"""Pre-trade risk: position sizing and the gates every new trade must pass.

All checks are pure functions of their inputs, so they are deterministic and testable.

Sizing
------
``qty = equity x risk_per_trade_pct / risk_per_unit`` where ``risk_per_unit`` comes from
scoring and already includes the stop distance, slippage and round-trip fees. The quantity
is rounded *down* to the lot size, then capped so that notional <= ``max_leverage`` x
equity. If the result is below one lot or the exchange's minimum notional, the trade is
rejected: the account is too small to take it at the configured risk.

Gates (a new trade is refused if any fails)
--------------------------------------------
* kill switch engaged;
* daily loss limit reached: equity is down ``max_daily_loss_pct`` from the start of the
  Cairo session (taken from the broker, so it includes unrealised P&L and anything that
  happened while the app was offline);
* ``max_open_trades`` reached, or a trade is already open on the symbol;
* ``max_trades_per_day`` reached;
* inside a high-impact news window;
* the symbol is blocked (e.g. an unexplained position found during reconciliation);
* the symbol had a losing stop-out less than ``cooldown_after_stop_minutes`` ago.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path

import yaml

from orderflow.core.config import ExecutionSettings, NewsSettings, RiskSettings, SizingMode
from orderflow.core.models import ZERO, Instrument

_HUNDRED = Decimal(100)


@dataclass(frozen=True)
class NewsEvent:
    time: datetime
    title: str
    before: timedelta
    after: timedelta

    def blocks(self, now: datetime) -> bool:
        return self.time - self.before <= now <= self.time + self.after


def load_news_calendar(cfg: NewsSettings, base_dir: Path | None = None) -> list[NewsEvent]:
    if not cfg.calendar_path:
        return []
    path = Path(cfg.calendar_path)
    if base_dir is not None and not path.is_absolute():
        path = base_dir / path
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = []
    for item in raw.get("events") or []:
        ts = datetime.fromisoformat(str(item["time"]))
        if ts.tzinfo is None:
            raise ValueError(f"news event {item.get('title')!r}: time needs a timezone (use Z)")
        out.append(NewsEvent(
            ts, str(item["title"]),
            timedelta(minutes=int(item.get("before_minutes", cfg.default_before_minutes))),
            timedelta(minutes=int(item.get("after_minutes", cfg.default_after_minutes))),
        ))  # fmt: skip
    return sorted(out, key=lambda e: e.time)


@dataclass
class DayStats:
    session_date: date
    start_equity: Decimal
    trades_opened: int = 0
    consecutive_losses: int = 0


def _in_asia_session(now: datetime, start_h: int, end_h: int) -> bool:
    h = now.astimezone(UTC).hour
    if start_h == end_h:
        return False
    if start_h < end_h:
        return start_h <= h < end_h
    return h >= start_h or h < end_h


@dataclass(frozen=True)
class SizeResult:
    qty: Decimal
    notional: Decimal
    risk_amount: Decimal  # money lost if stopped at the planned stop (incl. costs)
    reason: str | None  # set when the trade cannot be sized


def floor_to_lot(qty: Decimal, lot: Decimal) -> Decimal:
    return (qty / lot).to_integral_value(rounding=ROUND_FLOOR) * lot


def ceil_to_lot(qty: Decimal, lot: Decimal) -> Decimal:
    return (qty / lot).to_integral_value(rounding=ROUND_CEILING) * lot


def fixed_notional_target(risk: RiskSettings, score: float | None, min_score: float) -> Decimal:
    """Order value for ``fixed_notional`` sizing: the minimum for a setup that just clears
    the strategy's ``min_score``, rising linearly to the maximum at a score of 1.0."""
    lo, hi = Decimal(str(risk.fixed_notional_min_usd)), Decimal(str(risk.fixed_notional_max_usd))
    if score is None or min_score >= 1:
        return lo
    frac = min(1.0, max(0.0, (score - min_score) / (1 - min_score)))
    return lo + (hi - lo) * Decimal(str(round(frac, 4)))


def _size_fixed_notional(
    entry: Decimal, risk_per_unit: Decimal, instrument: Instrument, risk: RiskSettings,
    target: Decimal,
) -> SizeResult:  # fmt: skip
    hi = Decimal(str(risk.fixed_notional_max_usd))
    floor_value = max(Decimal(str(risk.fixed_notional_min_usd)), instrument.min_notional)
    qty = floor_to_lot(target / entry, instrument.lot_size)
    if qty * entry < floor_value:  # rounding down fell under the minimum: round up instead
        qty = ceil_to_lot(floor_value / entry, instrument.lot_size)
    notional = qty * entry
    cap = Decimal(str(risk.fixed_notional_lot_cap_usd))
    if notional > hi and cap > ZERO and notional <= cap:
        return SizeResult(
            qty, notional, qty * risk_per_unit,
            f"order value {notional:.2f}: the smallest possible order, above the {hi:.2f} "
            f"maximum but within the {cap:.2f} one-lot allowance",
        )  # fmt: skip
    if notional > hi:
        return SizeResult(
            qty, notional, ZERO,
            f"one order of {instrument.symbol} costs at least {notional:.2f} "
            f"(lot {instrument.lot_size}, exchange minimum {instrument.min_notional}), "
            f"above the {hi:.2f} maximum",
        )  # fmt: skip
    return SizeResult(qty, notional, qty * risk_per_unit, f"order value {notional:.2f}")


def size_position(
    equity: Decimal,
    entry: Decimal,
    risk_per_unit: Decimal,
    instrument: Instrument,
    risk: RiskSettings,
    execution: ExecutionSettings,
    score: float | None = None,
    min_score: float = 0.0,
) -> SizeResult:
    if equity <= ZERO:
        return SizeResult(ZERO, ZERO, ZERO, "no equity")
    if risk_per_unit <= ZERO:
        return SizeResult(ZERO, ZERO, ZERO, "risk per unit must be positive")
    cap = floor_to_lot(equity * Decimal(str(execution.max_leverage)) / entry, instrument.lot_size)
    if risk.sizing is SizingMode.FIXED_NOTIONAL:
        res = _size_fixed_notional(
            entry, risk_per_unit, instrument, risk, fixed_notional_target(risk, score, min_score)
        )
        if res.risk_amount > ZERO and res.qty > cap:
            return SizeResult(
                res.qty, res.notional, ZERO,
                f"order value {res.notional:.2f} needs more than {execution.max_leverage}x "
                f"leverage on equity {equity:.2f}",
            )  # fmt: skip
        return res
    budget = equity * Decimal(str(risk.risk_per_trade_pct)) / _HUNDRED
    qty = floor_to_lot(budget / risk_per_unit, instrument.lot_size)
    note = None
    if qty > cap:
        qty, note = cap, f"capped by max leverage {execution.max_leverage}x"
    notional = qty * entry
    if qty < instrument.lot_size:
        return SizeResult(
            qty,
            notional,
            ZERO,
            f"account too small: {budget:.2f} risk buys less than one lot "
            f"({instrument.lot_size}) at {risk_per_unit:.2f} risk per unit",
        )
    if notional < instrument.min_notional:
        return SizeResult(
            qty,
            notional,
            ZERO,
            f"notional {notional:.2f} below exchange minimum {instrument.min_notional}",
        )
    return SizeResult(qty, notional, qty * risk_per_unit, note)


def trade_gates(
    *,
    now: datetime,
    symbol: str,
    equity: Decimal,
    day: DayStats,
    open_symbols: Sequence[str],
    kill_switch: bool,
    blocked_symbols: Sequence[str],
    news: Sequence[NewsEvent],
    risk: RiskSettings,
    last_stop_out: Mapping[str, datetime] | None = None,
    last_close_ts: datetime | None = None,
) -> list[str]:
    """Reasons to refuse a new trade (empty list = allowed)."""
    out: list[str] = []
    stopped = (last_stop_out or {}).get(symbol)
    cooldown = timedelta(minutes=risk.cooldown_after_stop_minutes)
    if cooldown and stopped is not None and now - stopped < cooldown:
        out.append(
            f"cooldown: {symbol} stopped out at {stopped:%H:%M} UTC, "
            f"waiting {risk.cooldown_after_stop_minutes} min"
        )
    if kill_switch:
        out.append("kill switch engaged")
    loss_limit = day.start_equity * Decimal(str(risk.max_daily_loss_pct)) / _HUNDRED
    if day.start_equity - equity >= loss_limit:
        out.append(
            f"daily loss limit hit: equity {equity:.2f} vs start {day.start_equity:.2f} "
            f"(limit {risk.max_daily_loss_pct}%)"
        )
    if len(open_symbols) >= risk.max_open_trades:
        out.append(f"max open trades ({risk.max_open_trades}) reached")
    if symbol in open_symbols:
        out.append(f"already in a trade on {symbol}")
    if day.trades_opened >= risk.max_trades_per_day:
        out.append(f"max trades per day ({risk.max_trades_per_day}) reached")
    if symbol in blocked_symbols:
        out.append(f"{symbol} blocked (unexplained position found at reconciliation)")
    event = next((e for e in news if e.blocks(now)), None)
    if event is not None:
        out.append(f"news blackout: {event.title} at {event.time:%Y-%m-%d %H:%M} UTC")
    if risk.skip_asia_session and _in_asia_session(
        now, risk.asia_start_hour_utc, risk.asia_end_hour_utc
    ):
        out.append(
            f"session filter: Asia hours ({risk.asia_start_hour_utc:02d}:00-"
            f"{risk.asia_end_hour_utc:02d}:00 UTC) skipped"
        )
    if risk.max_consecutive_losses > 0 and day.consecutive_losses >= risk.max_consecutive_losses:
        out.append(
            f"circuit breaker: {day.consecutive_losses} consecutive losses "
            f"(limit {risk.max_consecutive_losses})"
        )
    if risk.post_trade_cooldown_minutes > 0 and last_close_ts is not None:
        post_cd = timedelta(minutes=risk.post_trade_cooldown_minutes)
        if now - last_close_ts < post_cd:
            out.append(
                f"post-trade cooldown: last trade closed at {last_close_ts:%H:%M} UTC, "
                f"waiting {risk.post_trade_cooldown_minutes} min"
            )
    return out
