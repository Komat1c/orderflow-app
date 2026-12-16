"""Multi-Strategy Arena: run multiple strategy profiles simultaneously on the live feed.

Each strategy runs in its own isolated virtual execution engine (PaperBroker +
ExecutionEngine + per-strategy SQLite StateStore) on the exact same live market
data and closed footprint scans. When ``multi_strategy_live`` is enabled, accepted
signals from any active strategy can also route into the live/primary broker with
automatic symbol-lock protection so two strategies never collide on one-way Bybit.
"""

from __future__ import annotations

import dataclasses
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from orderflow.core.config import Mode, Settings
from orderflow.core.models import ZERO, Instrument, Trade
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.engine import ExecutionEngine
from orderflow.execution.models import ManagedTrade, TradeState
from orderflow.execution.paper import PaperBroker
from orderflow.execution.risk import NewsEvent
from orderflow.execution.store import StateStore
from orderflow.modules.scoring import TradeSignal, score_setup
from orderflow.pipeline.replay import ScanResult

log = logging.getLogger("orderflow.arena")

STANDARD_STRATEGY = "standard"
UTC = timezone.utc

STRATEGY_LABELS: dict[str, str] = {
    "standard": "Standard",
    "deep_sweep": "Deep Sweep",
    "mle2_maker": "MLE 2.0 Maker",
    "conservative": "Conservative",
    "active_reversal": "Active Reversal",
    "fast_test": "Fast Test",
    "absorption": "Absorption (demo)",
    "exhaustion": "Exhaustion (demo)",
    "delta_divergence": "Delta Divergence (demo)",
    "value_reclaim": "Value Reclaim (demo)",
    "gamma_support": "Gamma Support (demo)",
    "seven_day_low": "7-day lows only (demo)",
    "confluence": "Confluence (demo)",
    "deep_sweep_absorption": "Deep sweep + absorption (demo)",
    "buying_tail": "Buying tail (demo)",
    "quick_exit": "Quick exit (demo)",
    "confirmed_turn": "Wait for the turn (demo)",
    "trend_days": "Trend days only (demo)",
    "deep_sweep_limit": "Deep sweep, limit entry (demo)",
}


def strategy_label(name: str) -> str:
    return STRATEGY_LABELS.get(name, name.replace("_", " ").title())


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def resolve_profiles_dir(config_dir: Path) -> Path:
    """Locate profiles/ whether config_dir is project_root (Android/Desktop) or config/."""
    direct = config_dir / "profiles"
    if direct.is_dir():
        return direct
    nested = config_dir / "config" / "profiles"
    if nested.is_dir():
        return nested
    return direct


def discover_strategies(config_dir: Path) -> list[str]:
    """Return ``standard`` plus every valid ``.yaml`` strategy profile in ``config/profiles``."""
    profiles_dir = resolve_profiles_dir(config_dir)
    found: list[str] = []
    if profiles_dir.is_dir():
        for p in sorted(profiles_dir.glob("*.yaml")):
            found.append(p.stem)
    return [STANDARD_STRATEGY, *found]


def _settings_to_dict(base_settings: Settings) -> dict[str, Any]:
    if hasattr(base_settings, "model_dump"):
        try:
            return base_settings.model_dump(mode="json")
        except TypeError:
            return base_settings.model_dump()

    def _plain(x: Any) -> Any:
        if isinstance(x, Enum):
            return x.value
        if dataclasses.is_dataclass(x):
            return {f.name: _plain(getattr(x, f.name)) for f in dataclasses.fields(x)}
        if isinstance(x, dict):
            return {k: _plain(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [_plain(v) for v in x]
        return x

    return _plain(base_settings)


def build_profile_settings(
    base_settings: Settings,
    config_dir: Path,
    strategy_name: str,
    *,
    force_paper: bool = True,
) -> Settings:
    """Layer a strategy profile over base settings cleanly using config validation."""
    raw = _settings_to_dict(base_settings)
    if strategy_name != STANDARD_STRATEGY:
        profile_file = resolve_profiles_dir(config_dir) / f"{strategy_name}.yaml"
        if not profile_file.is_file():
            log.warning("strategy profile %s not found at %s", strategy_name, profile_file)
        if profile_file.is_file():
            overlay = yaml.safe_load(profile_file.read_text(encoding="utf-8")) or {}
            if isinstance(overlay, dict):
                raw = _deep_merge(raw, overlay)
    raw.setdefault("runtime", {})["strategy"] = strategy_name
    if force_paper:
        raw.setdefault("app", {})["mode"] = Mode.PAPER.value
    if "scoring" in raw and isinstance(raw["scoring"], dict):
        raw["scoring"]["decision_log_path"] = None
    return Settings.model_validate(raw)


def _compute_max_drawdown_pct(curve: list[float]) -> float:
    peak = -math.inf
    worst = 0.0
    for v in curve:
        if v > peak:
            peak = v
        if peak > 0:
            dd = (peak - v) / peak
            if dd > worst:
                worst = dd
    return worst * 100.0


def compute_strategy_stats(
    strategy: str,
    trades: list[ManagedTrade],
    start_equity: float,
    current_equity: float,
    unrealized_pnl: float,
    *,
    enabled: bool,
    is_primary: bool,
    live_eligible: bool = False,
    signals_accepted: int = 0,
    signals_rejected: int = 0,
) -> dict[str, Any]:
    """Compute standardized per-strategy statistics for leaderboard comparison."""
    closed = [t for t in trades if t.state is TradeState.CLOSED]
    open_trades = [t for t in trades if t.active]
    closed.sort(key=lambda t: t.closed_ts or t.created_ts)

    pnls: list[float] = []
    rs: list[float] = []
    fees_total = 0.0
    eq = start_equity
    curve = [start_equity]

    for t in closed:
        net = float(t.net_pnl)
        pnls.append(net)
        fees_total += float(t.fees)
        eq += net
        curve.append(eq)
        planned_risk = (
            float(t.filled_qty * t.risk_per_unit)
            if t.filled_qty > ZERO and t.risk_per_unit > ZERO
            else 0.0
        )
        if planned_risk > 0:
            rs.append(net / planned_risk)

    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf: float | None = (gross_win / gross_loss) if gross_loss > 0 else (None if not wins else 99.0)
    win_rate = (len(wins) / len(pnls) * 100.0) if pnls else 0.0
    win_rs = [r for r in rs if r > 0]
    loss_rs = [r for r in rs if r <= 0]
    expectancy_r = (sum(rs) / len(rs)) if rs else 0.0
    avg_win_r = (sum(win_rs) / len(win_rs)) if win_rs else 0.0
    avg_loss_r = (sum(loss_rs) / len(loss_rs)) if loss_rs else 0.0
    net_realized = sum(pnls)
    total_pnl = net_realized + unrealized_pnl
    ret_pct = (total_pnl / start_equity * 100.0) if start_equity > 0 else 0.0
    max_dd = _compute_max_drawdown_pct(curve + [current_equity])

    return {
        "strategy": strategy,
        "label": strategy_label(strategy),
        "enabled": enabled,
        "is_primary": is_primary,
        "live_eligible": live_eligible,
        "start_equity": round(start_equity, 2),
        "equity": round(current_equity, 2),
        "net_pnl": round(net_realized, 2),
        "unrealized_pnl": round(unrealized_pnl, 2),
        "total_pnl": round(total_pnl, 2),
        "return_pct": round(ret_pct, 2),
        "trades": len(closed),
        "open_trades": len(open_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(win_rate, 1),
        "profit_factor": None if pf is None else round(pf, 2),
        "expectancy_r": round(expectancy_r, 3),
        "avg_win_r": round(avg_win_r, 2),
        "avg_loss_r": round(avg_loss_r, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "fees_paid": round(fees_total, 2),
        "signals_accepted": signals_accepted,
        "signals_rejected": signals_rejected,
        "recent_trades": [
            {
                "trade_id": t.trade_id,
                "symbol": t.symbol,
                "strategy": strategy,
                "state": t.state.value,
                "entry": str(t.avg_entry or t.entry_ref),
                "stop": str(t.stop_price),
                "net_pnl": round(float(t.net_pnl), 2),
                "exit_reason": t.exit_reason,
                "closed_ts": t.closed_ts.isoformat() if t.closed_ts else None,
            }
            for t in (open_trades + closed[-10:])
        ],
    }


@dataclass
class StrategyRunner:
    name: str
    settings: Settings
    paper: PaperBroker
    store: StateStore
    engine: ExecutionEngine
    start_equity: float
    enabled: bool = True
    signals_accepted: int = 0
    signals_rejected: int = 0
    last_prices: dict[str, Decimal] = field(default_factory=dict)


class StrategyArena:
    """Runs multiple strategy profiles in parallel shadow engines with live routing support."""

    def __init__(
        self,
        base_settings: Settings,
        data_dir: Path,
        config_dir: Path,
        instruments: dict[str, Instrument],
        calendar: SessionCalendar,
        news: list[NewsEvent] | None = None,
        clock: Callable[[], datetime] | None = None,
        strategies: list[str] | None = None,
    ) -> None:
        self.base_settings = base_settings
        self.data_dir = data_dir
        self.config_dir = config_dir
        self.instruments = instruments
        self.calendar = calendar
        self.news = news or []
        self._clock = clock or (lambda: datetime.now(UTC))
        self.primary_strategy = base_settings.runtime.strategy
        self.multi_strategy_live: bool = bool(
            getattr(base_settings.runtime, "multi_strategy_live", True)
        )
        self.fast_start_from_cache: bool = bool(
            getattr(base_settings.runtime, "fast_start_from_cache", False)
        )
        self.start_equity = float(
            getattr(
                base_settings.runtime,
                "arena_starting_balance",
                base_settings.account.paper_starting_balance,
            )
        )
        discovered = discover_strategies(config_dir)
        configured = (
            list(strategies)
            if strategies is not None
            else list(getattr(base_settings.runtime, "arena_strategies", None) or [])
        )
        if strategies is not None:
            self.strategy_names = list(dict.fromkeys(configured))
            self._configured_active: set[str] | None = set(self.strategy_names)
        else:
            # Show every bundled strategy in the UI; activate the ones checked in Settings.
            all_names = list(dict.fromkeys([*discovered, *configured, self.primary_strategy]))
            self.strategy_names = all_names
            self._configured_active = set(configured) if configured else None

        self.runners: dict[str, StrategyRunner] = {}
        self._arena_dir = self.data_dir / "arena"
        # Set by the runtime: the account is paper, demo or testnet (no real money), so every
        # enabled strategy may route there (see Runtime._may_route).
        self.practice_account = True

    async def start(self) -> None:
        self._arena_dir.mkdir(parents=True, exist_ok=True)
        for name in self.strategy_names:
            await self._init_runner(name)

    async def _init_runner(self, name: str, *, force_enabled: bool | None = None) -> None:
        try:
            s = build_profile_settings(self.base_settings, self.config_dir, name, force_paper=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("arena: skipping invalid strategy %s: %s", name, exc)
            return
        store = StateStore(self._arena_dir / f"{name}.sqlite")
        if force_enabled is not None:
            enabled = force_enabled
            store.put("arena_enabled", enabled)
        elif self._configured_active is not None:
            enabled = name in self._configured_active
            store.put("arena_enabled", enabled)
        else:
            saved_enabled = store.get("arena_enabled")
            enabled = True if saved_enabled is None else bool(saved_enabled)
        paper = PaperBroker(
            self.instruments,
            s.execution.paper,
            Decimal(str(self.start_equity)),
        )
        engine = ExecutionEngine(
            s,
            paper,
            store,
            self.instruments,
            self.calendar,
            self.news,
            clock=self._clock,
            on_event=None,
        )
        await engine.start()
        self.runners[name] = StrategyRunner(
            name=name,
            settings=s,
            paper=paper,
            store=store,
            engine=engine,
            start_equity=self.start_equity,
            enabled=enabled,
        )
        log.info("arena: registered strategy %s (enabled=%s)", name, enabled)

    def close(self) -> None:
        for r in self.runners.values():
            try:
                r.store.close()
            except Exception:  # noqa: BLE001
                pass

    def active_names(self) -> list[str]:
        return [name for name, r in self.runners.items() if r.enabled]

    def set_enabled(self, name: str, enabled: bool) -> bool:
        runner = self.runners.get(name)
        if runner is None:
            return False
        runner.enabled = enabled
        runner.store.put("arena_enabled", enabled)
        return True

    def set_all_enabled(self, enabled: bool, *, keep_primary: bool = False) -> list[str]:
        for name, runner in self.runners.items():
            val = True if (keep_primary and name == self.primary_strategy) else bool(enabled)
            runner.enabled = val
            runner.store.put("arena_enabled", val)
        return self.active_names()

    async def reset_strategy(self, name: str) -> bool:
        runner = self.runners.get(name)
        if runner is None:
            return False
        was_enabled = runner.enabled
        runner.store.close()
        db_file = self._arena_dir / f"{name}.sqlite"
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{db_file}{suffix}")
            if p.exists():
                p.unlink()
        await self._init_runner(name, force_enabled=was_enabled)
        return True

    async def on_trade(self, trade: Trade) -> None:
        sym = trade.instrument_key.split(":", 1)[1]
        for r in self.runners.values():
            r.last_prices[sym] = trade.price
            if r.enabled or r.engine.trades:
                await r.paper.on_trade(trade)

    async def on_scan(
        self,
        sym: str,
        result: ScanResult,
        live_since: datetime | None = None,
    ) -> dict[str, TradeSignal]:
        signals: dict[str, TradeSignal] = {}
        now = self._clock()
        for name, r in self.runners.items():
            if not r.enabled:
                continue
            sig = score_setup(result, r.settings)
            signals[name] = sig
            if not sig.accepted:
                r.signals_rejected += 1
                continue
            r.signals_accepted += 1
            if any(t.symbol == sym for t in r.engine.trades.values()):
                continue
            fast_start = self.fast_start_from_cache or bool(
                getattr(r.settings.runtime, "fast_start_from_cache", False)
            )
            if not fast_start and r.settings.runtime.min_live_minutes > 0:
                live_for = (now - live_since) if live_since else timedelta(0)
                if live_for < timedelta(minutes=r.settings.runtime.min_live_minutes):
                    continue
            await r.engine.submit(sig, strategy=name, strategy_settings=r.settings)
        return signals

    async def on_tick(self) -> None:
        for r in self.runners.values():
            if r.enabled or r.engine.trades:
                try:
                    await r.engine.on_tick()
                except Exception as exc:  # noqa: BLE001
                    log.debug("arena tick failed for %s: %s", r.name, exc)

    def _unrealized_for(self, r: StrategyRunner) -> float:
        total = ZERO
        for t in r.engine.trades.values():
            if t.open_qty > ZERO and t.avg_entry is not None:
                px = r.last_prices.get(t.symbol)
                if px is not None:
                    total += t.open_qty * (px - t.avg_entry)
        return float(total)

    def leaderboard(self, days: int = 90) -> dict[str, Any]:
        since = self._clock() - timedelta(days=days)
        rows: list[dict[str, Any]] = []
        for name, r in self.runners.items():
            trades = r.store.trades_since(since)
            upnl = self._unrealized_for(r)
            realized_sum = sum(
                (float(t.net_pnl) for t in trades if t.state is TradeState.CLOSED), 0.0
            )
            eq = r.start_equity + realized_sum + upnl
            live_ok = (
                r.enabled
                # untested profiles reach demo/testnet accounts, never real money
                and (r.settings.runtime.live_eligible or self.practice_account)
                and (self.multi_strategy_live or name == self.primary_strategy)
            )
            rows.append(
                compute_strategy_stats(
                    name,
                    trades,
                    r.start_equity,
                    eq,
                    upnl,
                    enabled=r.enabled,
                    is_primary=(name == self.primary_strategy),
                    live_eligible=live_ok,
                    signals_accepted=r.signals_accepted,
                    signals_rejected=r.signals_rejected,
                )
            )
        rows.sort(
            key=lambda x: (
                x["enabled"],
                x["trades"] > 0,
                x["expectancy_r"],
                x["total_pnl"],
                x["win_rate_pct"],
            ),
            reverse=True,
        )
        best = next(
            (r["strategy"] for r in rows if r["trades"] > 0 and r["total_pnl"] > 0), None
        )
        return {
            "primary_strategy": self.primary_strategy,
            "multi_strategy_live": self.multi_strategy_live,
            "fast_start_from_cache": self.fast_start_from_cache,
            "active_count": len(self.active_names()),
            "total_count": len(self.runners),
            "recommended_best": best,
            "strategies": rows,
        }
