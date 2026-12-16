"""Module 8: signal scoring, trade construction and the decision log.

One function, :func:`score_setup`, turns a :class:`ScanResult` (modules 1-7) into a
:class:`TradeSignal` that is either ACCEPTED or REJECTED, with every reason attached.

Components (each 0-1, weights in ``scoring.weights``)
------------------------------------------------------
* ``failed_sweep``  swept the low with no follow-through and reclaimed it = 1 (vetoed if
                    ``veto_no_follow_through_sweep``); follow-through then reclaimed (sellers
                    trapped below the low) = ``trap_credit``;
                    at the low but not swept yet = ``at_low_untested_credit``.
* ``excess``        today's low has a buying tail = 1; a poor (flat) low = 0; else 0.3.
* ``absorption``    holding bid absorption within ``absorption_max_distance_atr`` of
                    today's low: confirmed = 1, pending = ``absorption_pending_credit``;
                    + ``iceberg_bonus`` if an iceberg confirmed it.
* ``exhaustion``    module 6 score (x ``exhaustion_partial_factor`` if partial).
* ``divergence``    bullish CVD divergence present = 1.
* ``value_reclaim`` responsive at the low = ``responsive_credit``; + ``val_reclaim_bonus``
                    if composite VAL was reclaimed.
* ``gamma``         regime credit, + ``put_wall_bonus`` near the put wall (BTC/ETH only).
* ``invalidation``  stop hidden behind an LVN = 1; fallback stop beyond the swept low = 0.5.

Components that cannot be computed (no GEX for SOL, say) are left out and the weights are
renormalised; ``coverage`` reports the share of weight that was available. If value has
been migrating down (imbalance), the trade is vetoed if ``veto_imbalance_down``, otherwise
the score is multiplied by ``imbalance_down_penalty``.

The vetoes on shallow sweeps and on downtrend lows come from the first real-data backtest
(Sep-Dec 2026, BTC/ETH/SOL), where both lost about 0.6-0.7R per setup. They are switches
so their effect can be checked on other periods.

Hard rejections (vetoes) apply regardless of score: price still below the low,
initiative acceptance below the low, stop too wide, no target, R:R below ``min_rr``.

Strategy filters (vetoes when switched on by a profile): deep sweep only, minimum low
window, required components, required day types (``require_day_types``: today's auction so
far must be e.g. a trend day) and "wait for the turn" (``confirm_turn``: after today's low,
a ``confirm_interval`` bar has closed above the high of the bar that made the low).

Trade construction (long)
-------------------------
* Entry: current price plus ``slippage_ticks`` (market); for limit post-only entries the
  limit price, ``limit_offset_ticks`` below the last trade so the order rests on the book.
* Stop: below the nearest LVN under the entry (zone low minus a buffer) if within
  ``max_stop_atr``; otherwise just below today's swept low. Widened to ``min_stop_atr``.
* Targets: composite POC and VAH, HVNs, naked POCs and the GEX call wall above the entry,
  merged when close together, the first ``max_targets`` kept.
* R:R uses risk = entry - stop + exit slippage + round-trip fees, and reward net of fees,
  either allocation-weighted across targets or target 1 only (``rr_basis``).
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from orderflow.core.config import (
    EntryMode,
    RrBasis,
    ScoringSettings,
    Settings,
    TargetSource,
    parse_interval,
)
from orderflow.core.models import ZERO, Bar
from orderflow.modules.absorption import AbsorptionStatus
from orderflow.modules.amt import LowBehavior, MarketState, WindowContext
from orderflow.modules.footprint import DivergenceKind
from orderflow.modules.gex import GammaRegime
from orderflow.modules.scanner import SweepTag, WindowResult
from orderflow.pipeline.replay import ScanResult

log = logging.getLogger("orderflow.decisions")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_THRESHOLD_PREFIXES = ("R:R ", "coverage ", "score ")


class Decision(str, Enum):
    ACCEPT = "accept"
    REJECT = "reject"


@dataclass(frozen=True)
class Target:
    price: Decimal
    label: str
    allocation: float


@dataclass(frozen=True)
class TradeSignal:
    instrument_key: str
    symbol: str
    ts: datetime
    direction: str
    decision: Decision
    score: float
    coverage: float
    components: dict[str, float | None]
    window_sessions: int
    entry: Decimal
    stop: Decimal | None
    stop_basis: str | None
    targets: tuple[Target, ...]
    risk: Decimal | None  # per unit, incl. fees and slippage
    reward: Decimal | None  # per unit, net of fees
    rr: float | None
    reasons: tuple[str, ...]
    rejections: tuple[str, ...]
    # Hard vetoes only (structure), excluding score / R:R / coverage thresholds.
    vetoes: tuple[str, ...] = ()

    @property
    def accepted(self) -> bool:
        return self.decision is Decision.ACCEPT

    def to_log(self) -> dict[str, Any]:
        def conv(v: Any) -> Any:
            if isinstance(v, Decimal | datetime):
                return str(v)
            if isinstance(v, Enum):
                return v.value
            if isinstance(v, dict):
                return {k: conv(x) for k, x in v.items()}
            if isinstance(v, list | tuple):
                return [conv(x) for x in v]
            return v

        return conv(asdict(self))  # type: ignore[no-any-return]

    def summary(self) -> str:
        head = f"{self.decision.value.upper()} {self.symbol} long  score {self.score:.2f}"
        if self.stop is None or self.rr is None:
            return head
        tgts = ", ".join(f"{t.price} ({t.label}, {t.allocation:.0%})" for t in self.targets)
        return (
            f"{head}  R:R {self.rr:.2f}  entry {self.entry}  stop {self.stop} "
            f"({self.stop_basis})  targets {tgts}"
        )


# ----------------------------------------------------------------------------- helpers


def _round(price: Decimal, tick: Decimal, down: bool) -> Decimal:
    q = (price / tick).to_integral_value(rounding=ROUND_FLOOR if down else ROUND_CEILING)
    return q * tick


def _primary_window(result: ScanResult) -> WindowResult:
    """The longest flagged window: a 7D low outranks a 3D low."""
    return max(result.candidate.windows, key=lambda w: w.sessions)


def _context_window(result: ScanResult, sessions: int) -> WindowContext | None:
    if result.context is None:
        return None
    return next((w for w in result.context.windows if w.sessions == sessions), None)


# ----------------------------------------------------------------------------- components


def _failed_sweep(w: WindowResult, cfg: ScoringSettings) -> tuple[float, str]:
    if not w.swept:
        return cfg.at_low_untested_credit, f"at the {w.sessions}D low, not swept yet"
    if w.sweep is SweepTag.NO_FOLLOW_THROUGH and w.reclaimed:
        return 1.0, f"swept the {w.sessions}D low without follow-through and reclaimed it"
    if w.sweep is SweepTag.FOLLOW_THROUGH and w.reclaimed:
        return cfg.trap_credit, "follow-through below the low, then reclaimed (trapped sellers)"
    return 0.0, f"below the {w.sessions}D low, not reclaimed"


def _excess(result: ScanResult, cfg: ScoringSettings) -> tuple[float | None, str]:
    if result.context is None:
        return None, "no auction context"
    cur = result.context.current
    if cur.excess_low:
        return 1.0, f"excess low: {cur.lower_tail_rows}-row buying tail"
    if cur.poor_low:
        return 0.0, "poor low: flat bottom, the auction may return"
    return cfg.undetermined_credit, "no tail and not poor at today's low"


def _absorption(result: ScanResult, cfg: ScoringSettings) -> tuple[float | None, str]:
    ab, c = result.absorption, result.candidate
    if ab is None:
        return None, "no footprint data"
    ev = ab.latest_bid_absorption
    low = c.session_low if c.session_low is not None else c.last_price
    if ev is None or abs(ev.level_low - low) > c.atr * Decimal(str(cfg.absorption_max_distance_atr)):
        why = "no holding bid absorption near the low"
        if ab.broken_bid_absorptions:
            why += f" ({ab.broken_bid_absorptions} broken)"
        return 0.0, why
    value = 1.0 if ev.status is AbsorptionStatus.CONFIRMED else cfg.absorption_pending_credit
    if ev.iceberg:
        value = min(1.0, value + cfg.iceberg_bonus)
    return value, ev.describe()


def _exhaustion(result: ScanResult, cfg: ScoringSettings) -> tuple[float | None, str]:
    ex = result.exhaustion
    if ex is None:
        return None, "no footprint data"
    value = ex.score * (1.0 if ex.complete else cfg.exhaustion_partial_factor)
    return value, f"exhaustion {ex.score:.2f}{'' if ex.complete else ' (partial)'}"


def _divergence(result: ScanResult) -> tuple[float | None, str]:
    flow = result.order_flow
    if flow is None:
        return None, "no footprint data"
    div = next((d for d in flow.divergences if d.kind is DivergenceKind.BULLISH), None)
    return (1.0, div.describe()) if div else (0.0, "no bullish delta divergence")


def _value_reclaim(cw: WindowContext | None, cfg: ScoringSettings) -> tuple[float | None, str]:
    if cw is None:
        return None, "no auction context"
    la = cw.low_auction
    bonus = cfg.val_reclaim_bonus if la.reclaimed_val else 0.0
    if la.behavior is LowBehavior.INITIATIVE:
        return 0.0, "initiative: market accepting prices below the low"
    base = (
        cfg.responsive_credit if la.behavior is LowBehavior.RESPONSIVE else cfg.undetermined_credit
    )
    tail = ", VAL reclaimed" if la.reclaimed_val else ""
    return min(
        1.0, base + bonus
    ), f"{la.behavior.value} at the low, price {la.location.value}{tail}"


def _gamma(result: ScanResult, cfg: ScoringSettings) -> tuple[float | None, str]:
    g, c = result.gex, result.candidate
    if g is None:
        return None, result.gex_note or "no GEX"
    value = cfg.gamma_credit[g.regime.value]
    why = f"{g.regime.value} gamma"
    put_wall = g.to_price(g.put_wall, c.last_price)
    if put_wall is not None and abs(c.last_price - put_wall) <= c.atr * Decimal(
        str(cfg.put_wall_near_atr)
    ):
        value = min(1.0, value + cfg.put_wall_bonus)
        why += f", near the put wall {put_wall}"
    if g.regime is GammaRegime.NEGATIVE:
        why += " (moves may extend)"
    return value, why


def turn_confirmed(result: ScanResult, interval: str) -> tuple[bool, str]:
    """"Wait for the turn": has an ``interval`` bar closed above the high of the ``interval``
    bar that made today's low? Uses closed bars only (bars aligned to the epoch, like every
    bar in the app); a new low in the forming bar resets it."""
    step = parse_interval(interval)
    groups: list[tuple[int, list[Bar]]] = []
    for b in result.today_bars:
        k = int((b.start - _EPOCH) // step)
        if groups and groups[-1][0] == k:
            groups[-1][1].append(b)
        else:
            groups.append((k, [b]))
    if not groups:
        return False, f"waiting for the turn: no closed {interval} bar today yet"
    lows = [min(b.low for b in bars) for _, bars in groups]
    low = min(lows)
    c = result.candidate
    if c.session_low is not None and c.session_low < low:
        return False, f"waiting for the turn: new low {c.session_low} still forming"
    i = lows.index(low)
    high = max(b.high for b in groups[i][1])
    for k, bars in groups[i + 1 :]:
        complete = bars[-1].end >= _EPOCH + step * (k + 1)
        if complete and bars[-1].close > high:
            return True, (
                f"turn confirmed: a {interval} bar closed at {bars[-1].close}, above {high} "
                f"(the high of the bar that made the low {low})"
            )
    return False, f"waiting for the turn: no {interval} close above {high} since the low {low}"


# ----------------------------------------------------------------------------- trade levels


def _stop(result: ScanResult, entry: Decimal, cfg: ScoringSettings) -> tuple[Decimal, str]:
    c = result.candidate
    atr = c.atr
    buffer = atr * Decimal(str(cfg.stop_buffer_atr))
    max_dist = atr * Decimal(str(cfg.max_stop_atr))
    lvns = sorted(
        {n.zone_low for vl in result.volume_levels for n in vl.lvns if n.zone_low < entry},
        reverse=True,
    )
    for zone_low in lvns:
        stop = zone_low - buffer
        if entry - stop <= max_dist:
            return stop, f"below LVN zone {zone_low}"
        break  # only the nearest LVN qualifies as "directly below"
    low = c.session_low if c.session_low is not None else c.last_price
    return low - buffer, f"below today's low {low}"


def _targets(result: ScanResult, entry: Decimal, cfg: ScoringSettings) -> list[tuple[Decimal, str]]:
    c = result.candidate
    raw: list[tuple[Decimal, str]] = []
    src = set(cfg.target_sources)
    if result.context is not None:
        for w in result.context.windows:
            if TargetSource.POC in src:
                raw.append((w.composite.poc, f"{w.sessions}D POC"))
            if TargetSource.VAH in src:
                raw.append((w.composite.vah, f"{w.sessions}D VAH"))
    if TargetSource.HVN in src:
        raw += [(n.price, f"{vl.sessions}D HVN") for vl in result.volume_levels for n in vl.hvns]
    if TargetSource.NAKED_POC in src:
        raw += [(n.price, f"nPOC {n.session_date}") for n in result.naked_pocs]
    if TargetSource.CALL_WALL in src and result.gex is not None:
        wall = result.gex.to_price(result.gex.call_wall, c.last_price)
        if wall is not None:
            raw.append((wall, "call wall"))
    floor = entry + c.atr * Decimal(str(cfg.min_target_atr))
    merge = c.atr * Decimal(str(cfg.merge_targets_atr))
    kept: list[tuple[Decimal, str]] = []
    for price, label in sorted((p, lbl) for p, lbl in raw if p >= floor):
        if kept and price - kept[-1][0] <= merge:
            if label not in kept[-1][1]:
                kept[-1] = (kept[-1][0], f"{kept[-1][1]} + {label}")
            continue
        kept.append((price, label))
    return kept[: cfg.max_targets]


# ----------------------------------------------------------------------------- main


def score_setup(result: ScanResult, settings: Settings) -> TradeSignal:
    cfg = settings.scoring
    c = result.candidate
    tick = c.tick_size or Decimal("0.01")
    w = _primary_window(result)
    cw = _context_window(result, w.sessions)
    rejections: list[str] = []
    reasons: list[str] = [f"primary window: {w.sessions}D low {w.reference_low}"]

    comps: dict[str, float | None] = {}
    whys: dict[str, str] = {}
    comps["failed_sweep"], whys["failed_sweep"] = _failed_sweep(w, cfg)
    comps["excess"], whys["excess"] = _excess(result, cfg)
    comps["absorption"], whys["absorption"] = _absorption(result, cfg)
    comps["exhaustion"], whys["exhaustion"] = _exhaustion(result, cfg)
    comps["divergence"], whys["divergence"] = _divergence(result)
    comps["value_reclaim"], whys["value_reclaim"] = _value_reclaim(cw, cfg)
    comps["gamma"], whys["gamma"] = _gamma(result, cfg)

    if cfg.require_min_window_sessions and w.sessions < cfg.require_min_window_sessions:
        rejections.append(
            f"strategy trades only {cfg.require_min_window_sessions}D+ lows (this is a {w.sessions}D low)"
        )
    for comp, need in (cfg.require_components or {}).items():
        have = comps.get(comp)
        if have is None or have < need:
            got = "missing" if have is None else f"{have:.2f}"
            rejections.append(f"strategy needs {comp} >= {need:.2f} (got {got})")
    if w.swept and not w.reclaimed:
        rejections.append(f"price still below the {w.sessions}D low: no reclaim yet")
    if cfg.require_day_types:
        dt = result.context.current.day_type.value if result.context is not None else None
        if dt not in cfg.require_day_types:
            rejections.append(
                f"strategy trades only on {'/'.join(cfg.require_day_types)} days "
                f"(today so far: {dt or 'unknown'})"
            )
    if cfg.confirm_turn:
        ok, why = turn_confirmed(result, cfg.confirm_interval)
        reasons.append(why)
        if not ok:
            rejections.append(why)
    if cfg.require_deep_sweep and not (w.sweep is SweepTag.FOLLOW_THROUGH and w.reclaimed):
        rejections.append(f"not a deep sweep-and-reclaim of the {w.sessions}D low")
    if cfg.veto_no_follow_through_sweep and w.sweep is SweepTag.NO_FOLLOW_THROUGH:
        rejections.append(f"shallow sweep of the {w.sessions}D low (no follow-through)")
    if cfg.veto_imbalance_down and cw is not None and cw.state is MarketState.IMBALANCE_DOWN:
        rejections.append("value migrating down (downtrend): lows tend to keep breaking")
    if cw is not None and cw.low_auction.behavior is LowBehavior.INITIATIVE:
        rejections.append("initiative selling accepted below the low (continuation, not reversal)")

    # trade levels
    if cfg.entry is EntryMode.LIMIT_POST_ONLY:  # a resting bid, not a cross of the spread
        entry = _round(c.last_price - tick * cfg.limit_offset_ticks, tick, down=True)
    else:
        entry = _round(c.last_price + tick * cfg.slippage_ticks, tick, down=False)
    stop, stop_basis = _stop(result, entry, cfg)
    min_dist = c.atr * Decimal(str(cfg.min_stop_atr))
    if entry - stop < min_dist:
        stop, stop_basis = entry - min_dist, f"{stop_basis}, widened to {cfg.min_stop_atr} ATR"
    stop = _round(stop, tick, down=True)
    comps["invalidation"] = 1.0 if stop_basis.startswith("below LVN") else 0.5
    whys["invalidation"] = f"stop {stop_basis}"
    if entry - stop > c.atr * Decimal(str(cfg.max_stop_atr)):
        rejections.append(
            f"stop too wide: {entry - stop} > {cfg.max_stop_atr} ATR ({c.atr * Decimal(str(cfg.max_stop_atr)):.2f})"
        )

    found = _targets(result, entry, cfg)
    allocs = cfg.target_allocations[: len(found)]
    total_alloc = sum(allocs)
    targets = tuple(
        Target(_round(p, tick, down=True), label, a / total_alloc)
        for (p, label), a in zip(found, allocs, strict=False)
    )
    if not targets:
        rejections.append("no target above the entry")

    fees = entry * Decimal(str(cfg.fee_rate_round_trip))
    risk = entry - stop + tick * cfg.slippage_ticks + fees
    reward: Decimal | None = None
    rr: float | None = None
    if targets:
        if cfg.rr_basis is RrBasis.FIRST:
            reward = targets[0].price - entry - fees
        else:
            reward = sum(
                (Decimal(str(t.allocation)) * (t.price - entry - fees) for t in targets), ZERO
            )
        rr = float(reward / risk) if risk > ZERO else None
        if rr is None or rr < cfg.min_rr:
            rejections.append(f"R:R {rr:.3f} below {cfg.min_rr}" if rr is not None else "zero risk")

    # score
    total_w = sum(cfg.weights.values())
    avail = {k: v for k, v in comps.items() if v is not None}
    avail_w = sum(cfg.weights[k] for k in avail)
    coverage = avail_w / total_w
    raw = sum(cfg.weights[k] * v for k, v in avail.items()) / avail_w if avail_w else 0.0
    score = raw
    if cw is not None and cw.state is MarketState.IMBALANCE_DOWN:
        score = raw * cfg.imbalance_down_penalty
        reasons.append(f"value migrating down: score x {cfg.imbalance_down_penalty}")
    for k in cfg.weights:
        v = comps.get(k)
        reasons.append(f"{k} {'n/a' if v is None else f'{v:.2f}'} (w {cfg.weights[k]}): {whys[k]}")
    reasons.append(f"score {score:.2f}, coverage {coverage:.0%}")
    if coverage < cfg.min_coverage:
        rejections.append(f"coverage {coverage:.0%} below {cfg.min_coverage:.0%}")
    if score < cfg.min_score:
        rejections.append(f"score {score:.2f} below {cfg.min_score}")

    return TradeSignal(
        instrument_key=c.instrument_key,
        symbol=c.symbol,
        ts=c.ts,
        direction="long",
        decision=Decision.REJECT if rejections else Decision.ACCEPT,
        score=score,
        coverage=coverage,
        components=comps,
        window_sessions=w.sessions,
        entry=entry,
        stop=stop,
        stop_basis=stop_basis,
        targets=targets,
        risk=risk,
        reward=reward,
        rr=rr,
        reasons=tuple(reasons),
        rejections=tuple(rejections),
        vetoes=tuple(r for r in rejections if not r.startswith(_THRESHOLD_PREFIXES)),
    )


def log_decision(signal: TradeSignal, path: str | None) -> None:
    """Every decision, accepted or not, goes to the log and (optionally) a JSON-lines file."""
    log.info("%s", signal.summary())
    for r in signal.rejections:
        log.info("  rejected: %s", r)
    if path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(signal.to_log()) + "\n")
