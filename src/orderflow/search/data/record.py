"""Recording for the strategy search: one tick replay, saved for thousands of cheap trials.

During a normal backtest replay (``python -m orderflow.backtest ... --record-dir DIR``):

* :class:`SetupRecorder` writes one row per scan with a low candidate: everything the bot
  knew at that moment (low window, sweep, auction context, every score component, the
  standard trade construction with its stop and structure targets, the hard vetoes,
  whether the turn was confirmed) - ``setups-<SYMBOL>-<first>.csv.gz``;
* :class:`BarRecorder` keeps the price path as ``bar_seconds`` OHLC bars (prices stored as
  integer ticks) with traded value (USDT) from the first evaluated day to the end of the
  replay - ``bars-<SYMBOL>-<first>.npz``;
* the tick-by-tick results of the standard strategy on the same replay are saved too
  (``ticksim-<SYMBOL>-<first>.csv.gz``): the search's bar simulator is checked against them.

Nothing here looks ahead: a row holds what :func:`scan_and_analyze` returned at the scan,
and the bars are only read by the search from the bar after the signal on.
"""

from __future__ import annotations

import csv
import gzip
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orderflow.core.config import SCORE_COMPONENTS, Settings
from orderflow.core.models import Trade
from orderflow.modules.scoring import score_setup, turn_confirmed

if TYPE_CHECKING:
    from orderflow.backtest.simulate import Candidate
    from orderflow.pipeline.replay import HistoryBuilder, ScanResult

SETUP_COLUMNS = (
    "ts",
    "symbol",
    "tick",
    "last",
    "atr",
    "rvol",
    "session_low",
    "low_type",
    "window",
    "at_low",
    "swept",
    "sweep",
    "reclaimed",
    "ext_below_atr",
    "closes_below",
    "dist_atr",
    "day_type",
    "state",
    "behavior",
    "location",
    "reclaimed_val",
    "absorption",
    *(f"c_{k}" for k in SCORE_COMPONENTS),
    "score",
    "coverage",
    "entry",
    "stop",
    "stop_basis",
    "risk",
    "rr",
    "targets",
    "vetoes",
    "turn15",
    "turn30",
    "turn60",
    "turn240",
)
TICKSIM_COLUMNS = ("signal_ts", "entry_ts", "exit_ts", "entry", "stop", "r", "exit_reason")


def _f(x: Any) -> str:
    if x is None:
        return ""
    if isinstance(x, bool):
        return "1" if x else "0"
    if isinstance(x, float):
        return f"{x:.6g}"
    return str(x)


class SetupRecorder:
    """Called at every scan (see ``simulate_strategies(on_scan=...)``)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings  # the standard rules (no strategy filters)
        self.rows: list[list[str]] = []

    def __call__(self, ts: datetime, result: ScanResult, hb: HistoryBuilder) -> None:
        c = result.candidate
        if not c.windows:
            return
        sig = score_setup(result, self.settings)
        w = max(c.windows, key=lambda x: x.sessions)
        ctx = result.context
        cw = (
            next((x for x in ctx.windows if x.sessions == w.sessions), None)
            if ctx is not None
            else None
        )
        ab = result.absorption.latest_bid_absorption if result.absorption else None
        atr = float(c.atr) if c.atr else 0.0
        targets = ";".join(f"{t.price}:{t.allocation:.4g}:{t.label}" for t in sig.targets)
        row: list[Any] = [
            ts.isoformat(),
            c.symbol,
            c.tick_size,
            c.last_price,
            c.atr,
            c.rvol,
            c.session_low,
            c.low_type,
            w.sessions,
            w.at_low,
            w.swept,
            w.sweep.value,
            w.reclaimed,
            float(w.extension_below) / atr if atr else None,
            w.consecutive_closes_below,
            min((x.distance_atr for x in c.windows), key=abs),
            ctx.current.day_type.value if ctx is not None else "",
            cw.state.value if cw is not None else "",
            cw.low_auction.behavior.value if cw is not None else "",
            cw.low_auction.location.value if cw is not None else "",
            cw.low_auction.reclaimed_val if cw is not None else None,
            ab.status.value if ab is not None else "none",
            *(sig.components.get(k) for k in SCORE_COMPONENTS),
            sig.score,
            sig.coverage,
            sig.entry,
            sig.stop,
            sig.stop_basis or "",
            sig.risk,
            sig.rr,
            targets,
            " | ".join(sig.vetoes),
            *(turn_confirmed(result, iv)[0] for iv in ("15m", "30m", "1h", "4h")),
        ]
        self.rows.append([_f(x) for x in row])

    def write(self, path: Path) -> None:
        write_csv(path, SETUP_COLUMNS, self.rows)


class BarRecorder:
    """Passes trades through while building ``seconds`` OHLC bars from ``start`` on."""

    def __init__(self, trades: Iterable[Trade], start: datetime, tick: Decimal, seconds: int):
        self._it = iter(trades)
        self.start_s = int(start.timestamp())
        self.tick = tick
        self.seconds = seconds
        self.t: list[int] = []
        self.o: list[int] = []
        self.h: list[int] = []
        self.low: list[int] = []
        self.c: list[int] = []
        self.v: list[float] = []  # traded value (price x size) in the bar

    def __iter__(self) -> Iterator[Trade]:
        sec, tick = self.seconds, self.tick
        cur = -1
        for tr in self._it:
            s = int(tr.ts.timestamp())
            if s >= self.start_s:
                b = s - s % sec
                p = int((tr.price / tick).to_integral_value())
                value = float(tr.price * tr.size)
                if b != cur:
                    cur = b
                    self.t.append(b)
                    self.o.append(p)
                    self.h.append(p)
                    self.low.append(p)
                    self.c.append(p)
                    self.v.append(value)
                else:
                    self.v[-1] += value
                    if p > self.h[-1]:  # noqa: PLR1730 (hot loop: faster than max)
                        self.h[-1] = p
                    if p < self.low[-1]:  # noqa: PLR1730
                        self.low[-1] = p
                    self.c[-1] = p
            yield tr

    def save(self, path: Path) -> None:
        import numpy as np  # the search tools only (not on the phone)

        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path,
            t=np.asarray(self.t, dtype=np.int64),
            o=np.asarray(self.o, dtype=np.int64),
            h=np.asarray(self.h, dtype=np.int64),
            l=np.asarray(self.low, dtype=np.int64),
            c=np.asarray(self.c, dtype=np.int64),
            v=np.asarray(self.v, dtype=np.float64),
            tick=np.asarray([float(self.tick)]),
            seconds=np.asarray([self.seconds]),
        )


def ticksim_rows(cands: Sequence[Candidate]) -> list[list[str]]:
    return [
        [
            c.signal_ts.isoformat(),
            c.entry_ts.isoformat() if c.entry_ts else "",
            c.exit_ts.isoformat() if c.exit_ts else "",
            _f(c.entry),
            _f(c.initial_stop),
            _f(c.r),
            c.exit_reason,
        ]
        for c in cands
    ]


def write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
