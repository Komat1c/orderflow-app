from __future__ import annotations

import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from orderflow.adapters import binance, bybit
from orderflow.adapters.historical import load_binance_agg_trades
from orderflow.core.models import Side

from .conftest import utc

AGG_TRADE = {
    "e": "aggTrade",
    "E": 1765792800123,
    "s": "BTCUSDT",
    "a": 555,
    "p": "100000.10",
    "q": "0.250",
    "f": 1,
    "l": 3,
    "T": 1765792800000,
    "m": True,
}


def test_binance_agg_trade_buyer_maker_means_sell_aggressor() -> None:
    t = binance.parse_agg_trade(AGG_TRADE)
    assert t.aggressor is Side.SELL
    assert t.price == Decimal("100000.10") and t.size == Decimal("0.250")
    assert t.ts == utc(2025, 12, 15, 10, 0)
    assert t.instrument_key == "binance_usdm:BTCUSDT"
    assert binance.parse_agg_trade({**AGG_TRADE, "m": False}).aggressor is Side.BUY


def test_binance_depth_and_snapshot() -> None:
    upd = binance.parse_depth_update(
        {
            "e": "depthUpdate",
            "E": 1,
            "T": 1765792800000,
            "s": "BTCUSDT",
            "U": 10,
            "u": 12,
            "pu": 9,
            "b": [["100.0", "1.5"]],
            "a": [["100.1", "0"]],
        }
    )
    assert (upd.first_update_id, upd.final_update_id, upd.prev_final_update_id) == (10, 12, 9)
    assert upd.asks[0].size == 0 and not upd.is_snapshot
    snap = binance.parse_depth_snapshot(
        "BTCUSDT", {"lastUpdateId": 11, "E": 1, "T": 1765792800000, "bids": [], "asks": []}
    )
    assert snap.is_snapshot and snap.final_update_id == 11


def test_binance_exchange_info() -> None:
    inst = binance.parse_exchange_info_symbol(
        {
            "symbol": "BTCUSDT",
            "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                {"filterType": "LOT_SIZE", "stepSize": "0.001"},
                {"filterType": "MIN_NOTIONAL", "notional": "100"},
            ],
        }
    )
    assert inst.tick_size == Decimal("0.1") and inst.min_notional == Decimal(100)


def test_bybit_trades_use_taker_side() -> None:
    msg = {
        "topic": "publicTrade.BTCUSDT",
        "type": "snapshot",
        "ts": 1765792800000,
        "data": [
            {"T": 1765792800000, "s": "BTCUSDT", "S": "Buy", "v": "0.01", "p": "100000", "i": "a1"},
            {"T": 1765792800001, "s": "BTCUSDT", "S": "Sell", "v": "0.02", "p": "99999", "i": "a2"},
        ],
    }
    trades = bybit.parse_public_trades(msg)
    assert [t.aggressor for t in trades] == [Side.BUY, Side.SELL]
    assert trades[0].instrument_key == "bybit_linear:BTCUSDT"


def test_bybit_orderbook() -> None:
    upd = bybit.parse_orderbook(
        {
            "topic": "orderbook.50.BTCUSDT",
            "type": "delta",
            "ts": 1765792800000,
            "data": {"s": "BTCUSDT", "b": [["100", "1"]], "a": [], "u": 7, "seq": 1},
        }
    )
    assert not upd.is_snapshot and upd.final_update_id == 7


CSV_ROWS = "1,100.0,0.5,1,1,1765792800000,true\n2,100.1,0.25,2,2,1765792800500,false\n"


@pytest.mark.parametrize(
    "header",
    [
        "",
        ("agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker\n"),
    ],
)
def test_historical_csv(tmp_path: Path, header: str) -> None:
    p = tmp_path / "t.csv"
    p.write_text(header + CSV_ROWS)
    trades = list(load_binance_agg_trades(p, "BTCUSDT"))
    assert [t.aggressor for t in trades] == [Side.SELL, Side.BUY]


def test_historical_zip_and_ordering(tmp_path: Path) -> None:
    p = tmp_path / "t.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("BTCUSDT-aggTrades-2025-12-15.csv", CSV_ROWS)
    assert len(list(load_binance_agg_trades(p, "BTCUSDT"))) == 2
    bad = tmp_path / "bad.csv"
    bad.write_text("2,100,1,2,2,1765792800500,true\n1,100,1,1,1,1765792800000,true\n")
    with pytest.raises(ValueError, match="out of order"):
        list(load_binance_agg_trades(bad, "BTCUSDT"))
