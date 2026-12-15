"""Walk-forward validation of the two thresholds that decide which setups are traded
(``scoring.min_score`` and ``scoring.min_rr``).

The evaluated period is cut into ``backtest.folds`` equal, time-ordered folds. For each
fold after the first, every (min_score, min_rr) pair in the grid is tried on the
*training* data (anchored: all earlier folds; rolling: the previous fold only) and the pair
with the best expectancy in R (with at least ``min_trades_per_fold`` trades) is then
applied, unchanged, to the *test* fold. The test folds together form the out-of-sample
(OOS) result: data the choice never saw.

The in-sample (IS) optimum, meaning the best pair chosen with hindsight on the whole period,
is reported next to it. A large gap between IS and OOS is the classic sign of overfitting.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from orderflow.backtest.portfolio import PortfolioResult, Taken, simulate_portfolio
from orderflow.backtest.simulate import Candidate
from orderflow.core.config import Settings, WalkForwardMode
from orderflow.core.sessions import SessionCalendar


@dataclass(frozen=True)
class Fold:
    index: int
    train_start: datetime
    test_start: datetime
    test_end: datetime
    chosen: tuple[float, float]  # (min_score, min_rr)
    chosen_from: str  # "grid" or "default (too few training trades)"
    train_expectancy: float | None
    train_trades: int
    test: PortfolioResult

    @property
    def test_rs(self) -> list[float]:
        return [t.candidate.r for t in self.test.taken]


@dataclass(frozen=True)
class WalkForward:
    folds: list[Fold]
    combos_tried: int
    is_best: tuple[float, float]
    is_expectancy: float
    is_trades: int

    @property
    def oos_taken(self) -> list[Taken]:
        return [t for f in self.folds for t in f.test.taken]


def _between(cands: Sequence[Candidate], start: datetime, end: datetime) -> list[Candidate]:
    return [c for c in cands if start <= c.signal_ts < end]


def _train_between(cands: Sequence[Candidate], start: datetime, end: datetime) -> list[Candidate]:
    """Only trades whose outcome was already known before the test fold began."""
    return [
        c
        for c in cands
        if start <= c.signal_ts < end and c.exit_ts is not None and c.exit_ts <= end
    ]


def _expectancy(res: PortfolioResult) -> float | None:
    rs = [t.candidate.r for t in res.taken]
    return sum(rs) / len(rs) if rs else None


def _best(
    cands: Sequence[Candidate], settings: Settings, cal: SessionCalendar, min_trades: int
) -> tuple[tuple[float, float] | None, float | None, int]:
    bt = settings.backtest
    best: tuple[float, float] | None = None
    best_e, best_n = None, 0
    for s in bt.grid_min_score:
        for rr in bt.grid_min_rr:
            res = simulate_portfolio(cands, settings, cal, s, rr, 1.0)
            n, e = len(res.taken), _expectancy(res)
            if n < min_trades or e is None:
                continue
            if best_e is None or e > best_e or (e == best_e and n > best_n):
                best, best_e, best_n = (s, rr), e, n
    return best, best_e, best_n


def walk_forward(
    cands: Sequence[Candidate],
    settings: Settings,
    cal: SessionCalendar,
    start: datetime,
    end: datetime,
    start_equity: float,
) -> WalkForward:
    bt = settings.backtest
    k = bt.folds
    width = (end - start) / k
    edges = [start + width * i for i in range(k)] + [end]
    default = (settings.scoring.min_score, settings.scoring.min_rr)
    folds = []
    equity = start_equity
    # A grid of one pair means the thresholds were fixed in advance: nothing is learned, so
    # every fold (the first one included) is out-of-sample.
    fixed = len(bt.grid_min_score) * len(bt.grid_min_rr) == 1
    for i in range(0 if fixed else 1, k):
        train_start = (
            edges[0] if bt.walk_forward is WalkForwardMode.ANCHORED else edges[max(i - 1, 0)]
        )
        if fixed:
            chosen = (bt.grid_min_score[0], bt.grid_min_rr[0])
            origin, e, n = "fixed in advance", None, 0
        else:
            train = _train_between(cands, train_start, edges[i])
            choice, e, n = _best(train, settings, cal, bt.min_trades_per_fold)
            chosen, origin = (
                (choice, "grid") if choice else (default, "default (too few training trades)")
            )
        test = simulate_portfolio(
            _between(cands, edges[i], edges[i + 1]), settings, cal, chosen[0], chosen[1], equity
        )
        equity = test.end_equity
        folds.append(Fold(i, train_start, edges[i], edges[i + 1], chosen, origin, e, n, test))
    is_best, is_e, is_n = _best(cands, settings, cal, 1)
    return WalkForward(
        folds, len(bt.grid_min_score) * len(bt.grid_min_rr), is_best or default, is_e or 0.0, is_n
    )
