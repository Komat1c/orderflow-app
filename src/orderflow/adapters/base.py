"""Adapter interface and shared reconnect logic."""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from orderflow.core.config import ReconnectSettings
from orderflow.core.models import BookUpdate, Instrument, Trade

log = logging.getLogger(__name__)

TradeHandler = Callable[[Trade], Awaitable[None]]
BookHandler = Callable[[BookUpdate], Awaitable[None]]


class MarketDataAdapter(ABC):
    """A venue connection that emits normalized events.

    Adapters only translate and sequence data. They never compute signals, which keeps
    every analysis module venue-agnostic.
    """

    @abstractmethod
    async def load_instruments(self, symbols: list[str]) -> list[Instrument]:
        """Fetch tick size, lot size and minimums from the venue."""

    @abstractmethod
    async def run(self, on_trade: TradeHandler, on_book: BookHandler) -> None:
        """Stream until cancelled, reconnecting on failure."""


class Backoff:
    """Exponential reconnect backoff, reset after a healthy connection."""

    def __init__(self, settings: ReconnectSettings) -> None:
        self._s = settings
        self._current = settings.initial_backoff_s

    def reset(self) -> None:
        self._current = self._s.initial_backoff_s

    async def wait(self, reason: str) -> None:
        log.warning("reconnecting in %.1fs (%s)", self._current, reason)
        await asyncio.sleep(self._current)
        self._current = min(self._current * self._s.backoff_multiplier, self._s.max_backoff_s)
