"""Bybit V5 Options GEX adapter (BTC, ETH, SOL) with Deribit fallback.

Queries Bybit V5 public ``GET /v5/market/tickers?category=option&baseCoin=<CUR>``
(covered by the Bybit V5 read-only endpoint whitelist), parses both 4-part
(``BTC-27DEC26-100000-C``) and 5-part (``SOL-27DEC26-200-P-USDT``) option symbols,
and adapts quotes cleanly into ``orderflow.modules.gex.compute_gex``.
"""

from __future__ import annotations

import dataclasses
import inspect
import logging
import re
import statistics
import typing
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

import httpx

from orderflow.core.config import GexSettings
from orderflow.core.models import Venue

log = logging.getLogger("orderflow.bybit_options")
UTC = timezone.utc

_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}
# Matches: BTC-27DEC26-100000-C, ETH-3JAN27-3500-P, SOL-27DEC26-200-C-USDT
_OPT_SYM_RE = re.compile(
    r"^(?P<base>[A-Z0-9]+)-(?P<day>\d{1,2})(?P<mon>[A-Z]{3})(?P<yr>\d{2})-"
    r"(?P<strike>\d+(?:\.\d+)?)-(?P<side>[CP])(?:-[A-Z0-9]+)?$"
)

BYBIT_OPTIONS_TICKERS_PATH = "/v5/market/tickers"


def parse_bybit_option_symbol(
    symbol: str, expiry_hour_utc: int = 8
) -> tuple[str, datetime, Decimal, bool] | None:
    """Parse a Bybit option symbol into ``(base, expiry_utc, strike, is_call)``."""
    m = _OPT_SYM_RE.match(symbol.strip().upper())
    if not m:
        return None
    mon = _MONTHS.get(m.group("mon"))
    if mon is None:
        return None
    day = int(m.group("day"))
    year = 2000 + int(m.group("yr"))
    try:
        expiry = datetime(year, mon, day, expiry_hour_utc, 0, 0, tzinfo=UTC)
    except ValueError:
        return None
    strike = Decimal(m.group("strike"))
    if strike <= 0:
        return None
    is_call = m.group("side") == "C"
    return m.group("base"), expiry, strike, is_call


def _unwrap_quote_and_spot_types(compute_fn: Any) -> tuple[type[Any], type[Any]]:
    """Introspect ``compute_gex`` annotations to get exact ``(OptionQuote, spot_type)``."""
    try:
        hints = typing.get_type_hints(compute_fn)
    except Exception:  # noqa: BLE001
        hints = {}
    quote_cls: Any = None
    spot_cls: Any = Decimal
    for name, ann in hints.items():
        if name == "spot":
            spot_cls = float if ann is float else Decimal
        if name in ("quotes", "contracts", "options"):
            args = typing.get_args(ann)
            if args:
                quote_cls = args[0]
    if quote_cls is None:
        from orderflow.modules import gex as gex_mod

        for attr in ("OptionQuote", "OptionContract", "Quote"):
            cand = getattr(gex_mod, attr, None)
            if cand is not None and dataclasses.is_dataclass(cand):
                quote_cls = cand
                break
    if quote_cls is None:
        raise RuntimeError("Could not locate OptionQuote dataclass in orderflow.modules.gex")
    return quote_cls, spot_cls


def _coerce_numeric(val: Decimal, target_ann: Any) -> Any:
    if target_ann is float or (isinstance(target_ann, str) and "float" in target_ann):
        return float(val)
    if target_ann is int or (isinstance(target_ann, str) and target_ann == "int"):
        return int(val)
    args = typing.get_args(target_ann)
    if float in args and Decimal not in args:
        return float(val)
    return val


def _coerce_option_side(is_call: bool, target_ann: Any) -> Any:
    if target_ann is bool:
        return is_call
    if isinstance(target_ann, type) and issubclass(target_ann, Enum):
        want = ("call", "c") if is_call else ("put", "p")
        for member in target_ann:
            if str(member.value).lower() in want or member.name.lower() in want:
                return member
    return "call" if is_call else "put"


def _gex_expects_iv_percent() -> bool:
    """Detect if compute_gex divides IV by 100 internally; default False (decimal 0.58)."""
    try:
        from orderflow.modules import gex as gex_mod

        src = inspect.getsource(gex_mod)
        if re.search(r"\b(?:mark_iv|iv)\s*/\s*(?:100(?:\.0)?|Decimal\(['\"]100['\"]\))", src):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def build_option_quote(
    quote_cls: type[Any],
    *,
    symbol: str,
    currency: str,
    expiry: datetime,
    strike: Decimal,
    is_call: bool,
    open_interest: Decimal,
    iv_decimal: Decimal,
    gamma: Decimal | None,
    underlying: Decimal,
    mark_price: Decimal | None = None,
) -> Any:
    """Construct an instance of ``quote_cls`` matching its exact dataclass fields and types."""
    try:
        hints = typing.get_type_hints(quote_cls)
    except Exception:  # noqa: BLE001
        hints = {}
    iv_val = iv_decimal * Decimal("100") if _gex_expects_iv_percent() else iv_decimal

    kwargs: dict[str, Any] = {}
    for f in dataclasses.fields(quote_cls):
        fname = f.name
        low = fname.lower()
        ann = hints.get(fname, f.type)

        if low in ("instrument_name", "instrument", "symbol", "name"):
            kwargs[fname] = symbol
        elif low in ("currency", "base_coin", "base", "underlying_currency"):
            kwargs[fname] = currency
        elif low in ("expiry", "expiration", "expiry_ts", "expires"):
            kwargs[fname] = expiry
        elif low in ("ts", "timestamp", "as_of", "time", "updated_at") or ann is datetime or (isinstance(ann, str) and "datetime" in ann):
            kwargs[fname] = datetime.now(UTC)
        elif low in ("strike", "strike_price"):
            kwargs[fname] = _coerce_numeric(strike, ann)
        elif low in ("is_call",):
            kwargs[fname] = is_call
        elif low in ("option_type", "kind", "right", "side", "put_call", "type"):
            kwargs[fname] = _coerce_option_side(is_call, ann)
        elif low in ("open_interest", "oi"):
            kwargs[fname] = _coerce_numeric(open_interest, ann)
        elif low in ("iv", "mark_iv", "implied_volatility", "implied_vol", "sigma"):
            kwargs[fname] = _coerce_numeric(iv_val, ann)
        elif low in ("gamma",):
            if gamma is not None:
                kwargs[fname] = _coerce_numeric(gamma, ann)
            elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                kwargs[fname] = None
        elif low in ("underlying_price", "underlying", "spot", "index_price"):
            kwargs[fname] = _coerce_numeric(underlying, ann)
        elif low in ("mark_price", "price"):
            if mark_price is not None:
                kwargs[fname] = _coerce_numeric(mark_price, ann)
            elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                kwargs[fname] = _coerce_numeric(Decimal("0"), ann)
        elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
            kwargs[fname] = _coerce_numeric(Decimal("0"), ann)

    return quote_cls(**kwargs)


def parse_bybit_option_tickers(
    currency: str,
    rows: list[dict[str, Any]],
    *,
    expiry_hour_utc: int = 8,
    quote_cls: type[Any] | None = None,
    spot_cls: type[Any] | None = None,
) -> tuple[list[Any], Any]:
    """Convert raw Bybit V5 ``/v5/market/tickers?category=option`` list into ``(quotes, spot)``."""
    if quote_cls is None or spot_cls is None:
        from orderflow.modules.gex import compute_gex

        q_cls, s_cls = _unwrap_quote_and_spot_types(compute_gex)
        quote_cls = quote_cls or q_cls
        spot_cls = spot_cls or s_cls

    spots: list[float] = []
    parsed_rows: list[tuple[dict[str, Any], datetime, Decimal, bool, Decimal, Decimal, Decimal | None, Decimal]] = []

    for r in rows:
        sym = str(r.get("symbol") or "")
        info = parse_bybit_option_symbol(sym, expiry_hour_utc=expiry_hour_utc)
        if info is None:
            continue
        base, expiry, strike, is_call = info
        if base != currency.upper():
            continue
        try:
            oi = Decimal(str(r.get("openInterest") or "0"))
            iv_raw = str(r.get("markIv") or "")
            iv = Decimal(iv_raw) if iv_raw else Decimal("0")
            if iv > Decimal("5"):
                iv = iv / Decimal("100")
            idx_s = str(r.get("indexPrice") or r.get("underlyingPrice") or "0")
            und = Decimal(idx_s) if idx_s else Decimal("0")
            gamma_s = str(r.get("gamma") or "")
            gamma = Decimal(gamma_s) if gamma_s else None
        except Exception:  # noqa: BLE001
            continue
        if und > 0:
            spots.append(float(und))
        if oi <= 0 or iv <= 0:
            continue
        parsed_rows.append((r, expiry, strike, is_call, oi, iv, gamma, und))

    if not spots:
        raise ValueError(f"Bybit V5 options returned no valid spot price for {currency}")

    spot_dec = Decimal(f"{statistics.median(spots):.8f}").normalize()
    quotes = [
        build_option_quote(
            quote_cls,
            symbol=str(r.get("symbol") or ""),
            currency=currency.upper(),
            expiry=expiry,
            strike=strike,
            is_call=is_call,
            open_interest=oi,
            iv_decimal=iv,
            gamma=gamma,
            underlying=und if und > 0 else spot_dec,
            mark_price=Decimal(str(r.get("markPrice"))) if r.get("markPrice") else None,
        )
        for r, expiry, strike, is_call, oi, iv, gamma, und in parsed_rows
    ]
    spot_out = float(spot_dec) if spot_cls is float else spot_dec
    return quotes, spot_out


class BybitOptionsClient:
    """Async client for Bybit V5 public linear/USDC Options tickers (BTC, ETH, SOL)."""

    def __init__(
        self,
        cfg: GexSettings,
        timeout_s: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.cfg = cfg
        self.base_url = getattr(cfg, "bybit_rest_base_url", "https://api.bybit.com")
        self.timeout_s = timeout_s
        self._external_client = client

    async def fetch(self, currency: str) -> tuple[list[Any], Any]:
        cur = currency.upper()
        params = {"category": "option", "baseCoin": cur}
        if self._external_client is not None:
            resp = await self._external_client.get(BYBIT_OPTIONS_TICKERS_PATH, params=params)
        else:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout_s) as c:
                resp = await c.get(BYBIT_OPTIONS_TICKERS_PATH, params=params)
        resp.raise_for_status()
        body = resp.json()
        if int(body.get("retCode", 0)) != 0:
            raise RuntimeError(f"Bybit options retCode {body.get('retCode')}: {body.get('retMsg')}")
        rows = body.get("result", {}).get("list", [])
        if not rows:
            raise RuntimeError(f"Bybit V5 options returned 0 contracts for {cur}")
        return parse_bybit_option_tickers(cur, rows, expiry_hour_utc=self.cfg.expiry_hour_utc)


class CompositeOptionsClient:
    """Routes options GEX fetches between Bybit V5 Options and Deribit with automatic fallback."""

    def __init__(
        self,
        cfg: GexSettings,
        venue: Venue,
        timeout_s: float = 15.0,
    ) -> None:
        self.cfg = cfg
        self.venue = venue
        self.timeout_s = timeout_s
        self.bybit = BybitOptionsClient(cfg, timeout_s=timeout_s)
        self._deribit: Any = None

    def _get_deribit(self) -> Any:
        if self._deribit is None:
            from orderflow.adapters.deribit import DeribitOptionsClient

            self._deribit = DeribitOptionsClient(self.cfg, self.timeout_s)
        return self._deribit

    def _provider_order(self, currency: str) -> list[str]:
        pref = str(getattr(self.cfg, "provider", "auto")).lower()
        if pref == "bybit":
            return ["bybit"]
        if pref == "deribit":
            return ["deribit"]
        if currency.upper() == "SOL" or self.venue is Venue.BYBIT_LINEAR:
            return ["bybit", "deribit"]
        return ["deribit", "bybit"]

    async def fetch_with_provider(self, currency: str) -> tuple[list[Any], Any, str]:
        errors: list[str] = []
        for prov in self._provider_order(currency):
            try:
                if prov == "bybit":
                    quotes, spot = await self.bybit.fetch(currency)
                    return quotes, spot, "bybit"
                quotes, spot = await self._get_deribit().fetch(currency)
                return quotes, spot, "deribit"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{prov}: {exc}")
        raise RuntimeError(f"All GEX providers failed for {currency}: {'; '.join(errors)}")


def summarize_gex(gex_obj: Any, currency: str, provider: str | None = None) -> dict[str, Any] | None:
    """Safely extract a compact, JSON-ready GEX snapshot for Scanner cards and API responses."""
    if gex_obj is None:
        return None
    regime_raw = getattr(gex_obj, "regime", None)
    regime = regime_raw.value if isinstance(regime_raw, Enum) else (str(regime_raw) if regime_raw else "neutral")
    low_reg = regime.lower()
    if "pos" in low_reg or "pin" in low_reg:
        regime_tag = "PINNING"
    elif "neg" in low_reg or "vol" in low_reg:
        regime_tag = "VOLATILE"
    else:
        regime_tag = "NEUTRAL"

    def _num(attr_names: tuple[str, ...]) -> float | None:
        for a in attr_names:
            v = getattr(gex_obj, a, None)
            if v is not None:
                if hasattr(v, "strike"):
                    v = v.strike
                elif hasattr(v, "price"):
                    v = v.price
                try:
                    return float(v)
                except (TypeError, ValueError):
                    continue
        return None

    return {
        "currency": currency,
        "provider": provider or "unknown",
        "regime": regime,
        "regime_tag": regime_tag,
        "call_wall": _num(("call_wall", "call_wall_strike")),
        "put_wall": _num(("put_wall", "put_wall_strike")),
        "gamma_flip": _num(("zero_gamma", "gamma_flip", "flip_level", "zero_gamma_level")),
        "net_gex": _num(("net_gex", "total_gex", "net_gamma_exposure")),
        "spot": _num(("spot", "spot_price")),
    }
