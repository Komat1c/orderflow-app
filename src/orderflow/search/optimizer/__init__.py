"""Search methods over a family's parameter space.

* ``grid``: every combination (``grid_points`` per numeric range, every choice);
* ``random``: uniform draws; ``lhs``: Latin hypercube (each range cut into n strata, one
  draw per stratum, strata shuffled independently per parameter) for even coverage;
* ``tpe``: Optuna's Tree-structured Parzen Estimator, seeded with the exploration trials,
  refines around promising regions.

All draws are seeded: the same config and seed give the same trials.
"""

from __future__ import annotations

import itertools
import logging
import random
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

from orderflow.search.strategies import ParamSpec

log = logging.getLogger(__name__)

Params = dict[str, Any]
Objective = Callable[[Params], float]


def random_points(space: Mapping[str, ParamSpec], n: int, rng: random.Random) -> list[Params]:
    return [{k: p.from_unit(rng.random()) for k, p in space.items()} for _ in range(n)]


def lhs_points(space: Mapping[str, ParamSpec], n: int, rng: random.Random) -> list[Params]:
    if n <= 0:
        return []
    cols: dict[str, list[float]] = {}
    for k in space:
        strata = [(i + rng.random()) / n for i in range(n)]
        rng.shuffle(strata)
        cols[k] = strata
    return [{k: p.from_unit(cols[k][i]) for k, p in space.items()} for i in range(n)]


def grid_points(space: Mapping[str, ParamSpec], points: int) -> list[Params]:
    axes = []
    for p in space.values():
        if p.kind == "cat":
            axes.append(list(p.choices))
        else:
            vals = np.linspace(p.low, p.high, max(2, points))
            axes.append(sorted({p.clip(float(v)) for v in vals}))
    return [dict(zip(space, combo, strict=True)) for combo in itertools.product(*axes)]


def explore(
    space: Mapping[str, ParamSpec], method: str, n: int, seed: int, points: int = 3
) -> list[Params]:
    rng = random.Random(seed)
    if method == "grid":
        pts = grid_points(space, points)
        if len(pts) > n:  # a budget-sized, seeded subset of the grid
            pts = rng.sample(pts, n)
        return pts
    if method == "random":
        return random_points(space, n, rng)
    if method == "lhs":
        return lhs_points(space, n, rng)
    raise ValueError(f"unknown exploration method {method!r}")


def run_study(
    space: Mapping[str, ParamSpec],
    objective: Objective,
    n_explore: int,
    n_refine: int,
    seed: int,
    explore_method: str = "lhs",
    refine_method: str = "tpe",
    grid_points_per_param: int = 3,
) -> list[tuple[Params, float]]:
    """Explore, then refine; returns every (params, objective value) in order."""
    out: list[tuple[Params, float]] = []
    for p in explore(space, explore_method, n_explore, seed, grid_points_per_param):
        out.append((p, objective(p)))
    if n_refine <= 0 or refine_method == "none":
        return out
    if refine_method != "tpe":
        raise ValueError(f"unknown refinement method {refine_method!r}")
    import optuna  # the search extra only

    optuna.logging.set_verbosity(optuna.logging.WARNING)
    dists: dict[str, Any] = {}
    for k, spec in space.items():
        if spec.kind == "cat":
            dists[k] = optuna.distributions.CategoricalDistribution(list(spec.choices))
        elif spec.kind == "int":
            dists[k] = optuna.distributions.IntDistribution(int(spec.low), int(spec.high))
        else:
            dists[k] = optuna.distributions.FloatDistribution(spec.low, spec.high)
    study = optuna.create_study(
        direction="maximize",
        sampler=optuna.samplers.TPESampler(seed=seed, n_startup_trials=0, multivariate=True),
    )
    for p, v in out:
        study.add_trial(optuna.trial.create_trial(params=p, distributions=dists, value=v))

    def wrapped(trial: Any) -> float:
        p: Params = {}
        for k, sp in space.items():
            if sp.kind == "cat":
                p[k] = trial.suggest_categorical(k, list(sp.choices))
            elif sp.kind == "int":
                p[k] = trial.suggest_int(k, int(sp.low), int(sp.high))
            else:
                p[k] = trial.suggest_float(k, sp.low, sp.high)
        v = objective(p)
        out.append((p, v))
        return v

    study.optimize(wrapped, n_trials=n_refine)
    return out
