"""The three-stage leak-free discovery funnel.

Time is split once: the most recent ``holdout_fraction`` of the data is the **locked
holdout vault**; the rest is the development block, cut into walk-forward folds
``(Train_k, OOS_k)`` with an embargo gap between them (training trades still open at the
end of ``Train_k`` are purged from its metrics, so nothing overlaps the gap).

* **Stage 1 (per family, per fold):** explore (Latin hypercube / random / grid) then refine
  (Optuna TPE) strictly inside ``Train_k``, with every fitted statistic (median ATR,
  volatility percentiles, the trend/range split) fitted on ``Train_k`` only. Trials that
  trade too rarely, breach the drawdown cap or lose after fees are pruned.
* **Stage 2:** the top ``stage2_top_fraction`` of each fold's trials are frozen and run on
  every LATER out-of-sample window ``OOS_j`` (j >= k) through the shared multi-asset
  portfolio, each window with statistics fitted on its own ``Train_j``; the windows are
  stitched. Out-of-sample metrics, cross-fold consistency, IS-to-OOS decay and the
  Deflated Sharpe Ratio (N = every trial run) decide who goes on.
* **Stage 3 (top ``stage3_top``):** parameter plateau (+-10 % and +-20 % on each numeric
  parameter), cost stress (1.5x, 2x) and a one-bar entry delay, Monte Carlo (shuffled
  order; top 5 % winners dropped), regime attribution, the composite score and the hard
  disqualifiers, then the diversity filter (daily-return correlation) and ONE evaluation
  of the uncorrelated survivors on the holdout vault, recorded in the vault audit log.

Every trial is logged with its split, metrics and rejection reason.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import multiprocessing as mp
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from orderflow.search.data import DAY, Dataset, FoldContext
from orderflow.search.optimizer import run_study
from orderflow.search.simulator import (
    CostModel,
    PortfolioResult,
    RiskModel,
    run_portfolio,
)
from orderflow.search.strategies import FAMILIES, Family, ParamSpec, base_mask, selection
from orderflow.search.validation import (
    Metrics,
    MonteCarlo,
    composite,
    compute,
    daily_returns,
    deflated_sharpe,
    monte_carlo,
    norm_expectancy_pf,
    norm_ratio,
    stitch,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FunnelConfig:
    holdout_fraction: float = 0.18
    folds: int = 5
    fold_mode: str = "anchored"  # anchored | rolling
    min_train_days: int = 240
    embargo_days: int = 3
    budget_per_family: int = 2000
    explore_fraction: float = 0.4
    explore_method: str = "lhs"
    refine_method: str = "tpe"
    grid_points: int = 3
    stage2_top_fraction: float = 0.05
    stage3_top: int = 25
    min_train_trades: int = 40
    min_oos_trades: int = 100
    max_dd_pct: float = 15.0
    max_decay: float = 0.5
    plateau_steps: tuple[float, ...] = (-0.2, -0.1, 0.1, 0.2)
    plateau_min_score: float = 0.6
    cost_stress: tuple[float, ...] = (1.5, 2.0)
    stress_must_survive: float = 1.5
    mc_runs: int = 1000
    mc_drop_top: float = 0.05
    diversity_max_corr: float = 0.70
    weights: Mapping[str, float] = field(
        default_factory=lambda: {
            "sortino_calmar": 0.25,
            "dsr": 0.25,
            "consistency": 0.20,
            "plateau": 0.15,
            "expectancy_pf": 0.15,
        }
    )


@dataclass(frozen=True)
class Window:
    lo: int
    hi: int

    def days(self) -> float:
        return (self.hi - self.lo) / DAY


@dataclass(frozen=True)
class Fold:
    k: int
    train: Window
    oos: Window


@dataclass(frozen=True)
class Split:
    dev: Window
    vault: Window
    folds: tuple[Fold, ...]


def make_split(start: int, end: int, cfg: FunnelConfig) -> Split:
    start = start - start % DAY
    vault_lo = start + int((end - start) * (1 - cfg.holdout_fraction))
    vault_lo -= vault_lo % DAY
    first_oos = start + cfg.min_train_days * DAY
    if first_oos >= vault_lo:
        raise SystemExit("not enough data before the holdout vault for one training window")
    span = (vault_lo - first_oos) // cfg.folds
    span -= span % DAY
    if span < DAY:
        raise SystemExit("too many folds for the development block")
    emb = cfg.embargo_days * DAY
    folds = []
    for k in range(cfg.folds):
        oos_lo = first_oos + k * span
        oos_hi = vault_lo if k == cfg.folds - 1 else oos_lo + span
        tr_lo = (
            start
            if cfg.fold_mode == "anchored"
            else max(start, oos_lo - emb - cfg.min_train_days * DAY)
        )
        folds.append(Fold(k, Window(tr_lo, oos_lo - emb), Window(oos_lo, oos_hi)))
    return Split(Window(start, vault_lo), Window(vault_lo, end), tuple(folds))


@dataclass
class Candidate:
    cid: str
    family: str
    fold: int
    params: dict[str, Any]
    train: Metrics
    objective: float
    oos: Metrics | None = None
    oos_folds: list[dict[str, Any]] = field(default_factory=list)
    consistency: float = 0.0
    dsr: float = 0.0
    decay: float = 0.0
    stage2_score: float = 0.0
    plateau: float = 0.0
    plateau_detail: list[dict[str, Any]] = field(default_factory=list)
    stress: dict[str, float] = field(default_factory=dict)
    mc: MonteCarlo | None = None
    regimes: dict[str, dict[str, float]] = field(default_factory=dict)
    score: float = 0.0
    rejected: str = ""
    daily: np.ndarray | None = None
    trades: list[Any] = field(default_factory=list)  # stitched out-of-sample trades
    holdout: Metrics | None = None
    holdout_pass: bool = False


# --------------------------------------------------------------------------- evaluation


_DS: Dataset | None = None  # the worker's dataset (inherited by fork)
_BASE: np.ndarray | None = None


def _ds() -> Dataset:
    if _DS is None:
        raise RuntimeError("dataset not loaded in this process")
    return _DS


def _base() -> np.ndarray:
    global _BASE
    if _BASE is None:
        _BASE = base_mask(_ds())
    return _BASE


@dataclass(frozen=True)
class Env:
    costs: CostModel
    risk: RiskModel
    cfg: FunnelConfig
    fixed: Mapping[str, Mapping[str, Any]]  # family -> fixed params


def evaluate(
    fam: Family,
    params: Mapping[str, Any],
    ctx: FoldContext,
    w: Window,
    env: Env,
    costs: CostModel | None = None,
    delay: int = 0,
    start_equity: float | None = None,
) -> PortfolioResult:
    ds = _ds()
    p = {**env.fixed.get(fam.name, {}), **params}
    book, sel = selection(ds, fam, ctx, p, _base())
    entry = fam.entry(p)
    if delay:
        entry = replace(entry, delay_bars=entry.delay_bars + delay)
    return run_portfolio(
        ds,
        sel.rows,
        entry,
        fam.exit(p),
        ctx,
        costs or env.costs,
        env.risk,
        w.lo,
        w.hi,
        start_equity,
        book=book,
        direction=sel.direction,
        stop_px=sel.stop_px,
        target_px=sel.target_px,
        medians=ctx.median_atr_d if fam.book == "bars" else None,
    )


def train_metrics(res: PortfolioResult, w: Window, equity: float) -> Metrics:
    """Purge: trades still open at the end of the training window are left out."""
    kept = [t for t in res.trades if t.fill.exit_t < w.hi]
    return compute(kept, w.lo, w.hi, equity)


def objective_value(m: Metrics, cfg: FunnelConfig) -> tuple[float, str]:
    if m.trades < cfg.min_train_trades:
        return -2.0 + m.trades / max(1, cfg.min_train_trades), "too few training trades"
    if m.max_dd_pct > cfg.max_dd_pct:
        return -1.0 - min(1.0, (m.max_dd_pct - cfg.max_dd_pct) / 100), "training drawdown cap"
    if m.expectancy_r <= 0:
        return -1.0 + max(-1.0, m.expectancy_r), "negative expectancy after fees"
    return 0.5 * norm_ratio(m.sortino, m.calmar) + 0.5 * norm_expectancy_pf(
        m.expectancy_r, m.profit_factor
    ), ""


def _study(
    args: tuple[str, int, Mapping[str, ParamSpec], int, int, int, Env, Split],
) -> list[dict[str, Any]]:
    name, k, space, n_explore, n_refine, seed, env, split = args
    ds = _ds()
    fam = FAMILIES[name]
    fold = split.folds[k]
    ctx = FoldContext.fit(ds, fold.train.lo, fold.train.hi)  # Train_k only
    eq = env.risk.start_equity
    out: list[dict[str, Any]] = []

    def objective(p: dict[str, Any]) -> float:
        res = evaluate(fam, p, ctx, fold.train, env)
        m = train_metrics(res, fold.train, eq)
        v, why = objective_value(m, env.cfg)
        out.append(
            {
                "family": name,
                "fold": k,
                "params": dict(p),
                "train": m,
                "objective": v,
                "pruned": why,
            }
        )
        return v

    run_study(
        space,
        objective,
        n_explore,
        n_refine,
        seed,
        env.cfg.explore_method,
        env.cfg.refine_method,
        env.cfg.grid_points,
    )
    return out


def _oos(args: tuple[str, dict[str, Any], int, Env, Split, float, int]) -> dict[str, Any]:
    """Frozen params on every OOS window from fold k on (statistics fitted per window)."""
    name, params, k, env, split, cost_mult, delay = args
    ds = _ds()
    fam = FAMILIES[name]
    costs = env.costs.scaled(cost_mult)
    eq = env.risk.start_equity
    results = []
    per = []
    for fold in split.folds[k:]:
        ctx = FoldContext.fit(ds, fold.train.lo, fold.train.hi)
        res = evaluate(fam, params, ctx, fold.oos, env, costs, delay, eq)
        results.append(res)
        m = compute(res.trades, fold.oos.lo, fold.oos.hi, eq)
        per.append(
            {
                "fold": fold.k,
                "trades": m.trades,
                "net_return_pct": m.net_return_pct,
                "expectancy_r": m.expectancy_r,
                "regime": _regimes(ds, res, ctx, fam),
            }
        )
        eq = res.end_equity
    trades, lo, hi, start = stitch(results)
    m = compute(trades, lo, hi, start)
    return {
        "metrics": m,
        "folds": per,
        "trades": trades,
        "lo": lo,
        "hi": hi,
        "start": start,
        "daily": daily_returns(trades, lo, hi, start),
    }


def _regimes(
    ds: Dataset, res: PortfolioResult, ctx: FoldContext, fam: Family
) -> list[tuple[str, str]]:
    from orderflow.search.data import bar_book

    book = bar_book(ds) if fam.book == "bars" else ds.setups
    pct = ctx.atr_percentile(ds, book)
    out = []
    for t in res.trades:
        r = t.fill.row
        er = book.er20[r]
        out.append(
            (
                "trending" if np.isfinite(er) and er > ctx.er_median else "ranging",
                "high_vol" if np.isfinite(pct[r]) and pct[r] >= 0.5 else "low_vol",
            )
        )
    return out


def _holdout(args: tuple[str, dict[str, Any], Env, Split]) -> Metrics:
    name, params, env, split = args
    ds = _ds()
    ctx = FoldContext.fit(ds, split.dev.lo, split.dev.hi)  # everything before the vault
    res = evaluate(FAMILIES[name], params, ctx, split.vault, env)
    return compute(res.trades, split.vault.lo, split.vault.hi, env.risk.start_equity)


# ---------------------------------------------------------------------------- the funnel


@dataclass
class FunnelResult:
    split: Split
    trials: list[dict[str, Any]]
    candidates: list[Candidate]
    survivors: list[Candidate]
    walk_forward: dict[str, dict[str, Any]]
    n_trials: int
    sr_var: float
    rejections: dict[str, int]
    vault_evaluated: bool


def _pool(jobs: int) -> ProcessPoolExecutor | None:
    if jobs <= 1:
        return None
    return ProcessPoolExecutor(max_workers=jobs, mp_context=mp.get_context("fork"))


def _map(pool: ProcessPoolExecutor | None, fn: Any, items: Sequence[Any]) -> list[Any]:
    return list(pool.map(fn, items)) if pool is not None else [fn(x) for x in items]


def params_hash(family: str, params: Mapping[str, Any]) -> str:
    blob = json.dumps({"family": family, "params": params}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:10]


def run_funnel(
    ds: Dataset,
    spaces: Mapping[str, Mapping[str, ParamSpec]],
    env: Env,
    seed: int,
    jobs: int = 1,
    open_vault: bool = True,
) -> FunnelResult:
    global _DS, _BASE
    _DS, _BASE = ds, None
    cfg = env.cfg
    split = make_split(ds.start, ds.end, cfg)
    for name, space in spaces.items():
        FAMILIES[name].check(space)
    per_fold = max(2, cfg.budget_per_family // cfg.folds)
    n_explore = max(1, round(per_fold * cfg.explore_fraction))
    n_refine = per_fold - n_explore if cfg.refine_method != "none" else 0
    if cfg.refine_method == "none":
        n_explore = per_fold
    tasks = [
        (name, k, spaces[name], n_explore, n_refine, seed + 1000 * i + k, env, split)
        for i, name in enumerate(spaces)
        for k in range(cfg.folds)
    ]
    pool = _pool(jobs)
    try:
        log.info("stage 1: %d studies x %d trials", len(tasks), per_fold)
        stage1 = [t for batch in _map(pool, _study, tasks) for t in batch]
        for i, t in enumerate(stage1):
            t["trial_id"] = i
            t["stage"] = 1
        n_trials = len(stage1)
        ok = [t for t in stage1 if not t["pruned"]]
        srs = [t["train"].sr_daily for t in ok]
        sr_var = float(np.var(srs, ddof=1)) if len(srs) > 1 else 0.0

        # procedure-level walk-forward: each fold's best training trial on its OOS window
        wf_tasks = []
        for name in spaces:
            for k in range(cfg.folds):
                best = max(
                    (t for t in ok if t["family"] == name and t["fold"] == k),
                    key=lambda t: t["objective"],
                    default=None,
                )
                if best is not None:
                    wf_tasks.append((name, k, best["params"]))
        wf_runs = _map(pool, _wf_one, [(n, p, k, env, split) for n, k, p in wf_tasks])
        walk_forward = _walk_forward(spaces, wf_tasks, wf_runs, env.risk.start_equity)

        # Stage 2: top fraction per (family, fold), frozen, on later OOS windows
        cands: list[Candidate] = []
        for name in spaces:
            for k in range(cfg.folds):
                group = sorted(
                    (t for t in ok if t["family"] == name and t["fold"] == k),
                    key=lambda t: t["objective"],
                    reverse=True,
                )
                top = group[: max(1, math.ceil(len(group) * cfg.stage2_top_fraction))]
                for t in top:
                    cid = f"{name}-{params_hash(name, t['params'])}-f{k}"
                    cands.append(Candidate(cid, name, k, t["params"], t["train"], t["objective"]))
        log.info("stage 2: %d frozen candidates", len(cands))
        oos = _map(pool, _oos, [(c.family, c.params, c.fold, env, split, 1.0, 0) for c in cands])
        rejections: dict[str, int] = {}

        def reject(c: Candidate, why: str) -> None:
            c.rejected = why
            rejections[why] = rejections.get(why, 0) + 1

        for c, o in zip(cands, oos, strict=True):
            m: Metrics = o["metrics"]
            c.oos, c.oos_folds, c.daily, c.trades = m, o["folds"], o["daily"], o["trades"]
            traded = [f for f in o["folds"] if f["trades"] > 0]
            c.consistency = (
                sum(f["net_return_pct"] > 0 for f in o["folds"]) / len(o["folds"])
                if o["folds"]
                else 0.0
            )
            c.dsr = deflated_sharpe(m.sr_daily, m.days, m.skew, m.excess_kurtosis, n_trials, sr_var)
            ie = c.train.expectancy_r
            c.decay = 1 - m.expectancy_r / ie if ie > 0 else 1.0
            w = cfg.weights
            c.stage2_score = (
                w["sortino_calmar"] * norm_ratio(m.sortino, m.calmar)
                + w["dsr"] * c.dsr
                + w["consistency"] * c.consistency
                + w["expectancy_pf"] * norm_expectancy_pf(m.expectancy_r, m.profit_factor)
            ) / max(1e-9, 1 - w["plateau"])
            c.regimes = _regime_table(o, env.risk.start_equity)
            if not traded:
                reject(c, "no out-of-sample trades")
            elif m.trades < cfg.min_oos_trades:
                reject(c, f"fewer than {cfg.min_oos_trades} out-of-sample trades")
            elif m.max_dd_pct > cfg.max_dd_pct:
                reject(c, f"out-of-sample drawdown above {cfg.max_dd_pct:g}%")
            elif c.decay > cfg.max_decay:
                reject(c, f"in-sample to out-of-sample decay above {cfg.max_decay:.0%}")

        # Stage 3: robustness on the best remaining candidates
        alive = sorted(
            (c for c in cands if not c.rejected), key=lambda c: c.stage2_score, reverse=True
        )[: cfg.stage3_top]
        for c in (c for c in cands if not c.rejected and c not in alive):
            reject(c, "not in the stage-3 top")
        log.info("stage 3: %d candidates", len(alive))
        _stage3(pool, alive, spaces, env, split, seed, reject)

        survivors = sorted(
            (c for c in alive if not c.rejected), key=lambda c: c.score, reverse=True
        )
        survivors = _diversity(survivors, cfg.diversity_max_corr, reject)
        vault = False
        if survivors and open_vault:
            hold = _map(pool, _holdout, [(c.family, c.params, env, split) for c in survivors])
            for c, h in zip(survivors, hold, strict=True):
                c.holdout = h
                c.holdout_pass = (
                    h.trades > 0
                    and h.expectancy_r > 0
                    and h.net_return_pct > 0
                    and h.max_dd_pct <= cfg.max_dd_pct
                )
            vault = True
    finally:
        if pool is not None:
            pool.shutdown()
    return FunnelResult(
        split, stage1, cands, survivors, walk_forward, n_trials, sr_var, rejections, vault
    )


def _wf_one(args: tuple[str, dict[str, Any], int, Env, Split]) -> dict[str, Any]:
    name, params, k, env, split = args
    ds = _ds()
    fold = split.folds[k]
    ctx = FoldContext.fit(ds, fold.train.lo, fold.train.hi)
    res = evaluate(FAMILIES[name], params, ctx, fold.oos, env)
    return {
        "trades": res.trades,
        "m": compute(res.trades, fold.oos.lo, fold.oos.hi, env.risk.start_equity),
    }


def _walk_forward(
    spaces: Mapping[str, Any],
    tasks: list[tuple[str, int, dict[str, Any]]],
    runs: list[dict[str, Any]],
    equity: float,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name in spaces:
        mine = [(k, p, r) for (n, k, p), r in zip(tasks, runs, strict=True) if n == name]
        trades = []
        eq = equity
        for _, _, r in mine:  # chain the windows' returns onto one equity
            for t in r["trades"]:
                scale = eq / t.equity_before if t.equity_before > 0 else 1.0
                trades.append(replace_trade(t, scale))
                eq += t.pnl * scale
        lo = min((t.fill.entry_t for t in trades), default=0)
        hi = max((t.fill.exit_t for t in trades), default=0) + 1
        out[name] = {
            "folds": [{"fold": k, "params": p, "oos": r["m"]} for k, p, r in mine],
            "stitched": compute(trades, lo, hi, equity) if trades else Metrics(),
        }
    return out


def replace_trade(t: Any, scale: float) -> Any:
    from orderflow.search.simulator import Trade

    return Trade(t.fill, t.qty * scale, t.pnl * scale, t.equity_before * scale)


def _regime_table(o: dict[str, Any], equity: float) -> dict[str, dict[str, float]]:
    tags = [tag for f in o["folds"] for tag in f["regime"]]
    trades = o["trades"]
    out: dict[str, dict[str, float]] = {}
    for name in ("trending", "ranging", "high_vol", "low_vol"):
        sel = [t for t, (a, b) in zip(trades, tags, strict=False) if name in (a, b)]
        m = compute(sel, o["lo"], o["hi"], equity) if sel else Metrics()
        out[name] = {
            "trades": m.trades,
            "net_return_pct": m.net_return_pct,
            "win_rate": m.win_rate,
            "max_dd_pct": m.max_dd_pct,
        }
    return out


def _stage3(
    pool: ProcessPoolExecutor | None,
    alive: list[Candidate],
    spaces: Mapping[str, Mapping[str, ParamSpec]],
    env: Env,
    split: Split,
    seed: int,
    reject: Any,
) -> None:
    cfg = env.cfg
    jobs: list[tuple[int, str, tuple[str, dict[str, Any], int, Env, Split, float, int]]] = []
    for i, c in enumerate(alive):
        for mult in cfg.cost_stress:
            jobs.append((i, f"cost x{mult:g}", (c.family, c.params, c.fold, env, split, mult, 0)))
        jobs.append((i, "entry delay 1 bar", (c.family, c.params, c.fold, env, split, 1.0, 1)))
        for name, sp in spaces[c.family].items():
            if not sp.numeric:
                continue
            for step in cfg.plateau_steps:
                q = dict(c.params)
                q[name] = sp.perturb(c.params[name], step)
                if q[name] == c.params[name]:
                    continue
                jobs.append(
                    (i, f"plateau {name} {step:+.0%}", (c.family, q, c.fold, env, split, 1.0, 0))
                )
    results = _map(pool, _oos, [j[2] for j in jobs])
    by: dict[int, list[tuple[str, Metrics]]] = {}
    for (i, label, _), r in zip(jobs, results, strict=True):
        by.setdefault(i, []).append((label, r["metrics"]))
    for i, c in enumerate(alive):
        assert c.oos is not None
        base = c.oos.expectancy_r
        plate = [(lbl, m) for lbl, m in by.get(i, []) if lbl.startswith("plateau")]
        ratios = [min(max(m.expectancy_r / base, 0.0), 1.0) if base > 0 else 0.0 for _, m in plate]
        c.plateau = float(np.mean(ratios)) if ratios else 1.0
        c.plateau_detail = [
            {"change": lbl[len("plateau ") :], "expectancy_r": m.expectancy_r, "trades": m.trades}
            for lbl, m in plate
        ]
        c.stress = {
            lbl: m.expectancy_r for lbl, m in by.get(i, []) if not lbl.startswith("plateau")
        }
        c.mc = monte_carlo(c.trades, cfg.mc_runs, cfg.mc_drop_top, seed + i)
        c.score = composite(cfg.weights, c.oos, c.dsr, c.consistency, c.plateau)
        near_bad = any(m.expectancy_r <= 0 for lbl, m in plate if lbl.endswith("10%"))
        must = f"cost x{cfg.stress_must_survive:g}"
        if c.stress.get(must, -1.0) < 0:
            reject(c, f"negative expectancy at {cfg.stress_must_survive:g}x costs")
        elif c.plateau < cfg.plateau_min_score or near_bad:
            reject(c, "isolated spike (parameter plateau)")
        elif not c.mc.passed:
            reject(c, "depends on a few outlier trades (Monte Carlo)")


def _diversity(cands: list[Candidate], max_corr: float, reject: Any) -> list[Candidate]:
    chosen: list[Candidate] = []
    for c in cands:
        clone = None
        for w in chosen:
            if c.daily is None or w.daily is None:
                continue
            n = min(c.daily.size, w.daily.size)
            a, b = c.daily[-n:], w.daily[-n:]
            if n > 2 and a.std() > 0 and b.std() > 0 and np.corrcoef(a, b)[0, 1] > max_corr:
                clone = w
                break
        if clone is not None:
            reject(c, f"clone of {clone.cid} (daily returns correlated > {max_corr:.2f})")
        else:
            chosen.append(c)
    return chosen
