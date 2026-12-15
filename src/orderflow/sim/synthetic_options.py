"""Synthetic Deribit-style option chain for tests and demos (not market data)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from decimal import Decimal

from orderflow.core.models import OptionQuote

_MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def deribit_name(currency: str, expiry: datetime, strike: int, is_call: bool) -> str:
    return (
        f"{currency}-{expiry.day}{_MONTHS[expiry.month - 1]}{expiry.year % 100:02d}-"
        f"{strike}-{'C' if is_call else 'P'}"
    )


def synthetic_chain(
    now: datetime,
    spot: float = 100_000,
    currency: str = "BTC",
    put_peak: float = 0.95,  # put open interest concentrates 5% below spot
    call_peak: float = 1.10,  # call open interest concentrates 10% above spot
    expiry_days: tuple[int, ...] = (3, 10, 30),
) -> list[OptionQuote]:
    out = []
    for days in expiry_days:
        expiry = (now + timedelta(days=days)).replace(hour=8, minute=0, second=0, microsecond=0)
        for k in range(int(spot * 0.8), int(spot * 1.2) + 1, int(spot * 0.01)):
            m = k / spot
            iv = 0.50 + 0.6 * max(0.0, 1 - m) ** 2 * 4  # put skew
            for is_call, peak in ((True, call_peak), (False, put_peak)):
                oi = 50 + 1500 * math.exp(-(((m - peak) / 0.03) ** 2))
                out.append(
                    OptionQuote(
                        currency,
                        deribit_name(currency, expiry, k, is_call),
                        expiry,
                        Decimal(k),
                        is_call,
                        Decimal(str(round(oi, 1))),
                        Decimal(str(round(iv, 4))),
                        Decimal(str(round(spot * (1 + 0.0001 * days), 1))),
                        now,
                    )
                )
    return out
