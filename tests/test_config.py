from __future__ import annotations

from datetime import time, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from orderflow.core.config import (
    LIVE_ENV_FLAG,
    Mode,
    Settings,
    ValidationError,
    load_settings,
    parse_interval,
)
from orderflow.core.models import Venue

from .conftest import CONFIG_PATH


def _raw() -> dict[str, Any]:
    return yaml.safe_load(CONFIG_PATH.read_text())


def test_shipped_config_is_valid_and_paper_by_default() -> None:
    s = load_settings(CONFIG_PATH)
    assert s.app.mode is Mode.PAPER
    assert s.session.timezone == "Africa/Cairo"
    assert s.session.start_time == time(0, 0)
    assert s.symbols_for(Venue.BINANCE_USDM) == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]


def test_risk_above_ceiling_is_rejected() -> None:
    raw = _raw()
    raw["risk"]["risk_per_trade_pct"] = 100
    with pytest.raises(ValidationError, match="exceeds"):
        Settings.model_validate(raw)


def test_live_mode_requires_env_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _raw()
    raw["app"]["mode"] = "live"
    monkeypatch.delenv(LIVE_ENV_FLAG, raising=False)
    with pytest.raises(ValidationError, match=LIVE_ENV_FLAG):
        Settings.model_validate(raw)
    monkeypatch.setenv(LIVE_ENV_FLAG, "yes")
    assert Settings.model_validate(raw).app.mode is Mode.LIVE


def test_unknown_keys_and_timezones_are_rejected() -> None:
    raw = _raw()
    raw["session"]["timezone"] = "Mars/Olympus"
    with pytest.raises(ValidationError, match="timezone"):
        Settings.model_validate(raw)
    raw = _raw()
    raw["risk"]["typo_field"] = 1
    with pytest.raises(ValidationError):
        Settings.model_validate(raw)


def test_parse_interval() -> None:
    assert parse_interval("1m") == timedelta(minutes=1)
    assert parse_interval("4h") == timedelta(hours=4)
    for bad in ("0m", "1w", "m", ""):
        with pytest.raises(ValueError):
            parse_interval(bad)


def test_dsn_comes_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    s = load_settings(CONFIG_PATH)
    monkeypatch.delenv(s.storage.dsn_env, raising=False)
    with pytest.raises(RuntimeError):
        s.storage.dsn()
    monkeypatch.setenv(s.storage.dsn_env, "postgresql://x")
    assert s.storage.dsn() == "postgresql://x"


# --- strategy profiles ----------------------------------------------------------------------


def test_strategy_profile_layering(tmp_path: Path) -> None:
    from orderflow.core.config import load_settings, profile_names

    assert profile_names(CONFIG_PATH.parent)[:1] == ["standard"]
    assert "deep_sweep" in profile_names(CONFIG_PATH.parent)
    std = load_settings(CONFIG_PATH)
    assert std.runtime.strategy == "standard" and not std.scoring.require_deep_sweep

    ov = tmp_path / "ov.yaml"
    ov.write_text("runtime: {strategy: deep_sweep}\nscoring: {min_rr: 1.7}\n")
    s = load_settings(CONFIG_PATH, ov)
    assert s.runtime.strategy == "deep_sweep" and s.scoring.require_deep_sweep
    assert s.scoring.min_score == 0.3  # from the profile
    assert s.scoring.min_rr == 1.7  # the user's override wins over the profile


@pytest.mark.parametrize("name", ["../settings", "nope"])
def test_strategy_profile_rejects_bad_names(tmp_path: Path, name: str) -> None:
    from orderflow.core.config import load_settings

    ov = tmp_path / "ov.yaml"
    ov.write_text(f"runtime: {{strategy: '{name}'}}\n")
    with pytest.raises(ValueError, match="runtime.strategy"):
        load_settings(CONFIG_PATH, ov)


def test_strategies_layer_on_a_clean_base_not_the_lead_profile(tmp_path: Path) -> None:
    """Regression: with deep_sweep as the lead strategy, the arena's "standard" ran deep
    sweep rules (identical backtest rows) and other profiles inherited require_deep_sweep."""
    from orderflow.core.config import load_settings
    from orderflow.runtime.arena import build_profile_settings

    ov = tmp_path / "ov.yaml"
    ov.write_text("runtime: {strategy: deep_sweep}\n")
    lead = load_settings(CONFIG_PATH, ov)
    base = load_settings(CONFIG_PATH, ov, apply_strategy=False)
    assert lead.scoring.require_deep_sweep and not base.scoring.require_deep_sweep
    root = CONFIG_PATH.parents[1]
    std = build_profile_settings(base, root, "standard")
    deep = build_profile_settings(base, root, "deep_sweep")
    absorb = build_profile_settings(base, root, "absorption")
    assert not std.scoring.require_deep_sweep and std.scoring.min_score == base.scoring.min_score
    assert deep.scoring.require_deep_sweep
    assert not absorb.scoring.require_deep_sweep
