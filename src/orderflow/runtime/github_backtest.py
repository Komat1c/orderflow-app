"""Real-data backtests on GitHub, started and read from the phone.

The honest backtest needs every trade (Binance aggTrades), which is several GB per month for
BTC alone: far too much for a phone. GitHub's servers run it instead
(``.github/workflows/backtest.yml``) and commit the report to ``reports/``. This module lets
the app start that workflow, follow its progress and read the finished reports.

Credentials come from the environment (``GITHUB_TOKEN``, ``GITHUB_REPO``), set by the app
from its Settings screen. Use a fine-grained token for this repository only with
Actions: read and write, Contents: read. The token is never logged or returned.
"""

from __future__ import annotations

import base64
import os
import re
from datetime import UTC, date, datetime
from typing import Any

import httpx

from orderflow.core.config import GitHubSettings

TOKEN_ENV = "GITHUB_TOKEN"
REPO_ENV = "GITHUB_REPO"

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{3,20}$")
# a report folder, or one strategy's report inside an all-strategies run ("run/strategy")
_REPORT_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[a-z0-9_]+)?$")
_STAMPED_RE = re.compile(r"^\d{8}-\d{4}-")  # report folders start with their UTC time
_ACCOUNT_RE = re.compile(r"^\d+(\.\d+)?(,\d+(\.\d+)?){2,3}$")
ALL_STRATEGIES = "all"
REPORT_IMAGES = ("equity.svg", "account.svg")
SOURCES = ("binance", "bybit")  # trade data the workflow can replay


class GitHubError(Exception):
    """A user-facing problem (not configured, bad input, GitHub refused)."""


class GitHubBacktests:
    def __init__(self, cfg: GitHubSettings, client: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self.token = os.environ.get(TOKEN_ENV, "").strip()
        self.repo = os.environ.get(REPO_ENV, "").strip() or cfg.default_repo
        self._client = client

    @property
    def configured(self) -> bool:
        return bool(self.token) and bool(_REPO_RE.match(self.repo))

    async def _call(
        self, method: str, path: str, allow_404: bool = False, **kw: Any
    ) -> httpx.Response:
        if not self.configured:
            raise GitHubError("Add a GitHub token in Settings to run real-data backtests.")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": kw.pop("accept", "application/vnd.github+json"),
            "X-GitHub-Api-Version": self.cfg.api_version,
        }
        client = self._client or httpx.AsyncClient(timeout=self.cfg.timeout_s)
        try:
            resp = await client.request(
                method, f"{self.cfg.api_url}/repos/{self.repo}{path}", headers=headers, **kw
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub unreachable: {type(exc).__name__}") from exc
        finally:
            if self._client is None:
                await client.aclose()
        if resp.status_code in (401, 403):
            raise GitHubError(
                "GitHub refused the token. It needs Actions: read and write, and Contents: "
                "read and write for uploads (logs, recordings)."
            )
        if resp.status_code == 404 and allow_404:
            return resp
        if resp.status_code == 404:
            raise GitHubError(f"Not found on GitHub ({self.repo}): check the repository name.")
        if resp.status_code >= 400:
            raise GitHubError(f"GitHub error {resp.status_code}: {resp.text[:200]}")
        return resp

    # ------------------------------------------------------------------ start a run

    async def start(
        self, symbols: list[str], days: int | None, start: str | None, end: str | None,
        profile: str, profiles: list[str], account: str | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        syms = [s.strip().upper() for s in symbols if s.strip()]
        if not syms or len(syms) > self.cfg.max_symbols:
            raise GitHubError(f"Pick 1 to {self.cfg.max_symbols} coins.")
        bad = [s for s in syms if not _SYMBOL_RE.match(s)]
        if bad:
            raise GitHubError(f"Not a symbol: {', '.join(bad)}")
        inputs = {"symbols": ",".join(syms), "days": str(self.cfg.default_days)}
        if start:
            first = _iso_day(start, "start")
            last = _iso_day(end, "end") if end else None
            if last is not None and last < first:
                raise GitHubError("The end date is before the start date.")
            if ((last or datetime.now(UTC).date()) - first).days + 1 > self.cfg.max_days:
                raise GitHubError(f"At most {self.cfg.max_days} days per run.")
            inputs["start"] = first.isoformat()
            if last is not None:
                inputs["end"] = last.isoformat()
        elif days is not None:
            if not 1 <= days <= self.cfg.max_days:
                raise GitHubError(f"Days must be 1 to {self.cfg.max_days}.")
            inputs["days"] = str(days)
        if profile == ALL_STRATEGIES:
            inputs["profile"] = ALL_STRATEGIES  # every strategy, one replay
        elif profile and profile != "standard":
            if profile not in profiles:
                raise GitHubError(f"Unknown strategy {profile!r}.")
            inputs["profile"] = profile
        if account:
            if not _ACCOUNT_RE.match(account):
                raise GitHubError("Bad account settings.")
            inputs["account"] = account
        if source:
            if source not in SOURCES:
                raise GitHubError(f"Data source must be one of {', '.join(SOURCES)}.")
            inputs["source"] = source
        await self._call(
            "POST", f"/actions/workflows/{self.cfg.workflow}/dispatches",
            json={"ref": self.cfg.ref, "inputs": inputs},
        )  # fmt: skip
        return {"started": True, "inputs": inputs}

    # ------------------------------------------------------------------ read state

    async def runs(self) -> list[dict[str, Any]]:
        """Recent backtest and strategy-search runs, newest first."""
        found: list[dict[str, Any]] = []
        for wf in (self.cfg.workflow, self.cfg.search_workflow):
            resp = await self._call(
                "GET", f"/actions/workflows/{wf}/runs",
                params={"per_page": self.cfg.runs_listed}, allow_404=True,
            )  # fmt: skip
            if resp.status_code == 404:
                continue
            found += resp.json().get("workflow_runs", [])
        found.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        out = []
        for r in found[: self.cfg.runs_listed]:
            out.append({
                "id": r.get("id"), "number": r.get("run_number"),
                "title": r.get("display_title") or r.get("name"),
                "status": r.get("status"), "conclusion": r.get("conclusion"),
                "started": r.get("run_started_at") or r.get("created_at"),
                "updated": r.get("updated_at"), "url": r.get("html_url"),
            })  # fmt: skip
        return out

    async def reports(self) -> list[str]:
        """Report folders in ``reports/``, newest first (names start with the UTC time)."""
        resp = await self._call(
            "GET", f"/contents/{self.cfg.reports_dir}", params={"ref": self.cfg.ref}
        )
        names = [
            e["name"] for e in resp.json()
            if e.get("type") == "dir" and _STAMPED_RE.match(e.get("name", ""))
        ]  # fmt: skip
        return sorted(names, reverse=True)[: self.cfg.reports_listed]

    async def start_search(self, config: str, budget: int | None) -> dict[str, Any]:
        """The strategy search on the recorded dataset (Strategy search workflow)."""
        if not re.match(r"^[a-z0-9_]+$", config):
            raise GitHubError("Bad search config name.")
        if budget is not None and not 10 <= budget <= 20_000:
            raise GitHubError("Budget must be 10 to 20,000 trials per family.")
        inputs = {"mode": "search", "config": config, "dataset": self.cfg.search_dataset}
        if budget is not None:
            inputs["budget"] = str(budget)
        await self._call(
            "POST", f"/actions/workflows/{self.cfg.search_workflow}/dispatches",
            json={"ref": self.cfg.ref, "inputs": inputs},
        )  # fmt: skip
        return {"started": True, "inputs": inputs}

    async def report(self, name: str) -> dict[str, Any]:
        if not _REPORT_RE.match(name) or ".." in name:
            raise GitHubError("Bad report name.")
        base = f"/contents/{self.cfg.reports_dir}/{name}"
        md = await self._call(
            "GET", f"{base}/README.md", params={"ref": self.cfg.ref},
            accept="application/vnd.github.raw",
        )  # fmt: skip
        images: dict[str, str] = {}
        for img in REPORT_IMAGES:
            if f"]({img})" not in md.text:
                continue
            try:
                r = await self._call(
                    "GET", f"{base}/{img}", params={"ref": self.cfg.ref},
                    accept="application/vnd.github.raw",
                )  # fmt: skip
                images[img] = base64.b64encode(r.content).decode("ascii")
            except GitHubError:
                continue
        return {"name": name, "markdown": md.text, "images": images,
                "equity_svg_b64": images.get("equity.svg")}  # fmt: skip


class GitHubUploads(GitHubBacktests):
    """Upload files to a side branch of the repository (diagnostics exports, recordings).

    Side branches keep data out of ``main``: no app build is triggered and the code history
    stays small. A missing branch is created from ``main``."""

    async def ensure_branch(self, branch: str) -> None:
        if not _BRANCH_RE.match(branch):
            raise GitHubError(f"Bad branch name {branch!r}.")
        r = await self._call("GET", f"/git/ref/heads/{branch}", allow_404=True)
        if r.status_code != 404:
            return
        base = await self._call("GET", f"/git/ref/heads/{self.cfg.ref}")
        sha = base.json()["object"]["sha"]
        await self._call("POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": sha})

    async def put_file(self, path: str, content: bytes, message: str, branch: str) -> str:
        """Create or replace ``path`` on ``branch``; returns the file's web address."""
        if not _UPLOAD_PATH_RE.match(path) or ".." in path:
            raise GitHubError(f"Bad upload path {path!r}.")
        await self.ensure_branch(branch)
        body: dict[str, Any] = {
            "message": message, "branch": branch,
            "content": base64.b64encode(content).decode("ascii"),
        }  # fmt: skip
        existing = await self._call(
            "GET", f"/contents/{path}", allow_404=True, params={"ref": branch}
        )
        if existing.status_code == 200:
            body["sha"] = existing.json().get("sha")
        r = await self._call("PUT", f"/contents/{path}", json=body)
        return str((r.json().get("content") or {}).get("html_url") or "")

    async def start_demo_check(
        self, path: str, symbols: list[str], first: date, last: date, strategies: list[str],
        account: str | None,
    ) -> dict[str, Any]:  # fmt: skip
        """Replay the demo's coins and days on Bybit trades and compare with ``path`` (the
        demo trades already uploaded to the diagnostics branch)."""
        if not _UPLOAD_PATH_RE.match(path) or not path.startswith("reconcile/"):
            raise GitHubError(f"Bad demo-trades path {path!r}.")
        bad = [s for s in symbols if not _SYMBOL_RE.match(s)]
        names = [n for n in strategies if re.match(r"^[a-z0-9_]+$", n)]
        if bad or not symbols or not names:
            raise GitHubError("Nothing to check (no coins or strategies).")
        inputs = {
            "symbols": ",".join(symbols), "start": first.isoformat(), "end": last.isoformat(),
            "profile": ",".join(names), "source": "bybit", "reconcile": path,
        }  # fmt: skip
        if account and _ACCOUNT_RE.match(account):
            inputs["account"] = account
        await self._call(
            "POST", f"/actions/workflows/{self.cfg.workflow}/dispatches",
            json={"ref": self.cfg.ref, "inputs": inputs},
        )  # fmt: skip
        return {"started": True, "inputs": inputs}


_BRANCH_RE = re.compile(r"^[A-Za-z0-9_.-]{1,60}$")
_UPLOAD_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+){0,4}$")


def _iso_day(s: str, what: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError as exc:
        raise GitHubError(f"The {what} date must look like 2025-01-31.") from exc
