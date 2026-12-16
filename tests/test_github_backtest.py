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
