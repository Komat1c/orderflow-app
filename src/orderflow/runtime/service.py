"""The always-on runtime: feed -> modules 1-8 -> execution (module 9), plus approvals,
alerts and the local API the app talks to.

Scans run once per closed footprint bar (default 5m) per symbol. An accepted signal is
either submitted straight away or, with ``runtime.require_approval``, parked for the app
(Telegram says so) until approved, rejected or expired. Approval re-checks that price has
not run away from the signal.

Safety rails on top of module 9:
* no new trades until ``runtime.min_live_minutes`` of real order flow exists (warm-up
  candles never count as order flow);
* a symbol with an active trade or a pending approval is not re-signalled;
* repeated identical refusals are reported once per 30 minutes, not every scan.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from orderflow.core.config import Feed as FeedKind
from orderflow.core.config import Mode, Settings, parse_interval
from orderflow.core.models import BookUpdate, Instrument, Trade, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.binance_broker import BinanceFuturesBroker
from orderflow.execution.broker import Broker
from orderflow.execution.bybit_broker import BybitBroker
from orderflow.execution.engine import ExecutionEngine
from orderflow.execution.models import BrokerPosition, ClosedPosition, ManagedTrade
from orderflow.execution.paper import PaperBroker
from orderflow.execution.risk import load_news_calendar
from orderflow.execution.store import StateStore
from orderflow.modules.absorption import IcebergDetector
from orderflow.modules.gex import GexResult, compute_gex
from orderflow.modules.scoring import TradeSignal, log_decision, score_setup
from orderflow.pipeline.replay import HistoryBuilder, ScanResult, scan_and_analyze
from orderflow.runtime.arena import StrategyArena, restore_paper, save_paper
from orderflow.runtime.feeds import BinanceFeed, BybitFeed, Feed, SyntheticFeed
from orderflow.runtime.github_backtest import GitHubBacktests, GitHubUploads
from orderflow.runtime.notifier import TelegramNotifier
from orderflow.runtime.recorder import Recorder
from orderflow.runtime.screener import ScreenResult, screen

log = logging.getLogger("orderflow.runtime")
REFUSAL_REPEAT = timedelta(minutes=30)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass
class Approval:
    approval_id: str
    symbol: str
    signal: TradeSignal
    created: datetime
    expires: datetime
    atr: Decimal | None = None
    strategy: str = "standard"
    strategy_settings: Settings | None = None


@dataclass
class SymbolView:
    symbol: str
    last_price: Decimal | None = None
    last_trade_ts: datetime | None = None
    live_since: datetime | None = None
    last_scan_ts: datetime | None = None
    result: ScanResult | None = None
    signal: TradeSignal | None = None
    note: str = "warming up"
    last_refusal: tuple[tuple[str, ...], datetime] | None = None
    next_scan: datetime | None = None
    strategy_signals: dict[str, dict[str, Any]] = field(default_factory=dict)
    # What happened to the last accepted signal on the account: (traded?, text, when)
    trade_status: tuple[bool, str, datetime] | None = None

    def set_status(self, traded: bool, text: str, now: datetime) -> None:
        self.trade_status = (traded, text, now)


def is_bot_close(rec: ClosedPosition, bot: Sequence[ManagedTrade], window: timedelta) -> bool:
    """The exchange's own attribution when it has one; otherwise (order no longer
    retrievable) a bot trade on the same symbol that closed within ``window``."""
    if rec.ours is not None:
        return rec.ours
    return any(
        t.symbol == rec.symbol and t.closed_ts is not None
        and abs(t.closed_ts - rec.closed_ts) <= window
        for t in bot
    )  # fmt: skip


@dataclass
class RuntimeEvent:
    ts: datetime
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


class Runtime:
    def __init__(
        self,
        settings: Settings,
        data_dir: Path,
        config_dir: Path,
        offline_instruments: dict[str, Instrument],
        feed: Feed | None = None,
        broker: Broker | None = None,
        base_settings: Settings | None = None,
    ) -> None:
        self.s = settings
        self.data_dir = data_dir
        # settings without the lead strategy's profile: the base every strategy is built on
        self.base_s = base_settings or settings
        self.config_dir = config_dir
        self.cal = SessionCalendar.from_settings(settings.session)
        self.venue = settings.runtime.venue
        self.feed: Feed = feed or self._make_feed(offline_instruments)
        self.universe = ScreenResult()
        self._wanted_at: dict[str, datetime] = {}  # last time each deep symbol was wanted
        self._changing = asyncio.Lock()
        self._broker = broker
        self.events: deque[RuntimeEvent] = deque(maxlen=settings.runtime.events_kept)
        self.notifier = TelegramNotifier(settings.alerts)
        self.views: dict[str, SymbolView] = {}
        self.builders: dict[str, HistoryBuilder] = {}
        self.icebergs: dict[str, IcebergDetector] = {}
        self.approvals: dict[str, Approval] = {}
        self.gex: dict[str, GexResult] = {}
        self.gex_provider: dict[str, str] = {}
        self.instruments: dict[str, Instrument] = {}
        self.engine: ExecutionEngine | None = None
        self.arena: StrategyArena | None = None
        self.candle_cache_path: Path | None = None
        self.multi_strategy_live_override: bool | None = None
        self.github: GitHubBacktests | None = None  # created on first use (api.gh_client)
        self.overrides_path: Path | None = None  # the app's choices file (for diagnostics)
        # Recording for future backtests: real market data only, never the synthetic feed.
        self.recorder: Recorder | None = (
            Recorder(data_dir, settings.recording)
            if settings.recording.enabled and settings.runtime.feed is not FeedKind.SYNTHETIC
            else None
        )
        self.fast_start_override: bool | None = None
        self.paper: PaperBroker | None = None
        self._paper_saved = -1
        self.started: datetime | None = None
        self.phase = "starting"
        self.equity: Decimal | None = None  # refreshed by the tick loop
        # every position on the account (the bot's and any others), refreshed with equity
        self.positions: dict[str, BrokerPosition] = {}
        self.positions_ts: datetime | None = None
        # positions closed outside the bot (None = this exchange can't report them)
        self.external_closed: list[ClosedPosition] | None = []
        self.external_closed_ts: datetime | None = None
        self._step = parse_interval(settings.footprint.interval)
        self._warmup_sessions = max(
            settings.scanner.atr_period_sessions, max(settings.scanner.lookback_sessions) + 1
        )

    # ------------------------------------------------------------------ helpers

    def _make_feed(self, offline: dict[str, Instrument]) -> Feed:
        if self.s.runtime.feed is FeedKind.SYNTHETIC:
            return SyntheticFeed(self.s, offline)
        if self.venue is Venue.BYBIT_LINEAR:
            return BybitFeed(self.s, offline)
        return BinanceFeed(self.s, offline)

    @property
    def pinned(self) -> list[str]:
        return self.s.symbols_for(self.venue)

    def gex_currency(self, sym: str) -> str | None:
        cur = self.s.gex.symbols.get(sym)
        if cur:
            return cur
        if sym == "SOLUSDT" and self.venue is Venue.BYBIT_LINEAR and getattr(self.s.gex, "include_sol_on_bybit", True):
            return "SOL"
        return None

    def _register(self, sym: str, inst: Instrument) -> None:
        self.instruments[sym] = inst  # same dict as the engine and paper broker use
        self.builders[sym] = HistoryBuilder(inst, self.s, self.cal)
        self.icebergs[sym] = IcebergDetector(inst.key, self.s.iceberg)
        self.views[sym] = SymbolView(sym)

    def now(self) -> datetime:
        return self.feed.clock()

    def emit(self, kind: str, data: dict[str, Any]) -> None:
        self.events.append(RuntimeEvent(self.now(), kind, data))
        self.notifier.notify(kind, data)

    def data_path(self, rel: str | None) -> str | None:
        if rel is None:
            return None
        p = Path(rel)
        if p.is_absolute():
            return str(p)
        if len(p.parts) > 1 and p.parts[0] == self.data_dir.name:
            return str(self.data_dir.joinpath(*p.parts[1:]))
        return str(self.data_dir / p)

    # ------------------------------------------------------------------ start-up

    async def start(self) -> None:
        cache_rel = getattr(self.s.runtime, 'candle_cache_path', '')
        if cache_rel:
            cp = self.data_path(cache_rel)
            if cp:
                self.candle_cache_path = Path(cp)
                self.feed.candle_cache_path = self.candle_cache_path
        self.instruments = await self.feed.load_instruments()
        store_path = self.data_path(self.s.execution.store_path) or ":memory:"
        store = StateStore(store_path)
        all_inst = self.feed_instruments()
        for t in store.active_trades():
            if t.symbol not in self.instruments and t.symbol in all_inst:
                self.instruments[t.symbol] = all_inst[t.symbol]
                if hasattr(self.feed, "extra_symbols"):
                    self.feed.extra_symbols.add(t.symbol)
        can_screen = self.s.screener.enabled and self.feed.dynamic and bool(all_inst)
        if not self.instruments and not can_screen:
            store.close()
            raise RuntimeError("no instruments available")
        for sym, inst in list(self.instruments.items()):
            self._register(sym, inst)
        broker = self._broker or await self._make_broker()
        if self.paper is not None and broker is self.paper:
            # a paper account survives restarts (positions, resting orders, balance)
            restore_paper(self.paper, store, float(self.s.account.paper_starting_balance))
            self._paper_saved = self.paper.changes
        news_cfg = self.s.news
        news = load_news_calendar(news_cfg, self.config_dir) if news_cfg.calendar_path else []
        self.engine = ExecutionEngine(
            self.s,
            broker,
            store,
            self.instruments,
            self.cal,
            news,
            clock=self.now,
            on_event=self.emit,
        )
        report = await self.engine.start()
        if getattr(self.s.runtime, 'arena_enabled', False):
            self.arena = StrategyArena(
                self.base_s, self.data_dir, self.config_dir, self.instruments,
                self.cal, news, clock=self.now,
            )
            self.arena.practice_account = (
                self.s.app.mode is not Mode.LIVE or self.practice_account()
            )
            await self.arena.start()
        self.started = self.now()
        self.emit("runtime_started", {
            "mode": self.s.app.mode.value, "feed": self.s.runtime.feed.value,
            "symbols": sorted(self.instruments), "reconcile": report["actions"],
        })  # fmt: skip

    async def _make_broker(self) -> Broker:
        if self.s.app.mode is Mode.LIVE:
            live: BinanceFuturesBroker | BybitBroker
            if self.venue is Venue.BYBIT_LINEAR:
                live = BybitBroker(self.s)
            else:
                live = BinanceFuturesBroker(self.s)
            await live.check_account()
            return live
        self.paper = PaperBroker(
            self.instruments,
            self.s.execution.paper,
            Decimal(str(self.s.account.paper_starting_balance)),
        )
        return self.paper

    def _warmed_up(self) -> None:
        self.phase = "running"
        log.info("warm-up complete; live")

    # ------------------------------------------------------------------ market data

    async def on_trade(self, trade: Trade, live: bool) -> None:
        sym = trade.instrument_key.split(":", 1)[1]
        hb = self.builders.get(sym)
        if hb is None:
            return
        hb.on_trade(trade, footprint=live)
        view = self.views[sym]
        view.last_price, view.last_trade_ts = trade.price, trade.ts
        if not live:
            return
        if view.live_since is None:
            view.live_since = trade.ts
        self.icebergs[sym].on_trade(trade)
        if self.paper is not None:
            await self.paper.on_trade(trade)
        if self.arena is not None:
            await self.arena.on_trade(trade)
        if view.next_scan is None:
            view.next_scan = trade.ts - (trade.ts - _EPOCH) % self._step + self._step
        elif trade.ts >= view.next_scan:
            view.next_scan = trade.ts - (trade.ts - _EPOCH) % self._step + self._step
            await self.scan(sym)

    async def on_book(self, update: BookUpdate) -> None:
        sym = update.instrument_key.split(":", 1)[1]
        book = self.feed.books.get(sym)
        if book is not None and sym in self.icebergs:
            for ev in self.icebergs[sym].on_book(book, update.ts):
                log.info("iceberg %s @ %s (%s refreshes)", sym, ev.price, ev.refreshes)
                if self.recorder is not None:
                    self.recorder.iceberg(sym, self.venue.value, ev)

    # ------------------------------------------------------------------ scanning

    async def scan(self, sym: str) -> None:
        hb, view = self.builders[sym], self.views[sym]
        view.last_scan_ts = self.now()
        if len(hb.session_bars) < self._warmup_sessions:
            view.note = f"history: {len(hb.session_bars)}/{self._warmup_sessions} sessions"
            return
        icebergs = list(self.icebergs[sym].events) if self.feed.has_l2 else None
        currency = self.gex_currency(sym)
        result = scan_and_analyze(
            hb.snapshot(closed_bars_only=True),
            self.s,
            self.cal,
            icebergs,
            self.gex.get(currency) if currency else None,
        )
        view.result = result
        if result is None:
            view.signal, view.note = None, "not at a 3D/7D low"
            return
        arena_sigs: dict[str, TradeSignal] = {}
        if self.arena is not None:
            arena_sigs = await self.arena.on_scan(sym, result, view.live_since)
            view.strategy_signals = {
                name: {
                    "decision": sig.decision.value,
                    "score": round(sig.score, 2),
                    "rr": round(sig.rr, 2) if sig.rr is not None else None,
                    "accepted": sig.accepted,
                }
                for name, sig in arena_sigs.items()
            }
        signal = arena_sigs.get(self.s.runtime.strategy) or score_setup(result, self.s)
        view.signal = signal
        view.note = signal.decision.value
        log_decision(signal, self.data_path(self.s.scoring.decision_log_path))
        multi_live = (
            self.multi_strategy_live_override
            if self.multi_strategy_live_override is not None
            else bool(getattr(self.s.runtime, 'multi_strategy_live', True))
        )
        if multi_live and self.arena is not None and arena_sigs:
            accepted = [
                (name, sig, self.arena.runners[name].settings)
                for name, sig in arena_sigs.items()
                if sig.accepted
                and name in self.arena.runners
                and self._may_route(self.arena.runners[name].settings)
            ]
            go = [n for n, sig in arena_sigs.items() if sig.accepted]
            if go and not accepted:
                view.set_status(False, (
                    f"accepted by {', '.join(go)}, but untested strategies may not trade a "
                    "real-money account (they trade on demo, testnet and paper)"
                ), self.now())  # fmt: skip
            if accepted:
                accepted.sort(
                    key=lambda x: (x[0] == self.s.runtime.strategy, x[1].score),
                    reverse=True,
                )
                win_name, win_sig, win_settings = accepted[0]
                view.note = f'accept ({win_name})'
                await self._on_accepted(
                    sym, win_sig, strategy=win_name, strategy_settings=win_settings
                )
        elif signal.accepted and self._may_route(self.s):
            await self._on_accepted(
                sym, signal, strategy=self.s.runtime.strategy, strategy_settings=self.s
            )
        elif any(sig.accepted for sig in arena_sigs.values()):
            view.set_status(False, (
                "only the lead strategy trades your account while multi-strategy live is off; "
                "the GO strategies trade in their own paper accounts (Strategies tab)"
            ), self.now())  # fmt: skip

    def practice_account(self) -> bool:
        """Live mode on an exchange's demo or testnet account (fake money)."""
        ex = self.s.execution
        if self.venue is Venue.BYBIT_LINEAR:
            return ex.bybit.use_testnet or ex.bybit.use_demo_trading
        return ex.binance.use_testnet

    def _may_route(self, strategy_settings: Settings) -> bool:
        """Untested strategies (``runtime.live_eligible: false``) may trade paper, demo and
        testnet accounts, never real money; there they keep only their paper shadow."""
        if self.s.app.mode is not Mode.LIVE or strategy_settings.runtime.live_eligible:
            return True
        return self.practice_account()

    async def _on_accepted(
        self,
        sym: str,
        signal: TradeSignal,
        *,
        strategy: str | None = None,
        strategy_settings: Settings | None = None,
    ) -> None:
        assert self.engine is not None
        view = self.views[sym]
        if any(t.symbol == sym for t in self.engine.trades.values()):
            view.set_status(False, f"already in a trade on {sym} (one trade per symbol)", self.now())
            return
        if any(a.symbol == sym for a in self.approvals.values()):
            view.set_status(False, "waiting for your approval (Control tab)", self.now())
            return
        live_for = (self.now() - view.live_since) if view.live_since else timedelta(0)
        fast_start = (
            self.fast_start_override
            if self.fast_start_override is not None
            else bool(getattr(self.s.runtime, 'fast_start_from_cache', False))
        )
        if not fast_start and live_for < timedelta(minutes=self.s.runtime.min_live_minutes):
            minutes = int(live_for.total_seconds() // 60)
            need = self.s.runtime.min_live_minutes
            self._refused(sym, [f"order-flow warm-up: {minutes}/{need} min of live data"])
            return
        if self.s.runtime.require_approval:
            now = self.now()
            sig_atr = view.result.candidate.atr if view.result is not None else None
            a = Approval(
                uuid.uuid4().hex[:8],
                sym,
                signal,
                now,
                now + timedelta(seconds=self.s.runtime.approval_timeout_s),
                atr=sig_atr,
                strategy=strategy or self.s.runtime.strategy,
                strategy_settings=strategy_settings,
            )
            self.approvals[a.approval_id] = a
            view.set_status(False, "waiting for your approval (Control tab)", now)
            self.emit("approval_needed", {
                "approval_id": a.approval_id, "symbol": sym, "score": round(signal.score, 2),
                "rr": round(signal.rr or 0, 2), "expires_s": int(self.s.runtime.approval_timeout_s),
            })  # fmt: skip
            return
        trade, reasons = await self.engine.submit(
            signal, strategy=strategy or self.s.runtime.strategy, strategy_settings=strategy_settings
        )
        if reasons:
            self._refused(sym, reasons)
        elif trade is not None:
            name = strategy or self.s.runtime.strategy
            view.set_status(True, f"order placed ({name})", self.now())

    def _refused(self, sym: str, reasons: list[str]) -> None:
        view = self.views[sym]
        key = tuple(reasons)
        now = self.now()
        view.set_status(False, "; ".join(reasons), now)  # always shown on the scanner
        if (
            view.last_refusal
            and view.last_refusal[0] == key
            and now - view.last_refusal[1] < REFUSAL_REPEAT
        ):
            return
        view.last_refusal = (key, now)
        self.emit("trade_refused", {"symbol": sym, "reasons": reasons})

    # ------------------------------------------------------------------ approvals

    async def approve(self, approval_id: str) -> tuple[bool, str]:
        assert self.engine is not None
        a = self.approvals.pop(approval_id, None)
        if a is None:
            return False, "unknown or already handled approval"
        if self.now() > a.expires:
            return False, "approval expired"
        view = self.views[a.symbol]
        price = view.last_price
        atr = (
            a.atr
            if a.atr is not None
            else (view.result.candidate.atr if view.result is not None else None)
        )
        if price is not None and atr is not None:
            drift = abs(price - a.signal.entry)
            if drift > atr * Decimal(str(self.s.runtime.max_entry_drift_atr)):
                return (
                    False,
                    f"price moved {drift:.2f} since the signal (> {self.s.runtime.max_entry_drift_atr} ATR)",
                )
        trade, reasons = await self.engine.submit(
            a.signal, strategy=a.strategy, strategy_settings=a.strategy_settings
        )
        if trade is None:
            return False, "; ".join(reasons)
        return True, f"submitted {trade.trade_id}"

    def reject(self, approval_id: str) -> bool:
        return self.approvals.pop(approval_id, None) is not None

    def _expire_approvals(self) -> None:
        now = self.now()
        for k, a in list(self.approvals.items()):
            if now > a.expires:
                del self.approvals[k]
                self.events.append(RuntimeEvent(now, "approval_expired", {"symbol": a.symbol}))

    # ------------------------------------------------------------------ loops

    async def _tick_loop(self) -> None:
        assert self.engine is not None
        equity_interval = (
            0.0 if self.paper is not None else min(self.s.execution.reconcile_interval_s, 15.0)
        )
        last_equity: datetime | None = None
        while True:
            await asyncio.sleep(self.s.runtime.tick_interval_s)
            if self.phase == "running":
                try:
                    await self.engine.on_tick()
                    if self.arena is not None:
                        await self.arena.on_tick()
                    if self.paper is not None and self.paper.changes != self._paper_saved:
                        save_paper(self.paper, self.engine.store)
                        self._paper_saved = self.paper.changes
                except Exception as exc:  # noqa: BLE001 - never crash TaskGroup on transient error
                    log.warning("on_tick failed: %s", exc)
            now = self.now()
            if (
                last_equity is None
                or equity_interval <= 0
                or (now - last_equity).total_seconds() >= equity_interval
            ):
                try:
                    self.equity = await self.engine.broker.equity()
                    last_equity = now
                except Exception as exc:  # noqa: BLE001 - display only
                    log.debug("equity refresh failed: %s", exc)
                try:
                    self.positions = await self.engine.broker.positions()
                    self.positions_ts = now
                except Exception as exc:  # noqa: BLE001 - display only
                    log.debug("positions refresh failed: %s", exc)
            self._expire_approvals()

    async def _reconcile_loop(self) -> None:
        assert self.engine is not None
        while True:
            await asyncio.sleep(self.s.execution.reconcile_interval_s)
            try:
                await self.engine.reconcile()
            except Exception as exc:  # noqa: BLE001 - keep running; next pass retries
                log.warning("reconcile failed: %s", exc)

    async def _recording_upload_loop(self) -> None:
        """Upload complete days of recordings to GitHub, hourly; also prunes old files."""
        assert self.recorder is not None
        cfg = self.s.recording
        while True:
            await asyncio.sleep(cfg.upload_interval_s)
            up = GitHubUploads(self.s.github)
            if cfg.upload and up.configured:
                await self.recorder.upload(up, datetime.now(UTC))
            else:
                self.recorder.prune(datetime.now(UTC))

    async def _account_history_loop(self) -> None:
        """Positions closed on the account by anything other than the bot."""
        assert self.engine is not None
        rt = self.s.runtime
        while True:
            now = self.now()
            try:
                recs = await self.engine.broker.closed_positions(
                    now - timedelta(days=rt.account_history_days), now,
                    self.s.execution.client_id_prefix,
                )  # fmt: skip
                if recs is None:
                    self.external_closed = None
                else:
                    bot = self.engine.store.trades_since(
                        now - timedelta(days=rt.account_history_days)
                    )
                    window = timedelta(seconds=rt.account_match_window_s)
                    self.external_closed = [r for r in recs if not is_bot_close(r, bot, window)]
                self.external_closed_ts = now
            except Exception as exc:  # noqa: BLE001 - display only; retried next pass
                log.warning("account history refresh failed: %s", exc)
            await asyncio.sleep(rt.account_history_refresh_s)

    async def _gex_loop(self) -> None:
        from orderflow.adapters.bybit_options import CompositeOptionsClient

        client = CompositeOptionsClient(self.s.gex, self.venue, self.s.data.http_timeout_s)
        while True:
            wanted = {c for s in self.builders if (c := self.gex_currency(s)) is not None}
            for cur in sorted(wanted):
                try:
                    quotes, spot, prov = await client.fetch_with_provider(cur)
                    self.gex[cur] = compute_gex(cur, quotes, spot, self.now(), self.s.gex)
                    self.gex_provider[cur] = prov
                    if self.recorder is not None:
                        self.recorder.gex(self.gex[cur], str(prov))
                except Exception as exc:  # noqa: BLE001 - optional context
                    log.warning("GEX %s failed: %s", cur, exc)
            await asyncio.sleep(self.s.gex.refresh_minutes * 60)

    async def _universe_loop(self) -> None:
        """Stage 1 screen of the whole market, then promote / retire deep-analysis symbols."""
        assert isinstance(self.feed, BybitFeed)
        while self.phase != "running":
            await asyncio.sleep(5)
        while True:
            try:
                async with self.feed.client() as client:
                    self.universe = await screen(
                        client, self.feed.screenable_instruments, self.s, self.cal, self.now()
                    )
                await self._apply_shortlist(self.universe.shortlist)
            except Exception as exc:  # noqa: BLE001 - screening is best effort
                log.warning("universe screen failed: %s", exc)
            await asyncio.sleep(self.s.screener.refresh_minutes * 60)

    async def _apply_shortlist(self, shortlist: list[str]) -> None:
        assert self.engine is not None
        now = self.now()
        keep = set(self.pinned) | set(shortlist)
        keep |= {t.symbol for t in self.engine.trades.values()}
        keep |= {a.symbol for a in self.approvals.values()}
        for sym in keep:
            self._wanted_at[sym] = now
        async with self._changing:
            all_inst = self.feed_instruments()
            ordered = list(dict.fromkeys([*shortlist, *self.pinned, *sorted(keep)]))
            new = [s for s in ordered if s not in self.builders and s in all_inst]
            added: list[str] = []
            for sym in new:
                self._register(sym, all_inst[sym])
                try:
                    await self.feed.add_symbols([sym])
                except Exception as exc:  # noqa: BLE001 - rollback failed symbol cleanly
                    log.warning("failed to promote %s: %s", sym, exc)
                    for d in (self.builders, self.icebergs, self.views, self._wanted_at):
                        d.pop(sym, None)
                    continue
                added.append(sym)
            if added:
                self.emit("universe_added", {"symbols": added})
            grace = timedelta(minutes=self.s.screener.drop_after_minutes)
            stale = [
                s
                for s in list(self.builders)
                if s not in keep and now - self._wanted_at.get(s, now) >= grace
            ]
            if stale:
                await self.feed.remove_symbols(stale)
                for sym in stale:
                    for d in (self.builders, self.icebergs, self.views, self._wanted_at):
                        d.pop(sym, None)
                self.emit("universe_removed", {"symbols": stale})

    def feed_instruments(self) -> dict[str, Instrument]:
        return getattr(self.feed, "all_instruments", self.instruments)

    async def _feed_loop(self) -> None:
        backoff = 5.0
        first_run = True
        while True:
            try:
                if not first_run:
                    self.phase = "starting"
                    for sym in list(self.builders):
                        inst = self.instruments.get(sym)
                        if inst is not None:
                            self.builders[sym] = HistoryBuilder(inst, self.s, self.cal)
                            self.icebergs[sym] = IcebergDetector(inst.key, self.s.iceberg)
                            view = self.views[sym]
                            view.live_since = None
                            view.next_scan = None
                            view.note = "reconnecting"
                first_run = False
                await self.feed.run(self.on_trade, self.on_book, self._warmed_up)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("feed failed")
                self.emit("feed_error", {"error": f"{type(exc).__name__}: {exc}"})
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300.0)

    async def run(self, serve_api: bool = True) -> None:
        try:
            await self.start()
            async with asyncio.TaskGroup() as tg:
                tg.create_task(self._feed_loop())
                tg.create_task(self._tick_loop())
                tg.create_task(self._reconcile_loop())
                tg.create_task(self._account_history_loop())
                if self.recorder is not None:
                    tg.create_task(self._recording_upload_loop())
                tg.create_task(self.notifier.run())
                if self.s.gex.enabled and isinstance(self.feed, BinanceFeed | BybitFeed):
                    tg.create_task(self._gex_loop())
                if self.s.screener.enabled and self.feed.dynamic:
                    tg.create_task(self._universe_loop())
                if self.s.app.mode is Mode.LIVE and self.engine is not None:
                    broker = self.engine.broker
                    if isinstance(broker, BinanceFuturesBroker | BybitBroker):
                        tg.create_task(broker.run_user_stream(self.engine.reconcile))
                if serve_api:
                    from orderflow.runtime.api import serve

                    tg.create_task(serve(self))
        finally:
            if self.engine is not None:
                if self.paper is not None:
                    save_paper(self.paper, self.engine.store)
                self.engine.store.close()
            if self.arena is not None:
                self.arena.close()
