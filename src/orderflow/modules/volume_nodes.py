"""Module 3: volume nodes (HVN/LVN) and naked POCs.

Why these levels matter for the strategy
----------------------------------------
* **HVN (high-volume node):** price spent time and traded heavily there. It is accepted
  value and tends to attract and slow price, which makes it a natural **target**.
* **LVN (low-volume node):** price moved through quickly, so it was rejected. An LVN just
  below a long entry is a clean **invalidation**: if price accepts back into it, the
  rejection thesis is wrong. Price also tends to move fast through LVNs.
* **Naked (virgin) POC:** a prior session's point of control that no later session has
  traded back to. These often act as magnets and serve as **targets**.

Method
------
1. Bin the composite volume profile at the analysis row height (same grid as module 2),
   fill empty rows with zero and smooth with a centred moving average.
2. Find local maxima (HVN candidates) and minima (LVN candidates) and measure each one's
   **prominence**: how far it stands out from the surrounding profile, using the same
   definition as topographic prominence (and ``scipy.signal.find_peaks``).
3. Keep nodes whose prominence is at least ``min_prominence_pct`` of the profile's
   peak and whose volume relative to the mean row passes the HVN or LVN ratio. LVNs too
   close to the profile edges are dropped: those are tails, already handled by module 2.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum

from orderflow.core.config import VolumeNodeSettings
from orderflow.core.models import ZERO, Bar
from orderflow.modules.amt import SessionData
from orderflow.modules.profile import RowGrid, VolumeProfile, point_of_control


class NodeKind(str, Enum):
    HVN = "hvn"
    LVN = "lvn"


@dataclass(frozen=True)
class VolumeNode:
    kind: NodeKind
    row: int
    price: Decimal  # row midpoint
    zone_low: Decimal  # contiguous rows still above (HVN) / below (LVN) the ratio threshold
    zone_high: Decimal
    volume_ratio: float  # smoothed volume / mean row volume
    prominence_pct: float  # prominence / peak smoothed volume


@dataclass(frozen=True)
class NakedPoc:
    session_date: date
    price: Decimal
    age_sessions: int


@dataclass(frozen=True)
class Level:
    """A level relative to the current price, for targets and stops."""

    label: str  # "HVN", "LVN", "nPOC 2026-12-10"
    price: Decimal
    distance: Decimal  # level - price (positive = above)
    distance_atr: float


@dataclass(frozen=True)
class VolumeLevels:
    sessions: int  # composite window (e.g. 3 or 7)
    hvns: tuple[VolumeNode, ...]
    lvns: tuple[VolumeNode, ...]
    above: tuple[Level, ...]  # nearest first
    below: tuple[Level, ...]  # nearest first

    def nearest_above(self, kind: str) -> Level | None:
        return next((lv for lv in self.above if lv.label.startswith(kind)), None)

    def nearest_below(self, kind: str) -> Level | None:
        return next((lv for lv in self.below if lv.label.startswith(kind)), None)


# ----------------------------------------------------------------------------- signal math


def dense_series(hist: dict[int, Decimal]) -> tuple[int, list[float]]:
    """(first_row, volumes) over the contiguous row range, empty rows as 0."""
    if not hist:
        raise ValueError("empty profile")
    lo, hi = min(hist), max(hist)
    return lo, [float(hist.get(r, ZERO)) for r in range(lo, hi + 1)]


def smooth(values: Sequence[float], window: int) -> list[float]:
    """Centred moving average; the window shrinks at the edges."""
    if window <= 1:
        return list(values)
    half = window // 2
    out = []
    n = len(values)
    for i in range(n):
        a, b = max(0, i - half), min(n, i + half + 1)
        out.append(sum(values[a:b]) / (b - a))
    return out


def peaks(values: Sequence[float]) -> list[int]:
    """Indexes of local maxima. A plateau reports its left edge."""
    out = []
    n = len(values)
    for i in range(n):
        left = values[i - 1] if i > 0 else float("-inf")
        j = i
        while j + 1 < n and values[j + 1] == values[i]:
            j += 1
        right = values[j + 1] if j + 1 < n else float("-inf")
        if values[i] > left and values[i] > right and (i == 0 or values[i - 1] != values[i]):
            out.append(i)
    return out


def prominence(values: Sequence[float], i: int) -> float:
    """Height of peak ``i`` above the higher of the two lowest points that separate it
    from higher ground on each side (or from the series edge)."""
    h = values[i]
    left_min = h
    for j in range(i - 1, -1, -1):
        if values[j] > h:
            break
        left_min = min(left_min, values[j])
    right_min = h
    for j in range(i + 1, len(values)):
        if values[j] > h:
            break
        right_min = min(right_min, values[j])
    return h - max(left_min, right_min)


def _zone(values: Sequence[float], i: int, inside: float, kind: NodeKind) -> tuple[int, int]:
    def ok(v: float) -> bool:
        return v >= inside if kind is NodeKind.HVN else v <= inside

    a = i
    while a - 1 >= 0 and ok(values[a - 1]):
        a -= 1
    b = i
    while b + 1 < len(values) and ok(values[b + 1]):
        b += 1
    return a, b


def find_nodes(
    profile: VolumeProfile, grid: RowGrid, cfg: VolumeNodeSettings
) -> tuple[list[VolumeNode], list[VolumeNode]]:
    """(HVNs, LVNs), each sorted by price ascending."""
    first, raw = dense_series(profile.binned(grid))
    s = smooth(raw, cfg.smoothing_rows)
    top = max(s)
    mean = sum(s) / len(s)
    if top <= 0 or mean <= 0:
        return [], []
    hvn_cut = mean * cfg.hvn_min_volume_ratio
    lvn_cut = mean * cfg.lvn_max_volume_ratio
    min_prom = top * cfg.min_prominence_pct

    def node(kind: NodeKind, i: int, prom: float, cut: float) -> VolumeNode:
        a, b = _zone(s, i, cut, kind)
        return VolumeNode(
            kind=kind,
            row=first + i,
            price=grid.row_mid(first + i),
            zone_low=grid.row_low(first + a),
            zone_high=grid.row_high(first + b),
            volume_ratio=s[i] / mean,
            prominence_pct=prom / top,
        )

    hvns = []
    for i in peaks(s):
        p = prominence(s, i)
        if p >= min_prom and s[i] >= hvn_cut:
            hvns.append(node(NodeKind.HVN, i, p, hvn_cut))

    inverted = [-v for v in s]
    lvns = []
    edge = cfg.edge_exclusion_rows
    for i in peaks(inverted):
        if i < edge or i >= len(s) - edge:
            continue
        p = prominence(inverted, i)
        if p >= min_prom and s[i] <= lvn_cut:
            lvns.append(node(NodeKind.LVN, i, p, lvn_cut))
    return hvns, lvns


# ----------------------------------------------------------------------------- naked POCs


def naked_pocs(
    completed: Sequence[SessionData],
    later_ranges: Sequence[Bar],
    grid: RowGrid,
    cfg: VolumeNodeSettings,
) -> list[NakedPoc]:
    """POCs of the last ``naked_poc_lookback_sessions`` completed sessions that no later
    session has traded back to.

    ``later_ranges``: session bars (completed and the forming one) used to test touches.
    Crypto trades continuously, so a later session range that spans the POC means price
    traded through it.
    """
    tol = grid.tick_size * cfg.naked_poc_touch_tolerance_ticks
    window = list(completed)[-cfg.naked_poc_lookback_sessions :]
    out = []
    for age, data in enumerate(reversed(window), start=1):
        if data.volume.is_empty():
            continue
        poc = grid.row_mid(point_of_control(data.volume.binned(grid)))
        touched = any(
            b.start >= data.session.end and b.low - tol <= poc <= b.high + tol for b in later_ranges
        )
        if not touched:
            out.append(NakedPoc(data.session.session_date, poc, age))
    return sorted(out, key=lambda n: n.price)


# ----------------------------------------------------------------------------- levels


def nearest_levels(
    price: Decimal,
    atr: Decimal,
    hvns: Sequence[VolumeNode],
    lvns: Sequence[VolumeNode],
    pocs: Sequence[NakedPoc],
    per_side: int,
) -> tuple[tuple[Level, ...], tuple[Level, ...]]:
    def lv(label: str, p: Decimal) -> Level:
        d = p - price
        return Level(label, p, d, float(d / atr) if atr else 0.0)

    levels = [lv("HVN", n.price) for n in hvns]
    levels += [lv("LVN", n.price) for n in lvns]
    levels += [lv(f"nPOC {n.session_date}", n.price) for n in pocs]

    def take(side: list[Level]) -> tuple[Level, ...]:
        out: list[Level] = []
        counts: dict[str, int] = {}
        for item in sorted(side, key=lambda x: abs(x.distance)):
            kind = item.label.split()[0]
            if counts.get(kind, 0) < per_side:
                counts[kind] = counts.get(kind, 0) + 1
                out.append(item)
        return tuple(out)

    above = take([x for x in levels if x.distance > 0])
    below = take([x for x in levels if x.distance < 0])
    return above, below


def analyze_volume_levels(
    window_sessions: Sequence[SessionData],
    n_sessions: int,
    price: Decimal,
    atr: Decimal,
    pocs: Sequence[NakedPoc],
    grid: RowGrid,
    cfg: VolumeNodeSettings,
) -> VolumeLevels:
    composite = VolumeProfile.merge([s.volume for s in window_sessions])
    hvns, lvns = find_nodes(composite, grid, cfg)
    above, below = nearest_levels(price, atr, hvns, lvns, pocs, cfg.max_nodes_per_side)
    return VolumeLevels(n_sessions, tuple(hvns), tuple(lvns), above, below)
