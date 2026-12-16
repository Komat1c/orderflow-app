"""Real-data backtests started from the app (GitHub workflow dispatch, runs and reports)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from orderflow.core.config import GitHubSettings
from orderflow.runtime.github_backtest import GitHubBacktests, GitHubError

TOKEN = "github_pat_SECRET"
PROFILES = ["standard", "deep_sweep", "absorption"]


class FakeGitHub:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.status = 204

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        p = req.url.path
        if p.endswith("/dispatches"):
            return httpx.Response(self.status)
        if p.endswith("/runs"):
            return httpx.Response(200, json={"workflow_runs": [{
                "id": 1, "run_number": 7, "display_title": "Backtest BTCUSDT · deep_sweep",
                "status": "in_progress", "conclusion": None, "run_started_at": "2026-12-16T01:00:00Z",
                "updated_at": "2026-12-16T01:10:00Z", "html_url": "https://github.com/x",
            }]})  # fmt: skip
        if p.endswith("/contents/reports"):
            return httpx.Response(200, json=[
                {"name": "20261215-1510-BTCUSDT", "type": "dir"},
                {"name": "20261216-0100-BTCUSDT-deep_sweep", "type": "dir"},
                {"name": "LATEST.md", "type": "file"},
            ])  # fmt: skip
        if p.endswith("/README.md"):
            return httpx.Response(
                200, text="# Backtest\n\n## Verdict: X\n\n![equity curve](equity.svg)\n"
            )
        if p.endswith("/equity.svg"):
            return httpx.Response(200, text="<svg/>")
        return httpx.Response(404)


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> tuple[GitHubBacktests, FakeGitHub]:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("GITHUB_REPO", "Komat1c/orderflow-app")
    fake = FakeGitHub()
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    return GitHubBacktests(GitHubSettings(), client), fake


async def test_start_dispatches_the_workflow(gh: Any) -> None:
    g, fake = gh
    res = await g.start(["btcusdt", " ETHUSDT "], None, "2025-01-01", "2025-12-31",
                        "deep_sweep", PROFILES)  # fmt: skip
    req = fake.calls[-1]
    assert req.method == "POST"
    assert req.url.path == "/repos/Komat1c/orderflow-app/actions/workflows/backtest.yml/dispatches"
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    body = json.loads(req.content)
    assert body == {"ref": "main", "inputs": {
        "symbols": "BTCUSDT,ETHUSDT", "days": "60", "start": "2025-01-01",
        "end": "2025-12-31", "profile": "deep_sweep"}}  # fmt: skip
    assert TOKEN not in json.dumps(res)


@pytest.mark.parametrize(
    ("args", "msg"),
    [
        ((["BTC/USDT"], 30, None, None, "standard"), "Not a symbol"),
        (([], 30, None, None, "standard"), "Pick 1 to"),
        ((["BTCUSDT"], 0, None, None, "standard"), "Days must be"),
        ((["BTCUSDT"], None, "2025-13-01", None, "standard"), "must look like"),
        ((["BTCUSDT"], None, "2025-02-01", "2025-01-01", "standard"), "before the start"),
        ((["BTCUSDT"], None, "2024-01-01", "2025-12-31", "standard"), "At most"),
        ((["BTCUSDT"], 30, None, None, "../evil"), "Unknown strategy"),
    ],
)
async def test_start_rejects_bad_input(gh: Any, args: tuple[Any, ...], msg: str) -> None:
    g, fake = gh
    with pytest.raises(GitHubError, match=msg):
        await g.start(*args, PROFILES)
    assert not fake.calls  # nothing was sent


async def test_runs_reports_and_report(gh: Any) -> None:
    g, _ = gh
    runs = await g.runs()
    assert runs[0]["number"] == 7 and runs[0]["status"] == "in_progress"
    assert await g.reports() == ["20261216-0100-BTCUSDT-deep_sweep", "20261215-1510-BTCUSDT"]
    r = await g.report("20261216-0100-BTCUSDT-deep_sweep")
    assert r["markdown"].startswith("# Backtest") and r["equity_svg_b64"] == "PHN2Zy8+"
    with pytest.raises(GitHubError, match="Bad report name"):
        await g.report("../../secrets")


async def test_refused_token_and_missing_config(gh: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    g, fake = gh
    fake.status = 403
    with pytest.raises(GitHubError, match="refused the token") as exc:
        await g.start(["BTCUSDT"], 30, None, None, "standard", PROFILES)
    assert TOKEN not in str(exc.value)
    monkeypatch.delenv("GITHUB_TOKEN")
    unset = GitHubBacktests(GitHubSettings())
    assert not unset.configured
    with pytest.raises(GitHubError, match="Add a GitHub token"):
        await unset.runs()


async def test_all_strategies_account_and_sub_reports(gh: Any) -> None:
    g, fake = gh
    await g.start(["BTCUSDT"], 30, None, None, "all", PROFILES, account="85.02,5,10,150")
    body = json.loads(fake.calls[-1].content)
    assert body["inputs"]["profile"] == "all" and body["inputs"]["account"] == "85.02,5,10,150"
    with pytest.raises(GitHubError, match="Bad account"):
        await g.start(["BTCUSDT"], 30, None, None, "all", PROFILES, account="85;rm -rf")
    r = await g.report("20261216-0100-BTCUSDT-all/absorption")
    assert r["markdown"].startswith("# Backtest")
    for bad in ["../x", "a/../../b", "run/sub/deeper"]:
        with pytest.raises(GitHubError, match="Bad report name"):
            await g.report(bad)


async def test_source_and_demo_check_dispatch(gh: Any) -> None:
    g, fake = gh
    await g.start(["BTCUSDT"], 30, None, None, "standard", PROFILES, source="bybit")
    assert json.loads(fake.calls[-1].content)["inputs"]["source"] == "bybit"
    with pytest.raises(GitHubError, match="Data source"):
        await g.start(["BTCUSDT"], 30, None, None, "standard", PROFILES, source="ftx")

    from datetime import date

    from orderflow.runtime.github_backtest import GitHubUploads

    up = GitHubUploads(g.cfg, g._client)
    await up.start_demo_check("reconcile/demo-1.json", ["SOLUSDT", "BTCUSDT"],
                              date(2026, 12, 9), date(2026, 12, 15), ["deep_sweep", "standard"],
                              "91.41,5,10,100")  # fmt: skip
    inputs = json.loads(fake.calls[-1].content)["inputs"]
    assert inputs == {"symbols": "SOLUSDT,BTCUSDT", "start": "2026-12-09", "end": "2026-12-15",
                      "profile": "deep_sweep,standard", "source": "bybit",
                      "reconcile": "reconcile/demo-1.json", "account": "91.41,5,10,100"}  # fmt: skip
    with pytest.raises(GitHubError, match="Bad demo-trades path"):
        await up.start_demo_check("../x.json", ["BTCUSDT"], date(2026, 1, 1), date(2026, 1, 2),
                                  ["standard"], None)  # fmt: skip


async def test_demo_check_sends_complete_days_only(tmp_path: Any) -> None:
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from orderflow.core.models import Side
    from orderflow.execution.models import ManagedTrade, PlannedTarget
    from orderflow.runtime import demo_check

    from .test_runtime import make_runtime

    rt = await make_runtime(tmp_path)
    assert rt.engine is not None
    now = datetime(2026, 12, 16, 8, tzinfo=UTC)

    def trade(tid: str, created: datetime, closed: datetime | None) -> ManagedTrade:
        t = ManagedTrade(tid, "BTCUSDT", Side.BUY, created, Decimal("0.01"), Decimal(100000),
                         Decimal(99000), [PlannedTarget(Decimal(101000), 1.0, "POC")],
                         Decimal(1010), 0.7, strategy="deep_sweep")  # fmt: skip
        t.filled_qty, t.avg_entry, t.closed_ts = Decimal("0.01"), Decimal(100005), closed
        return t

    for t in (
        trade("old", now - timedelta(days=3), now - timedelta(days=3, hours=-1)),
        trade("open", now - timedelta(days=2), None),  # not closed: skipped
        trade("today", now - timedelta(hours=1), now),  # today: checked tomorrow
    ):
        rt.engine.store.save_trade(t)
    p = demo_check.build_payload(rt, 7, now)
    assert [t["trade_id"] for t in p["trades"]] == ["old"]
    assert p["version"] == 1 and p["last"] == "2026-12-15" and p["first"] == "2026-12-09"
    assert p["instruments"]["BTCUSDT"]["tick_size"] == "0.1"
    assert demo_check.pick(p, 6) == (["BTCUSDT"], ["deep_sweep"])
