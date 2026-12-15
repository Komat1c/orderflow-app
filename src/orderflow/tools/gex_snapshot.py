"""Fetch the Deribit options chain, print gamma exposure and optionally save a snapshot.

Run this regularly going forward if you want GEX in backtests: Deribit has no free
history, so saved snapshots are the only way to get it.

    python -m orderflow.tools.gex_snapshot --currency BTC
    python -m orderflow.tools.gex_snapshot --currency ETH --save data/gex/ETH-$(date +%Y%m%dT%H%M).json
    python -m orderflow.tools.scan_history --gex-json data/gex/BTC-....json --symbol BTCUSDT files...
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx

from orderflow.adapters.deribit import parse_book_summary
from orderflow.core.config import Settings, load_settings
from orderflow.modules.gex import GexResult, compute_gex


async def fetch_raw(settings: Settings, currency: str) -> dict[str, object]:
    cfg = settings.gex
    async with httpx.AsyncClient(
        base_url=cfg.rest_base_url, timeout=settings.data.http_timeout_s
    ) as c:
        summary = await c.get(
            cfg.book_summary_path, params={"currency": currency, "kind": "option"}
        )
        summary.raise_for_status()
        index = await c.get(cfg.index_price_path, params={"index_name": f"{currency.lower()}_usd"})
        index.raise_for_status()
    return {
        "currency": currency,
        "fetched_at": datetime.now(UTC).isoformat(),
        "index_price": index.json()["result"]["index_price"],
        "result": summary.json()["result"],
    }


def gex_from_raw(
    raw: dict[str, object], settings: Settings, now: datetime | None = None
) -> GexResult:
    fetched = datetime.fromisoformat(str(raw["fetched_at"]))
    quotes = parse_book_summary(raw["result"], settings.gex.expiry_hour_utc, fetched)  # type: ignore[arg-type]
    at = now or fetched
    return compute_gex(
        str(raw["currency"]), quotes, Decimal(str(raw["index_price"])), at, settings.gex
    )


def load_gex_snapshot(path: Path, settings: Settings) -> GexResult:
    return gex_from_raw(json.loads(path.read_text(encoding="utf-8")), settings)


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--config", default="config/settings.yaml")
    p.add_argument("--currency", default="BTC", choices=["BTC", "ETH"])
    p.add_argument("--save", type=Path, help="write the raw snapshot to this JSON file")
    args = p.parse_args()
    settings = load_settings(args.config)
    raw = asyncio.run(fetch_raw(settings, args.currency))
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(json.dumps(raw), encoding="utf-8")
    gex = gex_from_raw(raw, settings)
    for line in gex.describe(gex.spot):
        print(line)
    print("largest strikes (net, USD per 1%):")
    for s in gex.top_strikes:
        print(
            f"  {s.strike:>10}  {s.net / 1e6:+8.1f}M  (calls {s.call_gex / 1e6:+.1f}M, "
            f"puts {s.put_gex / 1e6:+.1f}M)"
        )


if __name__ == "__main__":
    main()
