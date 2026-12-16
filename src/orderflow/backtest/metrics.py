"""Performance statistics."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from orderflow.backtest.portfolio import PortfolioResult, Taken
from orderflow.core.sessions import SessionCalendar


@dataclass(frozen=True)
class Stats:
    trades: int
    win_rate: float
    avg_win_r: float
    avg_loss_r: float
    expectancy_r: float
    profit_factor: float | None  # None when there are no losses
    net_pnl: float
    return_pct: float
    max_drawdown_pct: float
    sharpe: float | None  # annualised from daily returns (365 days, crypto)
    sortino: float | None
    avg_hold_hours: float

    def row(self) -> dict[str, object]:
        def f(x: float | None, d: int = 2) -> str:
            return "n/a" if x is None else f"{x:.{d}f}"

        return {
            "Trades": self.trades, "Win rate": f"{self.win_rate:.0%}",
            "Avg win (R)": f(self.avg_win_r), "Avg loss (R)": f(self.avg_loss_r),
            "Expectancy (R)": f(self.expectancy_r, 3), "Profit factor": f(self.profit_factor),
            "Net P&L": f"{self.net_pnl:+,.2f}", "Return": f"{self.return_pct:+.1%}",
            "Max drawdown": f"{self.max_drawdown_pct:.1%}", "Sharpe": f(self.sharpe),
            "Sortino": f(self.sortino), "Avg hold (h)": f(self.avg_hold_hours, 1),
        }  # fmt: skip


def max_drawdown(curve: Sequence[float]) -> float:
    peak, worst = -math.inf, 0.0
    for v in curve:
        peak = max(peak, v)
        if peak > 0:
            worst = max(worst, (peak - v) / peak)
    return worst


def daily_returns(
    res: PortfolioResult, calendar: SessionCalendar, first: date, last: date
) -> list[float]:
    """Close-to-close equity returns per Cairo session, flat days included."""
    end_of_day: dict[date, float] = {}
    for ts, eq in res.equity_curve:
        end_of_day[calendar.session_date(ts)] = eq
    out, prev = [], res.start_equity
    d = first
    while d <= last:
        eq = end_of_day.get(d, prev)
        out.append(eq / prev - 1 if prev else 0.0)
        prev = eq
        d = date.fromordinal(d.toordinal() + 1)
    return out


def _ratio(rets: Sequence[float], downside: bool) -> float | None:
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    dev = [min(r, 0.0) for r in rets] if downside else [r - mean for r in rets]
    var = sum(x * x for x in dev) / (len(rets) - 1)
    if var <= 0:
        return None
    return mean / math.sqrt(var) * math.sqrt(365)


def stats(res: PortfolioResult, calendar: SessionCalendar, first: date, last: date) -> Stats:
    taken = res.taken
    rs = [t.candidate.r for t in taken]
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    gross_win = sum(t.pnl_usd for t in taken if t.pnl_usd > 0)
    gross_loss = -sum(t.pnl_usd for t in taken if t.pnl_usd <= 0)
    rets = daily_returns(res, calendar, first, last)
    holds = [
        (t.candidate.exit_ts - t.candidate.entry_ts).total_seconds() / 3600
        for t in taken
        if t.candidate.exit_ts and t.candidate.entry_ts
    ]
    net = res.end_equity - res.start_equity
    return Stats(
        trades=len(taken),
        win_rate=len(wins) / len(rs) if rs else 0.0,
        avg_win_r=sum(wins) / len(wins) if wins else 0.0,
        avg_loss_r=sum(losses) / len(losses) if losses else 0.0,
        expectancy_r=sum(rs) / len(rs) if rs else 0.0,
        profit_factor=(gross_win / gross_loss) if gross_loss > 0 else None,
        net_pnl=net,
        return_pct=net / res.start_equity if res.start_equity else 0.0,
        max_drawdown_pct=max_drawdown([res.start_equity] + [e for _, e in res.equity_curve]),
        sharpe=_ratio(rets, downside=False),
        sortino=_ratio(rets, downside=True),
        avg_hold_hours=sum(holds) / len(holds) if holds else 0.0,
    )


def bootstrap_mean_ci(
    values: Sequence[float], samples: int, seed: int, level: float = 0.95
) -> tuple[float, float] | None:
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    n = len(values)
    vals = list(values)
    means = sorted(sum(rng.choices(vals, k=n)) / n for _ in range(samples))
    lo = means[int((1 - level) / 2 * samples)]
    hi = means[min(samples - 1, int((1 + level) / 2 * samples))]
    return lo, hi


def breakdown(taken: Sequence[Taken], tag: str) -> list[dict[str, object]]:
    groups: dict[str, list[float]] = defaultdict(list)
    for t in taken:
        groups[t.candidate.tags.get(tag, "n/a")].append(t.candidate.r)
    rows = []
    for value, rs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        win = sum(r for r in rs if r > 0)
        loss = -sum(r for r in rs if r <= 0)
        rows.append({
            tag: value, "Trades": len(rs), "Win rate": f"{sum(r > 0 for r in rs) / len(rs):.0%}",
            "Expectancy (R)": f"{sum(rs) / len(rs):+.3f}",
            "Profit factor": f"{win / loss:.2f}" if loss > 0 else "n/a",
        })  # fmt: skip
    return rows


def first_last(ts: Sequence[datetime], calendar: SessionCalendar) -> tuple[date, date]:
    return calendar.session_date(min(ts)), calendar.session_date(max(ts))
