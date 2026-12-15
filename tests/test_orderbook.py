from __future__ import annotations

from decimal import Decimal

from orderflow.core.models import BookLevel, BookUpdate
from orderflow.core.orderbook import BinanceBookSync, BybitBookSync, L2Book, SyncState

from .conftest import KEY, utc

T0 = utc(2026, 1, 1)


def lv(price: str, size: str) -> BookLevel:
    return BookLevel(Decimal(price), Decimal(size))


def diff(first: int, final: int, prev: int, bids=(), asks=()) -> BookUpdate:  # type: ignore[no-untyped-def]
    return BookUpdate(KEY, T0, tuple(bids), tuple(asks), False, final, first, prev)


def snap(last_id: int) -> BookUpdate:
    return BookUpdate(KEY, T0, (lv("100", "1"), lv("99", "2")), (lv("101", "3"),), True, last_id)


def test_l2_book_basics() -> None:
    book = L2Book(KEY)
    book.apply_snapshot(snap(5))
    assert book.best_bid() == lv("100", "1") and book.best_ask() == lv("101", "3")
    book.apply_delta(diff(6, 6, 5, bids=[lv("100", "0"), lv("100.5", "4")]))
    assert book.best_bid() == lv("100.5", "4")
    assert book.size_at(Decimal(100)) == 0
    bids, _asks = book.top(5)
    assert [b.price for b in bids] == [Decimal("100.5"), Decimal(99)]
    assert not book.is_crossed()


def test_binance_sync_applies_buffered_diffs_after_snapshot() -> None:
    sync = BinanceBookSync(L2Book(KEY), max_buffer=100)
    sync.on_diff(diff(1, 4, 0))  # stale: u < lastUpdateId
    sync.on_diff(diff(5, 12, 4, bids=[lv("100", "9")]))  # straddles snapshot id 10
    sync.on_diff(diff(13, 15, 12, asks=[lv("101", "0")]))
    assert sync.state is SyncState.WAITING_FOR_SNAPSHOT
    assert sync.on_snapshot(snap(10)) is SyncState.LIVE
    assert sync.book.size_at(Decimal(100)) == Decimal(9)
    assert sync.book.best_ask() is None
    assert sync.book.last_update_id == 15
    assert sync.on_diff(diff(16, 16, 15, asks=[lv("102", "1")])) is SyncState.LIVE


def test_binance_sync_detects_gap() -> None:
    sync = BinanceBookSync(L2Book(KEY), max_buffer=100)
    sync.on_snapshot(snap(10))
    assert sync.on_diff(diff(9, 11, 8)) is SyncState.LIVE
    assert sync.on_diff(diff(14, 15, 13)) is SyncState.NEEDS_RESYNC  # pu 13 != 11
    sync.reset()
    assert sync.state is SyncState.WAITING_FOR_SNAPSHOT and sync.book.last_update_id is None


def test_binance_sync_rejects_first_diff_not_covering_snapshot() -> None:
    sync = BinanceBookSync(L2Book(KEY), max_buffer=100)
    sync.on_diff(diff(12, 14, 11))  # U=12 > lastUpdateId=10: we missed 11
    assert sync.on_snapshot(snap(10)) is SyncState.NEEDS_RESYNC


def test_bybit_sync() -> None:
    sync = BybitBookSync(L2Book(KEY))
    assert sync.on_message(diff(0, 5, 0)) is SyncState.WAITING_FOR_SNAPSHOT
    assert sync.on_message(snap(10)) is SyncState.LIVE
    sync.on_message(diff(0, 9, 0, bids=[lv("100", "7")]))  # stale, ignored
    assert sync.book.size_at(Decimal(100)) == Decimal(1)
    sync.on_message(diff(0, 11, 0, bids=[lv("100", "7")]))
    assert sync.book.size_at(Decimal(100)) == Decimal(7)
    sync.on_message(BookUpdate(KEY, T0, (lv("50", "1"),), (lv("51", "1"),), False, 1))
    assert sync.book.best_bid() == lv("50", "1")  # u == 1 is a venue reset
