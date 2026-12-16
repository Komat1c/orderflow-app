"""Local HTTP API and dashboard (standard library only, so it runs inside the Android app).

Security: binds to 127.0.0.1, and every ``/api/*`` call except ``/api/health`` needs
``Authorization: Bearer <token>``. On Android any installed app can reach localhost
ports, so the token is what stops another app from, say, releasing your kill switch.
The Android app generates the token and passes it to the dashboard in the URL fragment
(``#token=...``), which is never sent over the network.

Endpoints
  GET  /                      dashboard (static files)
  GET  /api/health            liveness (no token)
  GET  /api/status            mode, phase, equity, kill switch, day stats, open trades, approvals
  GET  /api/scanner           one row per symbol: price, low type, decision, score, R:R
  GET  /api/symbol/<SYM>      full latest analysis and decision for one symbol
  GET  /api/trades?days=7     trade history from the state store
  GET  /api/external?days=7   positions closed outside the bot (exchange records)
  GET  /api/gh                real-data backtests on GitHub: runs and reports
  GET  /api/gh/report?name=   one report (Markdown + equity curve)
  POST /api/gh/run            start a real-data backtest on GitHub
  POST /api/gh/democheck      send the bot's closed trades for a demo-vs-backtest check
  POST /api/gh/search         start the strategy search on GitHub
  GET  /api/recording         icebergs/GEX recorded for backtests; POST .../upload uploads now
  GET  /api/diagnostics       recent warnings/errors and the diagnostics exports
  POST /api/diagnostics/export   build a diagnostics zip (secrets removed)
  GET  /api/diagnostics/file?name=  download one export
  POST /api/diagnostics/upload   upload an export to the GitHub 'diagnostics' branch
  GET  /api/events            recent events
  GET  /api/universe          whole-market screen (Bybit): nearest to a low, deep set
  POST /api/kill              engage kill switch   (JSON body {"reason": "..."} optional)
  POST /api/kill/release      release kill switch
  POST /api/approve/<id>      approve a pending setup
  POST /api/reject/<id>       reject a pending setup
  POST /api/unblock/<SYM>     unblock a symbol after checking an unexplained position
  POST /api/flatten/<trade>   close one trade at market
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import mimetypes
import os
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, unquote, urlsplit

from orderflow.core.config import SizingMode
from orderflow.core.models import Venue
from orderflow.runtime import diagnostics
from orderflow.runtime.github_backtest import GitHubBacktests, GitHubError, GitHubUploads

if TYPE_CHECKING:
    from orderflow.runtime.service import Runtime

log = logging.getLogger("orderflow.api")
STATIC_DIR = Path(__file__).with_name("static")
MAX_BODY = 16_384


def _json_default(o: Any) -> Any:
    if isinstance(o, Decimal | datetime):
        return str(o)
    if isinstance(o, Enum):
        return o.value
    if isinstance(o, set | tuple):
        return list(o)
    raise TypeError(f"not JSON serialisable: {type(o).__name__}")


def dumps(obj: Any) -> bytes:
    return json.dumps(obj, default=_json_default).encode()


# ----------------------------------------------------------------------------- views


def status_view(rt: Runtime) -> dict[str, Any]:
    eng = rt.engine
    return {
        "phase": rt.phase,
        "mode": rt.s.app.mode.value,
        "testnet": (
            rt.s.execution.bybit.use_testnet
            if rt.venue is Venue.BYBIT_LINEAR
            else rt.s.execution.binance.use_testnet
        ),
        "feed": rt.s.runtime.feed.value,
        "strategy": rt.s.runtime.strategy,
        "bybit_demo": rt.venue is Venue.BYBIT_LINEAR and rt.s.execution.bybit.use_demo_trading,
        "multi_strategy_live": (
            rt.multi_strategy_live_override
            if getattr(rt, "multi_strategy_live_override", None) is not None
            else bool(getattr(rt.s.runtime, "multi_strategy_live", True))
        ),
        "fast_start_from_cache": (
            rt.fast_start_override
            if getattr(rt, "fast_start_override", None) is not None
            else bool(getattr(rt.s.runtime, "fast_start_from_cache", False))
        ),
        "active_strategies": (
            rt.arena.active_names() if getattr(rt, "arena", None) is not None else [rt.s.runtime.strategy]
        ),
        "require_approval": rt.s.runtime.require_approval,
        "now": rt.now(),
        "started": rt.started,
        "telegram": rt.notifier.enabled,
        "equity": rt.equity,
        "engine": eng.status() if eng else None,
        "positions": positions_view(rt),
        "approvals": [{
            "id": a.approval_id, "symbol": a.symbol, "strategy": getattr(a, "strategy", rt.s.runtime.strategy), "score": round(a.signal.score, 2),
            "rr": round(a.signal.rr or 0, 2), "entry": a.signal.entry, "stop": a.signal.stop,
            "targets": [t.price for t in a.signal.targets], "expires": a.expires,
        } for a in rt.approvals.values()],
    }  # fmt: skip


def positions_view(rt: Runtime) -> list[dict[str, Any]]:
    """Every open position on the account; ``managed`` marks the ones the bot opened."""
    managed = {t.symbol for t in rt.engine.trades.values()} if rt.engine else set()
    return [{
        "symbol": p.symbol, "side": "long" if p.qty > 0 else "short", "qty": abs(p.qty),
        "entry": p.entry_price, "mark": p.mark_price, "upnl": p.unrealized_pnl,
        "managed": p.symbol in managed, "as_of": rt.positions_ts,
    } for p in sorted(rt.positions.values(), key=lambda p: p.symbol)]  # fmt: skip


# ------------------------------------------------------------ real-data backtests (GitHub)


def gh_client(rt: Runtime) -> GitHubBacktests:
    client = getattr(rt, "github", None)
    if client is None:
        client = GitHubBacktests(rt.s.github)
        rt.github = client
    return client


def gh_profiles(rt: Runtime) -> list[str]:
    from orderflow.runtime.arena import discover_strategies

    return discover_strategies(rt.config_dir)


def gh_account(rt: Runtime) -> str | None:
    """The app's account for the backtest's account simulation: equity and the fixed order
    value per trade (None when sizing is % risk: the backtest then uses its defaults)."""
    r = rt.s.risk
    if r.sizing is not SizingMode.FIXED_NOTIONAL:
        return None
    equity = rt.equity if rt.equity and rt.equity > 0 else Decimal(
        str(rt.s.account.paper_starting_balance)
    )
    parts = [f"{float(equity):.2f}", f"{r.fixed_notional_min_usd:g}", f"{r.fixed_notional_max_usd:g}"]
    if r.fixed_notional_lot_cap_usd:
        parts.append(f"{r.fixed_notional_lot_cap_usd:g}")
    return ",".join(parts)


def diagnostics_view(rt: Runtime) -> dict[str, Any]:
    """Recent warnings/errors (newest first) and the exports on the phone."""
    errs = diagnostics.recent_errors()
    return {
        "errors": list(reversed(errs))[: rt.s.diagnostics.recent_errors_kept],
        "error_count": sum(e["level"] in ("ERROR", "CRITICAL") for e in errs),
        "warning_count": sum(e["level"] == "WARNING" for e in errs),
        "exports": diagnostics.exports(rt.data_dir),
        "github_configured": gh_client(rt).configured,
        "upload_branch": rt.s.diagnostics.upload_branch,
    }


async def _upload_export(up: GitHubUploads, path: Path, branch: str) -> dict[str, Any]:
    url = await up.put_file(
        f"diagnostics/{path.name}", path.read_bytes(), f"Diagnostics {path.stem}", branch
    )
    return {"uploaded": True, "branch": branch, "path": f"diagnostics/{path.name}", "url": url}


async def gh_call(fn: Callable[[], Awaitable[Any]]) -> tuple[int, str, bytes]:
    try:
        return 200, "application/json", dumps(await fn())
    except GitHubError as exc:
        return 400, "application/json", dumps({"error": str(exc)})


async def gh_view(rt: Runtime) -> tuple[int, str, bytes]:
    """Whether GitHub is set up, recent backtest runs and report folders."""
    gh = gh_client(rt)
    out: dict[str, Any] = {"configured": gh.configured, "repo": gh.repo,
                           "strategies": gh_profiles(rt), "runs": [], "reports": []}  # fmt: skip
    if gh.configured:
        try:
            out["runs"] = await gh.runs()
            out["reports"] = await gh.reports()
        except GitHubError as exc:
            out["error"] = str(exc)
    return 200, "application/json", dumps(out)


def external_view(rt: Runtime, days: int) -> dict[str, Any]:
    """Positions closed on the account outside the bot (from the exchange's records)."""
    rows = rt.external_closed
    if rows is None:
        return {"supported": False, "as_of": rt.external_closed_ts, "rows": []}
    since = rt.now() - timedelta(days=days)
    return {
        "supported": True, "as_of": rt.external_closed_ts,
        "rows": [{
            "symbol": r.symbol, "side": r.side, "qty": r.qty, "entry": r.entry_price,
            "exit": r.exit_price, "pnl": r.pnl, "closed": r.closed_ts,
        } for r in rows if r.closed_ts >= since],
    }  # fmt: skip




def _provenance_for(rt: Runtime, live_min: int) -> tuple[str, str]:
    """Classify order-flow provenance without ever conflating warmup candles with live tape."""
    feed_val = getattr(rt.s.runtime.feed, "value", str(rt.s.runtime.feed))
    if feed_val == "synthetic":
        return "SYNTHETIC_DEMO", "DEMO"
    if live_min >= 1:
        if getattr(rt.feed, "has_l2", False):
            return "VERIFIED_EXCHANGE", "VERIFIED"
        return "LIVE_TAPE", "LIVE TAPE"
    return "BROKER_OBSERVED", "CACHED"


def _gex_summary_for(rt: Runtime, sym: str) -> dict[str, Any] | None:
    gex_fn = getattr(rt, "gex_currency", None)
    cur = gex_fn(sym) if callable(gex_fn) else rt.s.gex.symbols.get(sym)
    if not cur:
        return None
    gex_map = getattr(rt, "gex", None) or {}
    gex_obj = gex_map.get(cur)
    if gex_obj is None:
        return None
    from orderflow.adapters.bybit_options import summarize_gex
    prov = (getattr(rt, "gex_provider", None) or {}).get(cur)
    return summarize_gex(gex_obj, cur, provider=prov)


def _trade_status(st: tuple[bool, str, datetime] | None) -> dict[str, Any] | None:
    return {"traded": st[0], "text": st[1], "at": st[2]} if st else None


def scanner_view(rt: Runtime) -> list[dict[str, Any]]:
    rows = []
    for sym, v in sorted(rt.views.items()):
        c = v.result.candidate if v.result else None
        sig = v.signal
        live_min = int((rt.now() - v.live_since).total_seconds() // 60) if v.live_since else 0
        prov_code, prov_label = _provenance_for(rt, live_min)
        rows.append({
            "symbol": sym, "price": v.last_price, "last_scan": v.last_scan_ts, "note": v.note,
            "live_minutes": live_min,
            "low_type": c.low_type if c else None,
            "distance_atr": round(c.nearest.distance_atr, 2) if c else None,
            "sweep": c.nearest.sweep.value if c else None,
            "rvol": round(c.rvol, 2) if c and c.rvol is not None else None,
            "decision": sig.decision.value if sig else None,
            "score": round(sig.score, 2) if sig else None,
            "rr": round(sig.rr, 2) if sig and sig.rr is not None else None,
            "rejections": list(sig.rejections) if sig else [],
            "strategy_signals": getattr(v, "strategy_signals", {}),
            "trade_status": _trade_status(getattr(v, "trade_status", None)),
            "provenance": prov_code,
            "provenance_label": prov_label,
            "gex": _gex_summary_for(rt, sym),
        })  # fmt: skip
    return rows


def symbol_view(rt: Runtime, sym: str) -> dict[str, Any] | None:
    v = rt.views.get(sym)
    if v is None:
        return None
    live_min = int((rt.now() - v.live_since).total_seconds() // 60) if v.live_since else 0
    prov_code, prov_label = _provenance_for(rt, live_min)
    out: dict[str, Any] = {
        "symbol": sym, "price": v.last_price, "note": v.note,
        "provenance": prov_code, "provenance_label": prov_label,
        "gex_summary": _gex_summary_for(rt, sym),
    }
    r = v.result
    if r is not None:
        c = r.candidate
        out["scanner"] = {
            "low_type": c.low_type,
            "atr": c.atr,
            "rvol": c.rvol,
            "reasons": list(c.reasons),
        }
        if r.context is not None:
            cur = r.context.current
            out["auction"] = {
                "day_type": cur.day_type.value, "opening": cur.opening_type.value,
                "ib": [cur.ib_low, cur.ib_high],
                "today": {"val": cur.levels.val, "poc": cur.levels.poc, "vah": cur.levels.vah},
                "windows": [{
                    "sessions": w.sessions, "state": w.state.value,
                    "val": w.composite.val, "poc": w.composite.poc, "vah": w.composite.vah,
                    "low": w.low_auction.reference_low, "behavior": w.low_auction.behavior.value,
                    "location": w.low_auction.location.value,
                } for w in r.context.windows],
                "reasons": list(cur.reasons),
            }  # fmt: skip
        out["levels"] = [{
            "sessions": vl.sessions,
            "above": [{"label": x.label, "price": x.price, "atr": round(x.distance_atr, 2)} for x in vl.above],
            "below": [{"label": x.label, "price": x.price, "atr": round(x.distance_atr, 2)} for x in vl.below],
        } for vl in r.volume_levels]  # fmt: skip
        out["order_flow"] = list(r.order_flow.reasons) if r.order_flow else []
        out["absorption"] = list(r.absorption.reasons) if r.absorption else []
        out["exhaustion"] = (
            {"score": round(r.exhaustion.score, 2), "reasons": list(r.exhaustion.reasons)}
            if r.exhaustion
            else None
        )
        out["gex"] = r.gex.describe(c.last_price) if r.gex else r.gex_note
    if v.signal is not None:
        out["signal"] = v.signal.to_log()
    return out


def trades_view(rt: Runtime, days: int) -> list[dict[str, Any]]:
    if rt.engine is None:
        return []
    since = rt.now() - timedelta(days=days)
    return [{
        "trade_id": t.trade_id, "symbol": t.symbol, "strategy": getattr(t, "strategy", "standard"), "state": t.state.value,
        "created": t.created_ts, "closed": t.closed_ts, "qty": t.filled_qty,
        "entry": t.avg_entry, "stop": t.stop_price, "exit_reason": t.exit_reason,
        "net_pnl": t.net_pnl, "fees": t.fees, "score": round(t.score, 2),
        "targets": [{"price": x.price, "filled": x.filled} for x in t.targets],
    } for t in reversed(rt.engine.store.trades_since(since))]  # fmt: skip


def universe_view(rt: Runtime) -> dict[str, Any]:
    u = rt.universe
    deep = set(rt.builders)
    return {
        "enabled": rt.s.screener.enabled and rt.feed.dynamic,
        "ts": u.ts, "screened": u.screened, "deep": sorted(deep), "shortlist": u.shortlist,
        "rows": [{
            "symbol": r.symbol, "price": r.price, "window": r.window, "low": r.low,
            "distance_atr": round(r.distance_atr, 2), "swept": r.swept,
            "turnover_m": round(r.turnover_24h / 1e6, 1), "deep": r.symbol in deep,
        } for r in u.rows[:50]],
    }  # fmt: skip


def events_view(rt: Runtime) -> list[dict[str, Any]]:
    return [{"ts": e.ts, "kind": e.kind, "data": e.data} for e in reversed(rt.events)]


# ----------------------------------------------------------------------------- server


class Api:
    def __init__(self, rt: Runtime, token: str) -> None:
        self.rt = rt
        self.token = token
        self.instance_id = secrets.token_hex(8)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status, ctype, body = await self._dispatch(reader)
        except TimeoutError:
            status, ctype, body = 408, "application/json", dumps({"error": "request timeout"})
        except Exception as exc:  # the dashboard shows the reason (token-protected, localhost)
            log.exception("API error")
            err = f"internal error: {type(exc).__name__}: {exc}"[:300]
            status, ctype, body = 500, "application/json", dumps({"error": err})
        head = (
            f"HTTP/1.1 {status} {_REASONS.get(status, 'OK')}\r\n"
            f"Content-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(head.encode() + body)
        try:
            await writer.drain()
        finally:
            writer.close()

    async def _dispatch(self, reader: asyncio.StreamReader) -> tuple[int, str, bytes]:
        request_line = (await asyncio.wait_for(reader.readline(), timeout=10.0)).decode("latin-1").strip()
        req_parts = request_line.split(" ")
        if len(req_parts) < 2:
            return 400, "text/plain", b"bad request"
        method, target = req_parts[0], req_parts[1]
        headers: dict[str, str] = {}
        while True:
            line = (await asyncio.wait_for(reader.readline(), timeout=10.0)).decode("latin-1")
            if line in ("\r\n", "\n", ""):
                break
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
        try:
            length = int(headers.get("content-length", "0") or 0)
        except ValueError:
            return 400, "application/json", dumps({"error": "invalid content-length"})
        if length < 0:
            return 400, "application/json", dumps({"error": "invalid content-length"})
        if length > MAX_BODY:
            return 413, "text/plain", b"too large"
        raw = await asyncio.wait_for(reader.readexactly(length), timeout=10.0) if length else b""
        url = urlsplit(target)
        path = unquote(url.path)
        if not path.startswith("/api/"):
            return self._static(path)
        if path == "/api/health":
            return (
                200,
                "application/json",
                dumps({"ok": True, "phase": self.rt.phase, "instance": self.instance_id}),
            )
        auth = headers.get("authorization", "")
        if not hmac.compare_digest(auth, f"Bearer {self.token}"):
            return 401, "application/json", dumps({"error": "missing or wrong token"})
        query = parse_qs(url.query)
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return 400, "application/json", dumps({"error": "invalid JSON"})
            if not isinstance(parsed, dict):
                return 400, "application/json", dumps({"error": "JSON body must be an object"})
            payload = parsed
        else:
            payload = {}
        route_timeout = 300.0 if path in ("/api/cache/download", "/api/backtest/run") else 10.0
        return await asyncio.wait_for(self._route(method, path, query, payload), timeout=route_timeout)

    async def _route(
        self, method: str, path: str, query: dict[str, list[str]], payload: dict[str, Any]
    ) -> tuple[int, str, bytes]:
        rt, eng = self.rt, self.rt.engine
        parts = path.strip("/").split("/")[1:]

        def ok(obj: Any) -> tuple[int, str, bytes]:
            return 200, "application/json", dumps(obj)

        def bad(msg: str, code: int = 400) -> tuple[int, str, bytes]:
            return code, "application/json", dumps({"error": msg})

        if method == "GET":
            if parts == ["status"]:
                return ok(status_view(rt))
            if parts == ["scanner"]:
                return ok(scanner_view(rt))
            if len(parts) == 2 and parts[0] == "symbol":
                view = symbol_view(rt, parts[1].upper())
                return ok(view) if view else bad("unknown symbol", 404)
            if parts == ["external"]:
                try:
                    days = int(query.get("days", ["7"])[0])
                except ValueError:
                    return bad("days must be an integer")
                return ok(external_view(rt, max(1, min(days, 365))))
            if parts == ["trades"]:
                try:
                    days = int(query.get("days", ["7"])[0])
                except ValueError:
                    return bad("days must be an integer")
                return ok(trades_view(rt, max(1, min(days, 365))))
            if parts == ["events"]:
                return ok(events_view(rt))
            if parts == ["universe"]:
                return ok(universe_view(rt))
            if parts == ["arena"]:
                from orderflow.runtime.arena_api import get_arena_payload
                return ok(get_arena_payload(rt))
            if parts == ["cache", "status"]:
                from orderflow.runtime.arena_api import get_cache_status
                return ok(get_cache_status(rt))
            if len(parts) == 2 and parts[0] == "jobs":
                from orderflow.runtime.arena_api import get_job_status
                job = get_job_status(parts[1])
                return ok(job) if job is not None else bad("unknown job", 404)
            if parts == ["gh"]:
                return await gh_view(rt)
            if parts == ["diagnostics"]:
                return ok(diagnostics_view(rt))
            if parts == ["recording"]:
                rec = getattr(rt, "recorder", None)
                return ok(rec.stats(datetime.now(UTC)) if rec else {"enabled": False})
            if parts == ["diagnostics", "file"]:
                export = diagnostics.export_path(rt.data_dir, query.get("name", [""])[0])
                if export is None:
                    return bad("no such export", 404)
                return 200, "application/zip", export.read_bytes()
            if parts == ["gh", "report"]:
                name = query.get("name", [""])[0]
                return await gh_call(lambda: gh_client(rt).report(name))
            if parts == ["backtest", "last"]:
                from orderflow.runtime.arena_api import get_last_backtest_report
                return ok(get_last_backtest_report(rt))
            return bad("not found", 404)
        if method != "POST":
            return bad("method not allowed", 405)
        if parts == ["recording", "upload"]:
            rec = getattr(rt, "recorder", None)
            if rec is None:
                return bad("recording is off (it only runs on real market data)")
            up = GitHubUploads(rt.s.github)
            if not up.configured:
                return bad("Add a GitHub token in Settings to upload recordings.")
            n = await rec.upload(up, datetime.now(UTC))
            if rec.last_error:
                return bad(rec.last_error)
            return ok({"uploaded": n})
        if parts == ["diagnostics", "export"]:
            app_info = {k: str(v)[:80] for k, v in payload.items() if k in ("app_version", "build")}
            built = await asyncio.to_thread(diagnostics.build_export, rt, app_info)
            return ok({"name": built.name, "size": built.stat().st_size, "path": str(built)})
        if parts == ["diagnostics", "upload"]:
            to_send = diagnostics.export_path(rt.data_dir, str(payload.get("name") or ""))
            if to_send is None:
                return bad("no such export", 404)
            branch = rt.s.diagnostics.upload_branch
            up = GitHubUploads(rt.s.github)
            return await gh_call(lambda: _upload_export(up, to_send, branch))
        if parts == ["gh", "run"]:
            gh_syms = payload.get("symbols")
            if not isinstance(gh_syms, list) or not all(isinstance(x, str) for x in gh_syms):
                return bad("symbols must be a list of strings")
            days_raw = payload.get("days")
            try:
                gh_days = int(days_raw) if days_raw not in (None, "") else None
            except (TypeError, ValueError):
                return bad("days must be an integer")
            return await gh_call(lambda: gh_client(rt).start(
                gh_syms, gh_days, payload.get("start") or None, payload.get("end") or None,
                str(payload.get("profile") or "standard"), gh_profiles(rt), gh_account(rt),
                str(payload.get("source") or "") or None,
            ))  # fmt: skip
        if parts == ["gh", "search"]:
            raw_budget = payload.get("budget")
            try:
                budget = int(raw_budget) if raw_budget not in (None, "") else None
            except (TypeError, ValueError):
                return bad("budget must be an integer")
            cfg_name = str(payload.get("config") or "orderflow")
            return await gh_call(lambda: gh_client(rt).start_search(cfg_name, budget))
        if parts == ["gh", "democheck"]:
            from orderflow.runtime import demo_check

            try:
                check_days = int(payload.get("days") or 7)
            except (TypeError, ValueError):
                return bad("days must be an integer")
            return await gh_call(lambda: demo_check.start(rt, check_days, gh_account(rt)))
        if parts == ["arena", "toggle"]:
            from orderflow.runtime.arena_api import toggle_arena_strategy
            return ok(
                toggle_arena_strategy(
                    rt, str(payload.get("strategy", "")), bool(payload.get("enabled", True))
                )
            )
        if parts == ["arena", "all"]:
            from orderflow.runtime.arena_api import set_all_arena_strategies
            return ok(set_all_arena_strategies(rt, bool(payload.get('enabled', True)), bool(payload.get('keep_primary', False))))
        if parts == ["arena", "mode"]:
            from orderflow.runtime.arena_api import set_arena_mode
            return ok(set_arena_mode(rt, payload.get('multi_strategy_live'), payload.get('fast_start_from_cache')))
        if parts == ["arena", "reset"]:
            from orderflow.runtime.arena_api import reset_arena_strategy
            return ok(await reset_arena_strategy(rt, str(payload.get("strategy", ""))))
        if parts == ["cache", "download"]:
            from orderflow.runtime.arena_api import trigger_cache_download
            syms = payload.get("symbols")
            if syms is not None and not isinstance(syms, list):
                return bad("symbols must be a list")
            try:
                days = int(payload.get("days", 30))
            except (TypeError, ValueError):
                return bad("days must be an integer")
            return ok(await trigger_cache_download(rt, syms, days))
        if parts == ["cache", "start"]:
            from orderflow.runtime.arena_api import start_cache_download_job
            syms = payload.get('symbols')
            if syms is not None and not isinstance(syms, list):
                return bad("symbols must be a list")
            try:
                days = int(payload.get('days', 30))
            except (TypeError, ValueError):
                return bad("days must be an integer")
            return ok(await start_cache_download_job(rt, syms, days, str(payload.get('universe', 'custom'))))
        if parts == ["backtest", "start"]:
            from orderflow.runtime.arena_api import start_backtest_job
            syms = payload.get('symbols')
            if syms is not None and not isinstance(syms, list):
                return bad("symbols must be a list")
            strats = payload.get('strategies')
            if strats is not None and not isinstance(strats, list):
                return bad("strategies must be a list")
            try:
                days = int(payload.get('days', 21))
            except (TypeError, ValueError):
                return bad("days must be an integer")
            return ok(
                await start_backtest_job(
                    rt, syms, days, strats, bool(payload.get('demo', False)),
                    str(payload.get('universe', 'custom')), bool(payload.get('auto_download', False)),
                )
            )
        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "cancel":
            from orderflow.runtime.arena_api import cancel_job
            return ok(cancel_job(parts[1]))
        if parts == ["backtest", "run"]:
            from orderflow.runtime.arena_api import run_backtest_payload
            syms = payload.get("symbols")
            if syms is not None and not isinstance(syms, list):
                return bad("symbols must be a list")
            strats = payload.get("strategies")
            if strats is not None and not isinstance(strats, list):
                return bad("strategies must be a list")
            try:
                days = int(payload.get("days", 21))
            except (TypeError, ValueError):
                return bad("days must be an integer")
            return ok(
                await run_backtest_payload(rt, syms, days, strats, bool(payload.get("demo", False)))
            )
        if eng is None:
            return bad("method not allowed", 405)
        if parts == ["kill"]:
            await eng.engage_kill_switch(str(payload.get("reason", "manual (app)")))
            return ok({"kill_switch": True})
        if parts == ["kill", "release"]:
            eng.release_kill_switch()
            return ok({"kill_switch": False})
        if len(parts) == 2 and parts[0] == "approve":
            done, msg = await rt.approve(parts[1])
            return ok({"ok": done, "message": msg}) if done else bad(msg, 409)
        if len(parts) == 2 and parts[0] == "reject":
            return ok({"ok": rt.reject(parts[1])})
        if len(parts) == 2 and parts[0] == "unblock":
            eng.unblock(parts[1].upper())
            return ok({"ok": True})
        if len(parts) == 2 and parts[0] == "flatten":
            trade = eng.trades.get(parts[1])
            if trade is None:
                return bad("no such open trade", 404)
            await eng.flatten(trade, "manual (app)")
            return ok({"ok": True})
        return bad("not found", 404)

    def _static(self, path: str) -> tuple[int, str, bytes]:
        if path in ("", "/"):
            rel = "index.html"
        elif path in ("/arena", "/arena/"):
            rel = "arena.html"
        else:
            rel = path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if STATIC_DIR.resolve() not in target.parents or not target.is_file():
            return 404, "text/plain", b"not found"
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return 200, ctype, target.read_bytes()


_REASONS = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    408: "Request Timeout",
    409: "Conflict",
    413: "Payload Too Large",
    500: "Internal Server Error",
}


def api_token(rt: Runtime) -> str:
    token = os.environ.get(rt.s.runtime.api_token_env)
    if token:
        return token
    token = secrets.token_urlsafe(24)
    os.environ[rt.s.runtime.api_token_env] = token
    return token


async def serve(rt: Runtime) -> None:
    token = api_token(rt)
    api = Api(rt, token)
    server = await asyncio.start_server(
        api.handle, rt.s.runtime.api_host, rt.s.runtime.api_port, reuse_address=True
    )
    url = f"http://{rt.s.runtime.api_host}:{rt.s.runtime.api_port}/#token={token}"
    log.info("dashboard: %s", url)
    async with server:
        await server.serve_forever()
