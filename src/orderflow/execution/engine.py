"""Module 9: execution engine (order management for bracket trades).

Lifecycle of a long trade
-------------------------
1. ``submit(signal)``: risk gates and sizing, then a MARKET buy (the entry).
2. On every entry fill, partial or not, a reduce-only STOP_MARKET sell for the filled
   quantity is placed at once, so filled exposure is never unprotected. A resize places the
   new stop *before* cancelling the old one, so there is no unprotected gap.
3. When the entry is done, reduce-only LIMIT sells are placed at each target, splitting
   the filled quantity by the planned allocations (rounded to lots; the remainder goes to the
   last target).
4. A target fill shrinks the stop to the remaining quantity. After
   ``move_stop_to_breakeven_after_targets`` targets, the stop moves to entry plus a small
   offset.
5. When the position reaches zero (stop, last target, or flatten), every remaining order is
   cancelled and the trade is closed.

Failure handling
----------------
* Entry rejected or expired with nothing filled: the trade fails cleanly. Entry not
  done after ``entry_timeout_s``: the remainder is cancelled and the filled part managed.
* Stop rejected or expired while a position is open: flatten immediately (market,
  reduce-only).
* Flatten rejected: engage the kill switch and raise a critical event. A human is needed.
* Fills we cannot attribute to an order (live: a triggered algo stop can come back under a
  new order id) reduce the matching trade as a stop exit.
* ``reconcile()`` runs at start-up and every ``reconcile_interval_s``. The exchange
  is the source of truth: positions closed while offline close the trade; missing stops
  and targets are re-placed; quantity mismatches are adopted; positions we did not open
  are reported (and blocked or flattened); stray orders carrying our prefix are cancelled.

Risk state (kill switch, blocked symbols, daily stats) is persisted in the store.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

from orderflow.core.config import DailyLossAction, EntryMode, OrphanAction, Settings
from orderflow.core.models import ZERO, Instrument, Side
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.broker import Broker
from orderflow.execution.models import (
    ManagedTrade,
    OrderKind,
    OrderRequest,
    OrderRole,
    OrderState,
    OrderStatus,
    OrderUpdate,
    PlannedTarget,
    TradeState,
)
from orderflow.execution.risk import (
    DayStats,
    NewsEvent,
    floor_to_lot,
    size_position,
    trade_gates,
)
from orderflow.execution.store import StateStore
from orderflow.modules.scoring import TradeSignal

log = logging.getLogger("orderflow.execution")
EventHandler = Callable[[str, dict[str, Any]], None]


class ExecutionEngine:
    def __init__(
        self,
        settings: Settings,
        broker: Broker,
        store: StateStore,
        instruments: dict[str, Instrument],
        calendar: SessionCalendar,
        news: list[NewsEvent] | None = None,
        clock: Callable[[], datetime] | None = None,
        on_event: EventHandler | None = None,
    ) -> None:
        self.s = settings
        self.cfg = settings.execution
        self.broker = broker
        self.store = store
        self.instruments = instruments
        self.calendar = calendar
        self.news = news or []
        self._clock = clock or (lambda: datetime.now(UTC))
        self._on_event = on_event
        self.trades: dict[str, ManagedTrade] = {}
        self._by_order: dict[str, str] = {}
        self._recent_closed: dict[str, ManagedTrade] = {}
        ks = store.get("kill_switch", {"engaged": False})
        self.kill_switch: bool = bool(ks["engaged"])
        self.blocked: set[str] = set(store.get("blocked_symbols", []))
        day = store.get("day")
        self.day: DayStats | None = (
            DayStats(
                datetime.fromisoformat(day["date"]).date(),
                Decimal(day["start_equity"]),
                day["trades_opened"],
                int(day.get("consecutive_losses", 0)),
            )
            if day
            else None
        )
        self._loss_flattened_on: str | None = store.get("loss_flattened_on")
        raw_last_close = store.get("last_close_ts")
        self._last_close_ts: datetime | None = (
            datetime.fromisoformat(raw_last_close) if raw_last_close else None
        )
        # symbol -> time of its last losing stop-out (persisted: survives restarts)
        self._last_stop_out: dict[str, datetime] = {
            k: datetime.fromisoformat(v) for k, v in (store.get("last_stop_out") or {}).items()
        }
        broker.set_update_handler(self.on_update)

    # ------------------------------------------------------------------ plumbing

    def now(self) -> datetime:
        return self._clock()

    def _emit(self, kind: str, **data: Any) -> None:
        log.info("%s %s", kind, data)
        if self._on_event is not None:
            self._on_event(kind, data)

    def _save(self, trade: ManagedTrade) -> None:
        self.store.save_trade(trade)

    def _save_day(self) -> None:
        if self.day is not None:
            self.store.put(
                "day",
                {
                    "date": self.day.session_date.isoformat(),
                    "start_equity": str(self.day.start_equity),
                    "trades_opened": self.day.trades_opened,
                    "consecutive_losses": self.day.consecutive_losses,
                },
            )

    async def start(self) -> dict[str, Any]:
        for t in self.store.active_trades():
            self.trades[t.trade_id] = t
            for cid in t.orders:
                self._by_order[cid] = t.trade_id
        report = await self.reconcile()
        await self._ensure_day()
        return report

    async def _ensure_day(self) -> DayStats:
        today = self.calendar.session_date(self.now())
        if self.day is None or self.day.session_date != today:
            self.day = DayStats(today, await self.broker.equity())
            self._save_day()
            self._emit("new_session", date=str(today), start_equity=str(self.day.start_equity))
        return self.day

    # ------------------------------------------------------------------ entries

    async def submit(
        self,
        signal: TradeSignal,
        *,
        strategy: str | None = None,
        strategy_settings: Settings | None = None,
    ) -> tuple[ManagedTrade | None, list[str]]:
        now = self.now()
        if not signal.accepted or signal.stop is None or signal.risk is None:
            return None, ["signal was rejected by scoring"]
        inst = self.instruments.get(signal.symbol)
        if inst is None:
            return None, [f"unknown instrument {signal.symbol}"]
        day = await self._ensure_day()
        equity = await self.broker.equity()
        eff = strategy_settings or self.s
        strat_name = strategy or eff.runtime.strategy
        reasons = trade_gates(
            now=now, symbol=signal.symbol, equity=equity, day=day,
            open_symbols=[t.symbol for t in self.trades.values()],
            kill_switch=self.kill_switch, blocked_symbols=sorted(self.blocked),
            news=self.news, risk=eff.risk, last_stop_out=self._last_stop_out,
            last_close_ts=self._last_close_ts,
        )  # fmt: skip
        size = size_position(
            equity, signal.entry, signal.risk, inst, eff.risk, eff.execution,
            score=signal.score, min_score=eff.scoring.min_score,
        )  # fmt: skip
        if size.risk_amount == ZERO:
            reasons.append(size.reason or "could not size position")
        if reasons:
            self._emit("trade_refused", symbol=signal.symbol, reasons=reasons)
            return None, reasons
        trade = ManagedTrade(
            trade_id=uuid.uuid4().hex[:8], symbol=signal.symbol, side=Side.BUY, created_ts=now,
            planned_qty=size.qty, entry_ref=signal.entry, stop_price=signal.stop,
            targets=[PlannedTarget(t.price, t.allocation, t.label) for t in signal.targets],
            risk_per_unit=signal.risk, score=signal.score, strategy=strat_name,
        )  # fmt: skip
        trade.log(
            now,
            f"submitted qty {size.qty} risk {size.risk_amount:.2f}"
            + (f" ({size.reason})" if size.reason else ""),
        )
        self.trades[trade.trade_id] = trade
        day.trades_opened += 1
        self._save_day()
        self._emit(
            "trade_submitted",
            trade_id=trade.trade_id,
            symbol=trade.symbol,
            strategy=trade.strategy,
            qty=str(size.qty),
            entry=str(signal.entry),
            stop=str(signal.stop),
            targets=[str(t.price) for t in signal.targets],
            score=round(signal.score, 2),
        )
        if eff.scoring.entry is EntryMode.LIMIT_POST_ONLY:
            tick = inst.tick_size
            limit_price = (signal.entry / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
            await self._place(
                trade, OrderKind.LIMIT, OrderRole.ENTRY, Side.BUY, size.qty,
                price=limit_price, post_only=True,
            )
        else:
            await self._place(trade, OrderKind.MARKET, OrderRole.ENTRY, Side.BUY, size.qty)
        return trade, []

    async def _place(
        self,
        trade: ManagedTrade,
        kind: OrderKind,
        role: OrderRole,
        side: Side,
        qty: Decimal,
        price: Decimal | None = None,
        trigger: Decimal | None = None,
        post_only: bool = False,
    ) -> OrderState:
        req = OrderRequest(
            trade.next_id(self.cfg.client_id_prefix, role),
            trade.trade_id,
            trade.symbol,
            side,
            kind,
            role,
            qty,
            price,
            trigger,
            reduce_only=role is not OrderRole.ENTRY,
            post_only=post_only,
        )
        st = OrderState(req)
        trade.orders[req.client_id] = st
        self._by_order[req.client_id] = trade.trade_id
        self._save(trade)
        await self.broker.place(req)
        return st

    async def _cancel(self, st: OrderState) -> None:
        if st.open:
            await self.broker.cancel(st.request)

    # ------------------------------------------------------------------ updates

    @staticmethod
    def _round_tick(price: Decimal, tick: Decimal) -> Decimal:
        return (price / tick).to_integral_value(rounding=ROUND_CEILING) * tick

    def _maybe_move_breakeven(self, trade: ManagedTrade, now: datetime, note: str = "") -> None:
        n = self.cfg.move_stop_to_breakeven_after_targets
        hit = sum(1 for t in trade.targets if t.filled)
        if not (n and hit >= n and not trade.breakeven and trade.avg_entry is not None):
            return
        inst = self.instruments.get(trade.symbol)
        if inst is None:
            return
        tick = inst.tick_size
        be = self._round_tick(trade.avg_entry + tick * self.cfg.breakeven_offset_ticks, tick)
        if be > trade.stop_price:
            trade.stop_price = be
            trade.breakeven = True
            suffix = f" ({note})" if note else ""
            trade.log(now, f"stop moved to breakeven {be}{suffix}")

    async def on_update(self, u: OrderUpdate) -> None:
        tid = self._by_order.get(u.client_id)
        if tid is None:
            await self._unattributed(u)
            return
        trade = self.trades.get(tid)
        if trade is None:
            # Known order for an already-closed trade (e.g. Bybit `execution` arriving
            # after `order` FILLED closed the trade): attach late fees, never misattribute.
            closed = self._recent_closed.get(tid)
            if closed is not None and u.fee != ZERO:
                st_closed = closed.orders.get(u.client_id)
                if st_closed is not None:
                    st_closed.fees += u.fee
                closed.fees += u.fee
                self._save(closed)
            return
        st = trade.orders[u.client_id]
        was_terminal = st.status.terminal
        old_filled = st.cum_filled
        role = st.request.role
        price = u.last_fill_price or u.avg_price

        # Monotonic status progression: never let a stale REST NEW or PARTIALLY_FILLED
        # revert a more advanced or terminal WebSocket status.
        defer_exit_fill = (
            role is not OrderRole.ENTRY and u.cum_filled > old_filled and price is None
        )
        if not was_terminal and not defer_exit_fill:
            if not (
                st.status is OrderStatus.PARTIALLY_FILLED
                and u.status in (OrderStatus.PENDING_NEW, OrderStatus.NEW)
            ):
                st.status = u.status

        if u.fee != ZERO:
            st.fees += u.fee
            trade.fees += u.fee
        st.reason = u.reason or st.reason

        if defer_exit_fill:
            new_fill = ZERO
        else:
            new_fill = max(u.cum_filled - old_filled, ZERO)
            st.cum_filled = max(old_filled, u.cum_filled)

        # Maintain weighted average fill price even when u.avg_price is None (Bybit execution).
        if u.avg_price is not None:
            st.avg_price = u.avg_price
        elif new_fill > ZERO and u.last_fill_price is not None:
            if st.avg_price is not None and old_filled > ZERO:
                st.avg_price = (
                    st.avg_price * old_filled + u.last_fill_price * new_fill
                ) / (old_filled + new_fill)
            else:
                st.avg_price = u.last_fill_price

        if role is OrderRole.ENTRY:
            await self._on_entry(trade, st, new_fill, was_terminal)
        elif new_fill > ZERO and price is not None:
            await self._on_exit_fill(trade, st, new_fill, price)
        elif not was_terminal and st.status in (OrderStatus.REJECTED, OrderStatus.EXPIRED):
            await self._on_exit_failure(trade, st)
        if trade.trade_id in self.trades:
            self._save(trade)

    async def _on_entry(
        self, trade: ManagedTrade, st: OrderState, new_fill: Decimal, was_terminal: bool
    ) -> None:
        now = self.now()
        if new_fill > ZERO:
            trade.filled_qty = st.cum_filled
            trade.avg_entry = st.avg_price
            trade.open_qty += new_fill
            trade.state = TradeState.OPEN
            trade.log(now, f"entry fill {new_fill} @ {st.avg_price}")
            if trade.avg_entry is not None and trade.avg_entry <= trade.stop_price:
                await self.flatten(trade, f"entry filled at {trade.avg_entry}, at or below stop")
                return
            await self._sync_stop(trade)
        elif st.avg_price is not None and trade.open_qty == trade.filled_qty > ZERO:
            trade.avg_entry = st.avg_price
        if st.status.terminal and not was_terminal and trade.trade_id in self.trades:
            if trade.filled_qty == ZERO:
                trade.state = TradeState.FAILED
                await self._close(trade, f"entry {st.status.value}: {st.reason or 'no fill'}")
                return
            if trade.open_orders(OrderRole.FLATTEN):
                return
            self._emit(
                "trade_opened",
                trade_id=trade.trade_id,
                symbol=trade.symbol,
                qty=str(trade.filled_qty),
                avg_entry=str(trade.avg_entry),
            )
            await self._place_targets(trade)

    async def _sync_stop(self, trade: ManagedTrade) -> None:
        """One stop for exactly the open quantity at the current stop price."""
        stops = trade.open_orders(OrderRole.STOP)
        want = trade.open_qty
        if want <= ZERO:
            for s in stops:
                await self._cancel(s)
            return
        if (
            len(stops) == 1
            and stops[0].remaining == want
            and stops[0].request.trigger == trade.stop_price
        ):
            return
        new_stop = await self._place(
            trade, OrderKind.STOP_MARKET, OrderRole.STOP, Side.SELL, want, trigger=trade.stop_price
        )
        if trade.trade_id not in self.trades or trade.open_qty <= ZERO:
            return
        if new_stop.status is OrderStatus.PENDING_NEW:
            # Network error: outcome unknown. Keep existing stops until reconciliation resolves.
            trade.log(self.now(), f"stop {new_stop.request.client_id} pending; keeping old stop(s)")
            return
        if not new_stop.open:
            alive = [s for s in stops if s.open]
            if not alive:
                return  # already flattened by _on_exit_failure
            covered = sum((s.remaining for s in alive), ZERO)
            if covered < trade.open_qty:
                self._emit(
                    "stop_failed",
                    trade_id=trade.trade_id,
                    symbol=trade.symbol,
                    reason=new_stop.reason or "replacement stop rejected while under-protected",
                )
                await self.flatten(
                    trade, f"stop resize {new_stop.status.value}: {new_stop.reason}"
                )
            else:
                # Existing reduce-only stop still covers the full open position: keep it active.
                self._emit(
                    "stop_failed",
                    trade_id=trade.trade_id,
                    symbol=trade.symbol,
                    reason=f"new stop rejected ({new_stop.reason}); keeping existing stop",
                )
            return
        for s in stops:  # new stop acknowledged; now remove the old ones
            await self._cancel(s)

    async def _place_targets(self, trade: ManagedTrade) -> None:
        for o in trade.open_orders(OrderRole.TARGET):
            await self._cancel(o)
        pending = [t for t in trade.targets if not t.filled]
        if not pending or trade.open_qty <= ZERO:
            return
        lot = self.instruments[trade.symbol].lot_size
        total_alloc = sum(t.allocation for t in pending)
        left = trade.open_qty
        plan: list[tuple[PlannedTarget, Decimal]] = []
        for i, t in enumerate(pending):
            q = (
                left
                if i == len(pending) - 1
                else floor_to_lot(trade.open_qty * Decimal(str(t.allocation / total_alloc)), lot)
            )
            q = min(q, left)
            if q >= lot:
                plan.append((t, q))
                left -= q
        if left > ZERO and plan:  # rounding leftovers go to the last placed target
            last_t, last_q = plan[-1]
            plan[-1] = (last_t, last_q + left)
        for t, q in plan:
            await self._place(trade, OrderKind.LIMIT, OrderRole.TARGET, Side.SELL, q, price=t.price)

    async def _on_exit_fill(
        self, trade: ManagedTrade, st: OrderState, qty: Decimal, price: Decimal
    ) -> None:
        now = self.now()
        entry = trade.avg_entry or trade.entry_ref
        pnl = qty * (price - entry)
        trade.realized_pnl += pnl
        trade.open_qty -= qty
        role = st.request.role
        trade.log(now, f"{role.value} fill {qty} @ {price} pnl {pnl:+.2f}")
        if role is OrderRole.TARGET and st.status is OrderStatus.FILLED:
            for t in trade.targets:
                if not t.filled and t.price == st.request.price:
                    t.filled = True
                    break
            hit = sum(1 for t in trade.targets if t.filled)
            self._emit(
                "target_hit",
                trade_id=trade.trade_id,
                symbol=trade.symbol,
                price=str(price),
                targets_hit=hit,
            )
            self._maybe_move_breakeven(trade, now)
        if trade.open_qty <= ZERO:
            reason = {
                OrderRole.STOP: "breakeven stop" if trade.breakeven else "stop",
                OrderRole.TARGET: "all targets",
                OrderRole.FLATTEN: "flattened",
            }[role]
            await self._close(trade, reason)
        elif role is not OrderRole.FLATTEN and not trade.open_orders(OrderRole.FLATTEN):
            await self._sync_stop(trade)

    async def _on_exit_failure(self, trade: ManagedTrade, st: OrderState) -> None:
        role = st.request.role
        trade.log(self.now(), f"{role.value} {st.status.value}: {st.reason}")
        if (
            role is OrderRole.STOP
            and trade.open_qty > ZERO
            and not trade.open_orders(OrderRole.STOP)
        ):
            self._emit(
                "stop_failed", trade_id=trade.trade_id, symbol=trade.symbol, reason=st.reason
            )
            await self.flatten(trade, f"stop {st.status.value}: {st.reason}")
        elif role is OrderRole.FLATTEN and trade.open_qty > ZERO:
            self._emit(
                "critical",
                trade_id=trade.trade_id,
                symbol=trade.symbol,
                message=f"FLATTEN FAILED ({st.reason}): position may be unprotected",
            )
            await self.engage_kill_switch(f"flatten failed on {trade.symbol}", flatten=False)

    async def _unattributed(self, u: OrderUpdate) -> None:
        if u.last_fill_qty <= ZERO or u.last_fill_price is None:
            return
        trade = next(
            (
                t
                for t in self.trades.values()
                if t.symbol == u.symbol and t.state is TradeState.OPEN
            ),
            None,
        )
        if trade is None:
            log.warning("unattributed fill %s on %s with no open trade", u.client_id, u.symbol)
            return
        # Treat as the protective stop firing (live: triggered algo orders get new ids).
        fake = OrderState(
            OrderRequest(
                u.client_id,
                trade.trade_id,
                u.symbol,
                Side.SELL,
                OrderKind.STOP_MARKET,
                OrderRole.STOP,
                u.last_fill_qty,
            ),
            OrderStatus.FILLED,
            u.last_fill_qty,
            u.last_fill_price,
            u.fee,
        )
        trade.fees += u.fee
        trade.log(self.now(), f"unattributed fill {u.client_id} treated as stop exit")
        await self._on_exit_fill(
            trade, fake, min(u.last_fill_qty, trade.open_qty), u.last_fill_price
        )
        if trade.trade_id in self.trades:
            self._save(trade)

    async def _close(self, trade: ManagedTrade, reason: str) -> None:
        for o in trade.open_orders():
            await self._cancel(o)
        if trade.state is not TradeState.FAILED:
            trade.state = TradeState.CLOSED
        trade.exit_reason = reason
        trade.closed_ts = self.now()
        if trade.state is TradeState.CLOSED and trade.filled_qty > ZERO and trade.realized_pnl == ZERO:
            try:
                settled = await self.broker.fetch_closed_pnl(
                    trade.symbol, trade.created_ts, order_link_ids=set(trade.orders)
                )
            except Exception as exc:  # noqa: BLE001 - best-effort settlement lookup
                log.warning("closed-pnl lookup failed for %s: %s", trade.symbol, exc)
                settled = None
            if settled is not None:
                trade.realized_pnl = settled.pnl + trade.fees
                trade.log(trade.closed_ts, f"exchange closedPnl settled: {settled.pnl:+.2f}")
            else:
                exit_px = next(
                    (
                        o.avg_price
                        for o in reversed(list(trade.orders.values()))
                        if o.request.role is not OrderRole.ENTRY and o.avg_price is not None
                    ),
                    None,
                )
                entry_px = trade.avg_entry or trade.entry_ref
                if exit_px is not None:
                    trade.realized_pnl = trade.filled_qty * (exit_px - entry_px)
                    trade.log(trade.closed_ts, f"fallback exit price {exit_px} -> pnl {trade.realized_pnl:+.2f}")
        if trade.state is TradeState.CLOSED:
            self._last_close_ts = trade.closed_ts
            self.store.put("last_close_ts", trade.closed_ts.isoformat())
            if self.day is not None:
                if trade.net_pnl < ZERO:
                    self.day.consecutive_losses += 1
                    self._save_day()
                elif trade.net_pnl > ZERO and self.day.consecutive_losses > 0:
                    self.day.consecutive_losses = 0
                    self._save_day()
        if reason == "stop":  # losing stop (not breakeven): start the symbol's cooldown
            self._last_stop_out[trade.symbol] = trade.closed_ts
            self.store.put(
                "last_stop_out", {k: v.isoformat() for k, v in self._last_stop_out.items()}
            )
        trade.log(trade.closed_ts, f"closed: {reason}")
        self.trades.pop(trade.trade_id, None)
        self._recent_closed[trade.trade_id] = trade
        if len(self._recent_closed) > 50:
            self._recent_closed.pop(next(iter(self._recent_closed)))
        if (
            trade.state is TradeState.FAILED
            and self.day is not None
            and self.day.session_date == self.calendar.session_date(trade.created_ts)
            and self.day.trades_opened > 0
        ):
            self.day.trades_opened -= 1
            self._save_day()
        self._save(trade)
        self._emit(
            "trade_closed",
            trade_id=trade.trade_id,
            symbol=trade.symbol,
            strategy=trade.strategy,
            reason=reason,
            net_pnl=f"{trade.net_pnl:.2f}",
            state=trade.state.value,
        )

    # ------------------------------------------------------------------ control

    async def flatten(self, trade: ManagedTrade, reason: str) -> None:
        trade.log(self.now(), f"flatten: {reason}")
        for o in trade.open_orders(OrderRole.ENTRY) + trade.open_orders(OrderRole.TARGET):
            await self._cancel(o)
        if trade.open_qty > ZERO and not trade.open_orders(OrderRole.FLATTEN):
            await self._place(trade, OrderKind.MARKET, OrderRole.FLATTEN, Side.SELL, trade.open_qty)
        elif trade.open_qty <= ZERO and trade.trade_id in self.trades:
            if trade.filled_qty == ZERO:
                trade.state = TradeState.FAILED
            await self._close(trade, reason)

    async def engage_kill_switch(self, reason: str, flatten: bool | None = None) -> None:
        self.kill_switch = True
        self.store.put(
            "kill_switch", {"engaged": True, "reason": reason, "ts": self.now().isoformat()}
        )
        self._emit("kill_switch", engaged=True, reason=reason)
        do_flatten = self.cfg.kill_switch_flatten if flatten is None else flatten
        for t in list(self.trades.values()):
            if do_flatten:
                await self.flatten(t, f"kill switch: {reason}")
            else:
                for o in t.open_orders(OrderRole.ENTRY):
                    await self._cancel(o)

    def release_kill_switch(self) -> None:
        self.kill_switch = False
        self.store.put("kill_switch", {"engaged": False, "ts": self.now().isoformat()})
        self._emit("kill_switch", engaged=False)

    def unblock(self, symbol: str) -> None:
        self.blocked.discard(symbol)
        self.store.put("blocked_symbols", sorted(self.blocked))

    async def on_tick(self) -> None:
        """Call periodically (e.g. every trade or every second): timeouts and daily loss."""
        now = self.now()
        day = await self._ensure_day()
        timeout = timedelta(seconds=self.cfg.entry_timeout_s)
        for t in list(self.trades.values()):
            for o in t.open_orders(OrderRole.ENTRY):
                if now - t.created_ts > timeout:
                    t.log(now, "entry timed out")
                    await self._cancel(o)
        if self.cfg.daily_loss_action is DailyLossAction.FLATTEN and self.trades:
            limit = day.start_equity * Decimal(str(self.s.risk.max_daily_loss_pct)) / 100
            equity = await self.broker.equity()
            key = day.session_date.isoformat()
            if day.start_equity - equity >= limit and self._loss_flattened_on != key:
                self._loss_flattened_on = key
                self.store.put("loss_flattened_on", key)
                self._emit("daily_loss_limit", equity=str(equity))
                for t in list(self.trades.values()):
                    await self.flatten(t, "daily loss limit")

    # ------------------------------------------------------------------ reconciliation

    async def reconcile(self) -> dict[str, Any]:
        now = self.now()
        positions = await self.broker.positions()
        broker_orders = await self.broker.open_orders()
        open_ids = {o.client_id for o in broker_orders}
        report: dict[str, Any] = {"ts": now.isoformat(), "actions": []}

        def act(msg: str) -> None:
            report["actions"].append(msg)

        for trade in list(self.trades.values()):
            pos = positions.get(trade.symbol)
            qty = pos.qty if pos else ZERO
            missing_targets = [
                st
                for st in trade.open_orders(OrderRole.TARGET)
                if st.request.client_id not in open_ids
            ]
            for st in trade.open_orders():
                if st.request.client_id not in open_ids:
                    st.status = OrderStatus.CANCELED
                    st.reason = "not on exchange at reconciliation"
            if trade.state is TradeState.PENDING_ENTRY:
                if qty > ZERO:
                    trade.filled_qty = trade.open_qty = qty
                    trade.avg_entry = pos.entry_price if pos else trade.entry_ref
                    trade.state = TradeState.OPEN
                    act(f"{trade.symbol}: entry filled while offline ({qty})")
                elif not trade.open_orders(OrderRole.ENTRY):
                    trade.state = TradeState.FAILED
                    act(f"{trade.symbol}: entry never filled, trade failed")
                    await self._close(trade, "entry not found at reconciliation")
                    continue
            if trade.state is TradeState.OPEN:
                if qty <= ZERO:
                    act(f"{trade.symbol}: position closed while offline")
                    await self._close(trade, "position closed while offline (P&L from exchange)")
                    continue
                if qty < trade.open_qty and missing_targets:
                    # Position shrank and target order(s) vanished: mark lowest target(s) filled
                    # so breakeven triggers and we never re-place an already-hit target below market.
                    reduction = trade.open_qty - qty
                    for mt in sorted(
                        missing_targets, key=lambda o: o.request.price or ZERO
                    ):
                        rem = mt.remaining
                        if reduction <= ZERO or rem <= ZERO:
                            break
                        mt.status = OrderStatus.FILLED
                        mt.cum_filled = mt.request.qty
                        mt.reason = "assumed filled while offline at reconciliation"
                        for pt in trade.targets:
                            if not pt.filled and pt.price == mt.request.price:
                                pt.filled = True
                                break
                        reduction -= rem
                        act(f"{trade.symbol}: target @ {mt.request.price} assumed filled offline")
                    self._maybe_move_breakeven(trade, now, "reconcile")
                if qty != trade.open_qty:
                    act(f"{trade.symbol}: quantity {trade.open_qty} -> {qty} (exchange)")
                    trade.open_qty = qty
                before = {o.request.client_id for o in trade.open_orders()}
                await self._sync_stop(trade)
                if trade.trade_id not in self.trades:
                    continue
                targets_qty = sum((o.remaining for o in trade.open_orders(OrderRole.TARGET)), ZERO)
                if (
                    targets_qty != trade.open_qty
                    and any(not t.filled for t in trade.targets)
                    and trade.symbol in self.instruments
                ):
                    await self._place_targets(trade)
                placed = {o.request.client_id for o in trade.open_orders()} - before
                if placed:
                    act(f"{trade.symbol}: re-placed protective orders {sorted(placed)}")
            self._save(trade)

        active = {t.symbol for t in self.trades.values()}
        for sym, pos in positions.items():
            if sym in active:
                continue
            if self.cfg.orphan_position_action is OrphanAction.FLATTEN:
                orphan = ManagedTrade(
                    uuid.uuid4().hex[:8],
                    sym,
                    Side.BUY if pos.qty > 0 else Side.SELL,
                    now,
                    abs(pos.qty),
                    pos.entry_price,
                    ZERO,
                    [],
                    ZERO,
                    0.0,
                    TradeState.OPEN,
                    abs(pos.qty),
                    pos.entry_price,
                    abs(pos.qty),
                )
                self.trades[orphan.trade_id] = orphan
                side = Side.SELL if pos.qty > 0 else Side.BUY
                await self._place(orphan, OrderKind.MARKET, OrderRole.FLATTEN, side, abs(pos.qty))
                act(f"{sym}: unexplained position {pos.qty} flattened")
            else:
                self.blocked.add(sym)
                self.store.put("blocked_symbols", sorted(self.blocked))
                act(f"{sym}: unexplained position {pos.qty}; symbol blocked, please check")
                self._emit("orphan_position", symbol=sym, qty=str(pos.qty))

        known = {cid for t in self.trades.values() for cid in t.orders if t.orders[cid].open}
        prefix = f"{self.cfg.client_id_prefix}-"
        for o in broker_orders:
            if o.client_id.startswith(prefix) and o.client_id not in known:
                await self.broker.cancel(
                    OrderRequest(
                        o.client_id, "", o.symbol, o.side, o.kind, OrderRole.TARGET, o.qty, o.price
                    )
                )
                act(f"{o.symbol}: cancelled stray order {o.client_id}")
        if report["actions"]:
            self._emit("reconciled", actions=report["actions"])
        return report

    # ------------------------------------------------------------------ status

    def status(self) -> dict[str, Any]:
        return {
            "mode": self.s.app.mode.value,
            "kill_switch": self.kill_switch,
            "blocked_symbols": sorted(self.blocked),
            "day": None if self.day is None else {
                "date": self.day.session_date.isoformat(),
                "start_equity": str(self.day.start_equity),
                "trades_opened": self.day.trades_opened,
                "consecutive_losses": self.day.consecutive_losses,
            },
            "open_trades": [{
                "trade_id": t.trade_id, "symbol": t.symbol, "strategy": t.strategy, "state": t.state.value,
                "qty": str(t.open_qty), "avg_entry": str(t.avg_entry), "stop": str(t.stop_price),
                "targets": [{"price": str(x.price), "filled": x.filled} for x in t.targets],
                "realized_pnl": str(t.realized_pnl), "fees": str(t.fees),
            } for t in self.trades.values()],
        }  # fmt: skip
