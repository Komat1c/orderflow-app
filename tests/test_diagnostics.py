"""Error log and diagnostics export: contents, and that secrets never leave the phone."""

from __future__ import annotations

import json
import logging
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from orderflow.core.config import DiagnosticsSettings, GitHubSettings
from orderflow.runtime import diagnostics
from orderflow.runtime.api import diagnostics_view
from orderflow.runtime.github_backtest import GitHubUploads

from .test_runtime import make_runtime

SECRET = "sk_live_THIS_MUST_NEVER_LEAK_123456"
TOKEN = "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz"


def test_redact_env_values_and_token_shapes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BYBIT_API_SECRET", SECRET)
    text = (
        f"auth failed for {SECRET}; token={TOKEN}; bot 123456789:AAH-abcdefghijklmnopqrstuvwxyz0123 "
        'headers {"X-BAPI-SIGN": "deadbeefcafe"} url http://127.0.0.1:8765/#token=abc123'
    )
    out = diagnostics.redact(text)
    for leak in (SECRET, TOKEN, "AAH-abcdefghijklmnopqrstuvwxyz0123", "deadbeefcafe", "abc123"):
        assert leak not in out
    assert out.count("[redacted]") >= 5
    assert "auth failed for" in out  # ordinary text survives


async def test_export_contains_everything_and_no_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BYBIT_API_SECRET", SECRET)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    diagnostics.install(tmp_path, DiagnosticsSettings())
    request_cleanup = diagnostics.uninstall
    log = logging.getLogger("orderflow.test")
    log.warning("order rejected for key %s", SECRET)
    try:
        raise RuntimeError(f"boom with {TOKEN}")
    except RuntimeError:
        log.exception("engine crashed")
    rt = await make_runtime(tmp_path)
    overrides = tmp_path / "app_overrides.yaml"
    overrides.write_text(f"runtime: {{strategy: standard}}\n# {SECRET}\n")
    rt.overrides_path = overrides

    view = diagnostics_view(rt)
    assert view["error_count"] >= 1 and view["warning_count"] >= 1
    assert view["errors"][0]["message"] == "engine crashed"  # newest first
    assert TOKEN not in view["errors"][0]["trace"]

    path = diagnostics.build_export(rt, {"app_version": "0.1.31"})
    assert diagnostics.export_path(tmp_path, path.name) == path
    assert diagnostics.export_path(tmp_path, "../../etc/passwd") is None
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        for expected in ("README.txt", "info.json", "errors.json", "events.json", "trades.json",
                         "positions.json", "scanner.json", "strategies.json", "settings.json",
                         "app_choices.yaml", "logs/orderflow.log"):  # fmt: skip
            assert expected in names, expected
        blob = b"".join(z.read(n) for n in names).decode("utf-8", "replace")
        info = json.loads(z.read("info.json"))
    assert info["app"]["app_version"] == "0.1.31"
    assert SECRET not in blob and TOKEN not in blob  # secrets never leave the phone
    assert "engine crashed" in blob  # but the errors do
    request_cleanup()


async def test_upload_creates_the_branch_and_replaces_existing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("GITHUB_REPO", "Komat1c/orderflow-app")
    calls: list[httpx.Request] = []
    state = {"branch": False, "file": True}

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        p = req.url.path
        if p.endswith("/git/ref/heads/diagnostics"):
            return httpx.Response(200 if state["branch"] else 404, json={})
        if p.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "abc"}})
        if p.endswith("/git/refs") and req.method == "POST":
            state["branch"] = True
            return httpx.Response(201, json={})
        if "/contents/diagnostics/" in p and req.method == "GET":
            return httpx.Response(200 if state["file"] else 404, json={"sha": "old"})
        if "/contents/diagnostics/" in p and req.method == "PUT":
            return httpx.Response(201, json={"content": {"html_url": "https://github.com/x"}})
        return httpx.Response(404)

    up = GitHubUploads(GitHubSettings(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    url = await up.put_file("diagnostics/d.zip", b"PK", "msg", "diagnostics")
    assert url == "https://github.com/x"
    create = next(r for r in calls if r.method == "POST")
    assert json.loads(create.content) == {"ref": "refs/heads/diagnostics", "sha": "abc"}
    put: Any = json.loads(next(r for r in calls if r.method == "PUT").content)
    assert put["branch"] == "diagnostics" and put["sha"] == "old" and put["content"] == "UEs="
    with pytest.raises(Exception, match="Bad upload path"):
        await up.put_file("../escape.zip", b"x", "m", "diagnostics")
