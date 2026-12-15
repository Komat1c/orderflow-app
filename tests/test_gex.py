from __future__ import annotations

import math
from datetime import timedelta
from decimal import Decimal

import pytest

from orderflow.adapters.deribit import parse_book_summary, parse_instrument_name
from orderflow.core.config import GexSettings, ValidationError, load_settings
from orderflow.core.models import OptionQuote
from orderflow.modules.gex import (
    GammaRegime,
    _legs,
    black76_gamma,
    compute_gex,
    is_fresh,
    total_gex,
)
from orderflow.sim.synthetic_options import synthetic_chain
from orderflow.tools.gex_snapshot import gex_from_raw

from .conftest import CONFIG_PATH, utc

S = load_settings(CONFIG_PATH)
CFG = S.gex
NOW = utc(2026, 12, 15, 10)
D = Decimal


def quote(
    strike: int,
    is_call: bool,
    oi: float = 100,
    iv: float = 0.5,
    days: int = 10,
    fwd: float = 100_000,
) -> OptionQuote:
    exp = (NOW + timedelta(days=days)).replace(hour=8, minute=0)
    return OptionQuote(
        "BTC",
        f"BTC-x-{strike}-{'C' if is_call else 'P'}",
        exp,
        D(strike),
        is_call,
        D(str(oi)),
        D(str(iv)),
        D(str(fwd)),
        NOW,
    )


# --------------------------------------------------------------------------- parsing


def test_parse_instrument_name() -> None:
    cur, exp, strike, call = parse_instrument_name("BTC-27DEC26-100000-C", 8)
    assert (cur, exp, strike, call) == ("BTC", utc(2026, 12, 27, 8), D(100000), True)
    assert parse_instrument_name("ETH-5JAN27-3500-P", 8)[1:] == (utc(2027, 1, 5, 8), D(3500), False)
    assert parse_instrument_name("XRP-5JAN27-0d55-P", 8)[2] == D("0.55")
    with pytest.raises(ValueError):
        parse_instrument_name("BTC-PERPETUAL", 8)


def test_parse_book_summary_skips_empty_rows() -> None:
    rows = [
        {
            "instrument_name": "BTC-27DEC26-100000-C",
            "open_interest": 12.5,
            "mark_iv": 52.4,
            "underlying_price": 100_100.0,
            "creation_timestamp": 1_765_792_800_000,
        },
        {
            "instrument_name": "BTC-27DEC26-110000-C",
            "open_interest": 0,
            "mark_iv": 50,
            "underlying_price": 100_100.0,
            "creation_timestamp": 1_765_792_800_000,
        },
        {
            "instrument_name": "BTC-PERPETUAL",
            "open_interest": 5,
            "mark_iv": None,
            "underlying_price": 1,
            "creation_timestamp": 1_765_792_800_000,
        },
    ]
    [q] = parse_book_summary(rows, 8, NOW)
    assert q.ts == NOW  # our fetch time, not creation_timestamp
    assert q.mark_iv == D("0.524") and q.open_interest == D("12.5") and q.forward == D("100100.0")


# --------------------------------------------------------------------------- maths


def test_black76_gamma_matches_finite_difference() -> None:
    def delta(f: float, k: float, s: float, t: float) -> float:
        d1 = (math.log(f / k) + 0.5 * s * s * t) / (s * math.sqrt(t))
        return 0.5 * (1 + math.erf(d1 / math.sqrt(2)))

    f, k, s, t, h = 100_000.0, 95_000.0, 0.55, 20 / 365, 1.0
    fd = (delta(f + h, k, s, t) - delta(f - h, k, s, t)) / (2 * h)
    assert black76_gamma(f, k, s, t) == pytest.approx(fd, rel=1e-5)
    assert black76_gamma(f, k, 0, t) == 0.0 and black76_gamma(f, k, s, 0) == 0.0


def test_sign_convention_drives_regime() -> None:
    calls = [quote(k, True) for k in (98_000, 100_000, 102_000)]
    pos = compute_gex("BTC", calls, D(100_000), NOW, CFG)
    assert pos.regime is GammaRegime.POSITIVE and pos.net_gex > 0
    flipped = CFG.model_copy(update={"dealer_call_sign": -1})
    assert compute_gex("BTC", calls, D(100_000), NOW, flipped).regime is GammaRegime.NEGATIVE
    puts = [quote(k, False) for k in (98_000, 100_000, 102_000)]
    assert compute_gex("BTC", puts, D(100_000), NOW, CFG).regime is GammaRegime.NEGATIVE


def test_balanced_book_is_neutral() -> None:
    book = [quote(100_000, True), quote(100_000, False)]
    r = compute_gex("BTC", book, D(100_000), NOW, CFG)
    assert r.regime is GammaRegime.NEUTRAL and abs(r.net_gex) < 1e-6


def test_dollar_gex_magnitude() -> None:
    q = quote(100_000, True, oi=1, iv=0.5, days=30)
    r = compute_gex("BTC", [q], D(100_000), NOW, CFG)
    t = (q.expiry - NOW).total_seconds() / (365 * 24 * 3600)
    expected = black76_gamma(100_000, 100_000, 0.5, t) * 1 * 100_000**2 * 0.01
    assert r.net_gex == pytest.approx(expected)


def test_expiry_filters() -> None:
    near = quote(100_000, True, days=0)  # expires 08:00 today, i.e. already past at 10:00
    far = quote(100_000, True, days=200)
    ok = quote(100_000, True, days=5)
    assert compute_gex("BTC", [near, far, ok], D(100_000), NOW, CFG).options_used == 1


# --------------------------------------------------------------------------- levels


def test_synthetic_chain_levels() -> None:
    chain = synthetic_chain(NOW, 100_000)
    r = compute_gex("BTC", chain, D(100_000), NOW, CFG)
    assert r.put_wall is not None and r.call_wall is not None and r.zero_gamma is not None
    assert D(94_000) <= r.put_wall <= D(96_000)
    assert D(109_000) <= r.call_wall <= D(111_000)
    assert r.put_wall < r.zero_gamma < r.call_wall
    legs = _legs(chain, D(100_000), NOW, CFG)
    flip = float(r.zero_gamma)
    assert abs(total_gex(legs, flip)) < 0.02 * r.gross_gex  # net GEX ~ 0 at the flip
    # below the flip, dealer put gamma dominates; above, call gamma
    assert total_gex(legs, flip * 0.97) < 0 < total_gex(legs, flip * 1.03)
    assert len(r.top_strikes) == CFG.top_strikes


def test_basis_adjustment_and_freshness() -> None:
    r = compute_gex("BTC", synthetic_chain(NOW, 100_000), D(100_000), NOW, CFG)
    assert r.to_price(D(95_000), D(100_100)) == D("95095.00")
    assert r.to_price(None, D(1)) is None
    assert is_fresh(r, NOW + timedelta(minutes=30), CFG)
    assert not is_fresh(r, NOW + timedelta(hours=2), CFG)
    assert any("dealers long calls, short puts" in x for x in r.describe(D(100_000)))


def test_snapshot_round_trip() -> None:
    raw = {
        "currency": "BTC",
        "fetched_at": NOW.isoformat(),
        "index_price": 100_000,
        "result": [
            {
                "instrument_name": q.instrument_name.replace("x", "25DEC26"),
                "open_interest": float(q.open_interest),
                "mark_iv": float(q.mark_iv) * 100,
                "underlying_price": float(q.forward),
                "creation_timestamp": 1_765_792_800_000,
            }
            for q in (quote(95_000, False), quote(105_000, True))
        ],
    }
    r = gex_from_raw(raw, S)
    assert r.currency == "BTC" and r.options_used == 2 and r.ts == NOW


def test_config_guards() -> None:
    raw = CFG.model_dump()
    for bad in ({"dealer_call_sign": 0}, {"dealer_put_sign": 2}, {"profile_step_pct": 0.5}):
        with pytest.raises(ValidationError):
            GexSettings.model_validate({**raw, **bad})


def test_scan_attaches_only_fresh_matching_gex() -> None:
    from orderflow.pipeline.replay import _select_gex

    r = compute_gex("BTC", synthetic_chain(NOW, 100_000), D(100_000), NOW, CFG)
    assert _select_gex("BTCUSDT", r, NOW + timedelta(minutes=10), S) == (r, None)
    assert "stale" in str(_select_gex("BTCUSDT", r, NOW + timedelta(hours=3), S)[1])
    assert "expected ETH" in str(_select_gex("ETHUSDT", r, NOW, S)[1])
    assert "no liquid options" in str(_select_gex("SOLUSDT", r, NOW, S)[1])
    assert _select_gex("BTCUSDT", None, NOW, S) == (None, "no GEX snapshot available")
    off = S.model_copy(update={"gex": CFG.model_copy(update={"enabled": False})})
    assert _select_gex("BTCUSDT", r, NOW, off) == (None, "GEX disabled")
