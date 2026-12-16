"""Plain-language summaries at the top of the reports."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from orderflow.backtest.plain import MARK, simplify_dir

REPORTS = Path(__file__).resolve().parents[1] / "reports"


def _copy(name: str, tmp: Path) -> Path:
    src = REPORTS / name
    dst = tmp / name
    shutil.copytree(src, dst)
    return dst


def test_single_report_gets_a_plain_block_once(tmp_path: Path) -> None:
    d = tmp_path / "20990101-0000-BTCUSDT-deep_sweep"
    d.mkdir()
    (d / "README.md").write_text("# Backtest: BTCUSDT\n\n**Period:** x\n\n## Verdict: NO EDGE\n")
    (d / "summary.json").write_text(json.dumps({
        "symbols": ["BTCUSDT"], "first": "2025-01-01", "last": "2025-12-31",
        "verdict": "NO EDGE OUT OF SAMPLE", "oos_ci": [-0.5, -0.1],
        "oos": {"Trades": 78, "Win rate": "32%", "Expectancy (R)": "-0.264",
                "Net P&L": "-2,481.33", "Return": "-9.9%", "Max drawdown": "10.6%"},
    }))  # fmt: skip
    assert simplify_dir(d) and simplify_dir(d)  # twice: still one block
    text = (d / "README.md").read_text()
    assert text.count("## In plain words") == 1 and text.count(MARK) == 1
    plain, details = text.split(MARK)
    assert "Lost money" in plain and "−$2,481" in plain and "−$32 per trade" in plain
    assert "even the most hopeful estimate is a loss" in plain
    assert "## Verdict: NO EDGE" in details and "**Period:** x" in details


def test_multi_and_search_reports(tmp_path: Path) -> None:
    if not (REPORTS / "20261216-0834-BTCUSDT-ETHUSDT-multi-bybit").exists():
        return
    d = _copy("20261216-0834-BTCUSDT-ETHUSDT-multi-bybit", tmp_path)
    simplify_dir(d)
    plain = (d / "README.md").read_text().split(MARK)[0]
    assert "None of the 4 strategies made money reliably" in plain
    assert "| Wait for the turn | 72 | −0.24R | Loses |" in plain
    sub = (d / "trend_days" / "README.md").read_text().split(MARK)[0]
    assert "Too few trades to tell" in sub
    s = _copy("20261216-1140-search-orderflow", tmp_path)
    simplify_dir(s)
    plain = (s / "README.md").read_text().split(MARK)[0]
    assert "Nothing safe to trade" in plain and "Wait for the turn" in plain
