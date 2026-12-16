"""Plain-language summaries at the top of every report.

Each report's README gets an "In plain words" block (what happened, in money and simple
words, and what to do) followed by a ``<!-- details -->`` marker; the app shows the block
and keeps everything after the marker behind "Show full details".

    python -m orderflow.backtest.plain reports/      # (re)write the block in every report

The block is rebuilt from the report's own data files (summary.json, leaderboard.json,
trials.csv, reconcile.json), so running it again just replaces it.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

MARK = "<!-- details -->"
HEAD = "## In plain words"
R_NOTE = (
    "_R = what one trade risks (the stop-loss distance; 0.5% of the account in these "
    "tests). −0.25R means a trade lost a quarter of what it risked, on average._"
)
SEARCH_NAMES = {
    "sweep_reclaim": "Sweep and reclaim",
    "confirmed_turn": "Wait for the turn",
    "absorption": "Absorption",
    "value_reclaim": "Back into value",
    "maker_reversal": "Limit-order reversal",
    "trend_aligned": "Dips in an uptrend",
    "vwap_stretch": "Stretch from average",
    "range_trade": "Range trading",
}
REASONS = {
    "too few training trades": "too few trades to judge",
    "negative expectancy after fees": "lost money after fees",
    "training drawdown cap": "losses piled up too deep",
    "no out-of-sample trades": "never traded on the new data",
    "in-sample to out-of-sample decay": "fell apart on the new data",
    "fewer than": "too few trades on the new data",
    "out-of-sample drawdown": "losses piled up too deep on the new data",
    "negative expectancy at": "lost money once costs were raised",
    "isolated spike": "only worked at one exact setting",
    "outlier trades": "depended on a few lucky trades",
    "clone of": "a near-copy of a better one",
    "not in the stage-3 top": "not among the best",
}


def _label(name: str, search: bool = False) -> str:
    if search and name in SEARCH_NAMES:
        return SEARCH_NAMES[name]
    try:
        from orderflow.runtime.arena import strategy_label

        return strategy_label(name).replace(" (demo)", "")
    except Exception:  # noqa: BLE001 - labels are cosmetic
        return name.replace("_", " ").capitalize()


def _num(x: Any) -> float:
    try:
        return float(str(x).replace(",", "").replace("%", ""))
    except ValueError:
        return float("nan")


def _money(x: float) -> str:
    sign = "−" if x < 0 else "+"
    return f"{sign}${abs(x):,.0f}"


def _r(x: float) -> str:
    return f"{'−' if x < 0 else '+'}{abs(x):.2f}R"


def _pct(x: float) -> str:
    return f"{'−' if x < 0 else '+'}{abs(x):.1f}%"


def _period(s: dict[str, Any]) -> str:
    syms = ", ".join(x.replace("USDT", "") for x in s.get("symbols", []))
    src = " (Bybit trades)" if s.get("source") == "bybit" else ""
    return f"{syms}, {s.get('first')} to {s.get('last')}{src}"


VERDICT_WORDS = {
    "POSITIVE OUT-OF-SAMPLE EDGE": (
        "Made money, and probably not by luck.",
        "Promising. Confirm it on another period, on demo, before any real money.",
    ),
    "POSITIVE BUT NOT SIGNIFICANT": (
        "Made a small profit, but it could easily be luck.",
        "Keep it on demo and test more data before trusting it.",
    ),
    "NOT ENOUGH EVIDENCE": (
        "Too few trades to tell whether it works.",
        "Test a longer period or more coins before drawing any conclusion.",
    ),
}


def plain_single(s: dict[str, Any], name: str = "") -> list[str]:
    o = s.get("oos") or s.get("configured") or {}
    trades = int(_num(o.get("Trades", 0)) or 0)
    net, ret = _num(o.get("Net P&L", 0)), _num(o.get("Return", 0))
    exp = _num(o.get("Expectancy (R)", 0))
    v = str(s.get("verdict", ""))
    head, todo = VERDICT_WORDS.get(
        v,
        ("Lost money." if exp < 0 else "No reliable profit.",
         "Don't trade it with real money."),
    )  # fmt: skip
    ci = s.get("oos_ci")
    luck = ""
    if ci and trades >= 30:
        lo, hi = ci
        if hi < 0:
            luck = "Not bad luck: even the most hopeful estimate is a loss."
        elif lo > 0:
            luck = "Not luck: even the most cautious estimate is a profit."
        else:
            luck = f"Somewhere between {_r(lo)} and {_r(hi)} per trade, so it could be break-even."
    who = f"**{_label(name)}**: " if name else ""
    lines = [
        HEAD, "",
        f"{who}**{head}** Tested on {_period(s)}.", "",
        f"- **Trades:** {trades}, and {o.get('Win rate', 'n/a')} of them were winners.",
        f"- **Result:** {_money(net)} on a $25,000 test account ({_pct(ret)})"
        + (f", about {_money(net / trades)} per trade ({_r(exp)})." if trades else "."),
        f"- **Worst drop along the way:** {o.get('Max drawdown', 'n/a')}.",
    ]  # fmt: skip
    if luck:
        lines.append(f"- **Luck?** {luck}")
    lines += [f"- **What to do:** {todo}", "", R_NOTE]
    return lines


def plain_multi(s: dict[str, Any]) -> list[str]:
    rows = []
    best = None
    for st in s.get("strategies", []):
        n, e = int(st.get("oos_trades") or 0), float(st.get("expectancy_r") or 0.0)
        if st.get("edge_after_correction"):
            word = "Makes money"
        elif n < 30:
            word = "Too few trades"
        elif e > 0:
            word = "Small profit, could be luck"
        else:
            word = "Loses"
        rows.append(f"| {_label(st['name'])} | {n} | {_r(e) if n else '–'} | {word} |")
        if best is None or e > best[1]:
            best = (st["name"], e)
    winners = [st for st in s.get("strategies", []) if st.get("edge_after_correction")]
    n_st = len(s.get("strategies", []))
    head = (f"**{len(winners)} of {n_st} strategies made money reliably.**" if winners
            else f"**None of the {n_st} strategies made money reliably.**")  # fmt: skip
    lines = [HEAD, "", f"{head} Tested on {_period(s)}.", "",
             "| Strategy | Trades | Per trade | Verdict |", "|---|---|---|---|", *rows, ""]  # fmt: skip
    acc = (s.get("account") or {}).get("stats")
    skipped = (s.get("account") or {}).get("skipped") or {}
    if acc and int(_num(acc.get("Trades", 0)) or 0) > 0:
        net = _num(acc.get("Net P&L", 0))
        lines.append(
            f"**All of them together, as the bot would trade:** {_money(net)} on $25,000 "
            f"({_pct(_num(acc.get('Return', 0)))}), {acc.get('Trades', 0)} trades, worst drop "
            f"{acc.get('Max drawdown', 'n/a')}."
        )
        lines.append("")
    elif acc:
        why = max(skipped, key=lambda k: skipped[k]) if skipped else "no setups"
        why = SKIP_WORDS.get(why, why)
        lines.append(f"**As the bot would trade them with your account settings:** no trades "
                     f"(reason: {why}).")  # fmt: skip
        lines.append("")
    todo = ("Confirm the winners on another period, on demo, before any real money."
            if winners else "Don't trade any of them with real money.")  # fmt: skip
    lines += [f"**What to do:** {todo}", "", R_NOTE]
    return lines


def plain_search(board: dict[str, Any], trials: Path | None) -> list[str]:
    wf = board.get("walk_forward") or {}
    survivors = board.get("survivors") or []
    passed = [x for x in survivors if x.get("holdout_pass")]
    dev = (board.get("split") or {}).get("dev") or ["?", "?"]
    if passed:
        head = (f"**Found {len(passed)} strategy setting(s) that passed every test.** Trade "
                "them on demo first.")  # fmt: skip
    elif survivors:
        head = ("**Nothing safe to trade.** The best one passed most tests but lost money "
                "in the final check on data it had never seen.")  # fmt: skip
    else:
        head = "**Nothing worth trading was found.**"
    lines = [
        HEAD, "",
        head,
        (f"It tried {board.get('n_trials', 0):,} combinations of settings for {len(wf)} "
        f"strategy type(s) on BTC and ETH ({dev[0]} to {dev[1]})."), "",
        "**If each type is re-tuned on the past and then traded on the next months:**", "",
        "| Strategy type | Trades | Per trade | Verdict |", "|---|---|---|---|",
    ]  # fmt: skip
    for fam, v in sorted(wf.items(), key=lambda kv: -(kv[1].get("stitched") or {}).get(
            "expectancy_r", -9)):  # fmt: skip
        st = v.get("stitched") or {}
        e, n = float(st.get("expectancy_r") or 0.0), int(st.get("trades") or 0)
        word = ("Too few trades" if n < 30 else "Makes money" if e > 0.05
                else "About break-even" if e > -0.05 else "Loses")  # fmt: skip
        lines.append(f"| {_label(fam, True)} | {n} | {_r(e) if n else '–'} | {word} |")
    lines.append("")
    for x in survivors[:3]:
        h = x.get("holdout") or {}
        o = x.get("oos") or {}
        lines.append(
            f"- **Closest: {_label(x.get('family', ''), True)}.** {o.get('trades', 0)} test trades "
            f"at {_r(float(o.get('expectancy_r', 0)))}; on the final unseen period "
            f"{h.get('trades', 0)} trades at {_r(float(h.get('expectancy_r', 0)))} "
            f"({'passed' if x.get('holdout_pass') else 'failed'})."
        )
    why = Counter[str]()
    if trials is not None and trials.exists():
        with trials.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                why[_reason(r.get("rejection") or "")] += 1
    why.pop("", None)
    if why:
        top = ", ".join(f"{k} ({v:,})" for k, v in why.most_common(3))
        lines.append(f"- **Why the rest were thrown out:** {top}.")
    todo = ("Run the winners on demo for a few weeks before any real money." if passed
            else "Don't tune this idea further: try a different kind of strategy, or wait "
                 "for new data to test on.")  # fmt: skip
    lines += [f"- **What to do:** {todo}", "", R_NOTE]
    return lines


SKIP_WORDS = {
    "smallest order above the max order value": (
        "the smallest BTC or ETH order costs more than your maximum order value"
    ),
    "order needs more leverage than allowed": "the orders would need more leverage than allowed",
}


def _reason(raw: str) -> str:
    for k, v in REASONS.items():
        if k in raw:
            return v
    return raw


def plain_reconcile(j: dict[str, Any]) -> list[str]:
    n, found = int(j.get("demo_trades", 0)), int(j.get("found", 0))
    lines = [f"**Demo vs backtest:** the backtest found {found} of your {n} demo trades."]
    gap = j.get("mean_r_gap")
    if gap is not None:
        if gap > 0.05:
            lines.append(
                f"On those, the backtest did {_r(gap)} per trade better than the demo really "
                "did, so backtest results are too optimistic by about that much."
            )
        elif gap < -0.05:
            lines.append(f"On those, the demo did {_r(-gap)} per trade better than the backtest.")
        else:
            lines.append("On those, the demo and the backtest ended up about the same.")
    bps = j.get("mean_entry_bps")
    if bps is not None:
        lines.append(
            f"Demo entries were {abs(bps) / 100:.2f}% "
            f"{'worse' if bps > 0 else 'better'} than the backtest's on average."
        )
    if j.get("backtest_only"):
        lines.append(
            f"The backtest also took {j['backtest_only']} trades the demo didn't (app off, "
            "warming up, or skipped by sizing)."
        )
    return [" ".join(lines), ""]


# ------------------------------------------------------------------------------ writing


def add_plain(readme: Path, block: list[str]) -> None:
    """Put ``block`` right under the title, then the details marker (idempotent)."""
    text = readme.read_text(encoding="utf-8")
    if MARK in text:  # drop the previous block
        title, _, rest = text.partition("\n")
        _, _, after = rest.partition(MARK)
        text = title + "\n" + after.lstrip("\n").removeprefix("## Details\n").lstrip("\n")
    title, _, rest = text.partition("\n")
    new = f"{title}\n\n" + "\n".join(block).rstrip() + f"\n\n{MARK}\n\n## Details\n\n"
    readme.write_text(new + rest.lstrip("\n"), encoding="utf-8")


def simplify_dir(d: Path) -> bool:
    """Add the plain block to one report folder (and its per-strategy sub-reports)."""
    readme = d / "README.md"
    if not readme.exists():
        return False
    block: list[str] | None = None
    if (d / "leaderboard.json").exists():
        block = plain_search(json.loads((d / "leaderboard.json").read_text()),
                             d / "trials.csv")  # fmt: skip
    elif (d / "summary.json").exists():
        s = json.loads((d / "summary.json").read_text())
        block = plain_multi(s) if "strategies" in s else plain_single(s, _profile_of(d))
        for sub in sorted(p for p in d.iterdir() if p.is_dir()):
            simplify_dir(sub)
    if block is None:
        return False
    if (d / "reconcile.json").exists():
        block = [HEAD, "", *plain_reconcile(json.loads((d / "reconcile.json").read_text())),
                 *block[2:]]  # fmt: skip
    add_plain(readme, block)
    return True


def _profile_of(d: Path) -> str:
    if (d.parent / "summary.json").exists():  # a strategy inside a multi-strategy run
        return d.name
    m = re.match(r"^\d{8}-\d{4}-(?:[A-Z0-9]+-)+([a-z][a-z0-9_]*)$", d.name)
    return m.group(1) if m and m.group(1) not in ("multi", "all", "bybit") else ""


def refresh_latest(reports: Path) -> None:
    """reports/LATEST.md = the newest report's README with its links made relative."""
    dirs = sorted(p for p in reports.iterdir() if p.is_dir() and re.match(r"^\d{8}-\d{4}-", p.name))
    if not dirs:
        return
    d = dirs[-1]
    text = (d / "README.md").read_text(encoding="utf-8")
    text = re.sub(r"\]\(([a-z0-9_./-]+\.(?:svg|md|json|csv))\)", rf"]({d.name}/\1)", text)
    (reports / "LATEST.md").write_text(text, encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("paths", nargs="+", type=Path, help="report folders, or reports/")
    a = p.parse_args()
    n = 0
    for path in a.paths:
        if (path / "README.md").exists():
            n += simplify_dir(path)
            continue
        for d in sorted(x for x in path.iterdir() if x.is_dir()):
            n += simplify_dir(d)
        if (path / "LATEST.md").exists():
            refresh_latest(path)
    print(f"plain summaries written: {n}")


if __name__ == "__main__":
    main()
