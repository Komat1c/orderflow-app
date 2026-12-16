"""Strategy families for the search: decoupled entry, context filter, exit and sizing blocks.

A family names 4-7 tunable parameters (the search space, with ranges, lives in
``config/search/*.yaml``) and turns a parameter set into

* an entry mask over the recorded setups (signal + regime/context filters),
* an :class:`EntrySpec` (market or post-only limit) and an :class:`ExitSpec`.

Every family shares the base mask: a valid entry bar after the signal, no structural veto
under the bot's rules (price still below the low, acceptance below it), not right after a
data gap. New families plug in by adding a :class:`Family` to :data:`FAMILIES`; the
optimizer, validation and reports need no change.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from orderflow.search.data import (
    BarBook,
    Dataset,
    FoldContext,
    bar_book,
    daily_range,
    htf_trend,
    rolling_vwap,
)
from orderflow.search.simulator import EntrySpec, ExitSpec

Params = Mapping[str, Any]
MIN_PARAMS, MAX_PARAMS = 4, 7


@dataclass(frozen=True)
class ParamSpec:
    name: str
    kind: str  # float | int | cat
    low: float = 0.0
    high: float = 1.0
    choices: tuple[Any, ...] = ()

    @classmethod
    def parse(cls, name: str, raw: Mapping[str, Any]) -> ParamSpec:
        if "choices" in raw:
            return cls(name, "cat", choices=tuple(raw["choices"]))
        kind = str(raw.get("type", "float"))
        if kind not in ("float", "int"):
            raise ValueError(f"{name}: type must be float, int or choices")
        lo, hi = float(raw["low"]), float(raw["high"])
        if not lo <= hi:
            raise ValueError(f"{name}: low > high")
        return cls(name, kind, lo, hi)

    @property
    def numeric(self) -> bool:
        return self.kind != "cat"

    def from_unit(self, u: float) -> Any:
        """Map u in [0, 1) onto the range (random / Latin hypercube sampling)."""
        u = min(max(u, 0.0), 1.0 - 1e-12)
        if self.kind == "cat":
            return self.choices[int(u * len(self.choices))]
        x = self.low + u * (self.high - self.low)
        return round(x) if self.kind == "int" else float(x)

    def clip(self, x: float) -> Any:
        x = min(max(x, self.low), self.high)
        return round(x) if self.kind == "int" else float(x)

    def perturb(self, value: Any, frac: float) -> Any:
        """value x (1 + frac), clipped; a zero value moves by frac of the range."""
        base = float(value)
        x = base * (1 + frac) if base != 0 else frac * (self.high - self.low)
        return self.clip(x)


@dataclass(frozen=True)
class Selection:
    """Rows of a book to act on (time order), with optional per-row direction (1 long,
    -1 short) and explicit stop / target prices."""

    rows: np.ndarray
    direction: np.ndarray | None = None
    stop_px: np.ndarray | None = None
    target_px: np.ndarray | None = None


@dataclass(frozen=True)
class Family:
    name: str
    summary: str
    tunables: tuple[str, ...]
    signal: Callable[[Dataset, FoldContext, Params], np.ndarray] | None = None
    entry: Callable[[Params], EntrySpec] = field(default=lambda p: EntrySpec())
    exit: Callable[[Params], ExitSpec] = field(default=lambda p: ExitSpec())
    # "setups": acts on the bot's recorded setups (long), via ``signal`` (a mask);
    # "bars": acts on the 5-minute bar-close grid, via ``select`` (long and/or short)
    book: str = "setups"
    select: Callable[[Dataset, FoldContext, Params], Selection] | None = None

    def check(self, space: Mapping[str, ParamSpec]) -> None:
        if set(space) != set(self.tunables):
            raise ValueError(
                f"{self.name}: the config must give ranges for exactly "
                f"{sorted(self.tunables)} (got {sorted(space)})"
            )
        if not MIN_PARAMS <= len(self.tunables) <= MAX_PARAMS:
            raise ValueError(f"{self.name}: {len(self.tunables)} parameters, allowed 4-7")


def base_mask(ds: Dataset) -> np.ndarray:
    s = ds.setups
    sl = s.num["session_low"]
    return (
        (s.i0 >= 0)
        & ~s.blocked_gap
        & ~s.structural_veto
        & np.isfinite(s.num["atr"])
        & (s.num["atr"] > 0)
        & np.isfinite(sl)
        & (sl < s.num["last"])
    )


def _ge(x: np.ndarray, v: float) -> np.ndarray:
    return np.nan_to_num(x, nan=-math.inf) >= v


def _exit(p: Params, max_hold_h: float = 72.0) -> ExitSpec:
    return ExitSpec(
        stop_buffer_atr=float(p["stop_buffer_atr"]),
        target_r=float(p["target_r"]),
        trail_atr=float(p.get("trail_atr", 0.0)),
        breakeven_r=float(p.get("breakeven_r", 0.0)),
        max_hold_h=float(p.get("max_hold_h", max_hold_h)),
    )


# --- signals -------------------------------------------------------------------------------


def _sweep_reclaim(ds: Dataset, ctx: FoldContext, p: Params) -> np.ndarray:
    n = ds.setups.num
    pct = _atr_pct(ds, ctx)
    return (
        (n["swept"] == 1)
        & (n["reclaimed"] == 1)
        & _ge(n["score"], p["min_score"])
        & _ge(n["ext_below_atr"], p["min_ext_below_atr"])
        & (np.nan_to_num(pct, nan=2.0) <= p["atr_pct_max"])
    )


def _confirmed_turn(ds: Dataset, ctx: FoldContext, p: Params) -> np.ndarray:
    n = ds.setups.num
    col = {"15m": "turn15", "30m": "turn30", "1h": "turn60", "4h": "turn240"}[str(p["confirm"])]
    return (n[col] == 1) & _ge(n["score"], p["min_score"])


def _absorption(ds: Dataset, ctx: FoldContext, p: Params) -> np.ndarray:
    s = ds.setups
    start, length = int(p["hour_start"]), int(p["hour_len"])
    in_window = ((s.hour - start) % 24) < length
    return (
        _ge(s.num["c_absorption"], p["min_absorption"])
        & _ge(s.num["score"], p["min_score"])
        & in_window
    )


def _value_reclaim(ds: Dataset, ctx: FoldContext, p: Params) -> np.ndarray:
    n = ds.setups.num
    return _ge(n["c_value_reclaim"], p["min_value_reclaim"]) & _ge(n["score"], p["min_score"])


def _maker_reversal(ds: Dataset, ctx: FoldContext, p: Params) -> np.ndarray:
    n = ds.setups.num
    return (n["swept"] == 1) & _ge(n["score"], p["min_score"])


def _trend_aligned(ds: Dataset, ctx: FoldContext, p: Params) -> np.ndarray:
    ret, er = _trend(ds, str(p["trend_tf"]), int(p["trend_lookback"]))
    n = ds.setups.num
    return (
        (np.nan_to_num(ret, nan=-1.0) > 0)
        & _ge(er, p["min_trend_er"])
        & _ge(n["score"], p["min_score"])
    )


# small caches: fitted percentiles per fold, higher-timeframe trends per (tf, lookback)
_PCT: dict[int, tuple[FoldContext, np.ndarray]] = {}


def _atr_pct(ds: Dataset, ctx: FoldContext) -> np.ndarray:
    key = id(ctx)
    hit = _PCT.get(key)
    if hit is None or hit[0] is not ctx:
        if len(_PCT) > 64:
            _PCT.clear()
        hit = (ctx, ctx.atr_percentile(ds))
        _PCT[key] = hit
    return hit[1]


_TREND: dict[tuple[int, str, int], tuple[Dataset, tuple[np.ndarray, np.ndarray]]] = {}


def _trend(ds: Dataset, tf: str, lookback: int) -> tuple[np.ndarray, np.ndarray]:
    key = (id(ds), tf, lookback)
    hit = _TREND.get(key)
    if hit is None or hit[0] is not ds:
        if len(_TREND) > 32:
            _TREND.clear()
        hit = (ds, htf_trend(ds, tf, lookback))
        _TREND[key] = hit
    return hit[1]


# --- bar-based families: buy cheap, sell expensive -----------------------------------------


def _sides(p: Params) -> tuple[bool, bool]:
    side = str(p.get("side", "both"))
    return side in ("long", "both"), side in ("short", "both")


def _combine(
    book: BarBook, long_m: np.ndarray, short_m: np.ndarray,
    long_stop: np.ndarray, short_stop: np.ndarray, long_tp: np.ndarray, short_tp: np.ndarray,
) -> Selection:  # fmt: skip
    ok = ~book.blocked_gap & (book.i0 >= 0)
    long_m &= ok
    short_m &= ok
    rows = np.nonzero(long_m | short_m)[0]
    is_long = long_m[rows]
    return Selection(
        rows,
        np.where(is_long, 1, -1),
        np.where(is_long, long_stop[rows], short_stop[rows]),
        np.where(is_long, long_tp[rows], short_tp[rows]),
    )


def _vwap_stretch(ds: Dataset, ctx: FoldContext, p: Params) -> Selection:
    """Buy when price is stretched below its rolling VWAP (in daily-ATR units), sell short
    when stretched above; take profit part or all of the way back to the VWAP."""
    book = bar_book(ds)
    vwap = rolling_vwap(ds, book, int(p["vwap_hours"]))
    last, atr = book.num["last"], book.atr_d
    good = np.isfinite(vwap) & np.isfinite(atr) & (atr > 0)
    dev = np.where(good, (last - vwap) / np.where(good, atr, 1), 0.0)
    calm = np.nan_to_num(book.er20, nan=1.0) <= float(p["max_er"])
    k = float(p["entry_dev_atr"])
    want_long, want_short = _sides(p)
    long_m = good & calm & (dev <= -k) if want_long else np.zeros(book.n, dtype=bool)
    short_m = good & calm & (dev >= k) if want_short else np.zeros(book.n, dtype=bool)
    stop_d = float(p["stop_atr"]) * atr
    tp = last + float(p["target_frac"]) * (vwap - last)
    return _combine(book, long_m, short_m, last - stop_d, last + stop_d, tp, tp)


def _range_trade(ds: Dataset, ctx: FoldContext, p: Params) -> Selection:
    """In a sideways market (low efficiency ratio over the range), buy near the bottom of
    the last N days' range and sell short near the top; target a level inside the range."""
    book = bar_book(ds)
    hi, lo, er = daily_range(ds, book, int(p["range_days"]))
    last, atr = book.num["last"], book.atr_d
    width = hi - lo
    good = np.isfinite(width) & (width > 0) & np.isfinite(atr) & (atr > 0)
    calm = np.nan_to_num(er, nan=1.0) <= float(p["max_range_er"])
    zone = float(p["entry_zone"]) * np.where(good, width, 0.0)
    want_long, want_short = _sides(p)
    long_m = (
        good & calm & (last >= lo) & (last <= lo + zone)
        if want_long
        else np.zeros(book.n, dtype=bool)
    )
    short_m = (
        good & calm & (last <= hi) & (last >= hi - zone)
        if want_short
        else np.zeros(book.n, dtype=bool)
    )
    buf = float(p["stop_buffer_atr"]) * atr
    lvl = float(p["target_level"]) * np.where(good, width, 0.0)
    return _combine(book, long_m, short_m, lo - buf, hi + buf, lo + lvl, hi - lvl)


FAMILIES: dict[str, Family] = {
    f.name: f
    for f in (
        Family(
            "sweep_reclaim",
            "Reclaimed sweep of a 3/7-day low, deep enough, not in the most volatile regime",
            (
                "min_score",
                "min_ext_below_atr",
                "stop_buffer_atr",
                "target_r",
                "max_hold_h",
                "atr_pct_max",
            ),
            _sweep_reclaim,
            exit=lambda p: _exit(p),
        ),
        Family(
            "confirmed_turn",
            "Wait for a higher-timeframe close above the bar that made the low; trailing exit",
            ("confirm", "min_score", "stop_buffer_atr", "target_r", "trail_atr"),
            _confirmed_turn,
            exit=lambda p: _exit(p),
        ),
        Family(
            "absorption",
            "Passive buyers absorbing at the low, within a time-of-day window",
            (
                "min_absorption",
                "min_score",
                "stop_buffer_atr",
                "target_r",
                "hour_start",
                "hour_len",
            ),
            _absorption,
            exit=lambda p: _exit(p),
        ),
        Family(
            "value_reclaim",
            "Back inside value after trading below it; stop to breakeven at a set gain",
            ("min_value_reclaim", "min_score", "stop_buffer_atr", "target_r", "breakeven_r"),
            _value_reclaim,
            exit=lambda p: _exit(p),
        ),
        Family(
            "maker_reversal",
            "Swept lows bought with a resting post-only bid below the market",
            ("limit_offset_atr", "expiry_bars", "min_score", "stop_buffer_atr", "target_r"),
            _maker_reversal,
            entry=lambda p: EntrySpec("limit", float(p["limit_offset_atr"]), int(p["expiry_bars"])),
            exit=lambda p: _exit(p),
        ),
        Family(
            "vwap_stretch",
            "Buy far below the rolling VWAP, sell short far above it; exit on the snap back",
            ("side", "vwap_hours", "entry_dev_atr", "stop_atr", "target_frac", "max_er"),
            entry=lambda p: EntrySpec(),
            exit=lambda p: ExitSpec(max_hold_h=float(p.get("max_hold_h", 48))),
            book="bars",
            select=_vwap_stretch,
        ),
        Family(
            "range_trade",
            "Sideways markets only: buy the bottom of the N-day range, sell short the top",
            ("side", "range_days", "max_range_er", "entry_zone", "stop_buffer_atr", "target_level"),
            entry=lambda p: EntrySpec(),
            exit=lambda p: ExitSpec(max_hold_h=float(p.get("max_hold_h", 96))),
            book="bars",
            select=_range_trade,
        ),
        Family(
            "trend_aligned",
            "Buy lows only inside a higher-timeframe uptrend (4h or daily)",
            (
                "trend_tf",
                "trend_lookback",
                "min_trend_er",
                "min_score",
                "stop_buffer_atr",
                "target_r",
            ),
            _trend_aligned,
            exit=lambda p: _exit(p),
        ),
    )
}


def entry_rows(
    ds: Dataset, fam: Family, ctx: FoldContext, p: Params, base: np.ndarray
) -> np.ndarray:
    """Indices (time order) of the setups this parameter set would act on."""
    if fam.signal is None:
        raise ValueError(f"{fam.name} acts on bars: use selection()")
    return np.nonzero(base & fam.signal(ds, ctx, p))[0]


def selection(
    ds: Dataset, fam: Family, ctx: FoldContext, p: Params, base: np.ndarray
) -> tuple[Any, Selection]:
    """(book, selection) for any family."""
    if fam.book == "bars":
        assert fam.select is not None
        return bar_book(ds), fam.select(ds, ctx, p)
    return ds.setups, Selection(entry_rows(ds, fam, ctx, p, base))
