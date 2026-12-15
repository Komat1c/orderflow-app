"""Phase 3 regression tests: graceful Android stop/restart, API health instance, and UI fixes."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from orderflow.core.config import Feed, load_settings
from orderflow.runtime import __main__ as rt_main
from orderflow.runtime.api import Api

from .conftest import CONFIG_PATH
from .test_runtime import make_runtime

ROOT = CONFIG_PATH.parents[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def test_api_health_returns_unique_instance_id_and_serves_cache_busted_root(
    tmp_path: Path,
) -> None:
    rt = await make_runtime(tmp_path)
    api1 = Api(rt, "tok")
    api2 = Api(rt, "tok")
    assert api1.instance_id and api2.instance_id and api1.instance_id != api2.instance_id

    server = await asyncio.start_server(api1.handle, "127.0.0.1", 0, reuse_address=True)
    port = server.sockets[0].getsockname()[1]
    async with server, httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
        health = (await c.get("/api/health")).json()
        assert health["ok"] is True and health["instance"] == api1.instance_id
        # MainActivity reloads /?v=<instance>#token=... on restart
        page = await c.get(f"/?v={api1.instance_id}")
        assert page.status_code == 200 and "Orderflow" in page.text


def test_android_main_stops_cleanly_and_restarts_on_same_port(tmp_path: Path) -> None:
    port = _free_port()
    overrides = tmp_path / "overrides.yaml"
    overrides.write_text(
        f"runtime:\n  feed: synthetic\n  api_port: {port}\n  synthetic_history_days: 2\n"
        f"scoring:\n  decision_log_path: null\n"
        f"news:\n  calendar_path: null\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "data"

    def run_once() -> str:
        errors: list[BaseException] = []

        def target() -> None:
            try:
                rt_main.android_main(str(CONFIG_PATH), str(overrides), str(data_dir))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        instance = ""
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                resp = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=0.5)
                if resp.status_code == 200:
                    instance = resp.json()["instance"]
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        assert instance, f"engine did not become healthy (errors={errors})"
        rt_main.android_stop()
        thread.join(timeout=5.0)
        assert not thread.is_alive(), "android_main did not exit cleanly after android_stop()"
        assert not errors, f"unexpected error in android_main: {errors}"
        return instance

    # Two consecutive starts on the exact same port must both succeed with distinct instances
    inst1 = run_once()
    inst2 = run_once()
    assert inst1 != inst2


def test_android_and_dashboard_phase3_guards() -> None:
    android_dir = ROOT / "android/app/src/main/java/com/orderflow/app"
    settings_kt = (android_dir / "SettingsActivity.kt").read_text(encoding="utf-8")
    service_kt = (android_dir / "TradingService.kt").read_text(encoding="utf-8")
    main_kt = (android_dir / "MainActivity.kt").read_text(encoding="utf-8")
    app_js = (ROOT / "src/orderflow/runtime/static/app.js").read_text(encoding="utf-8")

    # Android 15 edge-to-edge WindowInsets on SettingsActivity & testnet->real confirmation
    assert "setOnApplyWindowInsetsListener" in settings_kt
    assert "leavingTestnetForReal" in settings_kt
    assert "TradingService.restart(this)" in settings_kt

    # Clean in-process stop/restart: no AlarmManager or killProcess anywhere
    assert "AlarmManager" not in service_kt
    assert "killProcess" not in service_kt
    assert "android_stop" in service_kt
    assert "STOP_FOREGROUND_REMOVE" in service_kt
    assert "MANAGED_ENV_KEYS" in service_kt

    # MainActivity uses instance-aware restart and clean stop
    assert "TradingService.restart(" in main_kt
    assert "TradingService.stopBot(" in main_kt
    assert "healthInstance()" in main_kt

    # Dashboard uses adaptive price formatting and excludes zero-PnL trades from grossLoss
    assert "const px = (v) =>" in app_js
    assert "pnl.filter((x) => x < 0)" in app_js
    assert "grossLoss > 0 ? grossWin / grossLoss : null" in app_js
