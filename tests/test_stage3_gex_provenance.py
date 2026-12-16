from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from orderflow.adapters.bybit_options import (
    BybitOptionsClient,
    parse_bybit_option_symbol,
    summarize_gex,
)
from orderflow.core.config import Feed as FeedKind
from orderflow.core.config import load_settings
from orderflow.core.models import Venue
from orderflow.modules.gex import compute_gex
from orderflow.runtime.api import scanner_view

UTC = timezone.utc


def _settings():
    return load_settings("config/settings.yaml", None)


def test_parse_bybit_option_symbol_4_and_5_part() -> None:
    p1 = parse_bybit_option_symbol("BTC-27DEC26-100000-C")
    assert p1 is not None
    base, exp, strike, is_call = p1
    assert base == "BTC"
    assert exp == datetime(2026, 12, 27, 8, 0, tzinfo=UTC)
    assert strike == Decimal("100000")
    assert is_call is True

    p2 = parse_bybit_option_symbol("SOL-27DEC26-180-P-USDT")
    assert p2 is not None
    assert p2[0] == "SOL" and p2[2] == Decimal("180") and p2[3] is False

    assert parse_bybit_option_symbol("INVALID") is None


@pytest.mark.asyncio
async def test_bybit_v5_options_client_computes_real_gex() -> None:
    s = _settings()
    now = datetime.now(UTC)
    exp_dt = now + timedelta(days=11)
    exp_tag = exp_dt.strftime("%d%b%y").upper().lstrip("0")

    payload = {
        "retCode": 0,
        "retMsg": "OK",
        "result": {
            "category": "option",
            "list": [
                {
                    "symbol": f"SOL-{exp_tag}-200-C-USDT",
                    "indexPrice": "185.0",
                    "underlyingPrice": "185.2",
                    "openInterest": "25000",
                    "markIv": "0.65",
                    "gamma": "0.012",
                    "markPrice": "6.5",
                },
                {
                    "symbol": f"SOL-{exp_tag}-170-P-USDT",
                    "indexPrice": "185.0",
                    "underlyingPrice": "185.2",
                    "openInterest": "12000",
                    "markIv": "0.68",
                    "gamma": "0.010",
                    "markPrice": "5.1",
                },
                {
                    "symbol": f"SOL-{exp_tag}-185-C-USDT",
                    "indexPrice": "185.0",
                    "underlyingPrice": "185.2",
                    "openInterest": "18000",
                    "markIv": "0.64",
                    "gamma": "0.015",
                    "markPrice": "11.2",
                },
            ],
        },
    }

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v5/market/tickers"
        assert req.url.params.get("category") == "option"
        assert req.url.params.get("baseCoin") == "SOL"
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.bybit.com"
    ) as http_client:
        client = BybitOptionsClient(s.gex, client=http_client)
        quotes, spot = await client.fetch("SOL")

    assert len(quotes) == 3
    gex_res = compute_gex("SOL", quotes, spot, now, s.gex)
    summary = summarize_gex(gex_res, "SOL", provider="bybit")
    assert summary is not None
    assert summary["currency"] == "SOL"
    assert summary["provider"] == "bybit"
    assert summary["regime_tag"] in ("PINNING", "VOLATILE", "NEUTRAL")


def test_scanner_view_provenance_badges_and_gex() -> None:
    s = _settings()
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)

    view_live = SimpleNamespace(
        last_price=Decimal("95000"),
        last_scan_ts=now,
        note="not at a 3D/7D low",
        live_since=now - timedelta(minutes=12),
        result=None,
        signal=None,
        strategy_signals={},
    )
    view_cached = SimpleNamespace(
        last_price=Decimal("185"),
        last_scan_ts=now,
        note="warming up",
        live_since=None,
        result=None,
        signal=None,
        strategy_signals={},
    )

    rt = SimpleNamespace(
        s=s,
        venue=Venue.BYBIT_LINEAR,
        feed=SimpleNamespace(has_l2=True),
        views={"BTCUSDT": view_live, "SOLUSDT": view_cached},
        gex={},
        gex_provider={"SOL": "bybit"},
        now=lambda: now,
        gex_currency=lambda sym: {"BTCUSDT": "BTC", "SOLUSDT": "SOL"}.get(sym),
    )

    rows = {r["symbol"]: r for r in scanner_view(rt)}
    assert rows["BTCUSDT"]["provenance"] == "VERIFIED_EXCHANGE"
    assert rows["BTCUSDT"]["provenance_label"] == "VERIFIED"
    assert rows["SOLUSDT"]["provenance"] == "BROKER_OBSERVED"
    assert rows["SOLUSDT"]["provenance_label"] == "CACHED"

    rt_demo = SimpleNamespace(
        s=SimpleNamespace(runtime=SimpleNamespace(feed=FeedKind.SYNTHETIC), gex=s.gex),
        venue=Venue.BYBIT_LINEAR,
        feed=SimpleNamespace(has_l2=False),
        views={"BTCUSDT": view_live},
        gex={},
        gex_provider={},
        now=lambda: now,
        gex_currency=lambda sym: None,
    )
    demo_rows = scanner_view(rt_demo)
    assert demo_rows[0]["provenance"] == "SYNTHETIC_DEMO"
    assert demo_rows[0]["provenance_label"] == "DEMO"
