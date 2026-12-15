"""Deribit options chain (public REST, no API key needed).

``public/get_book_summary_by_currency?currency=BTC&kind=option`` returns one row per
option with ``instrument_name`` (e.g. ``BTC-27DEC26-100000-C``), ``open_interest`` (in the
underlying: 1 = 1 BTC), ``mark_iv`` (percent), ``underlying_price`` (the forward used for
that expiry's implied volatility).
``public/get_index_price?index_name=btc_usd`` gives the spot index.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from orderflow.core.config import GexSettings
from orderflow.core.models import ZERO, OptionQuote

log = logging.getLogger(__name__)

_NAME_RE = re.compile(r"^([A-Z]+)-(\d{1,2})([A-Z]{3})(\d{2})-(\d+(?:d\d+)?)-([CP])$")
_MONTHS = {
    m: i
    for i, m in enumerate(
        ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1
    )
}


def parse_instrument_name(name: str, expiry_hour_utc: int) -> tuple[str, datetime, Decimal, bool]:
    """'BTC-27DEC26-100000-C' -> ('BTC', 2026-12-27 08:00 UTC, 100000, True)."""
    m = _NAME_RE.match(name)
    if not m:
        raise ValueError(f"not a Deribit option name: {name!r}")
    cur, day, mon, yy, strike, kind = m.groups()
    expiry = datetime(2000 + int(yy), _MONTHS[mon], int(day), expiry_hour_utc, tzinfo=UTC)
    return cur, expiry, Decimal(strike.replace("d", ".")), kind == "C"


def parse_book_summary(
    rows: Iterable[dict[str, Any]], expiry_hour_utc: int, fetched_at: datetime
) -> list[OptionQuote]:
    """Rows without open interest or implied volatility are skipped (they add no gamma).

    Quotes are stamped with ``fetched_at`` (our own clock), not ``creation_timestamp``,
    whose meaning is not clearly documented, so freshness checks cannot be fooled by it.
    """
    out = []
    skipped = 0
    for row in rows:
        try:
            cur, expiry, strike, is_call = parse_instrument_name(
                row["instrument_name"], expiry_hour_utc
            )
        except ValueError:
            skipped += 1
            continue
        oi = Decimal(str(row.get("open_interest") or 0))
        iv = Decimal(str(row.get("mark_iv") or 0)) / 100
        fwd = Decimal(str(row.get("underlying_price") or 0))
        if oi <= ZERO or iv <= ZERO or fwd <= ZERO:
            skipped += 1
            continue
        out.append(
            OptionQuote(
                cur,
                row["instrument_name"],
                expiry,
                strike,
                is_call,
                oi,
                iv,
                fwd,
                fetched_at,
            )
        )
    if skipped:
        log.debug("deribit: skipped %d option rows (no OI/IV or unparsable)", skipped)
    return out


class DeribitOptionsClient:
    def __init__(self, cfg: GexSettings, timeout_s: float) -> None:
        self._cfg = cfg
        self._timeout = timeout_s

    async def fetch(self, currency: str) -> tuple[list[OptionQuote], Decimal]:
        """(option quotes, spot index price)."""
        async with httpx.AsyncClient(base_url=self._cfg.rest_base_url, timeout=self._timeout) as c:
            summary = await c.get(
                self._cfg.book_summary_path, params={"currency": currency, "kind": "option"}
            )
            summary.raise_for_status()
            index = await c.get(
                self._cfg.index_price_path, params={"index_name": f"{currency.lower()}_usd"}
            )
            index.raise_for_status()
        quotes = parse_book_summary(
            summary.json()["result"], self._cfg.expiry_hour_utc, datetime.now(UTC)
        )
        spot = Decimal(str(index.json()["result"]["index_price"]))
        return quotes, spot
