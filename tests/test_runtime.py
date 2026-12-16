"""Runtime: kline warm-up, approvals, warm-up gate, refusal de-duplication, alerts, local API."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from orderflow.core.config import Feed, load_settings
from orderflow.core.models import Instrument, Side
from orderflow.runtime.__main__ import load_offline_instruments
from orderflow.runtime.api import Api, scanner_view
from orderflow.runtime.notifier import TelegramNotifier, format_event
from orderflow.runtime.service import Runtime
from orderflow.runtime.warmup import kline_to_trades

from .conftest import CONFIG_PATH
from .test_execution import signal

D = Decimal
ROOT = CONFIG_PATH.parents[1]


# --------------------------------------------------------------------------- warm-up


def test_kline_to_trades_preserves_ohlc_volume_and_delta(btc: Instrument) -> None:
    up = [
        1765792800000,
        "100.0",
        "103.0",
        "99.0",
        "102.0",
        "10",
        1765792859999,
        "0",
        5,
        "6",
        "0",
        "0",
    ]
    trades = kline_to_trades(up, btc)
    assert [t.price for t in trades] == [D("100.0"), D("99.0"), D("103.0"), D("102.0")]
    assert sum(t.size for t in trades) == D(10)
    assert sum(t.signed_size for t in trades) == D(2)  # 6 taker buys - 4 taker sells
    assert all(t.ts.second in (0, 15, 30, 45) for t in trades)
    down = [
        1765792800000,
        "100.0",
        "101.0",
        "97.0",
        "98.0",
        "4",
        1765792859999,
        "0",
        5,
        "0",
        "0",
        "0",
    ]
    down_trades = kline_to_trades(down, btc)
    assert [t.aggressor for t in down_trades] == [Side.SELL] * 4  # no buys; all 4 OHLC kept
    assert [t.price for t in down_trades] == [D("100.0"), D("101.0"), D("97.0"), D("98.0")]
    assert sum(t.size for t in down_trades) == D(4)


def test_offline_instruments_file() -> None:
    inst = load_offline_instruments(ROOT / "config" / "instruments.yaml")
    assert set(inst) >= {"BTCUSDT", "ETHUSDT"} and inst["BTCUSDT"].tick_size == D("0.1")


# --------------------------------------------------------------------------- runtime logic


async def make_runtime(tmp_path: Path, **runtime: Any) -> Runtime:
    s = load_settings(CONFIG_PATH)
    rt_cfg = s.runtime.model_copy(update={"feed": Feed.SYNTHETIC, **runtime})
    s = s.model_copy(update={
        "runtime": rt_cfg,
        "scoring": s.scoring.model_copy(update={"decision_log_path": None}),
        "news": s.news.model_copy(update={"calendar_path": None}),
    })  # fmt: skip
    rt = Runtime(s, tmp_path, ROOT, load_offline_instruments(ROOT / "config" / "instruments.yaml"))
    await rt.start()
    return rt


def mark_live(rt: Runtime, sym: str, minutes: int) -> None:
    rt.views[sym].live_since = rt.now() - timedelta(minutes=minutes)
    rt.views[sym].last_price = D("100000")


async def test_warmup_gate_and_refusal_dedup(tmp_path: Path) -> None:
    rt = await make_runtime(tmp_path)
    mark_live(rt, "BTCUSDT", 10)
    await rt._on_accepted("BTCUSDT", signal())
    await rt._on_accepted("BTCUSDT", signal())
    refused = [e for e in rt.events if e.kind == "trade_refused"]
    assert len(refused) == 1 and "order-flow warm-up: 10/60" in refused[0].data["reasons"][0]
    assert rt.engine is not None and not rt.engine.trades


async def test_direct_submission(tmp_path: Path) -> None:
    rt = await make_runtime(tmp_path, min_live_minutes=0)
    mark_live(rt, "BTCUSDT", 5)
    await rt._on_accepted("BTCUSDT", signal())
    assert rt.engine is not None and len(rt.engine.trades) == 1
    await rt._on_accepted("BTCUSDT", signal())  # already in a trade: silently skipped
    assert len(rt.engine.trades) == 1


async def test_approval_flow(tmp_path: Path) -> None:
    rt = await make_runtime(tmp_path, min_live_minutes=0, require_approval=True)
    mark_live(rt, "BTCUSDT", 5)
    await rt._on_accepted("BTCUSDT", signal())
    [a] = rt.approvals.values()
    assert any(e.kind == "approval_needed" for e in rt.events)
    await rt._on_accepted("BTCUSDT", signal())
    assert len(rt.approvals) == 1  # no duplicate while pending
    rt.views["BTCUSDT"].result = SimpleNamespace(candidate=SimpleNamespace(atr=D(2000)))  # type: ignore[assignment]
    rt.views["BTCUSDT"].last_price = D(100_500)  # 500 > 0.1 x 2000 = 200
    ok, msg = await rt.approve(a.approval_id)
    assert not ok and "price moved" in msg

    await rt._on_accepted("BTCUSDT", signal())
    [b] = rt.approvals.values()
    rt.views["BTCUSDT"].last_price = D(100_050)
    ok, msg = await rt.approve(b.approval_id)
    assert ok and msg.startswith("submitted") and rt.engine and len(rt.engine.trades) == 1
    assert (await rt.approve(b.approval_id))[0] is False  # already handled


async def test_approval_expiry_and_reject(tmp_path: Path) -> None:
    rt = await make_runtime(tmp_path, min_live_minutes=0, require_approval=True)
    mark_live(rt, "BTCUSDT", 5)
    await rt._on_accepted("BTCUSDT", signal())
    [a] = rt.approvals.values()
    assert rt.reject(a.approval_id) and not rt.approvals
    await rt._on_accepted("BTCUSDT", signal())
    [c] = rt.approvals.values()
    rt.approvals[c.approval_id] = replace(c, expires=rt.now() - timedelta(seconds=1))
    rt._expire_approvals()
    assert not rt.approvals and rt.events[-1].kind == "approval_expired"


# --------------------------------------------------------------------------- alerts


def test_format_events() -> None:
    assert "LONG submitted" in format_event(
        "trade_submitted",
        {
            "symbol": "BTCUSDT",
            "qty": "0.2",
            "entry": "1",
            "stop": "0.9",
            "targets": ["2"],
            "score": 0.8,
        },
    )
    assert "ENGAGED" in format_event("kill_switch", {"engaged": True, "reason": "x"})
    assert "Reconciled" in format_event("reconciled", {"actions": ["a"]})


async def test_telegram_notifier(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_settings(CONFIG_PATH).alerts.model_copy(update={"min_interval_s": 0.0})
    monkeypatch.delenv(cfg.telegram_token_env, raising=False)
    assert not TelegramNotifier(cfg).enabled
    monkeypatch.setenv(cfg.telegram_token_env, "T")
    monkeypatch.setenv(cfg.telegram_chat_id_env, "42")
    sent: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append({"path": req.url.path, **json.loads(req.content)})
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(base_url="https://tg", transport=httpx.MockTransport(handler))
    n = TelegramNotifier(cfg, client)
    n.notify("trade_closed", {"symbol": "BTCUSDT", "reason": "stop", "net_pnl": "-120"})
    n.notify("not_configured_event", {})
    task = asyncio.create_task(n.run())
    for _ in range(50):
        if sent:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    assert sent == [
        {"path": "/botT/sendMessage", "chat_id": "42", "text": "⏹ BTCUSDT closed (stop): net -120"}
    ]


# --------------------------------------------------------------------------- API


async def test_api_auth_routes_and_static(tmp_path: Path) -> None:
    rt = await make_runtime(tmp_path, min_live_minutes=0)
    mark_live(rt, "BTCUSDT", 5)
    api = Api(rt, "secret-token")
    server = await asyncio.start_server(api.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    auth = {"Authorization": "Bearer secret-token"}
    async with server, httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
        assert (await c.get("/api/health")).json()["ok"] is True
        assert (await c.get("/api/status")).status_code == 401
        assert (
            await c.get("/api/status", headers={"Authorization": "Bearer nope"})
        ).status_code == 401
        status = (await c.get("/api/status", headers=auth)).json()
        assert status["mode"] == "paper" and status["engine"]["kill_switch"] is False
        assert len((await c.get("/api/scanner", headers=auth)).json()) == 3
        assert (await c.get("/api/symbol/BTCUSDT", headers=auth)).json()["symbol"] == "BTCUSDT"
        assert (await c.get("/api/symbol/NOPE", headers=auth)).status_code == 404

        await rt._on_accepted("BTCUSDT", signal())
        assert rt.engine is not None
        [trade_id] = rt.engine.trades
        trades = (await c.get("/api/trades?days=3", headers=auth)).json()
        assert trades[0]["trade_id"] == trade_id
        assert (await c.post(f"/api/flatten/{trade_id}", headers=auth)).json() == {"ok": True}

        assert (await c.post("/api/kill", headers=auth, json={"reason": "test"})).json()[
            "kill_switch"
        ]
        assert rt.engine.kill_switch
        assert (await c.post("/api/kill", json={})).status_code == 401  # no token, no action
        await c.post("/api/kill/release", headers=auth)
        assert not rt.engine.kill_switch
        assert (await c.post("/api/approve/zzz", headers=auth)).status_code == 409

        page = await c.get("/")
        assert page.status_code == 200 and "Orderflow" in page.text
        assert (await c.get("/app.js")).headers["content-type"].endswith("javascript")
        assert (await c.get("/../config/settings.yaml")).status_code == 404
        assert (await c.get("/%2e%2e/%2e%2e/pyproject.toml")).status_code == 404
        events = (await c.get("/api/events", headers=auth)).json()
        assert {"kill_switch", "runtime_started"} <= {e["kind"] for e in events}


def test_is_bot_close_falls_back_to_bot_trade_times() -> None:
    from decimal import Decimal as D

    from orderflow.execution.models import ClosedPosition
    from orderflow.runtime.service import is_bot_close

    t = datetime(2026, 12, 1, 10, tzinfo=UTC)

    def rec(ours: bool | None, sym: str = "BTCUSDT", dt: int = 0) -> ClosedPosition:
        return ClosedPosition(sym, "long", D(1), D(1), D(1), D(0), t + timedelta(seconds=dt), ours)

    class T:  # the two fields the matcher reads
        def __init__(self, symbol: str, closed_ts: datetime | None) -> None:
            self.symbol, self.closed_ts = symbol, closed_ts

    bot = [T("BTCUSDT", t), T("ETHUSDT", None)]
    w = timedelta(seconds=120)
    assert is_bot_close(rec(True), [], w) and not is_bot_close(rec(False), bot, w)  # exchange says
    assert is_bot_close(rec(None, dt=60), bot, w)  # unknown: a bot close 60 s apart
    assert not is_bot_close(rec(None, dt=600), bot, w)
    assert not is_bot_close(rec(None, "ETHUSDT"), bot, w)  # that bot trade never closed


def test_untested_strategies_trade_demo_but_never_real_money(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from orderflow.core.config import LIVE_ENV_FLAG, Mode, load_settings
    from orderflow.core.models import Venue
    from orderflow.runtime.service import Runtime

    from .conftest import CONFIG_PATH

    monkeypatch.setenv(LIVE_ENV_FLAG, "yes")
    base = load_settings(CONFIG_PATH)
    untested = load_settings(CONFIG_PATH, CONFIG_PATH.parent / "profiles" / "absorption.yaml")

    def runtime(testnet: bool, demo: bool) -> Any:
        ex = base.execution
        bybit = ex.bybit.model_copy(update={"use_testnet": testnet, "use_demo_trading": demo})
        s = base.model_copy(update={
            "app": base.app.model_copy(update={"mode": Mode.LIVE}),
            "execution": ex.model_copy(update={"bybit": bybit}),
        })  # fmt: skip
        rt = SimpleNamespace(s=s, venue=Venue.BYBIT_LINEAR)
        rt.practice_account = lambda: Runtime.practice_account(rt)  # type: ignore[arg-type]
        return rt

    demo, real = runtime(False, True), runtime(False, False)
    assert Runtime._may_route(demo, untested) and Runtime._may_route(runtime(True, False), untested)
    assert not Runtime._may_route(real, untested)  # real money: tested strategies only
    assert Runtime._may_route(real, base)
    paper = SimpleNamespace(s=base, venue=Venue.BYBIT_LINEAR)
    assert Runtime._may_route(paper, untested)  # type: ignore[arg-type]


async def test_scanner_shows_why_an_accepted_signal_was_not_traded(tmp_path: Path) -> None:
    rt = await make_runtime(tmp_path, min_live_minutes=60)
    mark_live(rt, "BTCUSDT", 5)  # only 5 minutes of live data
    await rt._on_accepted("BTCUSDT", signal())
    st = rt.views["BTCUSDT"].trade_status
    assert st is not None and not st[0] and "warm-up: 5/60" in st[1]
    # The refusal is shown on the scanner every time, even when the event log dedupes it.
    rt.views["BTCUSDT"].trade_status = None
    await rt._on_accepted("BTCUSDT", signal())
    assert rt.views["BTCUSDT"].trade_status is not None

    rt2 = await make_runtime(tmp_path / "b", min_live_minutes=0)
    mark_live(rt2, "BTCUSDT", 5)
    await rt2._on_accepted("BTCUSDT", signal())
    st2 = rt2.views["BTCUSDT"].trade_status
    assert st2 is not None and st2[0] and st2[1].startswith("order placed")
    await rt2._on_accepted("BTCUSDT", signal())
    st3 = rt2.views["BTCUSDT"].trade_status
    assert st3 is not None and not st3[0] and "already in a trade" in st3[1]
    row = next(r for r in scanner_view(rt2) if r["symbol"] == "BTCUSDT")
    assert row["trade_status"]["text"].startswith("already in a trade")
