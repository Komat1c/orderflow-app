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
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from orderflow.backtest.simulate import Candidate
from orderflow.core.config import Settings
from orderflow.core.sessions import SessionCalendar

LOSING_STOPS = ("stop", "entry below stop")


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
) -> PortfolioResult:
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
