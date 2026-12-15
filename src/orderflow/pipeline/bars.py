"""Trade -> bar aggregation with aggressor split (so every bar carries delta).

Intraday bars either anchor to each session start (default: no bar spans two Cairo
days) or to UTC epoch multiples of the interval (a 4h bar starts at 00:00, 04:00 UTC). Session bars align to the configured session calendar (Cairo days).
Empty intervals produce no bar; downstream code must not assume contiguous bars.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from orderflow.core.models import ZERO, Bar, Side, Trade
from orderflow.core.sessions import SessionCalendar

log = logging.getLogger(__name__)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
BucketFn = Callable[[datetime], tuple[datetime, datetime]]


def epoch_buckets(interval: timedelta) -> BucketFn:
    if interval <= timedelta(0):
        raise ValueError("interval must be positive")

    def bucket(ts: datetime) -> tuple[datetime, datetime]:
        n = (ts - _EPOCH) // interval
        start = _EPOCH + n * interval
        return start, start + interval

    return bucket


def session_anchored_buckets(interval: timedelta, calendar: SessionCalendar) -> BucketFn:
    """Buckets counted from each session's start, truncated at the session end.

    No bar ever spans two sessions, which keeps profiles and session lows clean. On a
    23h or 25h DST session the last bar is simply shorter or the count changes.
    """
    if interval <= timedelta(0):
        raise ValueError("interval must be positive")

    def bucket(ts: datetime) -> tuple[datetime, datetime]:
        s = calendar.session_for(ts)
        start = s.start + ((ts - s.start) // interval) * interval
        return start, min(start + interval, s.end)

    return bucket


def session_buckets(calendar: SessionCalendar) -> BucketFn:
    def bucket(ts: datetime) -> tuple[datetime, datetime]:
        s = calendar.session_for(ts)
        return s.start, s.end

    return bucket


@dataclass
class _Acc:
    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal = ZERO
    buy_volume: Decimal = ZERO
    sell_volume: Decimal = ZERO
    trade_count: int = 0

    def add(self, t: Trade) -> None:
        self.high = max(self.high, t.price)
        self.low = min(self.low, t.price)
        self.close = t.price
        self.volume += t.size
        if t.aggressor is Side.BUY:
            self.buy_volume += t.size
        else:
            self.sell_volume += t.size
        self.trade_count += 1


class BarBuilder:
    """Builds bars for one interval across many instruments.

    ``on_trade`` returns bars that closed because a trade arrived in a later bucket.
    ``flush_until`` closes bars whose end has passed, so quiet markets still emit
    bars on a clock tick.
    """

    def __init__(self, label: str, bucket: BucketFn) -> None:
        self.label = label
        self._bucket = bucket
        self._open: dict[str, _Acc] = {}
        self._closed_until: dict[str, datetime] = {}
        self.late_trades = 0

    def _emit(self, key: str, acc: _Acc) -> Bar:
        return Bar(
            key,
            self.label,
            acc.start,
            acc.end,
            acc.open,
            acc.high,
            acc.low,
            acc.close,
            acc.volume,
            acc.buy_volume,
            acc.sell_volume,
            acc.trade_count,
        )

    def on_trade(self, trade: Trade) -> list[Bar]:
        key = trade.instrument_key
        acc = self._open.get(key)
        closed_until = self._closed_until.get(key)
        if (acc is not None and trade.ts < acc.start) or (
            acc is None and closed_until is not None and trade.ts < closed_until
        ):
            self.late_trades += 1
            log.debug("%s %s: late trade %s dropped", key, self.label, trade.trade_id)
            return []
        closed: list[Bar] = []
        if acc is not None and trade.ts >= acc.end:
            closed.append(self._emit(key, acc))
            self._closed_until[key] = acc.end
            acc = None
        if acc is None:
            start, end = self._bucket(trade.ts)
            acc = _Acc(start, end, trade.price, trade.price, trade.price, trade.price)
            self._open[key] = acc
        acc.add(trade)
        return closed

    def flush_until(self, now: datetime) -> list[Bar]:
        closed = []
        for key, acc in list(self._open.items()):
            if acc.end <= now:
                closed.append(self._emit(key, acc))
                self._closed_until[key] = acc.end
                del self._open[key]
        return closed

    def partial(self, instrument_key: str) -> Bar | None:
        """The still-forming bar (useful for live 'current session' views)."""
        acc = self._open.get(instrument_key)
        return self._emit(instrument_key, acc) if acc else None
