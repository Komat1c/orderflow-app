"""Normalized market-data models shared by every module.

Design notes
------------
* Hot-path events (trades, book updates) are frozen ``slots`` dataclasses with minimal
  checks: we may process millions per day. Configuration, which is low-volume, is fully
  validated (see :mod:`orderflow.core.schema`).
* Prices and sizes are ``Decimal`` at the boundary, so exchange values are never
  corrupted by binary floating point. Analytics that key on price (footprints,
  profiles) use integer *ticks* via :meth:`Instrument.to_ticks`.
* All timestamps are timezone-aware UTC. Session logic (Cairo days) lives in
  :mod:`orderflow.core.sessions`, never here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from enum import Enum

ZERO = Decimal(0)


class Venue(str, Enum):
    BINANCE_USDM = "binance_usdm"
    BYBIT_LINEAR = "bybit_linear"


class AssetClass(str, Enum):
    CRYPTO_PERP = "crypto_perp"
    FUTURE = "future"
    EQUITY = "equity"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"

    @property
    def opposite(self) -> Side:
        return Side.SELL if self is Side.BUY else Side.BUY


def _require_utc(name: str, ts: datetime) -> None:
    if ts.tzinfo is None or ts.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be timezone-aware UTC, got {ts!r}")


def ms_to_utc(ms: int) -> datetime:
    """Convert exchange epoch milliseconds to an aware UTC datetime."""
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    venue: Venue
    asset_class: AssetClass
    tick_size: Decimal
    lot_size: Decimal
    min_notional: Decimal
    contract_multiplier: Decimal = Decimal(1)
    has_liquid_options: bool = False

    def __post_init__(self) -> None:
        for name in ("tick_size", "lot_size", "contract_multiplier"):
            if getattr(self, name) <= ZERO:
                raise ValueError(f"{self.symbol}: {name} must be positive")
        if self.min_notional < ZERO:
            raise ValueError(f"{self.symbol}: min_notional must be >= 0")

    @property
    def key(self) -> str:
        """Globally unique id, e.g. ``binance_usdm:BTCUSDT``."""
        return f"{self.venue.value}:{self.symbol}"

    def to_ticks(self, price: Decimal, *, strict: bool = True) -> int:
        """Price -> integer tick index. ``strict`` raises if price is off-grid."""
        q = price / self.tick_size
        rounded = q.to_integral_value(rounding=ROUND_HALF_EVEN)
        if strict and q != rounded:
            raise ValueError(f"{self.symbol}: price {price} not on tick grid {self.tick_size}")
        return int(rounded)

    def from_ticks(self, ticks: int) -> Decimal:
        return self.tick_size * ticks


@dataclass(frozen=True, slots=True)
class Trade:
    """One aggressor-classified print.

    ``aggressor`` is the side of the taker (market order). A BUY aggressor lifted the
    offer; a SELL aggressor hit the bid. Exchanges report this directly, so no tick-rule
    inference is needed for crypto.
    """

    instrument_key: str
    ts: datetime
    price: Decimal
    size: Decimal
    aggressor: Side
    trade_id: str
    recv_ts: datetime | None = None

    def __post_init__(self) -> None:
        _require_utc("ts", self.ts)
        if self.recv_ts is not None:
            _require_utc("recv_ts", self.recv_ts)
        if self.price <= ZERO or self.size <= ZERO:
            raise ValueError(f"trade {self.trade_id}: price and size must be positive")

    @property
    def notional(self) -> Decimal:
        return self.price * self.size

    @property
    def signed_size(self) -> Decimal:
        """+size for aggressive buys, -size for aggressive sells (delta contribution)."""
        return self.size if self.aggressor is Side.BUY else -self.size


@dataclass(frozen=True, slots=True)
class BookLevel:
    price: Decimal
    size: Decimal  # 0 means "remove this level" in a delta


@dataclass(frozen=True, slots=True)
class BookUpdate:
    """An L2 snapshot or incremental (diff) update.

    Sequence fields are venue-specific and interpreted by the venue's book synchronizer:
    Binance: U=first_update_id, u=final_update_id, pu=prev_final_update_id.
    Bybit:   u=final_update_id (1 means the venue reset the book).
    """

    instrument_key: str
    ts: datetime
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    is_snapshot: bool
    final_update_id: int
    first_update_id: int | None = None
    prev_final_update_id: int | None = None

    def __post_init__(self) -> None:
        _require_utc("ts", self.ts)


@dataclass(frozen=True, slots=True)
class Bar:
    """OHLCV bar with aggressor split, so delta is available at every timeframe."""

    instrument_key: str
    interval: str  # "1m", "4h", "session"
    start: datetime
    end: datetime  # exclusive
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    buy_volume: Decimal
    sell_volume: Decimal
    trade_count: int

    def __post_init__(self) -> None:
        _require_utc("start", self.start)
        _require_utc("end", self.end)
        if self.end <= self.start:
            raise ValueError("bar end must be after start")
        if not (self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high):
            raise ValueError(f"inconsistent OHLC for {self.instrument_key} at {self.start}")

    @property
    def delta(self) -> Decimal:
        return self.buy_volume - self.sell_volume


@dataclass(frozen=True, slots=True)
class OptionQuote:
    """One option's open interest and implied volatility at a point in time."""

    currency: str  # underlying, e.g. "BTC"
    instrument_name: str
    expiry: datetime  # UTC
    strike: Decimal
    is_call: bool
    open_interest: Decimal  # contracts, denominated in the underlying (1 = 1 BTC)
    mark_iv: Decimal  # annualised, as a fraction (0.55 = 55%)
    forward: Decimal  # underlying/forward price used by the venue for this expiry
    ts: datetime

    def __post_init__(self) -> None:
        _require_utc("expiry", self.expiry)
        _require_utc("ts", self.ts)
        if self.strike <= ZERO:
            raise ValueError(f"{self.instrument_name}: strike must be positive")
