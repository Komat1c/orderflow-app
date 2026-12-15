"""Historical tick loaders for backtesting.

Binance publishes daily aggTrades archives for USD-M futures at data.binance.vision.
CSV columns: agg_trade_id, price, quantity, first_trade_id, last_trade_id,
transact_time (ms), is_buyer_maker. Older files have no header row; newer ones do.
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

from orderflow.adapters.binance import instrument_key
from orderflow.core.models import Side, Trade, ms_to_utc

_TRUE = {"true", "1"}


def iter_binance_agg_trades_csv(lines: Iterator[str], symbol: str) -> Iterator[Trade]:
    key = instrument_key(symbol)
    last_ts = None
    for row in csv.reader(lines):
        if not row or not row[0].strip().isdigit():
            continue  # header or blank
        trade = Trade(
            instrument_key=key,
            ts=ms_to_utc(int(row[5])),
            price=Decimal(row[1]),
            size=Decimal(row[2]),
            aggressor=Side.SELL if row[6].strip().lower() in _TRUE else Side.BUY,
            trade_id=row[0],
        )
        if last_ts is not None and trade.ts < last_ts:
            raise ValueError(f"{symbol}: trades out of order at id {row[0]}")
        last_ts = trade.ts
        yield trade


def load_binance_agg_trades(path: str | Path, symbol: str) -> Iterator[Trade]:
    """Stream trades from a .csv or a .zip containing one .csv (no full load into memory)."""
    p = Path(path)
    if p.suffix == ".zip":
        with zipfile.ZipFile(p) as zf:
            names = [n for n in zf.namelist() if n.endswith(".csv")]
            if len(names) != 1:
                raise ValueError(f"{p}: expected exactly one CSV, found {names}")
            with zf.open(names[0]) as raw:
                yield from iter_binance_agg_trades_csv(io.TextIOWrapper(raw, "utf-8"), symbol)
    else:
        with p.open("r", encoding="utf-8") as fh:
            yield from iter_binance_agg_trades_csv(fh, symbol)
