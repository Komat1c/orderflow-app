"""Splits and embargo, purge, DSR, sampling, determinism, and the zero-edge null test."""

from __future__ import annotations

import math
import random
from pathlib import Path

import numpy as np
import pytest

from orderflow.search.__main__ import main
from orderflow.search.data import DAY, load_dataset
from orderflow.search.optimizer import lhs_points
from orderflow.search.strategies import FAMILIES, ParamSpec
from orderflow.search.validation import deflated_sharpe
from orderflow.search.validation.funnel import FunnelConfig, make_split


def test_split_has_a_locked_vault_and_embargoed_folds() -> None:
    start, end = 1_672_531_200, 1_672_531_200 + 1000 * DAY
    cfg = FunnelConfig(holdout_fraction=0.2, folds=4, min_train_days=300, embargo_days=3)
    sp = make_split(start, end, cfg)
    assert sp.vault.lo == sp.dev.hi and sp.vault.hi == end
    assert (end - sp.vault.lo) / (end - start) == pytest.approx(0.2, abs=0.002)
    prev = None
    for f in sp.folds:
        assert f.train.lo == start and f.train.hi == f.oos.lo - 3 * DAY  # embargo gap
        assert f.oos.hi <= sp.vault.lo  # nothing touches the vault
        if prev is not None:
            assert f.oos.lo == prev.oos.hi  # contiguous out-of-sample windows
        prev = f
    rolling = make_split(start, end, FunnelConfig(folds=4, min_train_days=300, fold_mode="rolling"))
    assert all(f.train.hi - f.train.lo <= 300 * DAY for f in rolling.folds)


def test_deflated_sharpe_penalizes_many_trials() -> None:
    one = deflated_sharpe(0.1, 500, 0.0, 0.0, 1, 0.001)
    many = deflated_sharpe(0.1, 500, 0.0, 0.0, 10_000, 0.001)
    assert one > 0.98 and many < one
    assert deflated_sharpe(0.0, 500, 0.0, 0.0, 1, 0.0) == pytest.approx(0.5)
    fat = deflated_sharpe(0.1, 500, -1.0, 10.0, 100, 0.001)
    assert fat < deflated_sharpe(0.1, 500, 0.0, 0.0, 100, 0.001)


def test_latin_hypercube_covers_every_stratum_and_is_seeded() -> None:
    space = {"a": ParamSpec("a", "float", 0, 10), "b": ParamSpec("b", "int", 1, 5),
             "c": ParamSpec("c", "cat", choices=("x", "y"))}  # fmt: skip
    pts = lhs_points(space, 10, random.Random(1))
    assert sorted(int(p["a"]) for p in pts) == list(range(10))
    assert pts == lhs_points(space, 10, random.Random(1))
    assert ParamSpec("z", "float", 0, 2).perturb(1.0, 0.2) == pytest.approx(1.2)
    assert ParamSpec("z", "int", 1, 40).perturb(10, -0.1) == 9


def test_families_have_four_to_seven_parameters() -> None:
    import yaml

    fams: dict[str, dict] = {}
    for f in ("orderflow", "mean_reversion"):
        fams.update(yaml.safe_load(Path(f"config/search/{f}.yaml").read_text())["families"])
    for name, fam in FAMILIES.items():
        assert 4 <= len(fam.tunables) <= 7, name
        fam.check({k: ParamSpec.parse(k, v) for k, v in fams[name]["params"].items()})


def test_zero_edge_null_is_rejected_and_runs_are_reproducible(tmp_path: Path) -> None:
    args = ["--config", "config/search/orderflow.yaml", "--synthetic", "11",
            "--synthetic-days", "420", "--budget", "40", "--jobs", "1"]  # fmt: skip
    assert main([*args, "--out", str(tmp_path / "a")]) == 0
    text = (tmp_path / "a" / "README.md").read_text()
    assert "NO STRATEGY SURVIVED" in text  # pure noise: nothing may get through
    assert main([*args, "--out", str(tmp_path / "b")]) == 0
    ta = (tmp_path / "a" / "trials.csv").read_text().splitlines()
    tb = (tmp_path / "b" / "trials.csv").read_text().splitlines()
    assert ta == tb  # every trial and metric identical: seeded, deterministic
    audit = tmp_path / "a" / "vault_audit.json"
    assert not audit.exists() or "run_count" in audit.read_text()


def test_purged_training_metrics_drop_trades_open_at_the_cut() -> None:
    from types import SimpleNamespace

    from orderflow.search.validation.funnel import Window, train_metrics

    def trade(exit_t: int, pnl: float) -> SimpleNamespace:
        f = SimpleNamespace(exit_t=exit_t, entry_t=exit_t - 10, r=pnl / 10, net_px=pnl,
                            risk_px=10.0)  # fmt: skip
        return SimpleNamespace(fill=f, pnl=pnl, equity_before=1000.0, qty=1.0)

    res = SimpleNamespace(trades=[trade(50, 10.0), trade(150, -10.0)])
    m = train_metrics(res, Window(0, 100), 1000.0)  # type: ignore[arg-type]
    assert m.trades == 1 and math.isclose(m.expectancy_r, 1.0)


def test_vault_audit_counts_repeat_evaluations(tmp_path: Path) -> None:
    from orderflow.search.reporting import append_audit, merge_audit

    p = tmp_path / "vault_audit.json"
    n1, f1, _ = append_audit(p, "abc", "setups-v1", (0, 86400), ["x"], ["a"])
    n2, f2, entries = append_audit(p, "def", "setups-v1", (0, 86400), ["y"], ["b"])
    n3, f3, _ = append_audit(p, "ghi", "setups-v1", (0, 86400), ["z"], ["a", "c"])
    assert (n1, n2, n3) == (1, 2, 3) and entries[-1]["run_count"] == 2
    assert (f1, f2, f3) == (1, 1, 2)  # new families get a first look; "a" is a re-look
    other = tmp_path / "other.json"
    append_audit(other, "zzz", "setups-v1", (0, 86400), ["z"])
    merge_audit(p, other)
    import json

    assert len(json.loads(p.read_text())) == 4


def test_dataset_round_trip(synthetic_dir: Path) -> None:
    ds = load_dataset(synthetic_dir)
    assert ds.symbols == ["BTCUSDT", "ETHUSDT"] and ds.setups.n > 1000
    s = ds.setups
    ok = s.i0 >= 0
    b = ds.bars["BTCUSDT"]
    btc = ok & (s.sym == 0)
    assert np.all(b.t[s.i0[btc]] > s.ts[btc])  # the entry bar starts after the signal


def test_a_planted_edge_is_found(tmp_path: Path) -> None:
    """Positive control: the same funnel that rejects noise finds a real (planted) edge."""
    out = tmp_path / "pos"
    assert main(["--config", "config/search/orderflow.yaml", "--synthetic", "21",
                 "--synthetic-days", "700", "--edge", "0.15", "--budget", "150",
                 "--families", "absorption", "--out", str(out)]) == 0  # fmt: skip
    text = (out / "README.md").read_text()
    assert "survived every check including the holdout vault" in text
    import json

    board = json.loads((out / "leaderboard.json").read_text())
    best = board["survivors"][0]
    assert best["family"] == "absorption" and best["params"]["min_absorption"] > 0.5
    assert best["holdout_pass"] and (out / "survivors" / f"{best['strategy_id']}.json").exists()


def test_mean_reversion_null_is_rejected(tmp_path: Path) -> None:
    """Long and short bar strategies on pure noise: nothing may get through."""
    out = tmp_path / "mr"
    assert main(["--config", "config/search/mean_reversion.yaml", "--synthetic", "13",
                 "--synthetic-days", "420", "--budget", "40", "--out", str(out)]) == 0  # fmt: skip
    assert "NO STRATEGY SURVIVED" in (out / "README.md").read_text()
