"""Bar simulator for the strategy search: execution realism and the shared portfolio clock.

Execution (long setups; see :class:`CostModel`):

* **Causality:** a setup recorded at a scan enters on the open of the first bar that starts
  AFTER the signal (``i0``), never on the signal's own bar; ``delay_bars`` adds bars.
* **Market (taker) orders** fill at that open plus the half-spread plus volatility-scaled
  slippage ``slip = base * (1 + k * max(0, atr / median_atr - 1))`` (``median_atr`` is
  fitted on the training window only), plus the taker fee.
* **Post-only maker limits** (entries and targets) fill only when a later bar trades
  STRICTLY through the price (``low < limit`` to buy, ``high > target`` to sell); an entry
  limit not filled within ``expiry_bars`` is cancelled (no trade).
* **Intrabar order is conservative:** when a bar's range holds both the stop and a target,
  the stop is taken first. A bar opening through the stop fills at its open (gap).
* **Funding:** every 8 hours (00:00, 08:00, 16:00 UTC) a long pays ``funding_rate_8h`` of
  its notional for each boundary crossed while open (configured rate: the recording has no
  funding history).
* Stress: ``CostModel.mult`` scales fees, spread and slippage (1.5x, 2x).
* Longs and shorts: a short mirrors a long (stop above, target below, trailing from the
  lowest close) with real-signed costs; it receives positive funding.

Portfolio (:func:`run_portfolio`): one synchronized clock over every symbol with shared
equity: one position per symbol, ``max_open`` positions, correlated-cluster slots and
notional caps, trades per day, daily loss stop, cooldown after a stop-out, risk per trade
(fixed fraction or volatility-targeted), leverage (margin) and liquidity-share caps. A
trade's exit never depends on the portfolio, so it is simulated once, when it opens.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from orderflow.search.data import Bars, Dataset, FoldContext

FUNDING_PERIOD = 8 * 3600  # 00:00, 08:00, 16:00 UTC
_WINDOW = 2880  # bars scanned per vectorized step (12 h of 15 s bars)
LOSING = ("stop", "gap stop")


@dataclass(frozen=True)
class CostModel:
    maker: float = 0.0002
    taker: float = 0.00055
    half_spread: float = 0.0001
    base_slippage: float = 0.0003
    vol_slope_k: float = 0.5
    funding_enabled: bool = True
    funding_rate_8h: float = 0.0001
    mult: float = 1.0  # stress multiplier on fees, spread and slippage

    def slippage(self, atr: float, median_atr: float) -> float:
        ratio = atr / median_atr if median_atr > 0 and math.isfinite(median_atr) else 1.0
        return self.base_slippage * (1 + self.vol_slope_k * max(0.0, ratio - 1)) * self.mult

    def scaled(self, mult: float) -> CostModel:
        return CostModel(
            self.maker,
            self.taker,
            self.half_spread,
            self.base_slippage,
            self.vol_slope_k,
            self.funding_enabled,
            self.funding_rate_8h,
            mult,
        )


@dataclass(frozen=True)
class EntrySpec:
    kind: str = "market"  # market | limit (post-only)
    limit_offset_atr: float = 0.0
    expiry_bars: int = 0
    delay_bars: int = 0


@dataclass(frozen=True)
class ExitSpec:
    stop_buffer_atr: float = 0.2  # stop = today's low - buffer x ATR
    target_r: float = 2.0  # one take-profit at entry + target_r x risk
    trail_atr: float = 0.0  # trailing stop: highest close - trail x ATR (0 = off)
    breakeven_r: float = 0.0  # stop to entry once the high reaches entry + be x risk
    max_hold_h: float = 72.0  # time stop
    # calibration only: the recorded structure stop/targets, breakeven after N targets
    recorded: bool = False
    breakeven_after_targets: int = 0


@dataclass(frozen=True)
class RiskModel:
    start_equity: float = 25_000.0
    risk_pct: float = 0.5
    sizing: str = "fixed_fractional"  # or vol_target (inverse ATR)
    max_leverage: float = 3.0
    max_liquidity_share: float = 0.01  # of the traded value in the hour before
    max_open: int = 3
    max_trades_per_day: int = 6
    daily_loss_pct: float = 2.0
    cooldown_minutes: int = 60
    clusters: Mapping[str, Sequence[str]] = field(default_factory=dict)
    cluster_slots: int = 2
    cluster_notional_pct: float | None = None  # % of equity per cluster (None = off)


@dataclass(frozen=True)
class Fill:
    row: int
    symbol: int
    entry_t: int
    exit_t: int
    entry_px: float
    risk_px: float  # entry - stop, per unit
    net_px: float  # net P&L per unit after every cost
    funding_px: float
    reason: str
    direction: int = 1  # 1 long, -1 short

    @property
    def r(self) -> float:
        return self.net_px / self.risk_px


@dataclass
class Trade:
    fill: Fill
    qty: float
    pnl: float
    equity_before: float


@dataclass
class PortfolioResult:
    lo: int
    hi: int
    start_equity: float
    trades: list[Trade] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)

    @property
    def end_equity(self) -> float:
        return self.start_equity + sum(t.pnl for t in self.trades)


def _first(mask: np.ndarray) -> int:
    if not mask.size:
        return -1
    i = int(np.argmax(mask))
    return i if mask[i] else -1


def _floor_tick(px: float, tick: float) -> float:
    return math.floor(px / tick + 1e-9) * tick


def simulate_fill(
    b: Bars,
    row: int,
    sym: int,
    i0: int,
    last: float,
    atr: float,
    session_low: float,
    targets_rec: Sequence[tuple[float, float]],
    stop_rec: float,
    entry: EntrySpec,
    ex: ExitSpec,
    costs: CostModel,
    median_atr: float,
    direction: int = 1,
    stop_px: float = math.nan,
    target_px: float = math.nan,
) -> Fill | str:
    """One trade from a signal, bar by bar (vectorized per window). A string = no trade.

    Shorts (``direction = -1``) run through the same logic on mirrored prices (x = -price:
    a short's stop above is a long's stop below, its target below a long's target above);
    costs keep their real sign (a short sells at the bid, buys back at the ask) and a short
    RECEIVES positive funding. ``stop_px`` / ``target_px`` (real prices) replace the
    exit spec's stop and target when given."""
    d = 1 if direction >= 0 else -1
    slip = costs.slippage(atr, median_atr)
    cross = costs.half_spread * costs.mult + slip  # paid on every market order
    taker, maker = costs.taker * costs.mult, costs.maker * costs.mult
    buy_in, sell_out = 1 + d * cross, 1 - d * cross  # market entry / exit, mirrored space

    def lo(a: int, z: int) -> np.ndarray:
        return b.l[a:z] if d == 1 else -b.h[a:z]

    def hi(a: int, z: int) -> np.ndarray:
        return b.h[a:z] if d == 1 else -b.l[a:z]

    def cl(a: int, z: int) -> np.ndarray:
        return b.c[a:z] if d == 1 else -b.c[a:z]

    i = i0 + entry.delay_bars
    if i >= b.n:
        return "no data after the signal"
    if entry.kind == "limit":
        limit = _floor_tick(d * last - entry.limit_offset_atr * atr, b.tick)
        top = min(b.n, i + max(1, entry.expiry_bars))
        j = _first(lo(i, top) < limit)  # strictly through
        if j < 0:
            return "limit entry not filled"
        i += j
        entry_px, fee_in = limit, abs(limit) * maker
    else:
        entry_px = d * b.o[i] * buy_in
        fee_in = abs(entry_px) * taker
    if ex.recorded:
        stop = stop_rec
        tgts = sorted(targets_rec)
    elif math.isfinite(stop_px):
        stop = _floor_tick(d * stop_px, b.tick)
        tgts = []
    else:
        stop = _floor_tick(session_low - ex.stop_buffer_atr * atr, b.tick)
        tgts = []
    if not (math.isfinite(stop) and stop < entry_px):
        return "stop not beyond the entry"
    risk = entry_px - stop
    if not ex.recorded:
        tp0 = d * target_px if math.isfinite(target_px) else entry_px + ex.target_r * risk
        if not tp0 > entry_px:
            return "target not beyond the entry"
        tgts = [(tp0, 1.0)]
    if not tgts:
        return "no target"
    end = min(b.n, i + max(1, int(ex.max_hold_h * 3600 / b.seconds)))
    left = 1.0
    pnl = -fee_in
    s = stop
    be_done = ex.breakeven_r <= 0
    be_level = entry_px + ex.breakeven_r * risk
    filled_targets = 0
    run_max = entry_px
    pos = i
    exit_t, reason = int(b.t[end - 1]), "time stop"
    exit_done = False
    while pos < end and not exit_done:
        w = min(end, pos + _WINDOW)
        lo_, hi_ = lo(pos, w), hi(pos, w)
        if ex.trail_atr > 0:
            prev = np.maximum.accumulate(np.concatenate([[run_max], cl(pos, w)[:-1]]))
            stops = np.maximum(s, prev - ex.trail_atr * atr)
        else:
            stops = np.full(w - pos, s)
        j_stop = _first(lo_ <= stops)
        j_tgt = _first(hi_ > tgts[filled_targets][0])
        j_be = -1 if be_done else _first(hi_ >= be_level)
        first_exit = min(x for x in (j_stop, j_tgt, w - pos) if x >= 0)
        if 0 <= j_be < first_exit:  # breakeven before anything else: from the next bar on
            s = max(s, entry_px)
            be_done = True
            if ex.trail_atr > 0:
                run_max = max(run_max, float(np.max(cl(pos, pos + j_be + 1))))
            pos += j_be + 1
            continue
        if j_stop >= 0 and (j_tgt < 0 or j_stop <= j_tgt):  # stop first on a tie
            k = pos + j_stop
            level = float(stops[j_stop])
            o = d * b.o[k]
            gap = o <= level
            px = (o if gap else level) * sell_out
            pnl += left * (px - entry_px) - left * abs(px) * taker
            exit_t, reason, exit_done = int(b.t[k]), "gap stop" if gap else "stop", True
            break
        if j_tgt >= 0:
            k = pos + j_tgt
            tp, alloc = tgts[filled_targets]
            part = min(left, alloc if filled_targets < len(tgts) - 1 else left)
            pnl += part * (tp - entry_px) - part * abs(tp) * maker
            left -= part
            filled_targets += 1
            if left <= 1e-12 or filled_targets >= len(tgts):
                exit_t, reason, exit_done = int(b.t[k]), "target", True
                left = 0.0
                break
            if (
                ex.recorded
                and ex.breakeven_after_targets
                and (filled_targets >= ex.breakeven_after_targets)
            ):
                s = max(s, entry_px)
            if ex.trail_atr > 0:
                run_max = max(run_max, float(np.max(cl(pos, k + 1))))
            pos = k + 1
            continue
        if ex.trail_atr > 0:
            run_max = max(run_max, float(np.max(cl(pos, w))))
        pos = w
    if not exit_done:  # time stop (or the data ended): market exit at the last close
        k = end - 1
        px = d * b.c[k] * sell_out
        pnl += left * (px - entry_px) - left * abs(px) * taker
        exit_t = int(b.t[k])
        reason = "time stop" if end < b.n else "end of data"
    entry_t = int(b.t[i])
    funding = 0.0
    if costs.funding_enabled:
        n = exit_t // FUNDING_PERIOD - entry_t // FUNDING_PERIOD
        funding = d * max(0, n) * costs.funding_rate_8h * abs(entry_px)  # shorts receive
    return Fill(row, sym, entry_t, exit_t, abs(entry_px), risk, pnl - funding, funding, reason, d)


def run_portfolio(
    ds: Dataset,
    rows: np.ndarray,
    entry: EntrySpec,
    ex: ExitSpec,
    ctx: FoldContext,
    costs: CostModel,
    risk: RiskModel,
    lo: int,
    hi: int,
    start_equity: float | None = None,
    cache: dict[tuple[object, ...], Fill | str] | None = None,
    book: Any = None,
    direction: np.ndarray | None = None,
    stop_px: np.ndarray | None = None,
    target_px: np.ndarray | None = None,
    medians: Mapping[int, float] | None = None,
) -> PortfolioResult:
    """Take the signals in ``rows`` (indices into ``book``, time order) whose signal is in
    [lo, hi). ``book`` is the recorded setups (default) or a bar-signal book; per-row
    ``direction`` (1 long / -1 short), ``stop_px`` and ``target_px`` (aligned with ``rows``)
    override the exit spec's stop and target; ``medians`` are the fitted median ATRs."""
    s = ds.setups if book is None else book
    med_atr = ctx.median_atr if medians is None else medians
    n_rows = len(rows)
    dirs = direction if direction is not None else np.ones(n_rows, dtype=np.int64)
    stops = stop_px if stop_px is not None else np.full(n_rows, np.nan)
    tgts = target_px if target_px is not None else np.full(n_rows, np.nan)
    res = PortfolioResult(lo, hi, risk.start_equity if start_equity is None else start_equity)
    equity = res.start_equity
    open_sym: dict[int, float] = {}  # symbol -> notional
    exits: list[tuple[int, int, int, float, float]] = []  # (exit_t, seq, sym, pnl, notional)
    last_stop: dict[int, int] = {}
    seq = 0
    day = -1
    day_start = equity
    day_count = 0
    cluster_of = {
        ds.symbols.index(sym): name
        for name, members in risk.clusters.items()
        for sym in members
        if sym in ds.symbols
    }
    cooldown = risk.cooldown_minutes * 60

    def skip(why: str) -> None:
        res.skipped[why] = res.skipped.get(why, 0) + 1

    def roll(ts: int) -> None:
        nonlocal day, day_start, day_count
        d = ts // 86_400
        if d > day:
            day, day_start, day_count = d, equity, 0

    def realise(ts: int) -> None:
        nonlocal equity
        while exits and exits[0][0] <= ts:
            ex_t, _, sym, pnl, _n = heapq.heappop(exits)
            roll(ex_t)
            equity += pnl
            open_sym.pop(sym, None)

    inside = np.nonzero((s.ts[rows] >= lo) & (s.ts[rows] < hi))[0]
    for j in inside:
        r = rows[j]
        ts = int(s.ts[r])
        realise(ts)
        roll(ts)
        sym = int(s.sym[r])
        if equity <= 0:
            skip("no equity")
            continue
        if sym in open_sym:
            skip("already in a trade on the symbol")
            continue
        if cooldown and sym in last_stop and ts - last_stop[sym] < cooldown:
            skip("cooldown after a stop-out")
            continue
        if len(open_sym) >= risk.max_open:
            skip("max open positions")
            continue
        cl = cluster_of.get(sym)
        members = [x for x in open_sym if cluster_of.get(x) == cl] if cl else []
        if cl and len(members) >= risk.cluster_slots:
            skip("correlated cluster full")
            continue
        if day_count >= risk.max_trades_per_day:
            skip("max trades per day")
            continue
        if day_start - equity >= day_start * risk.daily_loss_pct / 100:
            skip("daily loss limit")
            continue
        d, sp, tp = int(dirs[j]), float(stops[j]), float(tgts[j])
        key = (id(s), int(r), d, sp, tp, entry, ex, costs)
        f = cache.get(key) if cache is not None else None
        if f is None:
            b = ds.bars[ds.symbols[sym]]
            f = simulate_fill(
                b,
                int(r),
                sym,
                int(s.i0[r]),
                float(s.num["last"][r]),
                float(s.num["atr"][r]),
                float(s.num["session_low"][r]),
                s.targets[r],
                float(s.num["stop"][r]),
                entry,
                ex,
                costs,
                med_atr.get(sym, float("nan")),
                d,
                sp,
                tp,
            )
            if cache is not None:
                cache[key] = f
        if isinstance(f, str):
            skip(f)
            continue
        if f.entry_t < ts:  # cannot happen (entry bar starts after the signal); guard
            raise AssertionError("look-ahead: entry before the signal")
        atr = float(s.num["atr"][r])
        med = med_atr.get(sym, atr)
        scale = 1.0
        if risk.sizing == "vol_target" and atr > 0 and math.isfinite(med):
            scale = min(4.0, max(0.25, med / atr))
        risk_usd = equity * risk.risk_pct / 100 * scale
        qty = risk_usd / f.risk_px
        cap = equity * risk.max_leverage - sum(open_sym.values())  # shared margin
        if risk.max_liquidity_share > 0:
            cap = min(cap, risk.max_liquidity_share * float(s.value_1h[r]))
        if cl and risk.cluster_notional_pct is not None:
            used = sum(open_sym[x] for x in members)
            cap = min(cap, equity * risk.cluster_notional_pct / 100 - used)
        if cap <= 0:
            skip("no margin or liquidity left")
            continue
        notional = qty * f.entry_px
        if notional > cap:
            qty = cap / f.entry_px
            notional = cap
        pnl = qty * f.net_px
        res.trades.append(Trade(f, qty, pnl, equity))
        seq += 1
        heapq.heappush(exits, (f.exit_t, seq, sym, pnl, notional))
        open_sym[sym] = notional
        day_count += 1
        if f.reason in LOSING and f.net_px < 0:
            last_stop[sym] = f.exit_t
    return res


def calibrate(
    ds: Dataset, taker: float, maker: float, breakeven_after_targets: int, slippage_ticks: int = 5
) -> dict[str, float | int] | None:
    """The bar simulator against the replay's tick simulator, on the same setups: the
    standard strategy's recorded stop and structure targets, market entry, the replay's
    paper fees and slippage. R uses the recorded risk (as the tick simulator does)."""
    s = ds.setups
    pairs: list[tuple[float, float, str, str]] = []
    for si, sym in enumerate(ds.symbols):
        ticks = ds.ticksim.get(sym) or []
        if not ticks:
            continue
        b = ds.bars[sym]
        rows = np.nonzero(s.sym == si)[0]
        by_ts = {int(s.ts[r]): int(r) for r in rows}
        med_px = float(np.median(b.c)) if b.n else 1.0
        costs = CostModel(maker, taker, 0.0, slippage_ticks * b.tick / med_px, 0.0, False, 0.0)
        ex = ExitSpec(
            recorded=True, breakeven_after_targets=breakeven_after_targets, max_hold_h=24 * 30
        )
        for ts, r_tick, reason in ticks:
            r = by_ts.get(ts)
            if r is None or s.i0[r] < 0:
                continue
            f = simulate_fill(
                b,
                r,
                si,
                int(s.i0[r]),
                float(s.num["last"][r]),
                float(s.num["atr"][r]),
                float(s.num["session_low"][r]),
                s.targets[r],
                float(s.num["stop"][r]),
                EntrySpec(),
                ex,
                costs,
                float("nan"),
            )
            risk = float(s.num["risk"][r])
            if isinstance(f, str) or not (risk > 0) or not math.isfinite(r_tick):
                continue
            pairs.append((r_tick, f.net_px / risk, reason, f.reason))
    if not pairs:
        return None
    a = np.array([p[0] for p in pairs])
    b_ = np.array([p[1] for p in pairs])
    same = sum(1 for p in pairs if (p[0] > 0) == (p[1] > 0))
    return {
        "matched setups": len(pairs),
        "mean R tick": float(a.mean()),
        "mean R bars": float(b_.mean()),
        "mean abs diff R": float(np.abs(a - b_).mean()),
        "correlation": float(np.corrcoef(a, b_)[0, 1]) if len(pairs) > 2 else float("nan"),
        "same win/loss": same / len(pairs),
    }
