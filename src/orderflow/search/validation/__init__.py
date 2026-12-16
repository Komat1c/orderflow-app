"""Metrics, the Deflated Sharpe Ratio, Monte Carlo and the composite score.

Returns are realised: a trade's P&L lands on its exit day. Daily returns cover every UTC
day of the window (flat days count as 0). Ratios are annualized with 365 days.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from statistics import NormalDist
from typing import Any

import numpy as np

from orderflow.search.simulator import PortfolioResult, Trade

DAY = 86_400
_N = NormalDist()
EULER_GAMMA = 0.5772156649015329


@dataclass(frozen=True)
class Metrics:
    trades: int = 0
    win_rate: float = 0.0
    expectancy_r: float = 0.0
    profit_factor: float = 0.0
    net_return_pct: float = 0.0
    max_dd_pct: float = 0.0
    sharpe: float = 0.0
    sortino: float = 0.0
    calmar: float = 0.0
    sr_daily: float = 0.0  # non-annualized, for the Deflated Sharpe Ratio
    days: int = 0
    skew: float = 0.0
    excess_kurtosis: float = 0.0
    smoothness: float = 0.0  # R^2 of the equity curve against time

    def as_dict(self, prefix: str = "") -> dict[str, float]:
        return {f"{prefix}{k}": v for k, v in asdict(self).items()}


def daily_returns(trades: Sequence[Trade], lo: int, hi: int, start_equity: float) -> np.ndarray:
    d0, d1 = lo // DAY, max(lo // DAY + 1, -(-hi // DAY))
    pnl = np.zeros(d1 - d0)
    for t in trades:
        k = t.fill.exit_t // DAY - d0
        if 0 <= k < pnl.size:
            pnl[k] += t.pnl
    eq = start_equity + np.concatenate([[0.0], np.cumsum(pnl)[:-1]])
    return np.where(eq > 0, pnl / np.where(eq > 0, eq, 1), 0.0)


def max_drawdown_pct(trades: Sequence[Trade], start_equity: float) -> float:
    eq = start_equity
    peak = eq
    dd = 0.0
    for t in sorted(trades, key=lambda x: x.fill.exit_t):
        eq += t.pnl
        peak = max(peak, eq)
        if peak > 0:
            dd = max(dd, (peak - eq) / peak)
    return dd * 100


def compute(trades: Sequence[Trade], lo: int, hi: int, start_equity: float) -> Metrics:
    n = len(trades)
    if n == 0:
        return Metrics(days=max(1, (hi - lo) // DAY))
    r = np.array([t.fill.r for t in trades])
    pnl = np.array([t.pnl for t in trades])
    gains, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    pf = float(gains / losses) if losses > 0 else (10.0 if gains > 0 else 0.0)
    ret = daily_returns(trades, lo, hi, start_equity)
    days = ret.size
    mean, sd = float(ret.mean()), float(ret.std(ddof=1)) if days > 1 else 0.0
    down = ret[ret < 0]
    dsd = math.sqrt(float((down**2).sum()) / days) if days else 0.0
    sharpe = mean / sd * math.sqrt(365) if sd > 0 else 0.0
    sortino = mean / dsd * math.sqrt(365) if dsd > 0 else (10.0 if mean > 0 else 0.0)
    total = float(pnl.sum()) / start_equity
    dd = max_drawdown_pct(trades, start_equity)
    years = days / 365
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else -1.0
    calmar = cagr / (dd / 100) if dd > 0 else (10.0 if cagr > 0 else 0.0)
    skew = kurt = 0.0
    if sd > 0 and days > 3:
        z = (ret - mean) / sd
        skew, kurt = float((z**3).mean()), float((z**4).mean() - 3)
    eq = start_equity + np.cumsum(pnl[np.argsort([t.fill.exit_t for t in trades])])
    smooth = 0.0
    if n > 2 and np.std(eq) > 0:
        x = np.arange(n)
        smooth = float(np.corrcoef(x, eq)[0, 1] ** 2) * (1 if eq[-1] >= eq[0] else -1)
    return Metrics(
        n,
        float((r > 0).mean()),
        float(r.mean()),
        pf,
        total * 100,
        dd,
        sharpe,
        sortino,
        calmar,
        mean / sd if sd > 0 else 0.0,
        days,
        skew,
        kurt,
        smooth,
    )


def deflated_sharpe(
    sr: float, t_obs: int, skew: float, excess_kurtosis: float, n_trials: int, sr_var: float
) -> float:
    """Bailey & Lopez de Prado (2014): probability that the true Sharpe ratio exceeds the
    best one expected from ``n_trials`` independent tries with this cross-trial variance
    of Sharpe ratios (all Sharpe ratios per observation, not annualized)."""
    if t_obs < 2:
        return 0.0
    n = max(1, n_trials)
    if n == 1:
        sr0 = 0.0
    else:
        sr0 = math.sqrt(max(sr_var, 0.0)) * (
            (1 - EULER_GAMMA) * _N.inv_cdf(1 - 1 / n)
            + EULER_GAMMA * _N.inv_cdf(1 - 1 / (n * math.e))
        )
    denom = 1 - skew * sr + (excess_kurtosis + 2) / 4 * sr**2  # (gamma4 - 1) / 4
    z = (sr - sr0) * math.sqrt(t_obs - 1) / math.sqrt(max(denom, 1e-12))
    return _N.cdf(z)


@dataclass(frozen=True)
class MonteCarlo:
    dd95_pct: float
    expectancy_drop_top: float
    pf_drop_top: float
    passed: bool


def monte_carlo(trades: Sequence[Trade], runs: int, drop_top: float, seed: int) -> MonteCarlo:
    """Shuffle the order of the trades' returns (``runs`` times, seeded) for the 95th
    percentile drawdown; drop the top ``drop_top`` most profitable trades and re-score."""
    if not trades:
        return MonteCarlo(0.0, 0.0, 0.0, False)
    rets = [t.pnl / t.equity_before for t in trades if t.equity_before > 0]
    rng = random.Random(seed)
    dds = []
    for _ in range(runs):
        rng.shuffle(rets)
        eq = peak = 1.0
        dd = 0.0
        for x in rets:
            eq *= 1 + x
            peak = max(peak, eq)
            dd = max(dd, (peak - eq) / peak)
        dds.append(dd)
    dd95 = float(np.percentile(dds, 95)) * 100
    ordered = sorted(trades, key=lambda t: t.pnl, reverse=True)
    k = max(1, math.ceil(len(ordered) * drop_top))
    rest = ordered[k:]
    exp = float(np.mean([t.fill.r for t in rest])) if rest else 0.0
    gains = sum(t.pnl for t in rest if t.pnl > 0)
    losses = -sum(t.pnl for t in rest if t.pnl < 0)
    pf = gains / losses if losses > 0 else (10.0 if gains > 0 else 0.0)
    return MonteCarlo(dd95, exp, float(pf), bool(exp > 0 and pf > 1))


def norm_ratio(sortino: float, calmar: float, cap: float = 3.0) -> float:
    return 0.5 * min(max(sortino / cap, 0.0), 1.0) + 0.5 * min(max(calmar / cap, 0.0), 1.0)


def norm_expectancy_pf(exp_r: float, pf: float) -> float:
    return 0.5 * min(max(exp_r / 0.5, 0.0), 1.0) + 0.5 * min(max(pf - 1.0, 0.0), 1.0)


def composite(
    weights: Mapping[str, float], m: Metrics, dsr: float, consistency: float, plateau: float
) -> float:
    """The weighted out-of-sample score (weights sum to 1)."""
    return (
        weights["sortino_calmar"] * norm_ratio(m.sortino, m.calmar)
        + weights["dsr"] * dsr
        + weights["consistency"] * consistency
        + weights["plateau"] * plateau
        + weights["expectancy_pf"] * norm_expectancy_pf(m.expectancy_r, m.profit_factor)
    )


def stitch(results: Sequence[PortfolioResult]) -> tuple[list[Trade], int, int, float]:
    """Out-of-sample windows run one after another (each starting with the previous end
    equity): every trade, the covered span and the first start equity."""
    trades = [t for r in results for t in r.trades]
    if not results:
        return [], 0, 0, 0.0
    return trades, results[0].lo, results[-1].hi, results[0].start_equity


def as_jsonable(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: as_jsonable(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [as_jsonable(v) for v in x]
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, np.floating):
        return float(x)
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x
