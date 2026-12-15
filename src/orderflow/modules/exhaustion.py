"""Module 6: exhaustion score (0 to 1).

Exhaustion at a low means the sellers pushing price down are running out. We find the
**push**: footprint bars in the lookback window that each made a new low below every
earlier bar in the window. The last ``max_pushes`` of them are scored on four components,
each from 0 to 1:

* ``volume``: aggressive selling (bid volume) declines push after push. Score =
  (share of consecutive pushes where it fell) x min(1, total decline / ``volume_full_decline``).
* ``print``: the extreme price level traded very little (an exhaustion print). Score is 1
  when volume at the extreme level is at most ``print_full_ratio`` x the bar's mean level
  volume, 0 at ``print_zero_ratio`` or more, linear in between.
* ``divergence``: 1 if a bullish CVD divergence (module 4) has its second swing at the
  latest low. Otherwise ``delta_improvement_weight`` x (share of pushes where bar delta
  improved).
* ``range``: push bars narrow. Same form as ``volume``, using bar range.

The score is the weighted mean of the components that can be computed. With fewer than
``min_pushes`` pushes, ``volume`` and ``range`` are unavailable (``None``) and the weights
are renormalised over the rest; ``complete`` is False so scoring can discount it. If the
extreme is older than ``max_bars_since_extreme`` bars, the push is stale and the score is 0.

The mirror case (buyers exhausting at a high) uses ask volume, new highs and bearish
divergence.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise

from orderflow.core.config import ExhaustionSettings, FootprintSettings
from orderflow.core.models import ZERO, Side
from orderflow.modules.footprint import DivergenceKind, FootprintBar, delta_divergences


@dataclass(frozen=True)
class ExhaustionResult:
    exhausted_side: Side  # SELL = sellers exhausting at a low (bullish)
    score: float
    components: dict[str, float | None]
    pushes: int
    extreme: Decimal | None
    bars_since_extreme: int | None
    complete: bool  # all four components were computable
    reasons: tuple[str, ...]


def _trend_score(values: Sequence[Decimal], full_decline: float) -> tuple[float, str]:
    """Reward a steady, meaningful decline from the first to the last value."""
    pairs = list(pairwise(values))
    falling = sum(1 for a, b in pairs if b < a) / len(pairs)
    first, last = values[0], values[-1]
    decline = float(1 - last / first) if first > ZERO else 0.0
    score = falling * min(1.0, max(0.0, decline) / full_decline)
    return score, f"{[str(v) for v in values]} falling {falling:.0%}, decline {decline:.0%}"


def _ramp(ratio: float, full: float, zero: float) -> float:
    if ratio <= full:
        return 1.0
    if ratio >= zero:
        return 0.0
    return (zero - ratio) / (zero - full)


def score_exhaustion(
    bars: Sequence[FootprintBar],
    cfg: ExhaustionSettings,
    fp_cfg: FootprintSettings,
    side: Side = Side.SELL,
) -> ExhaustionResult:
    """``side=SELL``: sellers exhausting into a low. ``side=BUY``: buyers into a high."""
    window = list(bars)[-cfg.lookback_bars :]
    lows = side is Side.SELL
    extreme_of: Callable[[FootprintBar], Decimal] = (
        (lambda b: b.low) if lows else (lambda b: b.high)
    )

    def beyond(a: Decimal, b: Decimal) -> bool:
        return a < b if lows else a > b

    def aggressive(b: FootprintBar) -> Decimal:
        return b.sell_volume if lows else b.buy_volume

    def none(reason: str) -> ExhaustionResult:
        comps: dict[str, float | None] = dict.fromkeys(cfg.weights)
        return ExhaustionResult(side, 0.0, comps, 0, None, None, False, (reason,))

    if len(window) < 2:
        return none("not enough footprint bars")
    push_idx: list[int] = []
    running = extreme_of(window[0])
    for i in range(1, len(window)):
        if beyond(extreme_of(window[i]), running):
            push_idx.append(i)
            running = extreme_of(window[i])
    if not push_idx:
        return none(f"no new {'low' if lows else 'high'} in the last {len(window)} bars")
    since = len(window) - 1 - push_idx[-1]
    if since > cfg.max_bars_since_extreme:
        r = none(f"extreme is {since} bars old (> {cfg.max_bars_since_extreme}): stale")
        return ExhaustionResult(
            side, 0.0, r.components, len(push_idx), running, since, False, r.reasons
        )
    pushes = [window[i] for i in push_idx[-cfg.max_pushes :]]
    last = pushes[-1]
    comps: dict[str, float | None] = {}
    reasons: list[str] = [f"{len(pushes)} push bar(s) to {running}, latest {since} bar(s) ago"]

    if len(pushes) >= cfg.min_pushes:
        comps["volume"], why = _trend_score(
            [aggressive(b) for b in pushes], cfg.volume_full_decline
        )
        reasons.append(f"aggressive volume on pushes {why} -> {comps['volume']:.2f}")
        comps["range"], why = _trend_score([b.high - b.low for b in pushes], cfg.range_full_decline)
        reasons.append(f"push ranges {why} -> {comps['range']:.2f}")
    else:
        comps["volume"] = comps["range"] = None
        reasons.append(f"only {len(pushes)} push(es): volume/range trend not scored")

    row = last.low_row if lows else last.high_row
    levels = set(last.bid) | set(last.ask)
    mean_level = last.volume / len(levels) if levels else ZERO
    at_extreme = last.bid.get(row, ZERO) + last.ask.get(row, ZERO)
    ratio = float(at_extreme / mean_level) if mean_level else 1.0
    comps["print"] = _ramp(ratio, cfg.print_full_ratio, cfg.print_zero_ratio)
    reasons.append(
        f"extreme level traded {at_extreme} = {ratio:.2f}x mean level -> {comps['print']:.2f}"
    )

    wanted = DivergenceKind.BULLISH if lows else DivergenceKind.BEARISH
    div = next(
        (d for d in delta_divergences(window, fp_cfg)
         if d.kind is wanted and d.second_ts >= pushes[0].start),
        None,
    )  # fmt: skip
    if div is not None:
        comps["divergence"] = 1.0
        reasons.append(div.describe())
    elif len(pushes) >= 2:
        deltas = [b.delta for b in pushes]
        improving = [b > a if lows else b < a for a, b in pairwise(deltas)]
        share = sum(improving) / len(improving)
        comps["divergence"] = cfg.delta_improvement_weight * share
        reasons.append(
            f"no swing divergence; push deltas {[str(d) for d in deltas]} improving "
            f"{share:.0%} -> {comps['divergence']:.2f}"
        )
    else:
        comps["divergence"] = 0.0
        reasons.append("no divergence (single push)")

    available = {k: v for k, v in comps.items() if v is not None}
    weight = sum(cfg.weights[k] for k in available)
    score = sum(cfg.weights[k] * v for k, v in available.items()) / weight if weight else 0.0
    complete = len(available) == len(cfg.weights)
    reasons.append(f"exhaustion score {score:.2f}{'' if complete else ' (partial)'}")
    return ExhaustionResult(
        side, score, comps, len(pushes), running, since, complete, tuple(reasons)
    )
