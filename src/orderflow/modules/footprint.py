"""Module 4: footprint bars and order-flow statistics.

Terminology
-----------
* **Bid volume** at a level = volume of aggressive *sells* there (market sells hit the bid).
* **Ask volume** at a level = volume of aggressive *buys* there (market buys lift the ask).
* **Delta** = ask volume - bid volume. **CVD** = cumulative delta.
* **Diagonal imbalance** (standard footprint convention): buyers at level ``r`` are compared
  with sellers one level below (``ask[r]`` vs ``bid[r-1]``), because a buyer lifting at
  ``r`` traded against an offer while the bid sat at ``r-1``. A buy imbalance needs
  ``ask[r] >= ratio x bid[r-1]``; a sell imbalance needs ``bid[r] >= ratio x ask[r+1]``.
  A zero on the other side counts as an imbalance if the level has enough volume, but a
  level whose diagonal partner lies outside the bar (asks at the low, bids at the high)
  is never compared, because that partner is always empty.
* **Stacked imbalances**: ``min_stacked_levels`` or more consecutive same-side imbalances.
  Stacked buy imbalances mark aggressive buyers and often act as support afterwards.
* **Unfinished auction**: both bid and ask volume printed at the bar's extreme level. The
  auction did not finish there, and price often revisits it. A finished low shows zero
  bid volume at the low: sellers stopped hitting it.
* **Large market orders**: Binance ``aggTrade`` messages already merge the fills of one
  taker order at one price, so a large aggTrade is a reasonable proxy for a large market
  order. Large = size >= ``large_trade_multiple`` x EWMA trade size and notional >= a floor.

Levels are stored at a fixed row height per bar (``row_ticks``, set from daily ATR at the
start of each session), which bounds memory, unlike tick resolution.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal
from enum import Enum

from orderflow.core.config import FootprintSettings
from orderflow.core.models import ZERO, Instrument, Side, Trade
from orderflow.pipeline.bars import BucketFn


@dataclass(frozen=True, slots=True)
class LargeTrade:
    ts: datetime
    price: Decimal
    size: Decimal
    aggressor: Side


@dataclass(frozen=True)
class FootprintBar:
    instrument_key: str
    interval: str
    start: datetime
    end: datetime
    row_ticks: int
    tick_size: Decimal
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    bid: dict[int, Decimal]  # row -> aggressive sell volume
    ask: dict[int, Decimal]  # row -> aggressive buy volume
    trade_count: int
    max_delta: Decimal  # highest running delta inside the bar
    min_delta: Decimal  # lowest running delta inside the bar
    large_buy_volume: Decimal
    large_sell_volume: Decimal
    large_buy_count: int
    large_sell_count: int
    largest_trades: tuple[LargeTrade, ...]

    @property
    def buy_volume(self) -> Decimal:
        return sum(self.ask.values(), ZERO)

    @property
    def sell_volume(self) -> Decimal:
        return sum(self.bid.values(), ZERO)

    @property
    def volume(self) -> Decimal:
        return self.buy_volume + self.sell_volume

    @property
    def delta(self) -> Decimal:
        return self.buy_volume - self.sell_volume

    @property
    def row_size(self) -> Decimal:
        return self.tick_size * self.row_ticks

    def row_of(self, price: Decimal) -> int:
        return int((price / self.row_size).to_integral_value(rounding=ROUND_FLOOR))

    def row_price(self, row: int) -> Decimal:
        """Lower edge of a level."""
        return self.row_size * row

    @property
    def high_row(self) -> int:
        return self.row_of(self.high)

    @property
    def low_row(self) -> int:
        return self.row_of(self.low)


class LargeTradeDetector:
    """Flags trades far above the recent typical size (EWMA, O(1) per trade)."""

    def __init__(self, multiple: float, alpha: float, min_notional: float) -> None:
        self._multiple = multiple
        self._alpha = alpha
        self._min_notional = Decimal(str(min_notional))
        self._ewma: float | None = None

    def check(self, trade: Trade) -> bool:
        size = float(trade.size)
        if self._ewma is None:
            self._ewma = size
            return False
        large = size >= self._multiple * self._ewma and trade.notional >= self._min_notional
        self._ewma = self._alpha * size + (1 - self._alpha) * self._ewma
        return large


@dataclass
class _Acc:
    start: datetime
    end: datetime
    row_ticks: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    bid: dict[int, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    ask: dict[int, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    trade_count: int = 0
    running: Decimal = ZERO
    max_delta: Decimal = ZERO
    min_delta: Decimal = ZERO
    large_buy_volume: Decimal = ZERO
    large_sell_volume: Decimal = ZERO
    large_buy_count: int = 0
    large_sell_count: int = 0
    largest: list[LargeTrade] = field(default_factory=list)


class FootprintBuilder:
    """Trade-by-trade footprint construction for one instrument."""

    def __init__(
        self,
        instrument: Instrument,
        label: str,
        bucket: BucketFn,
        row_ticks: int,
        cfg: FootprintSettings,
    ) -> None:
        self.instrument = instrument
        self.label = label
        self._bucket = bucket
        self._row_ticks = row_ticks
        self._cfg = cfg
        self._detector = LargeTradeDetector(
            cfg.large_trade_multiple, cfg.large_trade_ewma_alpha, cfg.large_trade_min_notional
        )
        self._acc: _Acc | None = None
        self._closed_until: datetime | None = None
        self.late_trades = 0

    def set_row_ticks(self, row_ticks: int) -> None:
        """Takes effect from the next bar; a bar never mixes level heights."""
        if row_ticks <= 0:
            raise ValueError("row_ticks must be positive")
        self._row_ticks = row_ticks

    def _freeze(self, a: _Acc) -> FootprintBar:
        return FootprintBar(
            self.instrument.key, self.label, a.start, a.end, a.row_ticks,
            self.instrument.tick_size, a.open, a.high, a.low, a.close, dict(a.bid), dict(a.ask),
            a.trade_count, a.max_delta, a.min_delta, a.large_buy_volume, a.large_sell_volume,
            a.large_buy_count, a.large_sell_count, tuple(a.largest),
        )  # fmt: skip

    def on_trade(self, t: Trade) -> list[FootprintBar]:
        is_large = self._detector.check(t)
        a = self._acc
        if (a is not None and t.ts < a.start) or (
            a is None and self._closed_until is not None and t.ts < self._closed_until
        ):
            self.late_trades += 1
            return []
        closed: list[FootprintBar] = []
        if a is not None and t.ts >= a.end:
            closed.append(self._freeze(a))
            self._closed_until = a.end
            a = None
        if a is None:
            start, end = self._bucket(t.ts)
            a = self._acc = _Acc(start, end, self._row_ticks, t.price, t.price, t.price, t.price)
        a.high = max(a.high, t.price)
        a.low = min(a.low, t.price)
        a.close = t.price
        a.trade_count += 1
        row = int(
            (t.price / (self.instrument.tick_size * a.row_ticks)).to_integral_value(
                rounding=ROUND_FLOOR
            )
        )
        if t.aggressor is Side.BUY:
            a.ask[row] += t.size
            a.running += t.size
        else:
            a.bid[row] += t.size
            a.running -= t.size
        a.max_delta = max(a.max_delta, a.running)
        a.min_delta = min(a.min_delta, a.running)
        if is_large:
            if t.aggressor is Side.BUY:
                a.large_buy_volume += t.size
                a.large_buy_count += 1
            else:
                a.large_sell_volume += t.size
                a.large_sell_count += 1
            a.largest.append(LargeTrade(t.ts, t.price, t.size, t.aggressor))
            if len(a.largest) > self._cfg.max_large_trades_kept_per_bar:
                a.largest.remove(min(a.largest, key=lambda x: x.size))
        return closed

    def flush_until(self, now: datetime) -> list[FootprintBar]:
        if self._acc is not None and self._acc.end <= now:
            bar = self._freeze(self._acc)
            self._closed_until = self._acc.end
            self._acc = None
            return [bar]
        return []

    def partial(self) -> FootprintBar | None:
        return self._freeze(self._acc) if self._acc else None


# ----------------------------------------------------------------------------- per-bar stats


@dataclass(frozen=True)
class StackedZone:
    side: Side  # BUY = stacked buy (ask) imbalances
    low: Decimal  # lower edge of the lowest level
    high: Decimal  # upper edge of the highest level
    levels: int


@dataclass(frozen=True)
class FootprintStats:
    start: datetime
    delta: Decimal
    delta_pct: float  # delta / volume
    volume: Decimal
    poc: Decimal  # lower edge of the highest-volume level
    buy_imbalance_rows: tuple[int, ...]
    sell_imbalance_rows: tuple[int, ...]
    stacked: tuple[StackedZone, ...]
    unfinished_high: bool
    unfinished_low: bool
    finished_low_zero_bid: bool  # no aggressive selling printed at the low
    finished_high_zero_ask: bool
    bar_delta_divergence: bool  # bar closed down on positive delta, or up on negative
    large_net_volume: Decimal  # large buys - large sells


def _runs(rows: Sequence[int], min_len: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    if not rows:
        return out
    start = prev = rows[0]
    for r in rows[1:]:
        if r == prev + 1:
            prev = r
            continue
        if prev - start + 1 >= min_len:
            out.append((start, prev))
        start = prev = r
    if prev - start + 1 >= min_len:
        out.append((start, prev))
    return out


# Closed bars are re-analysed on every scan; results are reused. The entry keeps a reference
# to the bar (so its id cannot be recycled) and the trade count guards against a bar that is
# still forming.
_STATS_CACHE: dict[int, tuple[FootprintBar, FootprintSettings, int, FootprintStats]] = {}
_STATS_CACHE_MAX = 20_000


def analyze_bar(bar: FootprintBar, cfg: FootprintSettings) -> FootprintStats:
    hit = _STATS_CACHE.get(id(bar))
    if hit is not None and hit[0] is bar and hit[1] is cfg and hit[2] == bar.trade_count:
        return hit[3]
    stats = _analyze_bar(bar, cfg)
    if len(_STATS_CACHE) >= _STATS_CACHE_MAX:
        _STATS_CACHE.clear()
    _STATS_CACHE[id(bar)] = (bar, cfg, bar.trade_count, stats)
    return stats


def _analyze_bar(bar: FootprintBar, cfg: FootprintSettings) -> FootprintStats:
    rows = sorted(set(bar.bid) | set(bar.ask))
    vol = bar.volume
    level_totals = {r: bar.bid.get(r, ZERO) + bar.ask.get(r, ZERO) for r in rows}
    mean_level = vol / len(rows) if rows else ZERO
    min_level = mean_level * Decimal(str(cfg.min_imbalance_level_volume_ratio))
    ratio = Decimal(str(cfg.imbalance_ratio))

    buys, sells = [], []
    hi, lo = bar.high_row, bar.low_row
    for r in rows:
        ask, bid = bar.ask.get(r, ZERO), bar.bid.get(r, ZERO)
        if r > lo and ask > ZERO and ask >= min_level and ask >= ratio * bar.bid.get(r - 1, ZERO):
            buys.append(r)
        if r < hi and bid > ZERO and bid >= min_level and bid >= ratio * bar.ask.get(r + 1, ZERO):
            sells.append(r)

    stacked = [
        StackedZone(Side.BUY, bar.row_price(a), bar.row_price(b + 1), b - a + 1)
        for a, b in _runs(buys, cfg.min_stacked_levels)
    ] + [
        StackedZone(Side.SELL, bar.row_price(a), bar.row_price(b + 1), b - a + 1)
        for a, b in _runs(sells, cfg.min_stacked_levels)
    ]
    poc_row = max(rows, key=lambda r: (level_totals[r], -r)) if rows else lo
    return FootprintStats(
        start=bar.start,
        delta=bar.delta,
        delta_pct=float(bar.delta / vol) if vol else 0.0,
        volume=vol,
        poc=bar.row_price(poc_row),
        buy_imbalance_rows=tuple(buys),
        sell_imbalance_rows=tuple(sells),
        stacked=tuple(stacked),
        unfinished_high=bar.bid.get(hi, ZERO) > ZERO and bar.ask.get(hi, ZERO) > ZERO,
        unfinished_low=bar.bid.get(lo, ZERO) > ZERO and bar.ask.get(lo, ZERO) > ZERO,
        finished_low_zero_bid=bar.bid.get(lo, ZERO) == ZERO,
        finished_high_zero_ask=bar.ask.get(hi, ZERO) == ZERO,
        bar_delta_divergence=(bar.close < bar.open and bar.delta > ZERO)
        or (bar.close > bar.open and bar.delta < ZERO),
        large_net_volume=bar.large_buy_volume - bar.large_sell_volume,
    )


# ----------------------------------------------------------------------------- series


def cumulative_delta(
    bars: Sequence[FootprintBar], session_starts: Sequence[datetime] = ()
) -> list[Decimal]:
    """CVD at each bar's close. Resets at any of ``session_starts`` (pass none for no reset)."""
    resets = set(session_starts)
    out, running = [], ZERO
    for b in bars:
        if b.start in resets:
            running = ZERO
        running += b.delta
        out.append(running)
    return out


def pivot_lows(lows: Sequence[Decimal], left: int, right: int) -> list[int]:
    """Indexes strictly lower than ``left`` bars before and not higher than ``right`` after."""
    out = []
    for i in range(left, len(lows) - right):
        if all(lows[i] < lows[j] for j in range(i - left, i)) and all(
            lows[i] <= lows[j] for j in range(i + 1, i + 1 + right)
        ):
            out.append(i)
    return out


class DivergenceKind(str, Enum):
    BULLISH = "bullish"  # price lower low, CVD higher low: selling is weakening
    BEARISH = "bearish"  # price higher high, CVD lower high: buying is weakening


@dataclass(frozen=True)
class Divergence:
    kind: DivergenceKind
    first_ts: datetime
    second_ts: datetime
    first_price: Decimal
    second_price: Decimal
    first_cvd: Decimal
    second_cvd: Decimal

    def describe(self) -> str:
        what = "lower low" if self.kind is DivergenceKind.BULLISH else "higher high"
        cvd = "higher" if self.second_cvd > self.first_cvd else "lower"
        return (
            f"{self.kind.value} delta divergence: price {what} {self.first_price} -> "
            f"{self.second_price}, CVD {cvd} {self.first_cvd} -> {self.second_cvd}"
        )


def delta_divergences(bars: Sequence[FootprintBar], cfg: FootprintSettings) -> list[Divergence]:
    """Compare the last two swing lows (and highs) in the lookback window against CVD.

    CVD here is anchored at the start of the lookback window (never reset), so swings
    on either side of a session boundary remain comparable.
    """
    window = list(bars)[-cfg.divergence_lookback_bars :]
    if len(window) < cfg.pivot_left_bars + cfg.pivot_right_bars + 2:
        return []
    cvd = cumulative_delta(window)
    out: list[Divergence] = []
    lows = pivot_lows([b.low for b in window], cfg.pivot_left_bars, cfg.pivot_right_bars)
    if len(lows) >= 2:
        i, j = lows[-2], lows[-1]
        if window[j].low < window[i].low and cvd[j] > cvd[i]:
            out.append(
                Divergence(
                    DivergenceKind.BULLISH,
                    window[i].start,
                    window[j].start,
                    window[i].low,
                    window[j].low,
                    cvd[i],
                    cvd[j],
                )
            )
    highs = pivot_lows([-b.high for b in window], cfg.pivot_left_bars, cfg.pivot_right_bars)
    if len(highs) >= 2:
        i, j = highs[-2], highs[-1]
        if window[j].high > window[i].high and cvd[j] < cvd[i]:
            out.append(
                Divergence(
                    DivergenceKind.BEARISH,
                    window[i].start,
                    window[j].start,
                    window[i].high,
                    window[j].high,
                    cvd[i],
                    cvd[j],
                )
            )
    return out


# ----------------------------------------------------------------------------- context


@dataclass(frozen=True)
class OrderFlowContext:
    """Order flow for the current session, as handed to scoring (module 8)."""

    session_cvd: Decimal
    last_bar: FootprintStats | None
    stacked_buy_zones: tuple[StackedZone, ...]  # this session, oldest first
    stacked_sell_zones: tuple[StackedZone, ...]
    divergences: tuple[Divergence, ...]
    large_buy_volume: Decimal  # this session
    large_sell_volume: Decimal
    bars: int
    reasons: tuple[str, ...]


def build_order_flow_context(
    bars: Sequence[FootprintBar], session_start: datetime, cfg: FootprintSettings
) -> OrderFlowContext:
    """Summarise footprint bars; ``bars`` should cover at least the divergence lookback."""
    today = [b for b in bars if b.start >= session_start]
    stats = [analyze_bar(b, cfg) for b in today]
    session_cvd = sum((b.delta for b in today), ZERO)
    buy_zones = tuple(z for s in stats for z in s.stacked if z.side is Side.BUY)
    sell_zones = tuple(z for s in stats for z in s.stacked if z.side is Side.SELL)
    divs = tuple(delta_divergences(bars, cfg))
    big_buy = sum((b.large_buy_volume for b in today), ZERO)
    big_sell = sum((b.large_sell_volume for b in today), ZERO)
    reasons = [f"session CVD {session_cvd:+} over {len(today)} bars"]
    reasons += [d.describe() for d in divs]
    if buy_zones:
        z = buy_zones[-1]
        reasons.append(f"{len(buy_zones)} stacked buy imbalance zone(s); latest {z.low}-{z.high}")
    if sell_zones:
        z = sell_zones[-1]
        reasons.append(f"{len(sell_zones)} stacked sell imbalance zone(s); latest {z.low}-{z.high}")
    if big_buy or big_sell:
        reasons.append(f"large market orders: buys {big_buy}, sells {big_sell}")
    last = stats[-1] if stats else None
    if last and last.unfinished_low:
        reasons.append("last bar: unfinished low (bid and ask both printed at the low)")
    if last and last.finished_low_zero_bid:
        reasons.append("last bar: finished low (zero bid volume at the low)")
    return OrderFlowContext(
        session_cvd,
        last,
        buy_zones,
        sell_zones,
        divs,
        big_buy,
        big_sell,
        len(today),
        tuple(reasons),
    )
