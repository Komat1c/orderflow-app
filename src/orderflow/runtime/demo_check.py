"""Demo vs backtest, from the phone: send the bot's closed trades for a trade-by-trade check.

The app writes its closed trades of the last few days, the strategies they came from, its
own settings file and the exchange's tick sizes to ``reconcile/<stamp>.json`` on the
GitHub ``diagnostics`` branch, then starts the Backtest workflow on Bybit's own trades for
those coins and days (``orderflow.backtest.reconcile`` compares them). Only complete days
are checked: Bybit publishes a day's trades the next day.

Nothing secret is sent: the settings file holds choices (coins, sizes, strategies), never
API keys, and it is passed through the diagnostics redaction anyway.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from orderflow.runtime import diagnostics
from orderflow.runtime.github_backtest import GitHubError, GitHubUploads

if TYPE_CHECKING:
    from orderflow.runtime.service import Runtime

SCHEMA_VERSION = 1


def _s(x: Any) -> str | None:
    return None if x is None else str(x)


def build_payload(rt: Runtime, days: int, now: datetime) -> dict[str, Any]:
    """The closed trades created on complete Cairo sessions within the last ``days``."""
    if rt.engine is None:
        raise GitHubError("The trading engine is not running.")
    cal = rt.cal
    today = cal.session_date(now)
    last_day = today - timedelta(days=1)  # Bybit publishes a day's trades the next day
    first_day = today - timedelta(days=days)
    lo, hi = cal.session(first_day).start, cal.session(last_day).end
    trades = [
        t for t in rt.engine.store.trades_since(lo)
        if lo <= t.created_ts < hi and t.closed_ts is not None and t.filled_qty
    ]  # fmt: skip
    overrides = ""
    path = getattr(rt, "overrides_path", None)
    if path is not None and path.exists():
        overrides = diagnostics.redact(path.read_text(encoding="utf-8"))
    syms = {t.symbol for t in trades}
    return {
        "version": SCHEMA_VERSION,
        "created": now.isoformat(),
        "venue": rt.venue.value,
        "account": "practice" if rt.practice_account() else rt.s.app.mode.value,
        "first": first_day.isoformat(),
        "last": last_day.isoformat(),
        "overrides_yaml": overrides,
        "instruments": {
            s: {
                "tick_size": str(i.tick_size),
                "lot_size": str(i.lot_size),
                "min_notional": str(i.min_notional),
            }
            for s, i in rt.instruments.items()
            if s in syms
        },
        "trades": [
            {
                "trade_id": t.trade_id,
                "symbol": t.symbol,
                "strategy": getattr(t, "strategy", "standard"),
                "created": t.created_ts.isoformat(),
                "closed": t.closed_ts.isoformat() if t.closed_ts else None,
                "entry_ref": str(t.entry_ref),
                "entry": _s(t.avg_entry),
                "qty": str(t.filled_qty),
                "risk_per_unit": str(t.risk_per_unit),
                "net_pnl": str(t.net_pnl),
                "fees": str(t.fees),
                "exit_reason": t.exit_reason,
                "score": round(t.score, 3),
            }
            for t in trades
        ],
    }


def pick(payload: dict[str, Any], max_symbols: int) -> tuple[list[str], list[str]]:
    """The most-traded coins (GitHub runs are limited) and the strategies they used."""
    counts = Counter(t["symbol"] for t in payload["trades"])
    symbols = [s for s, _ in counts.most_common(max_symbols)]
    strategies = sorted({t["strategy"] for t in payload["trades"] if t["symbol"] in symbols})
    return symbols, strategies


async def start(rt: Runtime, days: int, account: str | None) -> dict[str, Any]:
    if not 1 <= days <= 30:
        raise GitHubError("Check 1 to 30 days.")
    now = datetime.now(UTC)
    payload = build_payload(rt, days, now)
    if not payload["trades"]:
        raise GitHubError(
            f"No closed bot trades from complete days in the last {days} days (today is "
            "checked tomorrow, once Bybit publishes its trades)."
        )
    symbols, strategies = pick(payload, rt.s.github.max_symbols)
    payload["trades"] = [t for t in payload["trades"] if t["symbol"] in symbols]
    up = GitHubUploads(rt.s.github)
    path = f"reconcile/demo-{now:%Y%m%d-%H%M%S}.json"
    await up.put_file(
        path, json.dumps(payload, indent=1).encode("utf-8"), f"Demo trades {path}",
        rt.s.diagnostics.upload_branch,
    )  # fmt: skip
    first, last = date.fromisoformat(payload["first"]), date.fromisoformat(payload["last"])
    started = await up.start_demo_check(path, symbols, first, last, strategies, account)
    return {**started, "trades": len(payload["trades"]), "path": path}
