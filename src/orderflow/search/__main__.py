"""Strategy discovery and parameter optimization on recorded order-flow setups.

    python -m orderflow.search --config config/search/orderflow.yaml --data data/setups \
        --out reports/search-x --audit reports/search/vault_audit.json --jobs 2
    python -m orderflow.search --config config/search/orderflow.yaml --synthetic 7 --out /tmp/s

``--synthetic SEED`` runs on a bundled synthetic recording (smoke test; ``--edge`` plants
an edge). The recording itself comes from ``python -m orderflow.backtest ... --record-dir``
(the Strategy search workflow, record mode).
"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from orderflow.search.data import load_dataset
from orderflow.search.reporting import append_audit, config_hash, write_report
from orderflow.search.simulator import CostModel, RiskModel, calibrate
from orderflow.search.strategies import FAMILIES, ParamSpec
from orderflow.search.validation.funnel import Env, FunnelConfig, run_funnel

log = logging.getLogger("orderflow.search")


def load_config(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    cfg = yaml.safe_load(text) or {}
    w = cfg.get("composite") or {}
    if w and abs(sum(w.values()) - 1.0) > 1e-9:
        raise SystemExit(f"composite weights must sum to 1 (got {sum(w.values()):.3f})")
    unknown = set(cfg.get("families") or {}) - set(FAMILIES)
    if unknown:
        raise SystemExit(f"unknown families in the config: {sorted(unknown)}")
    return cfg, config_hash(text)


def funnel_config(raw: dict[str, Any], budget: int | None) -> FunnelConfig:
    f = dict(raw.get("funnel") or {})
    for k in ("plateau_steps", "cost_stress"):
        if k in f:
            f[k] = tuple(f[k])
    if budget:
        f["budget_per_family"] = budget
    if raw.get("composite"):
        f["weights"] = dict(raw["composite"])
    return FunnelConfig(**f)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--config", type=Path, default=Path("config/search/orderflow.yaml"))
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--data", type=Path, help="recording directory")
    src.add_argument("--synthetic", type=int, metavar="SEED", help="bundled synthetic data")
    p.add_argument("--synthetic-days", type=int, default=420)
    p.add_argument("--edge", type=float, default=0.0, help="synthetic: planted edge strength")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--audit", type=Path, help="vault audit log (default: <out>/vault_audit.json)")
    p.add_argument("--dataset", default="", help="dataset name for the audit log")
    p.add_argument("--budget", type=int, help="trials per family (overrides the config)")
    p.add_argument("--families", help="comma list (default: every family in the config)")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--no-vault", action="store_true", help="never open the holdout vault")
    a = p.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr
    )
    raw, chash = load_config(a.config)
    cfg = funnel_config(raw, a.budget)
    d = raw.get("data") or {}
    tmp = None
    if a.synthetic is not None:
        from orderflow.search.data.synthetic import make_recording

        tmp = tempfile.TemporaryDirectory()
        root = make_recording(Path(tmp.name), a.synthetic, a.synthetic_days, edge=a.edge)
        dataset = a.dataset or f"synthetic-{a.synthetic}-edge{a.edge:g}"
    else:
        root, dataset = a.data, a.dataset or str(a.data)
    ds = load_dataset(
        root,
        int(d.get("gap_seconds", 900)),
        int(d.get("gap_block_seconds", 14400)),
        tuple(d.get("structural_vetoes", ("below the low", "acceptance below"))),
        d.get("symbols"),
    )
    log.info(
        "dataset: %s, %d setups, %s",
        ", ".join(ds.symbols),
        ds.setups.n,
        "; ".join(ds.integrity.lines()),
    )
    fams = raw.get("families") or {}
    names = [n.strip() for n in (a.families or ",".join(fams)).split(",") if n.strip()]
    spaces = {
        n: {k: ParamSpec.parse(k, v) for k, v in (fams[n].get("params") or {}).items()}
        for n in names
    }
    fixed = {n: dict(fams[n].get("fixed") or {}) for n in names}
    costs = CostModel(**(raw.get("costs") or {}))
    risk_raw = dict(raw.get("risk") or {})
    risk = RiskModel(**risk_raw)
    env = Env(costs, risk, cfg, fixed)
    cal = raw.get("calibration") or {}
    calib = calibrate(
        ds,
        float(cal.get("taker", 0.0005)),
        float(cal.get("maker", 0.0002)),
        int(cal.get("breakeven_after_targets", 1)),
    )
    res = run_funnel(ds, spaces, env, int(raw.get("seed", 42)), a.jobs, not a.no_vault)
    audit = None
    if res.vault_evaluated:
        path = a.audit or a.out / "vault_audit.json"
        run_count, family_runs, _ = append_audit(
            path,
            chash,
            dataset,
            (res.split.vault.lo, res.split.vault.hi),
            [c.cid for c in res.survivors],
            names,
        )
        audit = (run_count, family_runs, path)
        if family_runs > 1:
            log.warning(
                "holdout vault of %s evaluated %d times for these families: re-tuning risk",
                dataset,
                family_runs,
            )
    verdict = write_report(
        a.out, ds, res, cfg, costs, risk, fixed, dataset, chash, calib, audit, names
    )
    from orderflow.backtest.plain import simplify_dir

    simplify_dir(a.out)
    print(f"{verdict}\nreport: {a.out / 'README.md'}")
    if tmp is not None:
        tmp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
