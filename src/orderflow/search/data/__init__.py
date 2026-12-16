"""Dataset for the strategy search: recorded setups + price paths, as contiguous arrays.

Loaded from a recording directory (see :mod:`orderflow.search.data.record`):

* ``bars-<SYMBOL>-<first>.npz``: ``seconds`` OHLC bars (integer ticks) + traded value;
* ``setups-<SYMBOL>-<first>.csv.gz``: one row per scan with a low candidate;
* ``ticksim-<SYMBOL>-<first>.csv.gz``: the tick simulator's standard-strategy results.

Data integrity gate (:func:`integrity_gate`): chunks are merged per symbol, timestamps
must end up strictly increasing (exact duplicates from overlapping chunks are dropped,
anything else non-monotonic is an error), malformed bars (high < low, open/close outside
the range, non-positive prices) and zero-value bars are dropped and counted, nothing is
ever interpolated. A hole in the data longer than ``gap_seconds`` marks the next bar
``after_gap``; setups within ``gap_block_seconds`` after it are blocked (the replay's
lookbacks were built on incomplete data).

Features that need no fitting are computed here once, causally (from completed bars
before each setup only): daily ATR, 20-day efficiency ratio, higher-timeframe closes,
traded value in the hour before, hour of day. Anything fitted (median ATR, percentiles)
is fitted per fold by :class:`FoldContext` on the training window only.
"""

from __future__ import annotations

import csv
import gzip
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

DAY = 86_400
FOUR_H = 14_400
HTF = {"4h": FOUR_H, "1d": DAY}
_FILE_RE = re.compile(r"^(bars|setups|ticksim)-([A-Z0-9]+)-(\d{4}-\d{2}-\d{2})\.(npz|csv\.gz)$")

NUMERIC = (
    "tick",
    "last",
    "atr",
    "rvol",
    "session_low",
    "window",
    "at_low",
    "swept",
    "reclaimed",
    "ext_below_atr",
    "closes_below",
    "dist_atr",
    "reclaimed_val",
    "c_failed_sweep",
    "c_excess",
    "c_absorption",
    "c_exhaustion",
    "c_divergence",
    "c_value_reclaim",
    "c_gamma",
    "c_invalidation",
    "score",
    "coverage",
    "entry",
    "stop",
    "risk",
    "rr",
    "turn15",
    "turn30",
    "turn60",
    "turn240",
)
CATEGORICAL = ("low_type", "sweep", "day_type", "state", "behavior", "location", "absorption")


@dataclass
class Bars:
    """One symbol's price path, contiguous typed arrays (prices in quote currency)."""

    symbol: str
    tick: float
    seconds: int
    t: np.ndarray  # int64 bar start, epoch seconds, strictly increasing
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    v: np.ndarray  # traded value in the bar
    after_gap: np.ndarray  # bool: first bar after a hole in the data
    cum_v: np.ndarray = field(init=False)

    def __post_init__(self) -> None:
        self.cum_v = np.concatenate([[0.0], np.cumsum(self.v)])

    @property
    def n(self) -> int:
        return int(self.t.size)


@dataclass
class Htf:
    """Higher-timeframe bars (completed only are ever read): start times and closes."""

    start: np.ndarray
    close: np.ndarray
    high: np.ndarray
    low: np.ndarray
    cum_abs: np.ndarray  # cumulative |close change|, for efficiency ratios
    period: int


@dataclass
class Setups:
    """All recorded setups (every symbol), one row per scan, time-ordered."""

    ts: np.ndarray  # int64 epoch seconds
    sym: np.ndarray  # int index into Dataset.symbols
    num: dict[str, np.ndarray]  # float64 (NaN = not recorded / not applicable)
    cat: dict[str, np.ndarray]  # object arrays of strings
    vetoes: np.ndarray  # object array: " | "-joined hard vetoes under the standard rules
    targets: list[list[tuple[float, float]]]  # structure targets (price, allocation)
    # causal features, filled by Dataset.build_features
    i0: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    atr_d: np.ndarray = field(default_factory=lambda: np.zeros(0))
    er20: np.ndarray = field(default_factory=lambda: np.zeros(0))
    value_1h: np.ndarray = field(default_factory=lambda: np.zeros(0))
    hour: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    blocked_gap: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    structural_veto: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))

    @property
    def n(self) -> int:
        return int(self.ts.size)


@dataclass
class Integrity:
    duplicate_bars: int = 0
    malformed_bars: int = 0
    zero_value_bars: int = 0
    gaps: int = 0
    duplicate_setups: int = 0
    setups_outside_bars: int = 0
    setups_blocked_after_gap: int = 0

    def lines(self) -> list[str]:
        return [f"{k.replace('_', ' ')}: {v:,}" for k, v in self.__dict__.items()]


@dataclass
class Dataset:
    symbols: list[str]
    bars: dict[str, Bars]
    setups: Setups
    htf: dict[str, dict[str, Htf]]  # symbol -> "4h"/"1d" -> bars
    ticksim: dict[str, list[tuple[int, float, str]]]  # symbol -> (signal ts, R, exit reason)
    integrity: Integrity
    start: int  # first setup ts
    end: int  # last bar end
    daily_atr: dict[str, np.ndarray] = field(default_factory=dict)  # 14-day ATR per UTC day
    books: dict[int, BarBook] = field(default_factory=dict)  # bar-signal books by step (lazy)

    def rows_between(self, lo: int, hi: int) -> np.ndarray:
        """Boolean mask of setups with lo <= ts < hi."""
        return (self.setups.ts >= lo) & (self.setups.ts < hi)


# ------------------------------------------------------------------------------- loading


def _iso(s: str) -> int:
    return int(datetime.fromisoformat(s).timestamp())


def _float(x: str) -> float:
    try:
        return float(x) if x != "" else float("nan")
    except ValueError:
        return float("nan")


def load_bars_files(files: Sequence[Path], symbol: str, integ: Integrity) -> dict[str, Any]:
    parts = [np.load(f) for f in sorted(files)]
    tick = float(parts[0]["tick"][0])
    seconds = int(parts[0]["seconds"][0])
    t = np.concatenate([p["t"] for p in parts])
    cols = {k: np.concatenate([p[k] for p in parts]) for k in ("o", "h", "l", "c")}
    v = np.concatenate([p["v"] if "v" in p.files else np.ones(p["t"].size) for p in parts])
    return {"symbol": symbol, "tick": tick, "seconds": seconds, "t": t, "v": v, **cols}


def integrity_gate(raw: dict[str, Any], gap_seconds: int, integ: Integrity) -> Bars:
    """Merge, deduplicate, validate; never interpolate. See the module docstring."""
    t = np.asarray(raw["t"], dtype=np.int64)
    order = np.argsort(t, kind="stable")
    t = t[order]
    o, h, low, c = (np.asarray(raw[k])[order] for k in ("o", "h", "l", "c"))
    v = np.asarray(raw["v"], dtype=np.float64)[order]
    keep = np.ones(t.size, dtype=bool)
    if t.size:
        dup = np.concatenate([[False], t[1:] == t[:-1]])
        integ.duplicate_bars += int(dup.sum())
        keep &= ~dup
    bad = (h < low) | (o > h) | (o < low) | (c > h) | (c < low) | (low <= 0)
    integ.malformed_bars += int((bad & keep).sum())
    zero = v <= 0
    integ.zero_value_bars += int((zero & keep & ~bad).sum())
    keep &= ~bad & ~zero
    t, o, h, low, c, v = t[keep], o[keep], h[keep], low[keep], c[keep], v[keep]
    if t.size > 1 and not np.all(np.diff(t) > 0):
        raise ValueError(f"{raw['symbol']}: timestamps not strictly increasing after the gate")
    tick = float(raw["tick"])
    after_gap = np.zeros(t.size, dtype=bool)
    if t.size > 1:
        after_gap[1:] = np.diff(t) > gap_seconds
    integ.gaps += int(after_gap.sum())
    return Bars(
        raw["symbol"],
        tick,
        int(raw["seconds"]),
        t,
        o * tick,
        h * tick,
        low * tick,
        c * tick,
        v,
        after_gap,
    )


def make_htf(b: Bars, period: int) -> Htf:
    """Aggregate to ``period``-second bars aligned to the epoch (UTC days for 1d)."""
    k = b.t // period
    starts, idx = np.unique(k, return_index=True)
    ends = np.concatenate([idx[1:], [b.n]])
    close = b.c[ends - 1]
    high = np.maximum.reduceat(b.h, idx) if b.n else np.zeros(0)
    low = np.minimum.reduceat(b.l, idx) if b.n else np.zeros(0)
    absd = np.concatenate([[0.0], np.abs(np.diff(close))])
    return Htf(starts * period, close, high, low, np.cumsum(absd), period)


def _read_setups(files: Sequence[Path]) -> tuple[list[dict[str, str]], list[str]]:
    rows: list[dict[str, str]] = []
    for f in sorted(files):
        with gzip.open(f, "rt", encoding="utf-8", newline="") as fh:
            rows.extend(csv.DictReader(fh))
    return rows, sorted({r["symbol"] for r in rows})


def load_dataset(
    root: Path,
    gap_seconds: int = 900,
    gap_block_seconds: int = 4 * 3600,
    structural_vetoes: Sequence[str] = ("below the low", "acceptance below"),
    symbols: Sequence[str] | None = None,
) -> Dataset:
    files: dict[tuple[str, str], list[Path]] = {}
    for f in sorted(root.rglob("*")):
        m = _FILE_RE.match(f.name)
        if m:
            files.setdefault((m.group(1), m.group(2)), []).append(f)
    syms = sorted({s for (_, s) in files if symbols is None or s in symbols})
    if not syms:
        raise SystemExit(f"no recording in {root}")
    integ = Integrity()
    bars = {
        s: integrity_gate(load_bars_files(files[("bars", s)], s, integ), gap_seconds, integ)
        for s in syms
    }
    rows, _ = _read_setups([f for s in syms for f in files.get(("setups", s), [])])
    ticksim: dict[str, list[tuple[int, float, str]]] = {}
    for s in syms:
        out = []
        for f in files.get(("ticksim", s), []):
            with gzip.open(f, "rt", encoding="utf-8", newline="") as fh:
                out += [
                    (_iso(r["signal_ts"]), _float(r["r"]), r["exit_reason"])
                    for r in csv.DictReader(fh)
                ]
        ticksim[s] = sorted(out)
    setups = _setups_from_rows(rows, syms, integ)
    ds = Dataset(
        syms,
        bars,
        setups,
        {s: {k: make_htf(b, p) for k, p in HTF.items()} for s, b in bars.items()},
        ticksim,
        integ,
        int(setups.ts.min()) if setups.n else 0,
        max(int(b.t[-1]) + b.seconds for b in bars.values()),
    )
    build_features(ds, gap_block_seconds, structural_vetoes)
    return ds


def _setups_from_rows(rows: list[dict[str, str]], syms: list[str], integ: Integrity) -> Setups:
    sym_ix = {s: i for i, s in enumerate(syms)}
    seen: set[tuple[str, str]] = set()
    keep = []
    for r in rows:
        if r["symbol"] not in sym_ix:
            continue
        k = (r["symbol"], r["ts"])
        if k in seen:
            integ.duplicate_setups += 1
            continue
        seen.add(k)
        keep.append(r)
    keep.sort(key=lambda r: (r["ts"], r["symbol"]))
    ts = np.array([_iso(r["ts"]) for r in keep], dtype=np.int64)
    num = {k: np.array([_float(r.get(k, "")) for r in keep], dtype=np.float64) for k in NUMERIC}
    cat = {k: np.array([r.get(k, "") for r in keep], dtype=object) for k in CATEGORICAL}
    targets = []
    for r in keep:
        tg = []
        for part in filter(None, (r.get("targets") or "").split(";")):
            p, a, *_ = part.split(":")
            tg.append((float(p), float(a)))
        targets.append(tg)
    return Setups(
        ts,
        np.array([sym_ix[r["symbol"]] for r in keep], dtype=np.int64),
        num,
        cat,
        np.array([r.get("vetoes", "") for r in keep], dtype=object),
        targets,
    )


def build_features(ds: Dataset, gap_block_seconds: int, structural: Sequence[str]) -> None:
    """Causal features per setup (completed bars before the setup only)."""
    s = ds.setups
    n = s.n
    s.i0 = np.full(n, -1, dtype=np.int64)
    s.atr_d = np.full(n, np.nan)
    s.er20 = np.full(n, np.nan)
    s.value_1h = np.zeros(n)
    s.blocked_gap = np.zeros(n, dtype=bool)
    s.hour = (s.ts % DAY) // 3600
    s.structural_veto = np.array([any(p in v for p in structural) for v in s.vetoes], dtype=bool)
    for si, sym in enumerate(ds.symbols):
        m = np.nonzero(s.sym == si)[0]
        if not m.size:
            continue
        b = ds.bars[sym]
        ts = s.ts[m]
        # entry bar: the first bar that STARTS after the signal (never the signal's bar)
        i0 = np.searchsorted(b.t, ts, side="right")
        outside = (i0 >= b.n) | (ts < b.t[0])
        ds.integrity.setups_outside_bars += int(outside.sum())
        s.i0[m] = np.where(outside, -1, i0)
        lo = np.searchsorted(b.t, ts - 3600, side="left")
        s.value_1h[m] = b.cum_v[i0] - b.cum_v[lo]
        # gap block: time since the last after-gap bar at or before the signal
        gap_t = b.t[b.after_gap]
        if gap_t.size:
            j = np.searchsorted(gap_t, ts, side="right") - 1
            since = np.where(j >= 0, ts - gap_t[np.clip(j, 0, None)], np.inf)
            s.blocked_gap[m] = since < gap_block_seconds
        d = ds.htf[sym]["1d"]
        k = np.searchsorted(d.start + d.period, ts, side="right") - 1  # last completed day
        kk = np.clip(k, 0, None)
        datr = daily_atr(d)
        ds.daily_atr[sym] = datr
        s.atr_d[m] = np.where(k >= 0, datr[kk], np.nan)
        ok20 = k >= 20
        k20 = np.clip(k - 20, 0, None)
        path = d.cum_abs[kk] - d.cum_abs[k20]
        move = np.abs(d.close[kk] - d.close[k20])
        s.er20[m] = np.where(ok20 & (path > 0), move / np.where(path > 0, path, 1), np.nan)
    ds.integrity.setups_blocked_after_gap = int(s.blocked_gap.sum())


def daily_atr(d: Htf, period: int = 14) -> np.ndarray:
    """Simple 14-day average true range at the END of each day (NaN until 14 days)."""
    if not d.close.size:
        return np.zeros(0)
    tr = np.maximum(d.high[1:], d.close[:-1]) - np.minimum(d.low[1:], d.close[:-1])
    tr = np.concatenate([[d.high[0] - d.low[0]], tr])
    ctr = np.concatenate([[0.0], np.cumsum(tr)])
    k = np.arange(tr.size)
    out = (ctr[k + 1] - ctr[np.clip(k + 1 - period, 0, None)]) / period
    out[: period - 1] = np.nan
    return out


def htf_trend(ds: Dataset, tf: str, lookback: int) -> tuple[np.ndarray, np.ndarray]:
    """Per setup: (return over ``lookback`` completed ``tf`` bars, efficiency ratio)."""
    s = ds.setups
    ret = np.full(s.n, np.nan)
    er = np.full(s.n, np.nan)
    for si, sym in enumerate(ds.symbols):
        m = np.nonzero(s.sym == si)[0]
        if not m.size:
            continue
        h = ds.htf[sym][tf]
        k = np.searchsorted(h.start + h.period, s.ts[m], side="right") - 1
        ok = k >= lookback
        kk = np.clip(k, 0, None)
        kl = np.clip(k - lookback, 0, None)
        r = h.close[kk] - h.close[kl]
        path = h.cum_abs[kk] - h.cum_abs[kl]
        ret[m] = np.where(ok, r, np.nan)
        er[m] = np.where(ok & (path > 0), np.abs(r) / np.where(path > 0, path, 1), np.nan)
    return ret, er


class _NoTargets:
    """Bar signals carry no recorded structure targets."""

    def __getitem__(self, i: int) -> list[tuple[float, float]]:
        return []


@dataclass
class BarBook:
    """Signals on a fixed bar-close grid (default every 5 minutes) built from the recorded
    price path, for strategy families that do not start from the bot's setups. Same row
    attributes as :class:`Setups` so the portfolio clock takes either. Everything here is
    causal: a row at time ``ts`` uses only bars that ended by ``ts`` and enters on the first
    bar starting at or after ``ts``."""

    step: int
    ts: np.ndarray
    sym: np.ndarray
    i0: np.ndarray
    num: dict[str, np.ndarray]  # last, atr (= daily ATR), session_low / stop (unused: NaN)
    atr_d: np.ndarray
    er20: np.ndarray
    value_1h: np.ndarray
    hour: np.ndarray
    blocked_gap: np.ndarray
    targets: _NoTargets = field(default_factory=_NoTargets)
    _cache: dict[tuple[Any, ...], Any] = field(default_factory=dict, repr=False)

    @property
    def n(self) -> int:
        return int(self.ts.size)


def bar_book(ds: Dataset, step: int = 300, gap_block_seconds: int = 4 * 3600) -> BarBook:
    """Build (once per dataset) the bar-close signal grid."""
    hit = ds.books.get(step)
    if hit is not None:
        return hit
    parts = []
    for si, sym in enumerate(ds.symbols):
        b = ds.bars[sym]
        if not b.n:
            continue
        k = b.t // step
        starts, first = np.unique(k, return_index=True)
        last_i = np.concatenate([first[1:], [b.n]]) - 1
        ts = (starts + 1) * step  # the bar's close: every 15 s bar in it has ended
        i0 = np.searchsorted(b.t, ts, side="left")  # the first bar starting at/after it
        ok = i0 < b.n
        parts.append((si, ts[ok], i0[ok], b.c[last_i[ok]]))
    ts = np.concatenate([p[1] for p in parts])
    order = np.lexsort((np.concatenate([np.full(p[1].size, p[0]) for p in parts]), ts))
    sym = np.concatenate([np.full(p[1].size, p[0]) for p in parts])[order]
    ts = ts[order]
    i0 = np.concatenate([p[2] for p in parts])[order]
    last = np.concatenate([p[3] for p in parts])[order]
    n = ts.size
    atr_d = np.full(n, np.nan)
    er20 = np.full(n, np.nan)
    value_1h = np.zeros(n)
    blocked = np.zeros(n, dtype=bool)
    for si, name in enumerate(ds.symbols):
        m = np.nonzero(sym == si)[0]
        if not m.size:
            continue
        b = ds.bars[name]
        t = ts[m]
        lo = np.searchsorted(b.t, t - 3600, side="left")
        value_1h[m] = b.cum_v[i0[m]] - b.cum_v[lo]
        gap_t = b.t[b.after_gap]
        if gap_t.size:
            j = np.searchsorted(gap_t, t, side="right") - 1
            since = np.where(j >= 0, t - gap_t[np.clip(j, 0, None)], np.inf)
            blocked[m] = since < gap_block_seconds
        d = ds.htf[name]["1d"]
        kd = np.searchsorted(d.start + d.period, t, side="right") - 1
        kk = np.clip(kd, 0, None)
        atr_d[m] = np.where(kd >= 0, ds.daily_atr[name][kk], np.nan)
        k20 = np.clip(kd - 20, 0, None)
        path = d.cum_abs[kk] - d.cum_abs[k20]
        move = np.abs(d.close[kk] - d.close[k20])
        er20[m] = np.where((kd >= 20) & (path > 0), move / np.where(path > 0, path, 1), np.nan)
    nan = np.full(n, np.nan)
    book = BarBook(step, ts, sym, i0, {"last": last, "atr": atr_d, "session_low": nan,
                                        "stop": nan}, atr_d, er20, value_1h,
                   (ts % DAY) // 3600, blocked)  # fmt: skip
    ds.books[step] = book
    return book


def rolling_vwap(ds: Dataset, book: BarBook, hours: int) -> np.ndarray:
    """Volume-weighted average price of the ``hours`` before each row (traded value over
    traded size; size estimated per 15 s bar as value / typical price)."""
    key = ("vwap", hours)
    if key in book._cache:
        return np.asarray(book._cache[key])
    out = np.full(book.n, np.nan)
    for si, name in enumerate(ds.symbols):
        m = np.nonzero(book.sym == si)[0]
        if not m.size:
            continue
        b = ds.bars[name]
        typical = (b.h + b.l + b.c) / 3
        cs = np.concatenate([[0.0], np.cumsum(b.v / typical)])
        t = book.ts[m]
        hi = np.searchsorted(b.t, t, side="left")
        lo = np.searchsorted(b.t, t - hours * 3600, side="left")
        size = cs[hi] - cs[lo]
        val = b.cum_v[hi] - b.cum_v[lo]
        out[m] = np.where(size > 0, val / np.where(size > 0, size, 1), np.nan)
    if len(book._cache) > 64:
        book._cache.clear()
    book._cache[key] = out
    return out


def daily_range(ds: Dataset, book: BarBook, days: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per row: (high, low, efficiency ratio) of the ``days`` completed UTC days before it."""
    key = ("range", days)
    if key in book._cache:
        h, low, er = book._cache[key]
        return h, low, er
    hi_out = np.full(book.n, np.nan)
    lo_out = np.full(book.n, np.nan)
    er_out = np.full(book.n, np.nan)
    for si, name in enumerate(ds.symbols):
        m = np.nonzero(book.sym == si)[0]
        if not m.size:
            continue
        d = ds.htf[name]["1d"]
        nd = d.close.size
        if nd < days:
            continue
        win_hi = np.lib.stride_tricks.sliding_window_view(d.high, days).max(axis=1)
        win_lo = np.lib.stride_tricks.sliding_window_view(d.low, days).min(axis=1)
        k = np.searchsorted(d.start + d.period, book.ts[m], side="right") - 1  # last done day
        ok = k >= days - 1
        w = np.clip(k - (days - 1), 0, win_hi.size - 1)  # window ending at day k
        hi_out[m] = np.where(ok, win_hi[w], np.nan)
        lo_out[m] = np.where(ok, win_lo[w], np.nan)
        kk = np.clip(k, 0, None)
        kb = np.clip(k - days, 0, None)
        path = d.cum_abs[kk] - d.cum_abs[kb]
        move = np.abs(d.close[kk] - d.close[kb])
        er_out[m] = np.where((k >= days) & (path > 0), move / np.where(path > 0, path, 1),
                             np.nan)  # fmt: skip
    if len(book._cache) > 64:
        book._cache.clear()
    book._cache[key] = (hi_out, lo_out, er_out)
    return hi_out, lo_out, er_out


@dataclass(frozen=True)
class FoldContext:
    """Statistics fitted on ONE training window only, frozen for its OOS evaluation."""

    median_atr: dict[int, float]  # symbol index -> median setup ATR
    atr_d_sorted: dict[int, np.ndarray]  # symbol index -> sorted daily ATRs (percentiles)
    er_median: float  # trending vs ranging split
    fitted_on: tuple[int, int]
    median_atr_d: dict[int, float] = field(default_factory=dict)  # median daily ATR

    @classmethod
    def fit(cls, ds: Dataset, lo: int, hi: int) -> FoldContext:
        s = ds.setups
        m = ds.rows_between(lo, hi)
        med: dict[int, float] = {}
        med_d: dict[int, float] = {}
        pct: dict[int, np.ndarray] = {}
        for si, sym in enumerate(ds.symbols):
            atr = s.num["atr"][m & (s.sym == si)]
            atr = atr[np.isfinite(atr)]
            med[si] = float(np.median(atr)) if atr.size else float("nan")
            d = ds.htf[sym]["1d"]
            inside = (d.start >= lo) & (d.start + d.period <= hi)
            datr = ds.daily_atr[sym][inside]
            pct[si] = np.sort(datr[np.isfinite(datr)])
            med_d[si] = float(np.median(pct[si])) if pct[si].size else float("nan")
        er = s.er20[m]
        er = er[np.isfinite(er)]
        return cls(med, pct, float(np.median(er)) if er.size else 0.3, (lo, hi), med_d)

    def atr_percentile(self, ds: Dataset, book: Any = None) -> np.ndarray:
        """Every row's 14-day ATR as a percentile of the TRAINING window's daily values
        (rows of the recorded setups, or of a bar-signal book)."""
        s = ds.setups if book is None else book
        out = np.full(s.n, np.nan)
        for si, arr in self.atr_d_sorted.items():
            m = s.sym == si
            if arr.size:
                out[m] = np.searchsorted(arr, s.atr_d[m], side="right") / arr.size
        return out


def utc(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, UTC)
