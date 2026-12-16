"""Portfolio simulation: apply the live risk rules to simulated candidates.

Candidates (from :mod:`simulate`) above the chosen thresholds are taken in signal order,
exactly as the engine would gate them:

* one position per symbol (a later signal on the same symbol waits until it closes);
* at most ``risk.max_open_trades`` open, ``risk.max_trades_per_day`` per Cairo session;
* no new trade once the session's realised loss reaches ``risk.max_daily_loss_pct``;
* no new trade on a symbol within ``risk.cooldown_after_stop_minutes`` of a losing stop;
* size = ``risk.risk_per_trade_pct`` of current (realised) equity per trade, so a trade's
  P&L is its R multiple times that amount (compounding).

Exits are realised in time order before each new entry is considered.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from orderflow.backtest.simulate import Candidate
from orderflow.core.config import Settings
from orderflow.core.sessions import SessionCalendar

LOSING_STOPS = ("stop", "entry below stop")


# (candidate, equity) -> (risk in USD, None) or (0, reason to skip)
Sizer = Callable[[Candidate, float], tuple[float, str | None]]


@dataclass(frozen=True)
class Taken:
    candidate: Candidate
    risk_usd: float
    pnl_usd: float


@dataclass
class PortfolioResult:
    start_equity: float
    taken: list[Taken] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    equity_curve: list[tuple[datetime, float]] = field(default_factory=list)

    @property
    def end_equity(self) -> float:
        return self.equity_curve[-1][1] if self.equity_curve else self.start_equity


def select(cands: Sequence[Candidate], min_score: float, min_rr: float) -> list[Candidate]:
    return [c for c in cands if c.entry is not None and c.score >= min_score and c.rr >= min_rr]


def simulate_portfolio(
    cands: Sequence[Candidate],
    settings: Settings,
    calendar: SessionCalendar,
    min_score: float,
    min_rr: float,
    start_equity: float,
    sizer: Sizer | None = None,
) -> PortfolioResult:
    """``sizer``: risk in USD for a trade at the current equity, or a reason to skip it
    (default: ``risk.risk_per_trade_pct`` of equity, capped by ``max_leverage``)."""
    risk = settings.risk
    res = PortfolioResult(start_equity)
    equity = start_equity
    open_by_symbol: dict[str, Candidate] = {}
    exits: list[tuple[datetime, int, Candidate, float]] = []  # heap of (exit_ts, seq, cand, risk)
    day: date | None = None
    day_start, day_count = equity, 0
    seq = 0

    max_leverage = settings.execution.max_leverage
    cooldown = timedelta(minutes=risk.cooldown_after_stop_minutes)
    last_stop: dict[str, datetime] = {}

    def roll_day(d: date) -> None:
        nonlocal day, day_start, day_count
        if day is None or d > day:
            day, day_start, day_count = d, equity, 0

    def realise_until(ts: datetime | None) -> None:
        nonlocal equity
        while exits and (ts is None or exits[0][0] <= ts):
            ex_ts, _, c, risk_usd = heapq.heappop(exits)
            roll_day(calendar.session_date(ex_ts))
            pnl = c.r * risk_usd
            equity += pnl
            open_by_symbol.pop(c.symbol, None)
            if c.exit_reason in LOSING_STOPS:
                last_stop[c.symbol] = ex_ts
            res.taken.append(Taken(c, risk_usd, pnl))
            res.equity_curve.append((ex_ts, equity))

    def skip(reason: str) -> None:
        res.skipped[reason] = res.skipped.get(reason, 0) + 1

    ordered = sorted(
        select(cands, min_score, min_rr),
        key=lambda x: (x.entry_ts or x.signal_ts, x.signal_ts),
    )
    for c in ordered:
        assert c.entry_ts is not None and c.exit_ts is not None and c.entry is not None
        realise_until(c.entry_ts)
        roll_day(calendar.session_date(c.entry_ts))
        if equity <= 0:
            skip("no equity")
            continue
        if c.symbol in open_by_symbol:
            skip("already in a trade on the symbol")
            continue
        stopped = last_stop.get(c.symbol)
        if cooldown and stopped is not None and c.entry_ts - stopped < cooldown:
            skip("cooldown after a stop-out")
            continue
        if len(open_by_symbol) >= risk.max_open_trades:
            skip("max open trades")
            continue
        if day_count >= risk.max_trades_per_day:
            skip("max trades per day")
            continue
        if day_start - equity >= day_start * risk.max_daily_loss_pct / 100:
            skip("daily loss limit")
            continue
        if sizer is not None:
            sized, why = sizer(c, equity)
            if why is not None:
                skip(why)
                continue
            risk_usd = sized
        else:
            risk_usd = equity * risk.risk_per_trade_pct / 100
            if c.entry > 0 and c.risk_per_unit > 0:
                max_risk_usd = equity * max_leverage * (c.risk_per_unit / c.entry)
                risk_usd = min(risk_usd, max_risk_usd)
        open_by_symbol[c.symbol] = c
        day_count += 1
        seq += 1
        heapq.heappush(exits, (c.exit_ts, seq, c, risk_usd))
    realise_until(None)
    res.taken.sort(key=lambda t: t.candidate.exit_ts or t.candidate.signal_ts)
    return res


# --------------------------------------------------------------- the account, as the bot trades


@dataclass(frozen=True)
class AccountSizing:
    """Fixed order value per trade, as set in the app (risk.sizing: fixed_notional)."""

    min_usd: float
    max_usd: float
    lot_cap_usd: float = 0.0  # one smallest order allowed up to this when it exceeds max_usd


def fixed_order_sizer(
    sz: AccountSizing,
    lots: dict[str, tuple[float, float]],  # symbol -> (lot size, exchange min order value)
    min_score_of: dict[int, float],  # id(candidate) -> its strategy's min_score
    max_leverage: float,
) -> Sizer:
    """The live engine's fixed-order-value sizing (execution.risk.size_position) in floats:
    min_usd for a setup just at its strategy's min score, rising to max_usd at score 1.0;
    rounded to the lot; never under the exchange minimum; a coin whose smallest order costs
    more than max_usd (plus the one-lot allowance) is skipped, as live."""

    def size(c: Candidate, equity: float) -> tuple[float, str | None]:
        assert c.entry is not None
        lot, min_notional = lots.get(c.symbol, (0.0, 0.0))
        ms = min_score_of.get(id(c), 0.0)
        frac = 0.0 if ms >= 1 else min(1.0, max(0.0, (c.score - ms) / (1 - ms)))
        target = sz.min_usd + (sz.max_usd - sz.min_usd) * frac
        qty = target / c.entry
        if lot > 0:
            qty = math.floor(qty / lot + 1e-9) * lot
        floor_value = max(sz.min_usd, min_notional)
        if qty * c.entry < floor_value:
            qty = floor_value / c.entry
            if lot > 0:
                qty = math.ceil(qty / lot - 1e-9) * lot
        notional = qty * c.entry
        if notional > sz.max_usd + 1e-9 and not (sz.lot_cap_usd and notional <= sz.lot_cap_usd):
            return 0.0, "smallest order above the max order value"
        if notional > equity * max_leverage:
            return 0.0, "order needs more leverage than allowed"
        return qty * c.risk_per_unit, None

    return size


def simulate_account(
    per_strategy: Mapping[str, Sequence[Candidate]],
    strategy_settings: dict[str, Settings],
    account_settings: Settings,
    calendar: SessionCalendar,
    start_equity: float,
    sizer_for: Callable[[dict[int, float]], Sizer] | None = None,
) -> PortfolioResult:
    """All strategies trading ONE account the way the bot routes them: each strategy's
    setups that pass its own thresholds; when several fire on the same coin at the same bar,
    the highest score wins; then the account's risk rules (shared open slots, one trade per
    coin, per-day and daily-loss limits, cooldown) and its sizing."""
    best: dict[tuple[str, datetime], tuple[Candidate, float]] = {}
    for name, cands in per_strategy.items():
        sc = strategy_settings[name].scoring
        for c in select(cands, sc.min_score, sc.min_rr):
            c.tags["strategy"] = name
            key = (c.symbol, c.signal_ts)
            if key not in best or c.score > best[key][0].score:
                best[key] = (c, sc.min_score)
    merged = [c for c, _ in best.values()]
    min_score_of = {id(c): ms for c, ms in best.values()}
    sizer = sizer_for(min_score_of) if sizer_for else None
    return simulate_portfolio(merged, account_settings, calendar, 0.0, 0.0, start_equity, sizer)
