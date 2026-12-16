"""Demo vs backtest: does the simulator trade like the bot really did?

The app uploads its closed demo trades, the strategies it ran, its own settings and the
exchange's tick sizes (``reconcile/<stamp>.json`` on the ``diagnostics`` branch) and starts
a backtest of the same coins and days on Bybit's own trades. This module

* extracts the app's settings and tick sizes for that run (``--extract``), and
* matches every demo trade to the backtest setup of the same coin and strategy closest in
  time (within ``MATCH_WINDOW``), then compares entry price, exit and result in R.

Systematic gaps show where the backtest is too optimistic (entries, fills, exits) or where
the bot misses trades the backtest takes (restarts, warm-up, sizing refusals).

    python -m orderflow.backtest.reconcile --extract data/reconcile/x.json \\
        --overrides-out data/app-overrides.yaml --instruments-out data/app-instruments.json
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from orderflow.backtest.portfolio import PortfolioResult
from orderflow.backtest.report import table
from orderflow.backtest.simulate import Candidate
from orderflow.core.models import Instrument
from orderflow.core.sessions import SessionCalendar

log = logging.getLogger(__name__)

MATCH_WINDOW = timedelta(minutes=10)  # demo submission vs the backtest's bar-close scan
SCHEMA_VERSION = 1
MAX_ROWS = 60  # rows per table in the report (the CSV has everything)


@dataclass(frozen=True)
class DemoTrade:
    trade_id: str
    symbol: str
    strategy: str
    created: datetime
    closed: datetime | None
    entry: float | None
    r: float | None
    exit_reason: str

    @classmethod
    def parse(cls, d: Mapping[str, Any]) -> DemoTrade:
        def f(x: Any) -> float | None:
            try:
                return None if x in (None, "") else float(x)
            except (TypeError, ValueError):
                return None

        qty, risk, pnl = f(d.get("qty")), f(d.get("risk_per_unit")), f(d.get("net_pnl"))
        r = pnl / (risk * qty) if pnl is not None and risk and qty else None
        closed = d.get("closed")
        return cls(
            str(d.get("trade_id", "")), str(d["symbol"]), str(d.get("strategy") or "standard"),
            datetime.fromisoformat(str(d["created"])),
            datetime.fromisoformat(str(closed)) if closed else None,
            f(d.get("entry")), r, str(d.get("exit_reason") or ""),
        )  # fmt: skip


@dataclass(frozen=True)
class Match:
    demo: DemoTrade
    cand: Candidate | None
    same_strategy: bool
    accepted: bool  # the backtest setup also passed the strategy's own thresholds


def load_payload(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("version") != SCHEMA_VERSION:
        raise SystemExit(f"{path}: not a version-{SCHEMA_VERSION} demo-trades file")
    return raw


def extract(payload: Mapping[str, Any], overrides_out: Path, instruments_out: Path) -> None:
    """The app's settings (as an overrides file) and its exchange tick sizes."""
    overrides_out.parent.mkdir(parents=True, exist_ok=True)
    overrides_out.write_text(str(payload.get("overrides_yaml") or ""), encoding="utf-8")
    inst = payload.get("instruments") or {}
    instruments_out.write_text(json.dumps(inst if isinstance(inst, dict) else {}), "utf-8")


def demo_trades(payload: Mapping[str, Any]) -> list[DemoTrade]:
    out = []
    for d in payload.get("trades") or []:
        try:
            out.append(DemoTrade.parse(d))
        except (KeyError, ValueError) as exc:
            log.warning("demo trade skipped (%s): %s", exc, d)
    return sorted(out, key=lambda t: t.created)


def match_trades(
    demo: Sequence[DemoTrade],
    per_strategy: Mapping[str, Sequence[Candidate]],
    thresholds: Mapping[str, tuple[float, float]],
    window: timedelta = MATCH_WINDOW,
) -> list[Match]:
    """Each demo trade to the closest backtest setup on the same coin: its own strategy
    first, else any strategy."""

    def closest(t: DemoTrade, cands: Sequence[Candidate]) -> Candidate | None:
        near = [c for c in cands if c.symbol == t.symbol and abs(c.signal_ts - t.created) <= window]
        return min(near, key=lambda c: abs(c.signal_ts - t.created)) if near else None

    out = []
    for t in demo:
        own = closest(t, per_strategy.get(t.strategy, ()))
        if own is not None:
            ms, mr = thresholds.get(t.strategy, (0.0, 0.0))
            out.append(Match(t, own, True, own.score >= ms and own.rr >= mr))
            continue
        best: tuple[timedelta, Candidate] | None = None
        for cands in per_strategy.values():
            c = closest(t, cands)
            if c is not None and (best is None or abs(c.signal_ts - t.created) < best[0]):
                best = (abs(c.signal_ts - t.created), c)
        out.append(Match(t, best[1] if best else None, False, False))
    return out


def _bps(a: float, b: float) -> float:
    return (a - b) / b * 1e4 if b else 0.0


def write_reconcile(
    out_dir: Path,
    payload_path: Path,
    per_strategy: Mapping[str, Sequence[Candidate]],
    account: PortfolioResult | None,
    cal: SessionCalendar,
    insts: Mapping[str, Instrument],
    thresholds: Mapping[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """reconcile.md + a summary at the top of README.md; returns the summary numbers."""
    payload = load_payload(payload_path)
    demo = demo_trades(payload)
    matches = match_trades(demo, per_strategy, thresholds or {})
    found = [m for m in matches if m.cand is not None]
    pairs = [m for m in found if m.demo.r is not None and m.demo.closed is not None]
    gap = [m.cand.r - m.demo.r for m in pairs if m.cand is not None and m.demo.r is not None]
    slip = [
        _bps(m.demo.entry, m.cand.entry)
        for m in found
        if m.cand is not None and m.cand.entry is not None and m.demo.entry
    ]
    seen = {(m.cand.symbol, m.cand.signal_ts) for m in found if m.cand is not None}
    bt_only = [
        t.candidate for t in (account.taken if account is not None else [])
        if (t.candidate.symbol, t.candidate.signal_ts) not in seen
    ]  # fmt: skip

    def when(ts: datetime) -> str:
        return ts.astimezone(cal.tz).strftime("%m-%d %H:%M")

    rows = []
    for m in matches[:MAX_ROWS]:
        c, d = m.cand, m.demo
        rows.append({
            "Time (Cairo)": when(d.created), "Coin": d.symbol, "Strategy": d.strategy,
            "In backtest": ("same strategy" if m.same_strategy else "other strategy")
            + ("" if m.accepted or not m.same_strategy else ", below its thresholds")
            if c else "no",
            "Entry demo / bt": f"{d.entry:g} / {c.entry:g}" if c and c.entry and d.entry else "–",
            "Exit demo / bt": f"{d.exit_reason or 'open'} / {c.exit_reason}" if c else "–",
            "R demo / bt": (f"{d.r:+.2f}" if d.r is not None else "–")
            + " / " + (f"{c.r:+.2f}" if c else "–"),
        })  # fmt: skip
    only = [{
        "Time (Cairo)": when(c.signal_ts), "Coin": c.symbol,
        "Strategy": c.tags.get("strategy", "?"), "Backtest R": f"{c.r:+.2f}",
    } for c in bt_only[:MAX_ROWS]]  # fmt: skip

    n = len(demo)
    mean_gap = sum(gap) / len(gap) if gap else None
    mean_slip = sum(slip) / len(slip) if slip else None
    lines = [
        "## Demo vs backtest",
        "",
        (
            f"{n} closed demo trades checked against a replay of the same coins and days on "
            "Bybit's own trades, with the app's settings and strategies."
        ),
        "",
        (
            f"- **Found in the backtest:** {len(found)} of {n} "
            f"({sum(m.same_strategy for m in found)} under the same strategy)."
        ),
    ]
    if mean_slip is not None:
        lines.append(
            f"- **Entry price:** the demo filled {mean_slip:+.1f} bps from the backtest's entry "
            "on average (positive = the demo paid more)."
        )
    if mean_gap is not None:
        lines.append(
            f"- **Result:** over {len(gap)} trades with a result on both sides the backtest made "
            f"{mean_gap:+.2f}R per trade "
            + ("more than the demo (the backtest is too optimistic)" if mean_gap > 0
               else "less than the demo")
            + "."
        )  # fmt: skip
    lines += [
        (
            f"- **Backtest only:** {len(bt_only)} trades the backtest's account would have "
            "taken that the demo did not (app not running or warming up, sizing refusals, a "
            "different coin list)."
        ),
        (
            f"- **Demo only:** {n - len(found)} demo trades with no backtest setup within "
            f"{int(MATCH_WINDOW.total_seconds() // 60)} minutes (live data the replay did not "
            "see the same way)."
        ),
        "",
        "### Every demo trade",
        "",
        table(rows) if rows else "No closed demo trades in the file.",
        "### Backtest only",
        "",
        table(only) if only else "None.",
    ]
    detail = ["# Demo vs backtest, trade by trade", "", *lines[2:]]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "reconcile.md").write_text("\n".join(detail), encoding="utf-8")
    readme = out_dir / "README.md"
    text = readme.read_text(encoding="utf-8") if readme.exists() else ""
    head, _, rest = text.partition("\n\n")
    readme.write_text(f"{head}\n\n" + "\n".join(lines) + ("\n" + rest if rest else ""), "utf-8")
    summary = {
        "demo_trades": n, "found": len(found),
        "same_strategy": sum(m.same_strategy for m in found),
        "mean_r_gap": mean_gap, "mean_entry_bps": mean_slip, "backtest_only": len(bt_only),
        "coins": sorted({t.symbol for t in demo}), "tick_sizes": {
            s: str(i.tick_size) for s, i in insts.items()},
    }  # fmt: skip
    (out_dir / "reconcile.json").write_text(json.dumps(summary, indent=2, default=str), "utf-8")
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--extract", type=Path, required=True)
    p.add_argument("--overrides-out", type=Path, required=True)
    p.add_argument("--instruments-out", type=Path, required=True)
    a = p.parse_args()
    extract(load_payload(a.extract), a.overrides_out, a.instruments_out)
    print(f"extracted the app's settings and tick sizes from {a.extract}")


if __name__ == "__main__":
    main()
