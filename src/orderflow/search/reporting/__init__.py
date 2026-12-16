"""Search outputs: trials log, leaderboard, Markdown report, survivor specs, vault audit.

* ``trials.csv`` (+ ``trials.parquet`` when pyarrow is installed): every stage-1 trial
  with its split, parameters, training metrics and pruning reason, plus the stage-2/3
  out-of-sample results and rejection reason of every frozen candidate;
* ``leaderboard.json`` and ``README.md``: the funnel, the walk-forward procedure per
  family, the top uncorrelated survivors (IS, OOS, holdout, DSR, plateau, Monte Carlo 95 %
  drawdown, regimes) and why everything else was rejected;
* ``survivors/<strategy_id>.json``: a versioned spec per survivor for a live engine;
* ``vault_audit.json`` (shared across runs): every holdout-vault evaluation.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orderflow.search.data import Dataset, utc
from orderflow.search.simulator import CostModel, RiskModel
from orderflow.search.validation import Metrics, as_jsonable
from orderflow.search.validation.funnel import Candidate, FunnelConfig, FunnelResult

SCHEMA_VERSION = "1.0"


def _d(ts: int) -> str:
    return utc(ts).strftime("%Y-%m-%d")


def _fmt(x: float, nd: int = 2) -> str:
    return "n/a" if x is None or not math.isfinite(x) else f"{x:.{nd}f}"


def _table(rows: Sequence[Mapping[str, Any]]) -> str:
    if not rows:
        return "_none_\n"
    cols = list(rows[0])
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in rows]
    return "\n".join(out) + "\n"


def config_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


# ------------------------------------------------------------------------------ vault audit


def append_audit(
    path: Path,
    cfg_hash: str,
    dataset: str,
    vault: tuple[int, int],
    ids: Sequence[str],
    families: Sequence[str] = (),
) -> tuple[int, int, list[dict[str, Any]]]:
    """Log a vault evaluation. Returns (evaluations of this vault so far, evaluations that
    included any of these strategy families, every entry)."""
    entries: list[dict[str, Any]] = []
    if path.exists():
        entries = json.loads(path.read_text(encoding="utf-8"))
    key = f"{dataset}:{_d(vault[0])}:{_d(vault[1])}"
    same = [e for e in entries if e.get("vault") == key]
    run_count = 1 + len(same)
    fams = set(families)
    # entries written before families were logged count as overlapping (be conservative)
    family_runs = 1 + sum(1 for e in same if not e.get("families") or fams & set(e["families"]))
    entries.append(
        {
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "config_hash": cfg_hash,
            "dataset": dataset,
            "vault": key,
            "families": sorted(fams),
            "candidate_ids": list(ids),
            "run_count": run_count,
            "family_run_count": family_runs,
        }
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    return run_count, family_runs, entries


def merge_audit(target: Path, other: Path) -> None:
    """Union of two audit logs (the workflow merges with entries pushed meanwhile)."""
    a = json.loads(target.read_text()) if target.exists() else []
    b = json.loads(other.read_text()) if other.exists() else []
    seen = set()
    out = []
    for e in sorted(a + b, key=lambda e: (e.get("timestamp", ""), e.get("config_hash", ""))):
        k = json.dumps(e, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(e)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out, indent=2), encoding="utf-8")


# ------------------------------------------------------------------------------- outputs


def _mrow(prefix: str, m: Metrics | None) -> dict[str, Any]:
    return (m or Metrics()).as_dict(prefix)


def write_trials(out: Path, res: FunnelResult) -> Path:
    rows: list[dict[str, Any]] = []
    for t in res.trials:
        rows.append(
            {
                "trial_id": t["trial_id"],
                "stage": 1,
                "family": t["family"],
                "fold": t["fold"],
                "split": f"train {_d(res.split.folds[t['fold']].train.lo)}.."
                f"{_d(res.split.folds[t['fold']].train.hi)}",
                "params": json.dumps(t["params"], sort_keys=True),
                "objective": t["objective"],
                **_mrow("train_", t["train"]),
                "rejection": t["pruned"],
            }
        )
    for c in res.candidates:
        rows.append(
            {
                "trial_id": c.cid,
                "stage": 3 if c.score else 2,
                "family": c.family,
                "fold": c.fold,
                "split": f"oos {_d(res.split.folds[c.fold].oos.lo)}..{_d(res.split.dev.hi)}",
                "params": json.dumps(c.params, sort_keys=True),
                "objective": c.stage2_score,
                **_mrow("train_", c.train),
                **_mrow("oos_", c.oos),
                "dsr": c.dsr,
                "consistency": c.consistency,
                "decay": c.decay,
                "plateau": c.plateau,
                "score": c.score,
                "rejection": c.rejected,
            }
        )
    cols: list[str] = []
    for r in rows:
        cols += [k for k in r if k not in cols]
    path = out / "trials.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    try:
        import pandas as pd

        pd.DataFrame(rows, columns=cols).to_parquet(out / "trials.parquet", index=False)
    except (ImportError, ValueError):  # pyarrow missing: the CSV is complete anyway
        pass
    return path


def survivor_spec(
    c: Candidate,
    family_summary: str,
    fixed: Mapping[str, Any],
    costs: CostModel,
    risk: RiskModel,
    dataset: str,
    ds: Dataset,
    res: FunnelResult,
) -> dict[str, Any]:
    from orderflow.search.data import FoldContext
    from orderflow.search.strategies import FAMILIES

    ctx = FoldContext.fit(ds, res.split.dev.lo, res.split.dev.hi)
    fam = FAMILIES[c.family]
    p = {**fixed, **c.params}
    spec: dict[str, Any] = as_jsonable(
        {
            "schema_version": SCHEMA_VERSION,
            "strategy_id": c.cid,
            "family": c.family,
            "description": family_summary,
            "direction": "long",
            "params": c.params,
            "fixed_params": dict(fixed),
            "entry": asdict(fam.entry(p)),
            "exit": asdict(fam.exit(p)),
            "risk": {k: v for k, v in asdict(risk).items()},
            "cost_model": asdict(costs),
            "fitted_on_development_block": {
                "from": _d(res.split.dev.lo),
                "to": _d(res.split.dev.hi),
                "median_atr": {ds.symbols[k]: v for k, v in ctx.median_atr.items()},
                "trend_range_split_er20": ctx.er_median,
            },
            "symbols": ds.symbols,
            "dataset": dataset,
            "is_metrics": asdict(c.train),
            "oos_metrics": asdict(c.oos) if c.oos else None,
            "oos_dsr": c.dsr,
            "plateau_score": c.plateau,
            "monte_carlo": asdict(c.mc) if c.mc else None,
            "holdout_metrics": asdict(c.holdout) if c.holdout else None,
            "holdout_pass": c.holdout_pass,
            "created": datetime.now(UTC).isoformat(timespec="seconds"),
        }
    )
    return spec


def write_report(
    out: Path,
    ds: Dataset,
    res: FunnelResult,
    cfg: FunnelConfig,
    costs: CostModel,
    risk: RiskModel,
    fixed: Mapping[str, Mapping[str, Any]],
    dataset: str,
    cfg_hash: str,
    calibration: Mapping[str, Any] | None,
    audit: tuple[int, int, Path] | None,
    families_used: Sequence[str],
) -> str:
    from orderflow.search.strategies import FAMILIES

    out.mkdir(parents=True, exist_ok=True)
    write_trials(out, res)
    sp = res.split
    winners = [c for c in res.survivors if c.holdout_pass]
    if not res.survivors:
        verdict = "NO STRATEGY SURVIVED: nothing found that holds up out of sample."
    elif not winners:
        verdict = (
            f"{len(res.survivors)} candidate(s) survived validation but FAILED the "
            "locked holdout vault: do not trade them."
        )
    else:
        verdict = (
            f"{len(winners)} strategy(ies) survived every check including the holdout "
            "vault: paper/demo trade them before any real money."
        )
    lines = [
        f"# Strategy search · {', '.join(ds.symbols)}",
        "",
        (
            f"**Data:** {_d(ds.start)} → {_d(ds.end)} · **Development:** {_d(sp.dev.lo)} → "
            f"{_d(sp.dev.hi)} · **Locked holdout vault:** {_d(sp.vault.lo)} → {_d(sp.vault.hi)} · "
            f"**Generated:** {datetime.now(UTC):%Y-%m-%d %H:%M} UTC · config `{cfg_hash}`"
        ),
        "",
        f"## Verdict: {verdict}",
        "",
        (
            f"{res.n_trials:,} parameter sets tried across {len(families_used)} families "
            f"({cfg.folds} walk-forward folds, {cfg.embargo_days}-day embargo). "
            f"{len(res.candidates)} went out of sample, "
            f"{sum(1 for c in res.candidates if c.score)} reached the robustness stage, "
            f"{len(res.survivors)} survived it, {len(winners)} passed the holdout vault."
        ),
        "",
    ]
    if audit is not None:
        run_count, family_runs, path = audit
        if family_runs > 1:
            lines += [
                (
                    f"> **Warning: the holdout vault has now been evaluated {family_runs} times "
                    f"for these strategy families** (see `{path.name}`). Only the first look is "
                    "a clean test; later ones risk re-tuning to the vault."
                ),
                "",
            ]
        elif run_count > 1:
            lines += [
                (
                    "> First look at the holdout vault for these strategy families, but the "
                    f"vault period was opened {run_count - 1} time(s) before for others (see "
                    f"`{path.name}`): the research has seen this period, so treat a pass as "
                    "weaker evidence and confirm it on newer data."
                ),
                "",
            ]
        else:
            lines += [
                ("The holdout vault was evaluated once, by this run (logged in the vault audit)."),
                "",
            ]
    if res.survivors:
        lines += ["## Survivors", ""]
        rows = []
        for c in res.survivors:
            o, h = c.oos or Metrics(), c.holdout or Metrics()
            rows.append(
                {
                    "Strategy": c.cid,
                    "Score": _fmt(c.score),
                    "IS exp (R)": _fmt(c.train.expectancy_r),
                    "OOS trades": o.trades,
                    "OOS exp (R)": _fmt(o.expectancy_r),
                    "OOS PF": _fmt(o.profit_factor),
                    "OOS max DD %": _fmt(o.max_dd_pct, 1),
                    "DSR": _fmt(c.dsr),
                    "Plateau": _fmt(c.plateau),
                    "MC 95% DD %": _fmt(c.mc.dd95_pct if c.mc else float("nan"), 1),
                    "Holdout trades": h.trades,
                    "Holdout exp (R)": _fmt(h.expectancy_r),
                    "Holdout": "PASS" if c.holdout_pass else "FAIL",
                }
            )
        lines += [_table(rows), ""]
        for c in res.survivors[:5]:
            lines += [
                f"### {c.cid}",
                "",
                "```json",
                json.dumps(c.params, indent=1),
                "```",
                "",
                "Regimes (out of sample):",
                "",
                _table(
                    [
                        {
                            "Regime": k,
                            **{
                                kk: _fmt(vv) if isinstance(vv, float) else vv
                                for kk, vv in v.items()
                            },
                        }
                        for k, v in c.regimes.items()
                    ]
                ),
                "Stress: " + ", ".join(f"{k}: {_fmt(v)}R" for k, v in c.stress.items()),
                "",
            ]
    lines += [
        "## Walk-forward procedure (each fold's best training trial on its next window)",
        "",
        ("If optimizing on the past and trading the next period worked, these would be positive."),
        "",
    ]
    wf_rows = []
    for name in families_used:
        st = res.walk_forward.get(name, {}).get("stitched", Metrics())
        folds = res.walk_forward.get(name, {}).get("folds", [])
        wf_rows.append(
            {
                "Family": name,
                "OOS trades": st.trades,
                "Expectancy (R)": _fmt(st.expectancy_r),
                "Win rate": _fmt(st.win_rate),
                "Net %": _fmt(st.net_return_pct, 1),
                "Max DD %": _fmt(st.max_dd_pct, 1),
                "Profitable folds": f"{sum(f['oos'].net_return_pct > 0 for f in folds)}/{len(folds)}",
            }
        )
    lines += [_table(wf_rows), ""]
    lines += ["## Best candidates out of sample (before the robustness stage)", ""]
    best = sorted(res.candidates, key=lambda c: c.stage2_score, reverse=True)[:10]
    lines += [
        _table(
            [
                {
                    "Candidate": c.cid,
                    "IS trades": c.train.trades,
                    "IS exp": _fmt(c.train.expectancy_r),
                    "OOS trades": (c.oos or Metrics()).trades,
                    "OOS exp": _fmt((c.oos or Metrics()).expectancy_r),
                    "OOS DD %": _fmt((c.oos or Metrics()).max_dd_pct, 1),
                    "DSR": _fmt(c.dsr),
                    "Consistency": _fmt(c.consistency),
                    "Rejected": c.rejected or "survived",
                }
                for c in best
            ]
        ),
        "",
    ]
    pruned: dict[str, int] = {}
    for t in res.trials:
        if t["pruned"]:
            pruned[t["pruned"]] = pruned.get(t["pruned"], 0) + 1
    lines += [
        "## Rejection summary",
        "",
        _table(
            [
                {"Stage": "1 (training)", "Reason": k, "Count": v}
                for k, v in sorted(pruned.items(), key=lambda kv: -kv[1])
            ]
            + [
                {"Stage": "2-3 (out of sample)", "Reason": k, "Count": v}
                for k, v in sorted(res.rejections.items(), key=lambda kv: -kv[1])
            ]
        ),
        "",
    ]
    lines += [
        "## Folds",
        "",
        _table(
            [
                {
                    "Fold": f.k,
                    "Train": f"{_d(f.train.lo)} → {_d(f.train.hi)}",
                    "Out of sample": f"{_d(f.oos.lo)} → {_d(f.oos.hi)}",
                }
                for f in sp.folds
            ]
        ),
        "",
    ]
    if calibration:
        lines += [
            "## Bar simulator vs tick simulator",
            "",
            (
                "The same standard-strategy setups simulated on the recorded 15-second bars and "
                "tick by tick during the replay:"
            ),
            "",
            _table(
                [{k: (_fmt(v, 3) if isinstance(v, float) else v) for k, v in calibration.items()}]
            ),
            "",
        ]
    lines += [
        "## Data integrity",
        "",
        *[f"- {x}" for x in ds.integrity.lines()],
        "",
        "## Method",
        "",
        (
            f"- Costs: maker {costs.maker:.3%}, taker {costs.taker:.3%}, half-spread "
            f"{costs.half_spread:.3%}, slippage {costs.base_slippage:.3%} x (1 + "
            f"{costs.vol_slope_k:g} x max(0, ATR / median ATR - 1)), funding "
            f"{costs.funding_rate_8h:.3%} per 8 h (configured)."
        ),
        (
            f"- Risk: {risk.risk_pct:g}% per trade ({risk.sizing}), max {risk.max_open} open, "
            f"{risk.cluster_slots} per correlated cluster, {risk.daily_loss_pct:g}% daily loss "
            f"stop, leverage <= {risk.max_leverage:g}x, notional <= "
            f"{risk.max_liquidity_share:.0%} of the hour's traded value."
        ),
        (
            f"- Funnel: {cfg.budget_per_family} trials per family ({cfg.explore_method} "
            f"exploration then {cfg.refine_method}), top {cfg.stage2_top_fraction:.0%} out of "
            f"sample, top {cfg.stage3_top} stress-tested. Hard disqualifiers: OOS drawdown > "
            f"{cfg.max_dd_pct:g}%, < {cfg.min_oos_trades} OOS trades, decay > "
            f"{cfg.max_decay:.0%}, negative at {cfg.stress_must_survive:g}x costs, plateau or "
            "Monte Carlo failure."
        ),
        "- Composite: " + ", ".join(f"{v:g} x {k}" for k, v in cfg.weights.items()) + ".",
        "",
        "Files: [trials.csv](trials.csv), [leaderboard.json](leaderboard.json).",
    ]
    text = "\n".join(lines) + "\n"
    (out / "README.md").write_text(text, encoding="utf-8")
    board = {
        "schema_version": SCHEMA_VERSION,
        "dataset": dataset,
        "config_hash": cfg_hash,
        "split": {
            "dev": [_d(sp.dev.lo), _d(sp.dev.hi)],
            "vault": [_d(sp.vault.lo), _d(sp.vault.hi)],
            "folds": [
                {"train": [_d(f.train.lo), _d(f.train.hi)], "oos": [_d(f.oos.lo), _d(f.oos.hi)]}
                for f in sp.folds
            ],
        },
        "n_trials": res.n_trials,
        "survivors": [
            {
                "strategy_id": c.cid,
                "family": c.family,
                "params": c.params,
                "score": c.score,
                "is": asdict(c.train),
                "oos": asdict(c.oos) if c.oos else None,
                "dsr": c.dsr,
                "consistency": c.consistency,
                "plateau": c.plateau,
                "mc": asdict(c.mc) if c.mc else None,
                "regimes": c.regimes,
                "stress": c.stress,
                "holdout": asdict(c.holdout) if c.holdout else None,
                "holdout_pass": c.holdout_pass,
            }
            for c in res.survivors
        ],
        "walk_forward": {
            k: {
                "stitched": asdict(v["stitched"]),
                "folds": [
                    {"fold": f["fold"], "params": f["params"], "oos": asdict(f["oos"])}
                    for f in v["folds"]
                ],
            }
            for k, v in res.walk_forward.items()
        },
        "rejections": res.rejections,
    }
    (out / "leaderboard.json").write_text(
        json.dumps(as_jsonable(board), indent=1, default=str), "utf-8"
    )
    for c in res.survivors:
        spec = survivor_spec(
            c, FAMILIES[c.family].summary, fixed.get(c.family, {}), costs, risk, dataset, ds, res
        )
        d = out / "survivors"
        d.mkdir(exist_ok=True)
        (d / f"{c.cid}.json").write_text(json.dumps(spec, indent=1, default=str), "utf-8")
    return verdict
