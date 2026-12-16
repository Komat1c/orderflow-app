from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from orderflow.backtest.no_cheat import (
    apply_clv_delta_proxy,
    run_multi_strategy_no_cheat,
)
from orderflow.core.config import EntryMode, load_settings
from orderflow.runtime.arena import (
    build_profile_settings,
    discover_strategies,
    resolve_profiles_dir,
)

UTC = timezone.utc


def test_profiles_resolved_from_both_config_dir_and_project_root() -> None:
    # Works when passed Path("config") (tests/CLI)
    p_cfg = resolve_profiles_dir(Path("config"))
    assert p_cfg.is_dir() and p_cfg.name == "profiles"
    s_cfg = discover_strategies(Path("config"))

    # Works when passed project root Path(".") (Runtime/Android build_runtime!)
    p_root = resolve_profiles_dir(Path("."))
    assert p_root.is_dir() and p_root.name == "profiles"
    s_root = discover_strategies(Path("."))

    assert s_cfg == s_root
    assert "standard" in s_root
    assert "mle2_maker" in s_root
    assert len(s_root) >= 6

    # Verify profiles actually apply distinct settings when given project root!
    base = load_settings("config/settings.yaml", None)
    maker = build_profile_settings(base, Path("."), "mle2_maker", force_paper=True)
    assert maker.scoring.entry is EntryMode.LIMIT_POST_ONLY
    assert maker.risk.skip_asia_session is True
    assert maker.risk.max_consecutive_losses == 3


def test_clv_delta_proxy_replaces_flat_fifty_fifty_rows() -> None:
    t0 = 1_700_000_000_000
    # Bullish close near high (vol=100, flat 50/50 -> should become ~90 buy)
    bull = [t0, "100", "110", "100", "109", "100", t0 + 59_999, "0", 0, "50", "0", "0"]
    # Bearish close near low (vol=100, flat 50/50 -> should become ~10 buy)
    bear = [t0 + 60_000, "109", "110", "100", "101", "100", t0 + 119_999, "0", 0, "50", "0", "0"]
    # Real Binance row (already asymmetric taker buy = 73 -> untouched!)
    real = [t0 + 120_000, "101", "105", "100", "102", "100", t0 + 179_999, "0", 0, "73", "0", "0"]

    out = apply_clv_delta_proxy([bull, bear, real])
    assert float(out[0][9]) > 80.0
    assert float(out[1][9]) < 20.0
    assert float(out[2][9]) == 73.0


def test_no_cheat_backtest_discovers_all_strategies_from_project_root() -> None:
    base = load_settings("config/settings.yaml", None)
    report = run_multi_strategy_no_cheat(
        base,
        Path("."),  # project root (exact path Android Runtime passes)
        None,
        ["BTCUSDT"],
        days=16,
        demo=True,
    )
    names = {r["strategy"] for r in report["strategies"]}
    assert "standard" in names
    assert "mle2_maker" in names
    assert len(names) >= 6
    assert report["causality_audit"]["passed"] is True
