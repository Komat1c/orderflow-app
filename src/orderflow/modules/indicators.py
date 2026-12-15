"""Small, dependency-free indicators on Bar sequences."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from orderflow.core.config import AtrMethod
from orderflow.core.models import Bar


class InsufficientDataError(ValueError):
    """Raised when a calculation does not have enough history to be meaningful."""


def true_ranges(bars: Sequence[Bar]) -> list[Decimal]:
    out: list[Decimal] = []
    prev_close: Decimal | None = None
    for b in bars:
        hl = b.high - b.low
        if prev_close is None:
            out.append(hl)
        else:
            out.append(max(hl, abs(b.high - prev_close), abs(b.low - prev_close)))
        prev_close = b.close
    return out


def atr(bars: Sequence[Bar], period: int, method: AtrMethod) -> Decimal:
    """Average true range. Wilder smoothing seeds with an SMA of the first ``period`` TRs."""
    if period <= 0:
        raise ValueError("period must be positive")
    if len(bars) < period:
        raise InsufficientDataError(f"ATR({period}) needs {period} bars, got {len(bars)}")
    trs = true_ranges(bars)
    if method is AtrMethod.SMA:
        return sum(trs[-period:], Decimal(0)) / period
    value = sum(trs[:period], Decimal(0)) / period
    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period
    return value
