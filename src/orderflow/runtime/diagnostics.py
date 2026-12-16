"""Error log and exportable diagnostics.

* Every log line goes to a size-capped, rotating file in ``<data>/logs`` (INFO and up), and
  warnings and errors are also kept in memory for the dashboard.
* :func:`build_export` writes one zip with everything needed to understand a problem: the
  logs, recent errors and events, the settings, trades, positions, scanner state and strategy
  stats. Secrets never leave the phone: every value of a credential environment variable,
  and anything shaped like a token, is replaced with ``[redacted]`` in every file.
"""

from __future__ import annotations

import io
import json
import logging
import os
import platform
import re
import sys
import zipfile
from collections import deque
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orderflow.core.config import DiagnosticsSettings

if TYPE_CHECKING:
    from orderflow.runtime.service import Runtime

LOG_DIR = "logs"
LOG_FILE = "orderflow.log"
EXPORT_DIR = "exports"
EXPORT_NAME_RE = re.compile(r"^diagnostics-\d{8}-\d{6}\.zip$")

# Environment variables whose values must never appear in an export.
SECRET_ENV = (
    "BYBIT_API_KEY", "BYBIT_API_SECRET", "BINANCE_API_KEY", "BINANCE_API_SECRET",
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GITHUB_TOKEN", "ORDERFLOW_API_TOKEN",
)  # fmt: skip
# Token shapes, in case one turns up somewhere unexpected (a URL, an error message).
_TOKEN_PATTERNS = (
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),  # Telegram bot token
    re.compile(
        r"(?i)(token|secret|api[_-]?key|signature|X-BAPI-SIGN)(\"?\s*[:=]\s*\"?)[^\s\",&}]+"
    ),
    re.compile(r"#token=[^\s\"']+"),
)
REDACTED = "[redacted]"
_SECRET_MIN_LEN = 6  # shorter values would redact ordinary words


def redact(text: str, extra: tuple[str, ...] = ()) -> str:
    """Remove every credential value and anything shaped like a token."""
    secrets = [os.environ.get(k, "") for k in SECRET_ENV] + list(extra)
    for s in sorted({s.strip() for s in secrets if len(s.strip()) >= _SECRET_MIN_LEN}, key=len,
                    reverse=True):  # fmt: skip
        text = text.replace(s, REDACTED)
    for pat in _TOKEN_PATTERNS:
        text = pat.sub(
            lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}" if m.re.groups >= 2 else REDACTED,
            text,
        )
    return text


class RecentErrors(logging.Handler):
    """Warnings and errors kept in memory for the dashboard (newest last)."""

    def __init__(self, keep: int) -> None:
        super().__init__(level=logging.WARNING)
        self.records: deque[dict[str, Any]] = deque(maxlen=keep)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            exc = ""
            if record.exc_info:
                exc = logging.Formatter().formatException(record.exc_info)
            self.records.append({
                "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "message": redact(record.getMessage()),
                "trace": redact(exc)[-4000:],
            })  # fmt: skip
        except Exception:  # noqa: BLE001 - logging must never raise
            self.handleError(record)


_recent: RecentErrors | None = None


def install(data_dir: Path, cfg: DiagnosticsSettings) -> RecentErrors:
    """Add the rotating log file and the in-memory error list to the root logger (call after
    ``configure_logging``). Safe to call again: replaces its own handlers only."""
    global _recent
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_orderflow_diagnostics", False):
            root.removeHandler(h)
    log_dir = data_dir / LOG_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(
        log_dir / LOG_FILE, maxBytes=int(cfg.log_file_mb * 1024 * 1024),
        backupCount=cfg.log_files_kept, encoding="utf-8",
    )  # fmt: skip
    fh.setLevel(cfg.file_level.upper())
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    recent = RecentErrors(cfg.recent_errors_kept)
    handlers: list[logging.Handler] = [fh, recent]
    for h in handlers:
        setattr(h, "_orderflow_diagnostics", True)  # noqa: B010 - marks our own handlers
        root.addHandler(h)
    if root.level > fh.level:
        root.setLevel(fh.level)
    _recent = recent
    return recent


def uninstall() -> None:
    """Remove the handlers :func:`install` added (tests, shutdown)."""
    global _recent
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_orderflow_diagnostics", False):
            root.removeHandler(h)
            h.close()
    _recent = None


def recent_errors() -> list[dict[str, Any]]:
    return list(_recent.records) if _recent else []


# ------------------------------------------------------------------------------ export


def _section(fn: Any) -> Any:
    """Run one export section; a failure becomes a note instead of breaking the export."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - partial export beats no export
        return {"error": f"{type(exc).__name__}: {exc}"}


def build_export(rt: Runtime, app_info: dict[str, Any] | None = None) -> Path:
    """Write ``<data>/exports/diagnostics-YYYYMMDD-HHMMSS.zip`` and return its path."""
    from orderflow.runtime import api, arena_api

    cfg = rt.s.diagnostics
    days = cfg.export_days
    now = datetime.now(UTC)
    out_dir = rt.data_dir / EXPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in sorted(out_dir.glob("diagnostics-*.zip"))[: -cfg.exports_kept or None]:
        old.unlink(missing_ok=True)  # keep only the newest few
    path = out_dir / f"diagnostics-{now:%Y%m%d-%H%M%S}.zip"

    def plain(o: Any) -> Any:
        try:
            return api._json_default(o)
        except TypeError:
            return str(o)  # anything else (times, paths, ...) as text, never a failure

    def js(obj: Any) -> str:
        return redact(json.dumps(obj, indent=1, default=plain))

    info = {
        "exported_at": now.isoformat(),
        "app": app_info or {},
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "venue": rt.venue.value,
        "mode": rt.s.app.mode.value,
        "feed": rt.s.runtime.feed.value,
        "strategy": rt.s.runtime.strategy,
        "equity": rt.equity,
        "symbols": sorted(rt.views),
    }
    sections: dict[str, Any] = {
        "info.json": info,
        "status.json": lambda: api.status_view(rt),
        "errors.json": recent_errors,
        "events.json": lambda: api.events_view(rt),
        "trades.json": lambda: api.trades_view(rt, days),
        "positions.json": lambda: api.positions_view(rt),
        "outside_bot_closed.json": lambda: api.external_view(rt, days),
        "scanner.json": lambda: api.scanner_view(rt),
        "strategies.json": lambda: arena_api.get_arena_payload(rt),
        "last_in_app_backtest.json": lambda: arena_api.get_last_backtest_report(rt),
        "settings.json": lambda: rt.s.model_dump(),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", _README.format(when=now.isoformat(), days=days))
        for name, fn in sections.items():
            z.writestr(name, js(_section(fn) if callable(fn) else fn))
        for f in sorted((rt.data_dir / LOG_DIR).glob(f"{LOG_FILE}*")):
            z.writestr(f"logs/{f.name}", redact(f.read_text(encoding="utf-8", errors="replace")))
        overrides = getattr(rt, "overrides_path", None)
        if overrides and Path(overrides).exists():
            z.writestr("app_choices.yaml", redact(Path(overrides).read_text(encoding="utf-8")))
    return path


def exports(data_dir: Path) -> list[dict[str, Any]]:
    d = data_dir / EXPORT_DIR
    files = sorted(d.glob("diagnostics-*.zip"), reverse=True) if d.is_dir() else []
    return [{"name": f.name, "size": f.stat().st_size} for f in files]


def export_path(data_dir: Path, name: str) -> Path | None:
    """The export file for ``name``, or None for anything that isn't one of ours."""
    if not EXPORT_NAME_RE.match(name):
        return None
    p = data_dir / EXPORT_DIR / name
    return p if p.is_file() else None


def zip_bytes_listing(path: Path) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as z:
        return z.namelist()


_README = """Orderflow diagnostics export, {when}

What is inside (all secrets removed: API keys, secrets and tokens show as [redacted]):
  info.json                   app version, exchange, mode, strategy, equity
  status.json                 the dashboard's status (engine, risk state, positions)
  errors.json                 recent warnings and errors with stack traces
  events.json                 recent bot events (signals, refusals, orders, alerts)
  trades.json                 the bot's trades over the last {days} days
  positions.json              every open position on the account
  outside_bot_closed.json     positions closed outside the bot (Bybit only)
  scanner.json                what the scanner sees for each coin, with trade status
  strategies.json             each strategy's paper results
  last_in_app_backtest.json   the last quick candle backtest
  settings.json               the effective settings
  app_choices.yaml            the choices made in the app's Settings screen
  logs/                       the bot's log files

Send this file to Claude (or upload it to GitHub from the app) to get help with the app.
"""


