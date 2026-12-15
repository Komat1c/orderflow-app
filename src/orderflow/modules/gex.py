"""Module 7: dealer gamma exposure (GEX) from the Deribit options chain.

Model
-----
For each option: Black-76 gamma on the forward (Deribit quotes implied volatility against
the expiry's forward, and rates are close to zero, so discounting is ignored):

    d1    = (ln(F/K) + sigma^2 T / 2) / (sigma sqrt(T))
    gamma = phi(d1) / (F sigma sqrt(T))

Dollar GEX for a 1% move = sign x gamma x OI x F^2 x 0.01, where OI is in coins (one
Deribit contract = 1 BTC or 1 ETH) and ``sign`` is the assumed dealer side for that option
type (``dealer_call_sign`` / ``dealer_put_sign``). It is the dollar amount dealers must buy
(negative: sell) to stay delta-hedged after a 1% rise.

Outputs
-------
* net GEX by strike, and total net GEX at the current spot;
* **regime**: positive net GEX means dealers hedge against the move (buy dips, sell rips),
  so price tends to mean-revert. Negative net GEX means hedging chases the move, so moves
  can extend. Within ``neutral_band_ratio`` of gross GEX it is called neutral;
* **zero-gamma flip**: the spot level where total net GEX changes sign, found by
  recomputing every option's gamma on a grid of hypothetical spots (forwards scaled
  proportionally, implied volatility held constant) and interpolating the crossing nearest
  to spot;
* **call wall / put wall**: the strikes with the largest call and put gamma.

Assumptions and limitations (read these)
----------------------------------------
1. **Dealer side is assumed, not observed.** Open interest does not say who is long. The
   default (dealers long calls, short puts) is the equity-index convention. In crypto,
   call overwriting and put buying are common, but so are speculative call buying and
   put selling. Treat the regime as a hypothesis and check it against performance by
   regime in the backtest (module 10).
2. Open interest updates slowly and includes positions that may be hedged elsewhere.
3. Implied volatility is held fixed across the spot grid (no skew dynamics), so the
   flip level is an approximation.
4. Only Deribit is counted. It holds most crypto options open interest, but not all
   (e.g. CME, OKX, on-chain venues).
5. Levels are in Deribit index terms. They are shifted to the perpetual's price using the
   current perp/index ratio (the basis), which is small but not zero.
6. Free historical options data does not exist for Deribit, so backtests on older data
   run without GEX unless snapshots were recorded going forward.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum

from orderflow.core.config import GexSettings
from orderflow.core.models import OptionQuote

_SECONDS_PER_YEAR = 365.0 * 24 * 3600
_INV_SQRT_2PI = 1.0 / math.sqrt(2 * math.pi)


class GammaRegime(str, Enum):
    POSITIVE = "positive"  # mean-reverting
    NEGATIVE = "negative"  # trend-amplifying
    NEUTRAL = "neutral"


@dataclass(frozen=True)
class StrikeGex:
    strike: Decimal
    call_gex: float  # signed, USD per 1% move
    put_gex: float

    @property
    def net(self) -> float:
        return self.call_gex + self.put_gex


@dataclass(frozen=True)
class GexResult:
    currency: str
    ts: datetime
    spot: Decimal  # Deribit index
    options_used: int
    net_gex: float  # USD per 1% move, at spot
    gross_gex: float
    regime: GammaRegime
    zero_gamma: Decimal | None
    call_wall: Decimal | None
    put_wall: Decimal | None
    top_strikes: tuple[StrikeGex, ...]  # by |net|, largest first
    assumptions: str

    def to_price(self, level: Decimal | None, perp_price: Decimal) -> Decimal | None:
        """Shift an index-based level to the perpetual's price (basis adjustment)."""
        if level is None:
            return None
        return (level * perp_price / self.spot).quantize(Decimal("0.01"))

    def describe(self, perp_price: Decimal) -> list[str]:
        def fmt(x: Decimal | None) -> str:
            p = self.to_price(x, perp_price)
            return "n/a" if p is None else str(p)

        return [
            (
                f"{self.regime.value} gamma: net {self.net_gex / 1e6:+,.1f}M USD per 1% "
                f"(gross {self.gross_gex / 1e6:,.1f}M, {self.options_used} options, "
                f"{self.ts:%H:%M} UTC)"
            ),
            (
                f"zero-gamma flip {fmt(self.zero_gamma)}, put wall {fmt(self.put_wall)}, "
                f"call wall {fmt(self.call_wall)} (perp terms)"
            ),
            f"assumption: {self.assumptions}",
        ]


def black76_gamma(forward: float, strike: float, sigma: float, t_years: float) -> float:
    if forward <= 0 or strike <= 0 or sigma <= 0 or t_years <= 0:
        return 0.0
    vol_t = sigma * math.sqrt(t_years)
    d1 = (math.log(forward / strike) + 0.5 * vol_t * vol_t) / vol_t
    return _INV_SQRT_2PI * math.exp(-0.5 * d1 * d1) / (forward * vol_t)


@dataclass(frozen=True)
class _Leg:
    strike: float
    is_call: bool
    oi: float
    iv: float
    t: float
    fwd_ratio: float  # forward / spot, held constant when spot moves
    sign: int


def _legs(
    quotes: Sequence[OptionQuote], spot: Decimal, now: datetime, cfg: GexSettings
) -> list[_Leg]:
    legs = []
    s = float(spot)
    for q in quotes:
        left = q.expiry - now
        if left < timedelta(hours=cfg.min_hours_to_expiry) or left > timedelta(
            days=cfg.max_days_to_expiry
        ):
            continue
        legs.append(
            _Leg(
                float(q.strike),
                q.is_call,
                float(q.open_interest),
                float(q.mark_iv),
                left.total_seconds() / _SECONDS_PER_YEAR,
                float(q.forward) / s,
                cfg.dealer_call_sign if q.is_call else cfg.dealer_put_sign,
            )
        )
    return legs


def _leg_gex(leg: _Leg, spot: float) -> float:
    f = spot * leg.fwd_ratio
    return leg.sign * black76_gamma(f, leg.strike, leg.iv, leg.t) * leg.oi * f * f * 0.01


def total_gex(legs: Sequence[_Leg], spot: float) -> float:
    return sum(_leg_gex(leg, spot) for leg in legs)


def find_zero_gamma(legs: Sequence[_Leg], spot: float, cfg: GexSettings) -> float | None:
    steps = round(cfg.profile_range_pct / cfg.profile_step_pct)
    grid = [spot * (1 + cfg.profile_step_pct * k) for k in range(-steps, steps + 1)]
    values = [total_gex(legs, x) for x in grid]
    crossings: list[float] = []
    last_nz: tuple[float, float] | None = None
    for x, v in zip(grid, values, strict=True):
        if v == 0:
            continue
        if last_nz is not None and last_nz[1] * v < 0:
            x0, v0 = last_nz
            crossings.append(x0 + (x - x0) * (-v0) / (v - v0))
        last_nz = (x, v)
    return min(crossings, key=lambda x: abs(x - spot)) if crossings else None


def compute_gex(
    currency: str, quotes: Sequence[OptionQuote], spot: Decimal, now: datetime, cfg: GexSettings
) -> GexResult:
    legs = _legs(quotes, spot, now, cfg)
    s = float(spot)
    by_strike: dict[float, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for leg in legs:
        by_strike[leg.strike][0 if leg.is_call else 1] += _leg_gex(leg, s)
    strikes = [StrikeGex(Decimal(str(k)), c, p) for k, (c, p) in by_strike.items()]
    net = sum(x.net for x in strikes)
    gross = sum(abs(x.call_gex) + abs(x.put_gex) for x in strikes)
    if gross == 0 or abs(net) < cfg.neutral_band_ratio * gross:
        regime = GammaRegime.NEUTRAL
    else:
        regime = GammaRegime.POSITIVE if net > 0 else GammaRegime.NEGATIVE
    lo, hi = s * (1 - cfg.profile_range_pct), s * (1 + cfg.profile_range_pct)
    near = [x for x in strikes if lo <= float(x.strike) <= hi]
    call_wall = max(near, key=lambda x: abs(x.call_gex), default=None)
    put_wall = max(near, key=lambda x: abs(x.put_gex), default=None)
    flip = find_zero_gamma(legs, s, cfg) if legs else None
    signs = (
        f"dealers {'long' if cfg.dealer_call_sign > 0 else 'short'} calls, "
        f"{'long' if cfg.dealer_put_sign > 0 else 'short'} puts"
    )
    return GexResult(
        currency=currency,
        ts=max((q.ts for q in quotes), default=now),
        spot=spot,
        options_used=len(legs),
        net_gex=net,
        gross_gex=gross,
        regime=regime,
        zero_gamma=Decimal(str(round(flip, 2))) if flip is not None else None,
        call_wall=call_wall.strike if call_wall and call_wall.call_gex else None,
        put_wall=put_wall.strike if put_wall and put_wall.put_gex else None,
        top_strikes=tuple(
            sorted(strikes, key=lambda x: abs(x.net), reverse=True)[: cfg.top_strikes]
        ),
        assumptions=signs,
    )


def is_fresh(result: GexResult, now: datetime, cfg: GexSettings) -> bool:
    return now - result.ts <= timedelta(minutes=cfg.max_staleness_minutes)
