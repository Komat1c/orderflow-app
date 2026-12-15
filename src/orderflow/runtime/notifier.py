"""Telegram alerts.

Set two environment variables (names configurable in ``alerts``):
  TELEGRAM_BOT_TOKEN  from @BotFather
  TELEGRAM_CHAT_ID    your chat id (message the bot, then open
                      https://api.telegram.org/bot<token>/getUpdates to read it)

Messages are queued and sent by a background task, so a slow or failing Telegram never
blocks trading. Without the variables, alerts are logged and dropped.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

from orderflow.core.config import AlertSettings

log = logging.getLogger(__name__)
TELEGRAM_API = "https://api.telegram.org"


def format_event(kind: str, data: dict[str, Any]) -> str:
    sym = data.get("symbol", "")
    if kind == "trade_submitted":
        return (
            f"🟦 {sym} LONG submitted: qty {data.get('qty')} @ ~{data.get('entry')}, "
            f"stop {data.get('stop')}, targets {', '.join(data.get('targets', []))} "
            f"(score {data.get('score')})"
        )
    if kind == "trade_opened":
        return f"✅ {sym} filled {data.get('qty')} @ {data.get('avg_entry')}"
    if kind == "target_hit":
        return f"🎯 {sym} target {data.get('targets_hit')} hit @ {data.get('price')}"
    if kind == "trade_closed":
        return f"⏹ {sym} closed ({data.get('reason')}): net {data.get('net_pnl')}"
    if kind == "trade_refused":
        return f"⛔ {sym} setup refused: {'; '.join(data.get('reasons', []))}"
    if kind == "approval_needed":
        return (
            f"❓ {sym} setup needs approval in the app (score {data.get('score')}, "
            f"R:R {data.get('rr')}), expires in {data.get('expires_s')}s"
        )
    if kind in ("stop_failed", "critical"):
        return f"🚨 {sym} {kind.upper()}: {data.get('message') or data.get('reason')}"
    if kind == "kill_switch":
        state = "ENGAGED" if data.get("engaged") else "released"
        return f"🛑 Kill switch {state}" + (f": {data.get('reason')}" if data.get("reason") else "")
    if kind == "daily_loss_limit":
        return f"📉 Daily loss limit hit (equity {data.get('equity')}): flattening"
    if kind == "orphan_position":
        return f"⚠️ {sym}: position {data.get('qty')} not opened by the bot. Symbol blocked."
    if kind == "reconciled":
        return "🔄 Reconciled with exchange:\n" + "\n".join(data.get("actions", []))
    if kind == "runtime_started":
        return f"▶️ Bot started ({data.get('mode')}, {data.get('feed')}): {', '.join(data.get('symbols', []))}"
    if kind == "feed_error":
        return f"⚠️ Market data problem: {data.get('error')}"
    return f"{kind}: {data}"


class TelegramNotifier:
    def __init__(self, cfg: AlertSettings, client: httpx.AsyncClient | None = None) -> None:
        self._cfg = cfg
        self._token = os.environ.get(cfg.telegram_token_env)
        self._chat = os.environ.get(cfg.telegram_chat_id_env)
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=500)
        self._client = client
        self.sent = 0
        if not self.enabled:
            log.info(
                "Telegram alerts disabled (%s / %s not set)",
                cfg.telegram_token_env,
                cfg.telegram_chat_id_env,
            )

    @property
    def enabled(self) -> bool:
        return bool(self._token and self._chat)

    def notify(self, kind: str, data: dict[str, Any]) -> None:
        """Non-blocking: queue a message if this event type is configured."""
        if kind not in self._cfg.events or not self.enabled:
            return
        try:
            self._queue.put_nowait(format_event(kind, data))
        except asyncio.QueueFull:
            log.warning("alert queue full; dropping %s", kind)

    async def run(self) -> None:
        if not self.enabled:
            return
        client = self._client or httpx.AsyncClient(base_url=TELEGRAM_API, timeout=10.0)
        while True:
            text = await self._queue.get()
            try:
                resp = await client.post(
                    f"/bot{self._token}/sendMessage",
                    json={"chat_id": self._chat, "text": text[:4000]},
                )
                resp.raise_for_status()
                self.sent += 1
            except httpx.HTTPError as exc:
                log.warning("Telegram send failed: %s", exc)
            await asyncio.sleep(self._cfg.min_interval_s)
