from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from orderflow.core.config import EntryMode, Settings
from orderflow.core.models import Side
from orderflow.execution.bybit_broker import BybitBroker, is_allowed_endpoint
from orderflow.execution.models import OrderKind, OrderRequest, OrderRole
from orderflow.execution.risk import DayStats, trade_gates


def _load_settings(profile: str | None = None, live: bool = False) -> Settings:
    raw = yaml.safe_load(Path("config/settings.yaml").read_text(encoding="utf-8"))
    if profile:
        ov = yaml.safe_load(Path(f"config/profiles/{profile}.yaml").read_text(encoding="utf-8"))
        for k, v in ov.items():
            if isinstance(v, dict) and isinstance(raw.get(k), dict):
                raw[k].update(v)
            else:
                raw[k] = v
    if live:
        raw["app"]["mode"] = "live"
    return Settings.model_validate(raw)


def test_mle2_maker_profile_validates() -> None:
    s = _load_settings("mle2_maker")
    assert s.scoring.entry is EntryMode.LIMIT_POST_ONLY
    assert s.risk.skip_asia_session is True
    assert s.risk.max_consecutive_losses == 3
    assert s.risk.post_trade_cooldown_minutes == 15


def test_bybit_endpoint_whitelist() -> None:
    assert is_allowed_endpoint("POST", "/v5/order/create")
    assert is_allowed_endpoint("GET", "/v5/position/closed-pnl")
    assert is_allowed_endpoint("GET", "/v5/market/tickers?category=option")
    assert not is_allowed_endpoint("POST", "/v5/asset/withdraw/create")
    assert not is_allowed_endpoint("POST", "/v5/asset/transfer/inter-transfer")
    assert not is_allowed_endpoint("POST", "/v5/market/tickers")


@pytest.mark.asyncio
async def test_bybit_broker_blocks_withdrawal_and_uses_post_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORDERFLOW_ALLOW_LIVE", "yes")
    monkeypatch.setenv("BYBIT_API_KEY", "test-key")
    monkeypatch.setenv("BYBIT_API_SECRET", "test-secret")
    s = _load_settings(live=True)

    posted: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            posted.append(json.loads(req.content.decode()))
        return httpx.Response(200, json={"retCode": 0, "retMsg": "OK", "result": {}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api-demo.bybit.com")
    broker = BybitBroker(s, client=client)

    with pytest.raises(PermissionError):
        await broker._request("POST", "/v5/asset/withdraw/create", {"coin": "USDT"})

    await broker.place(
        OrderRequest(
            "of-1-e1", "1", "BTCUSDT", Side.BUY, OrderKind.LIMIT, OrderRole.ENTRY,
            Decimal("0.01"), price=Decimal("90000"), reduce_only=False, post_only=True,
        )
    )
    await broker.place(
        OrderRequest(
            "of-1-t1", "1", "BTCUSDT", Side.SELL, OrderKind.LIMIT, OrderRole.TARGET,
            Decimal("0.01"), price=Decimal("92000"), reduce_only=True, post_only=True,
        )
    )
    assert posted[0]["timeInForce"] == "PostOnly"
    assert posted[1]["timeInForce"] == "GTC"
    await client.aclose()


@pytest.mark.asyncio
async def test_bybit_closed_pnl_retries_on_settlement_lag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORDERFLOW_ALLOW_LIVE", "yes")
    monkeypatch.setenv("BYBIT_API_KEY", "test-key")
    monkeypatch.setenv("BYBIT_API_SECRET", "test-secret")
    s = _load_settings(live=True)

    calls = {"closed": 0}
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v5/position/closed-pnl":
            calls["closed"] += 1
            if calls["closed"] == 1:
                return httpx.Response(200, json={"retCode": 0, "retMsg": "OK", "result": {"list": []}})
            return httpx.Response(
                200,
                json={
                    "retCode": 0,
                    "retMsg": "OK",
                    "result": {
                        "list": [{
                            "symbol": "BTCUSDT",
                            "orderId": "ord-99",
                            "side": "Sell",
                            "closedSize": "0.01",
                            "avgEntryPrice": "90000",
                            "avgExitPrice": "91000",
                            "closedPnl": "9.64",
                            "updatedTime": str(int((t0 + timedelta(minutes=5)).timestamp() * 1000)),
                        }]
                    },
                },
            )
        if req.url.path == "/v5/execution/list":
            return httpx.Response(
                200,
                json={"retCode": 0, "retMsg": "OK", "result": {"list": [{"orderLinkId": "of-1-s2"}]}},
            )
        return httpx.Response(200, json={"retCode": 0, "retMsg": "OK", "result": {}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api-demo.bybit.com")
    broker = BybitBroker(s, client=client)
    rec = await broker.fetch_closed_pnl("BTCUSDT", t0, order_link_ids={"of-1-s2"}, delays=(0.0, 0.0, 0.0))
    assert rec is not None
    assert rec.pnl == Decimal("9.64")
    assert calls["closed"] == 2
    await client.aclose()


def test_risk_gates_asia_streak_and_post_trade_cooldown() -> None:
    s = _load_settings("mle2_maker")
    t_asia = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    t_london = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    day_ok = DayStats(t_london.date(), Decimal("10000"), trades_opened=1, consecutive_losses=0)
    day_streak = DayStats(t_london.date(), Decimal("10000"), trades_opened=3, consecutive_losses=3)

    r_asia = trade_gates(
        now=t_asia, symbol="BTCUSDT", equity=Decimal("10000"), day=day_ok,
        open_symbols=[], kill_switch=False, blocked_symbols=[], news=[], risk=s.risk,
    )
    assert any("Asia" in x for x in r_asia)

    r_streak = trade_gates(
        now=t_london, symbol="BTCUSDT", equity=Decimal("10000"), day=day_streak,
        open_symbols=[], kill_switch=False, blocked_symbols=[], news=[], risk=s.risk,
    )
    assert any("consecutive losses" in x for x in r_streak)

    r_cd = trade_gates(
        now=t_london, symbol="BTCUSDT", equity=Decimal("10000"), day=day_ok,
        open_symbols=[], kill_switch=False, blocked_symbols=[], news=[], risk=s.risk,
        last_close_ts=t_london - timedelta(minutes=5),
    )
    assert any("post-trade cooldown" in x for x in r_cd)

    r_pass = trade_gates(
        now=t_london, symbol="BTCUSDT", equity=Decimal("10000"), day=day_ok,
        open_symbols=[], kill_switch=False, blocked_symbols=[], news=[], risk=s.risk,
        last_close_ts=t_london - timedelta(minutes=20),
    )
    assert r_pass == []
