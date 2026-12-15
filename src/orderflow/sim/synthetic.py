"""Deterministic synthetic trade streams for tests and demos.

Price follows a target path (piecewise-linear waypoints) with mean reversion and noise.
Aggressor side leans with the short-term move, so delta behaves plausibly. This is NOT a
market model and must never be used to judge strategy performance.
"""

from __future__ import annotations

import random
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from orderflow.core.models import Instrument, Side, Trade

TargetFn = Callable[[datetime], float]


@dataclass(frozen=True)
class SyntheticConfig:
    step: timedelta = timedelta(seconds=10)
    reversion: float = 0.08
    noise: float = 6.0
    base_size: float = 0.05
    seed: int = 7


def waypoints(points: Sequence[tuple[datetime, float]]) -> TargetFn:
    """Piecewise-linear target through (time, price) points."""
    pts = sorted(points)
    times = [t for t, _ in pts]

    def target(ts: datetime) -> float:
        i = bisect_right(times, ts)
        if i == 0:
            return pts[0][1]
        if i == len(pts):
            return pts[-1][1]
        (t0, p0), (t1, p1) = pts[i - 1], pts[i]
        return p0 + (p1 - p0) * ((ts - t0) / (t1 - t0))

    return target


def generate(
    instrument: Instrument,
    start: datetime,
    end: datetime,
    target: TargetFn,
    cfg: SyntheticConfig | None = None,
    size_multiplier: Callable[[datetime], float] = lambda _ts: 1.0,
) -> Iterator[Trade]:
    cfg = cfg or SyntheticConfig()
    rng = random.Random(cfg.seed)
    tick = float(instrument.tick_size)
    price = target(start)
    ts = start
    i = 0
    while ts < end:
        prev = price
        price += cfg.reversion * (target(ts) - price) + rng.gauss(0, cfg.noise)
        price = max(price, tick)
        px = Decimal(str(round(round(price / tick) * tick, 10))).quantize(instrument.tick_size)
        lean = 0.5 + max(-0.35, min(0.35, (price - prev) / (4 * cfg.noise)))
        side = Side.BUY if rng.random() < lean else Side.SELL
        size = cfg.base_size * size_multiplier(ts) * rng.uniform(0.2, 1.8)
        qty = Decimal(str(max(size, float(instrument.lot_size)))).quantize(instrument.lot_size)
        yield Trade(instrument.key, ts, px, qty, side, str(i))
        i += 1
        ts += cfg.step
