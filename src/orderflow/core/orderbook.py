"""Local L2 order book plus venue-specific sequence synchronizers.

A local book is only trustworthy if every diff is applied in order with no gaps. Each
synchronizer enforces its venue's documented sequencing rules and reports
``NEEDS_RESYNC`` instead of silently drifting. The caller then fetches a fresh snapshot.
"""

from __future__ import annotations

import logging
from collections import deque
from decimal import Decimal
from enum import Enum

from sortedcontainers import SortedDict

from orderflow.core.models import ZERO, BookLevel, BookUpdate

log = logging.getLogger(__name__)


class L2Book:
    """Price-level book. Bids and asks are kept sorted; best price is O(1)."""

    def __init__(self, instrument_key: str) -> None:
        self.instrument_key = instrument_key
        self._bids: SortedDict = SortedDict()  # ascending; best bid = last
        self._asks: SortedDict = SortedDict()  # ascending; best ask = first
        self.last_update_id: int | None = None

    def clear(self) -> None:
        self._bids.clear()
        self._asks.clear()
        self.last_update_id = None

    @staticmethod
    def _apply_side(side: SortedDict, levels: tuple[BookLevel, ...]) -> None:
        for lvl in levels:
            if lvl.size == ZERO:
                side.pop(lvl.price, None)
            else:
                side[lvl.price] = lvl.size

    def apply_snapshot(self, update: BookUpdate) -> None:
        self.clear()
        self._apply_side(self._bids, update.bids)
        self._apply_side(self._asks, update.asks)
        self.last_update_id = update.final_update_id

    def apply_delta(self, update: BookUpdate) -> None:
        self._apply_side(self._bids, update.bids)
        self._apply_side(self._asks, update.asks)
        self.last_update_id = update.final_update_id

    def best_bid(self) -> BookLevel | None:
        if not self._bids:
            return None
        price, size = self._bids.peekitem(-1)
        return BookLevel(price, size)

    def best_ask(self) -> BookLevel | None:
        if not self._asks:
            return None
        price, size = self._asks.peekitem(0)
        return BookLevel(price, size)

    def top(self, levels: int) -> tuple[list[BookLevel], list[BookLevel]]:
        """Best ``levels`` bids (high to low) and asks (low to high)."""
        bids = [BookLevel(p, s) for p, s in reversed(self._bids.items()[-levels:])]
        asks = [BookLevel(p, s) for p, s in self._asks.items()[:levels]]
        return bids, asks

    def size_at(self, price: Decimal) -> Decimal:
        return self._bids.get(price) or self._asks.get(price) or ZERO

    def is_crossed(self) -> bool:
        bb, ba = self.best_bid(), self.best_ask()
        return bb is not None and ba is not None and bb.price >= ba.price


class SyncState(str, Enum):
    WAITING_FOR_SNAPSHOT = "waiting_for_snapshot"
    LIVE = "live"
    NEEDS_RESYNC = "needs_resync"


class BinanceBookSync:
    """Binance USD-M futures diff-depth synchronization.

    Documented procedure:
      1. Buffer stream events, then fetch a REST snapshot (``lastUpdateId``).
      2. Drop buffered events with ``u < lastUpdateId``.
      3. The first applied event must satisfy ``U <= lastUpdateId <= u``.
      4. Every later event must have ``pu`` equal to the previous event's ``u``.
    """

    def __init__(self, book: L2Book, max_buffer: int) -> None:
        self.book = book
        self.state = SyncState.WAITING_FOR_SNAPSHOT
        self._buffer: deque[BookUpdate] = deque(maxlen=max_buffer)
        self._first_applied = False

    def reset(self) -> None:
        self.book.clear()
        self._buffer.clear()
        self._first_applied = False
        self.state = SyncState.WAITING_FOR_SNAPSHOT

    def on_diff(self, update: BookUpdate) -> SyncState:
        if self.state is SyncState.WAITING_FOR_SNAPSHOT:
            if len(self._buffer) == self._buffer.maxlen:
                log.warning("%s: depth buffer full; oldest diffs dropped", self.book.instrument_key)
            self._buffer.append(update)
            return self.state
        if self.state is SyncState.NEEDS_RESYNC:
            return self.state
        self._apply(update)
        return self.state

    def on_snapshot(self, snapshot: BookUpdate) -> SyncState:
        self.book.apply_snapshot(snapshot)
        self._first_applied = False
        self.state = SyncState.LIVE
        last_id = snapshot.final_update_id
        pending = [u for u in self._buffer if u.final_update_id >= last_id]
        self._buffer.clear()
        for update in pending:
            self._apply(update)
            if self.state is SyncState.NEEDS_RESYNC:
                break
        return self.state

    def _apply(self, update: BookUpdate) -> None:
        last = self.book.last_update_id
        assert last is not None
        if not self._first_applied:
            first_id = update.first_update_id
            if update.final_update_id < last:
                return  # stale, already covered by snapshot
            straddles = first_id is not None and first_id <= last <= update.final_update_id
            contiguous = update.prev_final_update_id == last
            if not (straddles or contiguous):
                self._fail(
                    f"first diff U={first_id} u={update.final_update_id} "
                    f"pu={update.prev_final_update_id} vs snapshot {last}"
                )
                return
            self._first_applied = True
        elif update.prev_final_update_id != last:
            self._fail(f"gap: pu={update.prev_final_update_id} != last u={last}")
            return
        self.book.apply_delta(update)

    def _fail(self, reason: str) -> None:
        log.warning("%s: book out of sync (%s); resync required", self.book.instrument_key, reason)
        self.state = SyncState.NEEDS_RESYNC


class BybitBookSync:
    """Bybit v5 orderbook: snapshot then deltas over the same websocket topic.

    A delta's ``u`` must be greater than the last applied ``u``. ``u == 1`` or a new
    snapshot message means the venue reset the book: we replace it entirely.
    """

    def __init__(self, book: L2Book) -> None:
        self.book = book
        self.state = SyncState.WAITING_FOR_SNAPSHOT

    def on_message(self, update: BookUpdate) -> SyncState:
        if update.is_snapshot or update.final_update_id == 1:
            self.book.apply_snapshot(update)
            self.state = SyncState.LIVE
            return self.state
        if self.state is not SyncState.LIVE:
            return self.state
        last = self.book.last_update_id
        if last is not None and update.final_update_id <= last:
            log.debug("%s: stale delta u=%s", self.book.instrument_key, update.final_update_id)
            return self.state
        self.book.apply_delta(update)
        return self.state
