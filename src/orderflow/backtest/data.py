"""Historical tick data for backtests.

Two free sources, both with the aggressor (taker) side the footprint needs:

* ``binance``: Binance USD-M futures daily ``aggTrades`` archives, e.g.
  ``https://data.binance.vision/data/futures/um/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2026-11-01.zip``.
  Each row: agg_trade_id, price, quantity, first_trade_id, last_trade_id, transact_time (ms),
  is_buyer_maker.
* ``bybit``: Bybit USDT perpetual daily trade files (the exchange the bot trades on), e.g.
  ``https://public.bybit.com/trading/BTCUSDT/BTCUSDT2026-11-01.csv.gz``. A header row names
  the columns (timestamp in seconds, symbol, side = taker side Buy/Sell, size, price, ...);
  rows are not guaranteed to be in time order, so each day is sorted.

Speed: a busy symbol has millions of rows per day. :func:`load_trades` optionally merges
prints with the same price and aggressor side inside a ``compression_ms`` window (one
second by default) before building ``Trade`` objects. Volume at price, delta and every
high/low are preserved exactly; only the order of prints *within* the window is coarsened.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from orderflow.core.models import Instrument, Side, Trade, ms_to_utc
from orderflow.modules.absorption import IcebergEvent
from orderflow.modules.gex import GammaRegime, GexResult, StrikeGex

log = logging.getLogger(__name__)


BINANCE = "binance"
BYBIT = "bybit"
SOURCES = (BINANCE, BYBIT)


def day_file(data_dir: Path, symbol: str, d: date, source: str = BINANCE) -> Path:
    if source == BYBIT:
        return data_dir / symbol / f"{symbol}{d.isoformat()}.csv.gz"
    return data_dir / symbol / f"{symbol}-aggTrades-{d.isoformat()}.zip"


def days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def compact_file(data_dir: Path, symbol: str, d: date, compression_ms: int) -> Path:
    return data_dir / "compact" / symbol / f"{symbol}-{d.isoformat()}-{compression_ms}ms.csv.gz"


def fetch_day(client: httpx.Client, base_url: str, path: Path, symbol: str) -> bool:
    """Stream one daily archive to disk. False when the exchange has not published it (404)."""
    url = f"{base_url}/{symbol}/{path.name}"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with client.stream("GET", url) as resp:
        if resp.status_code == 404:
            log.warning("%s: not published (%s)", path.name, url)
            return False
        resp.raise_for_status()
        with tmp.open("wb") as fh:
            for chunk in resp.iter_bytes(1 << 20):
                fh.write(chunk)
    tmp.rename(path)
    log.info("downloaded %s (%.1f MB)", path.name, path.stat().st_size / 1e6)
    return True


def stream_trades(
    data_dir: Path,
    base_url: str,
    instrument: Instrument,
    first: date,
    last: date,
    compression_ms: int,
    download: bool,
    keep_raw: bool = False,
    timeout_s: float = 300.0,
    source: str = BINANCE,
    missing: list[date] | None = None,
) -> Iterator[Trade]:
    """Trades for ``first..last`` one day at a time, using little disk.

    Each day is read from a small gzip cache of already-merged prints if present; otherwise
    the raw archive is used (downloaded first when ``download``), merged, written to the
    cache, and deleted unless ``keep_raw``. Missing days are skipped with a warning.
    """  # fmt: skip
    sym = instrument.symbol
    client = httpx.Client(timeout=timeout_s, follow_redirects=True) if download else None
    seq = 0
    try:
        for d in days(first, last):
            cache = compact_file(data_dir, sym, d, compression_ms)
            if not cache.exists():
                raw = day_file(data_dir, sym, d, source)
                if not raw.exists() and not (client and fetch_day(client, base_url, raw, sym)):
                    log.warning("%s %s: no data, day skipped", sym, d)
                    if missing is not None:
                        missing.append(d)
                    continue
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache.with_suffix(".part")
                loader = load_bybit_trades if source == BYBIT else load_trades
                with gzip.open(tmp, "wt", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh)
                    for t in loader([raw], instrument, compression_ms):
                        w.writerow(
                            [round(t.ts.timestamp() * 1000), t.price, t.size, t.aggressor.value]
                        )
                tmp.rename(cache)
                if not keep_raw:
                    raw.unlink()
            with gzip.open(cache, "rt", encoding="utf-8", newline="") as fh:
                for row in csv.reader(fh):
                    seq += 1
                    yield Trade(instrument.key, ms_to_utc(int(row[0])), Decimal(row[1]),
                                Decimal(row[2]), Side(row[3]), str(seq))  # fmt: skip
    finally:
        if client:
            client.close()


def _rows(path: Path) -> Iterator[list[str]]:
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if n.endswith(".csv")]
        with zf.open(names[0]) as raw:
            for row in csv.reader(io.TextIOWrapper(raw, "utf-8")):
                if row and row[0][:1].isdigit():
                    yield row


def load_trades(
    files: Iterable[Path], instrument: Instrument, compression_ms: int
) -> Iterator[Trade]:
    """Trades from daily archives in order, optionally merged per window/price/side."""
    key = instrument.key
    seq = 0
    for path in files:
        bucket: dict[tuple[str, bool], list[float | int]] = {}
        window = -1
        for row in _rows(path):
            ts = int(row[5])
            maker = row[6].strip().lower() in ("true", "1")
            if compression_ms <= 0:
                seq += 1
                yield Trade(
                    key,
                    ms_to_utc(ts),
                    Decimal(row[1]),
                    Decimal(row[2]),
                    Side.SELL if maker else Side.BUY,
                    str(seq),
                )
                continue
            w = ts // compression_ms
            if w != window:
                yield from _flush(bucket, key, seq)
                seq += len(bucket)
                bucket = {}
                window = w
            k = (row[1], maker)
            acc = bucket.get(k)
            if acc is None:
                bucket[k] = [ts, float(row[2])]
            else:
                acc[1] += float(row[2])
        yield from _flush(bucket, key, seq)
        seq += len(bucket)


def _flush(
    bucket: dict[tuple[str, bool], list[float | int]], key: str, seq: int
) -> Iterator[Trade]:
    for i, ((price, maker), (ts, qty)) in enumerate(
        sorted(bucket.items(), key=lambda kv: kv[1][0])
    ):
        size = Decimal(repr(round(float(qty), 8)))
        if size > 0:
            yield Trade(
                key,
                ms_to_utc(int(ts)),
                Decimal(price),
                size,
                Side.SELL if maker else Side.BUY,
                str(seq + i),
            )


# Bybit public trade files: columns are found by name (older files may lack some columns).
_BYBIT_DEFAULT_COLS = ("timestamp", "symbol", "side", "size", "price")


def _bybit_rows(path: Path) -> Iterator[tuple[int, str, float, bool]]:
    """(time ms, price text, size, seller is the aggressor) in file order."""
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        first = next(reader, None)
        if first is None:
            return
        header = [c.strip().lower() for c in first]
        has_header = not first[0][:1].isdigit()
        cols = header if has_header else list(_BYBIT_DEFAULT_COLS)
        try:
            i_ts, i_side = cols.index("timestamp"), cols.index("side")
            i_size, i_price = cols.index("size"), cols.index("price")
        except ValueError as exc:
            raise ValueError(f"{path.name}: unexpected Bybit columns {first}") from exc
        rows = reader if has_header else _chain_row(first, reader)
        for row in rows:
            if len(row) <= max(i_ts, i_side, i_size, i_price):
                continue
            ts = float(row[i_ts])
            ms = int(ts) if ts > 1e11 else round(ts * 1000)  # seconds (usual) or ms
            yield ms, row[i_price].strip(), float(row[i_size]), row[i_side].strip()[:1] in "Ss"


def _chain_row(first: list[str], rest: Iterator[list[str]]) -> Iterator[list[str]]:
    yield first
    yield from rest


def load_bybit_trades(
    files: Iterable[Path], instrument: Instrument, compression_ms: int
) -> Iterator[Trade]:
    """Bybit daily trade files in time order, optionally merged per window/price/side
    (the same merge as :func:`load_trades`; a whole day is read before sorting)."""
    key = instrument.key
    seq = 0
    for path in files:
        if compression_ms <= 0:
            rows = sorted(_bybit_rows(path), key=lambda r: r[0])
            for ms, price, size, sell in rows:
                seq += 1
                yield Trade(key, ms_to_utc(ms), Decimal(price), Decimal(repr(size)),
                            Side.SELL if sell else Side.BUY, str(seq))  # fmt: skip
            continue
        bucket: dict[tuple[int, str, bool], list[float | int]] = {}
        for ms, price, size, sell in _bybit_rows(path):
            k = (ms // compression_ms, price, sell)
            acc = bucket.get(k)
            if acc is None:
                bucket[k] = [ms, size]
            else:
                acc[0] = min(int(acc[0]), ms)
                acc[1] += size
        for (_, price, sell), (first_ms, qty) in sorted(
            bucket.items(), key=lambda kv: (kv[0][0], kv[1][0])
        ):
            size_d = Decimal(repr(round(float(qty), 8)))
            if size_d > 0:
                seq += 1
                yield Trade(key, ms_to_utc(int(first_ms)), Decimal(price), size_d,
                            Side.SELL if sell else Side.BUY, str(seq))  # fmt: skip


def mirror_constant(first_price: Decimal, multiplier: float, tick: Decimal) -> Decimal:
    """M for :func:`mirror_trades`: ``multiplier`` x the first price, on the tick grid (so
    every mirrored price stays on the grid too)."""
    raw = first_price * Decimal(str(multiplier))
    return (raw / tick).to_integral_value() * tick


def mirror_trades(trades: Iterable[Trade], mirror: Decimal) -> Iterator[Trade]:
    """Upside-down market for testing shorts with the long-side analysis: price -> M - price
    (highs become lows; absolute distances, ATR and the tick grid are preserved) and the
    aggressor side flips (aggressive buying becomes aggressive selling)."""
    for t in trades:
        price = mirror - t.price
        if price <= 0:
            raise ValueError(
                f"{t.instrument_key}: price {t.price} is above the mirror constant {mirror}; "
                "raise backtest.mirror_multiplier"
            )
        flipped = Side.SELL if t.aggressor is Side.BUY else Side.BUY
        yield replace(t, price=price, aggressor=flipped)


# ----------------------------------------------------------- recordings made by the app


@dataclass(frozen=True)
class Recordings:
    """Order-book icebergs and options GEX recorded live by the app, for one symbol."""

    icebergs: list[IcebergEvent]  # sorted by ts
    gex: list[GexResult]  # sorted by ts
    iceberg_days: set[date]  # days with an iceberg file (an empty day still had the book)
    gex_days: set[date]


def _read_lines(base: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in (base.with_suffix(".jsonl.gz"), base.with_suffix(".jsonl")):
        if path.exists():
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rt", encoding="utf-8") as fh:
                rows += [json.loads(line) for line in fh if line.strip()]
            break
    return rows


def _iceberg(r: dict[str, Any]) -> IcebergEvent:
    return IcebergEvent(
        Side(r["side"]), Decimal(r["price"]), Decimal(r["executed"]),
        Decimal(r["displayed_peak"]), int(r["refreshes"]),
        datetime.fromisoformat(r["first_ts"]), datetime.fromisoformat(r["ts"]),
    )  # fmt: skip


def _gex(r: dict[str, Any]) -> GexResult:
    def d(x: Any) -> Decimal | None:
        return None if x is None else Decimal(x)

    return GexResult(
        currency=r["currency"], ts=datetime.fromisoformat(r["ts"]), spot=Decimal(r["spot"]),
        options_used=int(r["options_used"]), net_gex=float(r["net_gex"]),
        gross_gex=float(r["gross_gex"]), regime=GammaRegime(r["regime"]),
        zero_gamma=d(r.get("zero_gamma")), call_wall=d(r.get("call_wall")),
        put_wall=d(r.get("put_wall")),
        top_strikes=tuple(StrikeGex(Decimal(k), float(c), float(p))
                          for k, c, p in r.get("top_strikes", [])),
        assumptions=f"recorded live ({r.get('provider', '?')})",
    )  # fmt: skip


def load_recordings(
    root: Path, symbol: str, currency: str | None, first: date, last: date
) -> Recordings:
    """Recordings for ``first..last`` (UTC days). Missing days simply aren't covered."""
    ice: list[IcebergEvent] = []
    gex: list[GexResult] = []
    ice_days: set[date] = set()
    gex_days: set[date] = set()
    for d in days(first, last):
        rows = _read_lines(root / "icebergs" / symbol / d.isoformat())
        if rows or (root / "icebergs" / symbol / f"{d.isoformat()}.jsonl.gz").exists():
            ice_days.add(d)
            ice += [_iceberg(r) for r in rows]
        if currency:
            g = _read_lines(root / "gex" / currency / d.isoformat())
            if g:
                gex_days.add(d)
                gex += [_gex(r) for r in g]
    return Recordings(
        sorted(ice, key=lambda e: e.ts), sorted(gex, key=lambda g: g.ts), ice_days, gex_days
    )
