# ruff: noqa: ISC004  (long report lines are built from implicitly joined strings)
"""Backtest report: Markdown (renders on GitHub, including on a phone), SVG equity curve,
CSV trade lists and a JSON summary."""

from __future__ import annotations

import csv
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from orderflow.backtest.metrics import Stats, bootstrap_mean_ci, breakdown, stats
from orderflow.backtest.portfolio import PortfolioResult
from orderflow.backtest.simulate import Candidate
from orderflow.backtest.walkforward import WalkForward
from orderflow.core.config import Settings
from orderflow.core.sessions import SessionCalendar

TAGS = [
    "low_type",
    "sweep",
    "behavior",
    "absorption",
    "exhaustion",
    "divergence",
    "day_type",
    "state",
    "gex",
]


@dataclass(frozen=True)
class Verdict:
    label: str
    explanation: str


def table(rows: Sequence[dict[str, Any]]) -> str:
    if not rows:
        return "_none_\n"
    cols = list(rows[0])
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(str(r.get(c, "")) for c in cols) + " |" for r in rows]
    return "\n".join(out) + "\n"


def svg_curve(
    series: dict[str, list[tuple[datetime, float]]],
    start_equity: float,
    width: int = 720,
    height: int = 260,
) -> str:
    colors = ["#2b59c3", "#138a4a", "#c0392b"]
    pts_all = [(t, v) for s in series.values() for t, v in s]
    if not pts_all:
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="60"><text x="10" y="35" font-family="sans-serif" font-size="14">No closed trades</text></svg>'
    t0 = min(t for t, _ in pts_all).timestamp()
    t1 = max(t for t, _ in pts_all).timestamp()
    vals = [v for _, v in pts_all] + [start_equity]
    lo, hi = min(vals), max(vals)
    pad, span_t, span_v = 50, max(t1 - t0, 1), max(hi - lo, 1e-9)

    def xy(t: datetime, v: float) -> str:
        x = pad + (t.timestamp() - t0) / span_t * (width - pad - 10)
        y = height - 30 - (v - lo) / span_v * (height - 50)
        return f"{x:.1f},{y:.1f}"

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" font-family="sans-serif" font-size="11">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
    ]
    y0 = height - 30 - (start_equity - lo) / span_v * (height - 50)
    parts.append(
        f'<line x1="{pad}" y1="{y0:.1f}" x2="{width - 10}" y2="{y0:.1f}" stroke="#cccccc" stroke-dasharray="4 3"/>'
    )
    parts.append(f'<text x="4" y="{y0 + 4:.1f}" fill="#666">{start_equity:,.0f}</text>')
    parts.append(
        f'<text x="4" y="24" fill="#666">{hi:,.0f}</text><text x="4" y="{height - 30}" fill="#666">{lo:,.0f}</text>'
    )
    for i, (name, s) in enumerate(series.items()):
        if not s:
            continue
        pts = [xy(s[0][0], start_equity)] + [xy(t, v) for t, v in s]
        c = colors[i % len(colors)]
        parts.append(
            f'<polyline fill="none" stroke="{c}" stroke-width="2" points="{" ".join(pts)}"/>'
        )
        parts.append(f'<text x="{pad + 10 + i * 220}" y="{height - 8}" fill="{c}">■ {name}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def verdict(wf: WalkForward, settings: Settings, ci: tuple[float, float] | None) -> Verdict:
    oos = [t.candidate.r for t in wf.oos_taken]
    n = len(oos)
    e = sum(oos) / n if n else 0.0
    need = settings.backtest.min_trades_for_verdict
    if n < need:
        return Verdict(
            "NOT ENOUGH EVIDENCE",
            f"Only {n} out-of-sample trades (need at least {need}). Test a longer "
            "period or more symbols before drawing any conclusion.",
        )
    if ci is not None and ci[0] > 0:
        return Verdict(
            "POSITIVE OUT-OF-SAMPLE EDGE",
            f"Out-of-sample expectancy {e:+.3f}R over {n} trades, and the 95% interval "
            f"({ci[0]:+.3f}R to {ci[1]:+.3f}R) excludes zero.",
        )
    if e > 0:
        return Verdict(
            "POSITIVE BUT NOT SIGNIFICANT",
            f"Out-of-sample expectancy {e:+.3f}R over {n} trades, but the 95% interval "
            f"includes zero: it could be luck.",
        )
    return Verdict(
        "NO EDGE OUT OF SAMPLE",
        f"Out-of-sample expectancy {e:+.3f}R over {n} trades. Do not trade this live.",
    )


def warnings(
    wf: WalkForward, configured: Stats, cands: Sequence[Candidate], demo: bool,
    coverage: dict[str, dict[str, int]] | None = None,
) -> list[str]:  # fmt: skip
    out = []
    oos = [t.candidate.r for t in wf.oos_taken]
    oos_e = sum(oos) / len(oos) if oos else 0.0
    if demo:
        out.append(
            "**Synthetic data.** This run used generated prices built to bounce off their "
            "lows. It only checks that the pipeline works; the numbers mean nothing."
        )
    if wf.is_expectancy > 0 and wf.is_expectancy - oos_e > 0.2:
        out.append(
            f"**Overfitting risk:** the best thresholds chosen with hindsight earn "
            f"{wf.is_expectancy:+.3f}R, but out of sample only {oos_e:+.3f}R. Expect live "
            "results closer to the out-of-sample figure, or worse."
        )
    if wf.combos_tried > 1:
        out.append(
            f"{wf.combos_tried} threshold combinations were tried. The more you try, the more "
            "a good-looking result can be luck; trust the out-of-sample numbers, not the best "
            "in-sample ones, and do not keep re-tuning to the same data."
        )
    else:
        out.append(
            "Thresholds were fixed in advance (nothing tuned), so the whole period is "
            "out-of-sample. Do not change them after seeing this result."
        )
    defaults = sum(f.chosen_from.startswith("default") for f in wf.folds)
    if defaults:
        out.append(
            f"{defaults} fold(s) had too few training trades and fell back to the "
            "configured thresholds."
        )
    if configured.trades and configured.trades < 30:
        out.append(
            f"The configured thresholds produced only {configured.trades} trades: "
            "statistics on so few trades are very noisy."
        )
    cov = coverage or {}
    total = sum(c.get("days", 0) for c in cov.values())
    ice = sum(c.get("iceberg_days", 0) for c in cov.values())
    gex = sum(c.get("gex_days", 0) for c in cov.values())
    if all(c.tags.get("gex") == "unknown" for c in cands) and not gex:
        out.append(
            "No options (GEX) history for this period, so the gamma component was missing "
            "(its weight was redistributed). The app records GEX from now on; backtests of "
            "recorded days will include it."
        )
    elif total:
        out.append(f"Options GEX from the app's recordings on {gex} of {total} symbol-days.")
    if ice:
        out.append(
            f"Order-book icebergs from the app's recordings (Bybit book) on {ice} of {total} "
            "symbol-days; the other days had no iceberg confirmation of absorption."
        )
    else:
        out.append(
            "No order-book history for this period, so iceberg confirmation of absorption "
            "is absent (it is used live). The app records icebergs from now on."
        )
    return out


def data_label(source: str) -> str:
    if source == "bybit":
        return "Bybit USDT perpetual public trades (public.bybit.com, the bot's exchange)"
    return "Binance USD-M futures `aggTrades` (data.binance.vision)"


def write_report(
    out_dir: Path,
    settings: Settings,
    cal: SessionCalendar,
    symbols: Sequence[str],
    first: date,
    last: date,
    cands: Sequence[Candidate],
    configured: PortfolioResult,
    wf: WalkForward,
    demo: bool,
    per_symbol: dict[str, int],
    profile: str | None = None,
    coverage: dict[str, dict[str, int]] | None = None,
    source: str = "binance",
    unfilled: tuple[int, int] = (0, 0),
) -> Verdict:
    out_dir.mkdir(parents=True, exist_ok=True)
    bt, sc, p = settings.backtest, settings.scoring, settings.execution.paper
    cfg_stats = stats(configured, cal, first, last)
    oos_start = wf.folds[0].test.start_equity if wf.folds else configured.start_equity
    oos_taken = sorted(wf.oos_taken, key=lambda t: t.candidate.exit_ts or t.candidate.signal_ts)
    oos_curve: list[tuple[datetime, float]] = []
    eq = oos_start
    for t in oos_taken:
        eq += t.pnl_usd
        oos_curve.append((t.candidate.exit_ts or t.candidate.signal_ts, eq))
    oos_res = PortfolioResult(oos_start, taken=oos_taken, equity_curve=oos_curve)
    oos_first = cal.session_date(wf.folds[0].test_start) if wf.folds else first
    oos_stats = stats(oos_res, cal, oos_first, last)
    ci = bootstrap_mean_ci([t.candidate.r for t in wf.oos_taken], bt.bootstrap_samples, bt.seed)
    v = verdict(wf, settings, ci)

    (out_dir / "equity.svg").write_text(
        svg_curve(
            {
                f"Configured (score ≥ {sc.min_score}, R:R ≥ {sc.min_rr})": configured.equity_curve,
                "Walk-forward out-of-sample": oos_res.equity_curve,
            },
            configured.start_equity,
        ),
        encoding="utf-8",
    )

    fold_rows = [{
        "Fold": f.index, "Train from": cal.session_date(f.train_start).isoformat(),
        "Test": (
            f"{cal.session_date(f.test_start).isoformat()} → "
            f"{cal.session_date(f.test_end - timedelta(microseconds=1)).isoformat()}"
        ),
        "Chosen score / R:R": f"{f.chosen[0]} / {f.chosen[1]}", "How": f.chosen_from,
        "Train exp. (R)": "n/a" if f.train_expectancy is None else f"{f.train_expectancy:+.3f}",
        "Train trades": f.train_trades, "Test trades": len(f.test_rs),
        "Test exp. (R)": f"{sum(f.test_rs) / len(f.test_rs):+.3f}" if f.test_rs else "n/a",
    } for f in wf.folds]  # fmt: skip

    lines = [
        f"# Backtest: {', '.join(symbols)}" + (f" · profile `{profile}`" if profile else ""),
        "",
        f"**Period evaluated:** {first} → {last} (Cairo sessions) · "
        f"**Generated:** {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
        "",
        *(
            [
                "**SHORT test.** Shorts at 3D/7D *highs*, simulated by replaying the market upside "
                "down (price flipped, buyers and sellers swapped) through the unchanged long-side "
                "analysis. Fees are charged on real prices and the CSV files show real prices; "
                'in the breakdowns below, "low" means the high and "buyers" the sellers.',
                "",
            ]
            if any(c.mirror for c in cands)
            else []
        ),
        f"## Verdict: {v.label}",
        "",
        v.explanation,
        "",
        "![equity curve](equity.svg)",
        "",
        "## Results with the configured thresholds",
        "",
        f"Score ≥ {sc.min_score}, R:R ≥ {sc.min_rr}, {settings.risk.risk_per_trade_pct}% risk per "
        f"trade, max {settings.risk.max_open_trades} open, {settings.risk.max_trades_per_day}/day, "
        f"{settings.risk.max_daily_loss_pct}% daily loss limit, starting equity "
        f"{configured.start_equity:,.0f}.",
        "",
        table([cfg_stats.row()]),
        "Skipped by portfolio rules: "
        + (", ".join(f"{k}: {n}" for k, n in configured.skipped.items()) or "none"),
        "",
        "## Walk-forward (out-of-sample)",
        "",
        f"{bt.folds} time-ordered folds, {bt.walk_forward.value} training window. Thresholds "
        "chosen on the training data only, then applied unchanged to the next fold.",
        "",
        table(fold_rows),
        "**All test folds together (out-of-sample):**",
        "",
        table([oos_stats.row()]),
        (
            "95% bootstrap interval for OOS expectancy: "
            + (f"{ci[0]:+.3f}R to {ci[1]:+.3f}R" if ci else "n/a (fewer than 2 trades)")
        ),
        "",
        f"Best thresholds with hindsight on the whole period (in-sample): score ≥ {wf.is_best[0]}, "
        f"R:R ≥ {wf.is_best[1]} → {wf.is_expectancy:+.3f}R over {wf.is_trades} trades.",
        "",
        "## Warnings",
        "",
        *[f"- {w}" for w in warnings(wf, cfg_stats, cands, demo, coverage)],
        *(
            [
                f"- Limit entries: {unfilled[0]} of {unfilled[1]} setups were never filled "
                f"within {settings.execution.entry_timeout_s:g} s (the price did not trade "
                f"{p.limit_fill_through_ticks} tick(s) through the bid). Missed setups are not "
                "trades and are left out; the ones that did fill include the ones that kept "
                "falling."
            ]
            if unfilled[1] and sc.entry.value != "market"
            else []
        ),
        "",
        "## Breakdown by setup type (configured thresholds)",
        "",
    ]
    for tag in TAGS:
        rows = breakdown(configured.taken, tag)
        if rows:
            lines += [f"**{tag}**", "", table(rows)]
    lines += [
        "## Method",
        "",
        f"- Data: {data_label(source)} (aggressor side included), prints merged per "
        f"{bt.compression_ms} ms, price and side (volume at price, delta and highs/lows exact).",
        "- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, "
        "footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score "
        f"≥ {bt.study_min_score} and R:R ≥ {bt.study_min_rr} were simulated tick by tick: "
        + (
            f"entry as a resting limit bid {sc.limit_offset_ticks} tick(s) under the last trade, "
            f"filled only when traded {p.limit_fill_through_ticks} tick(s) through within "
            f"{settings.execution.entry_timeout_s:g} s, maker fee {p.maker_fee_rate:.3%}; "
            if sc.entry.value != "market"
            else f"entry at the next print + {p.slippage_ticks} ticks, taker fee "
            f"{p.taker_fee_rate:.3%}; "
        )
        + "stop at the "
        f"first print at or below it − {p.slippage_ticks} ticks; targets only when traded "
        f"{p.limit_fill_through_ticks} tick(s) through, maker fee {p.maker_fee_rate:.3%}; stop to "
        "breakeven after target 1.",
        "- Portfolio rules applied afterwards in signal order (see above).",
        f"- Candidates per symbol: {', '.join(f'{k}: {n}' for k, n in per_symbol.items())}.",
        *(
            [
                "- Prints replayed (incl. warm-up): "
                + ", ".join(f"{k}: {c.get('prints', 0):,}" for k, c in (coverage or {}).items())
                + "."
                + (
                    f" Days without data: {missing}."
                    if (missing := sum(c.get("missing_days", 0) for c in (coverage or {}).values()))
                    else ""
                )
            ]
            if coverage and any("prints" in c for c in coverage.values())
            else []
        ),
        "- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), "
        "`summary.json`.",
        "",
    ]
    (out_dir / "README.md").write_text("\n".join(lines), encoding="utf-8")
    _write_csv(
        out_dir / "trades.csv",
        [t.candidate for t in configured.taken],
        {t.candidate.cid: t.pnl_usd for t in configured.taken},
    )
    _write_csv(out_dir / "candidates.csv", list(cands), {})
    (out_dir / "summary.json").write_text(
        json.dumps(
            {
                "symbols": list(symbols),
                "source": source,
                "first": str(first),
                "last": str(last),
                "verdict": v.label,
                "configured": cfg_stats.row(),
                "oos": oos_stats.row(),
                "oos_ci": ci,
                "folds": fold_rows,
                "in_sample_best": list(wf.is_best),
                "candidates": len(cands),
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return v


def _write_csv(path: Path, cands: Sequence[Candidate], pnl: dict[str, float]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "id",
                "symbol",
                "direction",
                "signal",
                "entry_time",
                "exit_time",
                "score",
                "planned_rr",
                "entry",
                "initial_stop",
                "final_stop",
                "targets",
                "exit_reason",
                "targets_hit",
                "r",
                "pnl_usd",
                *TAGS,
            ]
        )
        for c in cands:
            w.writerow(
                [
                    c.cid,
                    c.symbol,
                    "short" if c.mirror else "long",
                    c.signal_ts.isoformat(),
                    c.entry_ts.isoformat() if c.entry_ts else "",
                    c.exit_ts.isoformat() if c.exit_ts else "",
                    f"{c.score:.3f}",
                    f"{c.rr:.2f}",
                    _px(c.entry, c.mirror),
                    _px(c.initial_stop, c.mirror),
                    _px(c.stop, c.mirror),
                    " ".join(_px(p, c.mirror) for p, _ in c.targets),
                    c.exit_reason,
                    c.targets_hit,
                    f"{c.r:.3f}",
                    f"{pnl[c.cid]:.2f}" if c.cid in pnl else "",
                    *[c.tags.get(t, "") for t in TAGS],
                ]
            )


def _px(x: float | None, mirror: float = 0.0) -> str:
    """A price as text; for a short simulated on mirrored data, the real price."""
    if x is None:
        return ""
    return f"{(mirror - x) if mirror else x:.10g}"


# ------------------------------------------------------------- many strategies, one replay


@dataclass(frozen=True)
class StrategyRow:
    name: str
    verdict: Verdict
    oos_rs: list[float]  # out-of-sample R per trade


CORRECTION_MIN_SAMPLES = 20_000  # bootstrap samples for the multiple-testing interval


def write_summary(
    out_dir: Path, settings: Settings, cal: SessionCalendar, symbols: Sequence[str],
    first: date, last: date, rows: Sequence[StrategyRow], account: PortfolioResult | None,
    sizing: Any, demo: bool, account_lots_from: str = "", source: str = "binance",
) -> str:  # fmt: skip
    """Ranking of every strategy scored on the same replay, with a multiple-testing check,
    and the whole account as the bot would trade it. Returns a one-line summary."""
    out_dir.mkdir(parents=True, exist_ok=True)
    bt = settings.backtest
    n = max(1, len(rows))
    level = 1 - 0.05 / n  # Bonferroni: keep the chance of ANY lucky "pass" near 5%
    samples = max(bt.bootstrap_samples, CORRECTION_MIN_SAMPLES)

    def rng(ci: tuple[float, float] | None) -> str:
        return "n/a" if ci is None else f"{ci[0]:+.2f} to {ci[1]:+.2f}"

    ranked = []
    for r in rows:
        k = len(r.oos_rs)
        exp = sum(r.oos_rs) / k if k else 0.0
        ci = bootstrap_mean_ci(r.oos_rs, bt.bootstrap_samples, bt.seed)
        adj = bootstrap_mean_ci(r.oos_rs, samples, bt.seed, level=level)
        passes = adj is not None and adj[0] > 0 and k >= bt.min_trades_for_verdict
        ranked.append((exp, r, k, ci, adj, passes))
    # enough trades to judge first, then by out-of-sample expectancy
    ranked.sort(key=lambda x: (x[2] >= bt.min_trades_for_verdict, x[0]), reverse=True)
    table_rows = [{
        "#": i + 1, "Strategy": f"[{r.name}]({r.name}/README.md)", "OOS trades": k,
        "Win rate": f"{sum(x > 0 for x in r.oos_rs) / k:.0%}" if k else "n/a",
        "Expectancy (R)": f"{exp:+.3f}" if k else "n/a", "95% range": rng(ci),
        f"Range corrected for {n} tests": rng(adj),
        "Edge after correction": "YES" if passes else "no", "Verdict": r.verdict.label,
    } for i, (exp, r, k, ci, adj, passes) in enumerate(ranked)]  # fmt: skip
    winners = [r.name for (_, r, _, _, _, p) in ranked if p]
    headline = (
        f"{len(winners)} of {n} strategies show an edge after correcting for {n} tests: "
        + ", ".join(winners)
        if winners
        else f"None of the {n} strategies shows an edge after correcting for {n} tests."
    )
    lines = [
        f"# Backtest: all strategies · {', '.join(symbols)}",
        "",
        f"**Period evaluated:** {first} → {last} (Cairo sessions) · "
        f"**Generated:** {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
        "",
        f"{n} strategies scored on **the same replay** of every real trade (each also has "
        "its own full report: tap its name).",
        "",
        f"## Result: {headline}",
        "",
        table(table_rows),
        f"**Reading this:** with {n} strategies tested at once, one of them looking good by "
        "luck is likely. The corrected range widens each interval so that the chance of ANY "
        f"lucky pass stays near 5%. Only a strategy whose corrected range is entirely above "
        f"zero, with at least {bt.min_trades_for_verdict} trades, counts as evidence of an "
        "edge, and even then it should be confirmed on another period before real money.",
        "",
    ]
    summary_account: dict[str, Any] | None = None
    if account is not None:
        acc = stats(account, cal, first, last)
        how = (
            f"fixed order value {sizing.min_usd:g}–{sizing.max_usd:g} USD per trade "
            f"(scaled by setup quality, {account_lots_from} lot sizes"
            + (
                f", one smallest order allowed up to {sizing.lot_cap_usd:g} USD"
                if sizing.lot_cap_usd
                else ""
            )
            + ")"
            if sizing is not None
            else f"{settings.risk.risk_per_trade_pct}% of equity at risk per trade"
        )
        by: dict[str, list[float]] = {}
        for t in account.taken:
            by.setdefault(t.candidate.tags.get("strategy", "?"), []).append(t.pnl_usd)
        won = [{"Strategy": k, "Trades": len(v), "Net P&L": f"{sum(v):+,.2f}"}
               for k, v in sorted(by.items(), key=lambda kv: -len(kv[1]))]  # fmt: skip
        (out_dir / "account.svg").write_text(
            svg_curve({"Account": account.equity_curve}, account.start_equity),
            encoding="utf-8",
        )
        lines += [
            "## Your account, as the bot would trade it",
            "",
            f"All {n} strategies on ONE account, routed like the live bot: each strategy's "
            "setups that pass its own thresholds; when several fire on the same coin at the "
            "same bar, the highest score wins; then the account's limits "
            f"({settings.risk.max_open_trades} open, {settings.risk.max_trades_per_day} per day, "
            f"{settings.risk.max_daily_loss_pct}% daily loss, one trade per coin, cooldown "
            f"after a stop-out). Sizing: {how}. Starting equity {account.start_equity:,.2f}.",
            "",
            "![account equity](account.svg)",
            "",
            table([acc.row()]),
            "Skipped: " + (", ".join(f"{k}: {v}" for k, v in account.skipped.items()) or "none"),
            "",
            "**Trades by strategy (who won the routing):**",
            "",
            table(won),
        ]
        summary_account = {"stats": acc.row(), "skipped": account.skipped}
    lines += [
        "## Still different from live",
        "",
        *(
            [
                "- The replay uses Binance trades; the bot watches Bybit (prices track closely, "
                "the individual trades differ). Run with source `bybit` to use Bybit's own."
            ]
            if source != "bybit"
            else [
                "- Bybit's own trades are replayed; the bot's live data can still miss or "
                "delay a few (reconnects, restarts)."
            ]
        ),
        "- Order-book icebergs and options gamma are only available from the days the app "
        "has recorded them.",
        "- Not simulated: news pauses, the Asia-session skip of Mle2 Maker, the warm-up after "
        "restarts, manual approvals. Limit entries assume a fill once the price trades "
        "through the bid (the queue position is unknown).",
        *(["- **Synthetic data**: this run only checks the pipeline."] if demo else []),
        "",
    ]
    (out_dir / "README.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / "summary.json").write_text(json.dumps({
        "symbols": list(symbols), "first": str(first), "last": str(last), "source": source,
        "strategies": [{"name": r.name, "verdict": r.verdict.label, "oos_trades": k,
                        "expectancy_r": exp if k else None, "ci95": ci, "ci_corrected": adj,
                        "edge_after_correction": p} for (exp, r, k, ci, adj, p) in ranked],
        "account": summary_account, "headline": headline,
    }, indent=2, default=str), encoding="utf-8")  # fmt: skip
    return headline
