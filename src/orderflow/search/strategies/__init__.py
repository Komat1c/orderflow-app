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

from orderflow.search.data import Dataset, FoldContext, htf_trend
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
class Family:
    name: str
    summary: str
    tunables: tuple[str, ...]
    signal: Callable[[Dataset, FoldContext, Params], np.ndarray]
    entry: Callable[[Params], EntrySpec] = field(default=lambda p: EntrySpec())
    exit: Callable[[Params], ExitSpec] = field(default=lambda p: ExitSpec())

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
    return np.nonzero(base & fam.signal(ds, ctx, p))[0]
