"""Record what no historical download contains, so future backtests can use it.

* Iceberg events from the live order book (hidden liquidity refilling at the best bid/ask),
  which confirm absorption.
* Options gamma (GEX) snapshots, which the Gamma Support strategy and the gamma score use.

Both are tiny (kilobytes a day). They are appended to daily JSON-lines files under
``<data>/recordings/<kind>/<key>/<YYYY-MM-DD>.jsonl`` (UTC days). Once a day is complete it
is gzipped and uploaded to the ``recordings`` branch of the GitHub repository, where the
real-data backtest picks it up (orderflow.backtest.data.load_recordings).
"""

from __future__ import annotations

import gzip
import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from orderflow.core.config import RecordingSettings
from orderflow.modules.absorption import IcebergEvent
from orderflow.modules.gex import GexResult

log = logging.getLogger(__name__)

ICEBERGS = "icebergs"
GEX = "gex"
STATE_FILE = "uploaded.json"


def iceberg_row(symbol: str, venue: str, ev: IcebergEvent) -> dict[str, Any]:
    return {
        "symbol": symbol, "venue": venue, "ts": ev.ts.isoformat(),
        "first_ts": ev.first_ts.isoformat(), "side": ev.resting_side.value,
        "price": str(ev.price), "executed": str(ev.executed),
        "displayed_peak": str(ev.displayed_peak), "refreshes": ev.refreshes,
    }  # fmt: skip


def gex_row(res: GexResult, provider: str) -> dict[str, Any]:
    def d(x: Any) -> str | None:
        return None if x is None else str(x)

    return {
        "currency": res.currency, "provider": provider, "ts": res.ts.isoformat(),
        "spot": str(res.spot), "options_used": res.options_used, "net_gex": res.net_gex,
        "gross_gex": res.gross_gex, "regime": res.regime.value,
        "zero_gamma": d(res.zero_gamma), "call_wall": d(res.call_wall),
        "put_wall": d(res.put_wall),
        "top_strikes": [[str(s.strike), s.call_gex, s.put_gex] for s in res.top_strikes],
    }  # fmt: skip


class Recorder:
    def __init__(self, data_dir: Path, cfg: RecordingSettings) -> None:
        self.cfg = cfg
        self.root = data_dir / cfg.dir
        self.counts: dict[str, int] = {ICEBERGS: 0, GEX: 0}  # since start
        self.last_upload: datetime | None = None
        self.last_error: str | None = None

    # --------------------------------------------------------------------- writing

    def _append(self, kind: str, key: str, ts: datetime, row: dict[str, Any]) -> None:
        if not self.cfg.enabled:
            return
        day = ts.astimezone(UTC).date()
        path = self.root / kind / key / f"{day.isoformat()}.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, separators=(",", ":")) + "\n")
            self.counts[kind] += 1
        except OSError as exc:  # recording must never disturb trading
            log.warning("recording %s failed: %s", kind, exc)

    def iceberg(self, symbol: str, venue: str, ev: IcebergEvent) -> None:
        self._append(ICEBERGS, symbol, ev.ts, iceberg_row(symbol, venue, ev))

    def gex(self, res: GexResult, provider: str) -> None:
        self._append(GEX, res.currency, res.ts, gex_row(res, provider))

    # --------------------------------------------------------------------- state

    def _state(self) -> dict[str, str]:
        p = self.root / STATE_FILE
        try:
            data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
            return {str(k): str(v) for k, v in data.items()}
        except (OSError, ValueError):
            return {}

    def _save_state(self, state: dict[str, str]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / STATE_FILE).write_text(json.dumps(state, indent=1), encoding="utf-8")

    def files(self) -> list[Path]:
        return sorted(self.root.glob("*/*/*.jsonl")) if self.root.is_dir() else []

    def pending(self, today: date) -> list[Path]:
        """Complete days (before ``today``, UTC) not uploaded yet."""
        done = self._state()
        return [
            f for f in self.files()
            if date.fromisoformat(f.stem) < today and str(f.relative_to(self.root)) not in done
        ]  # fmt: skip

    def stats(self, now: datetime) -> dict[str, Any]:
        files = self.files()
        days = sorted({f.stem for f in files})
        return {
            "enabled": self.cfg.enabled, "upload": self.cfg.upload, "branch": self.cfg.branch,
            "since_start": dict(self.counts), "days_on_phone": len(days),
            "first_day": days[0] if days else None, "files": len(files),
            "pending_upload": len(self.pending(now.astimezone(UTC).date())),
            "uploaded_total": len(self._state()),
            "last_upload": self.last_upload, "last_error": self.last_error,
        }  # fmt: skip

    # --------------------------------------------------------------------- upload

    async def upload(self, uploader: Any, now: datetime) -> int:
        """Gzip and upload every complete day not uploaded yet; prune old local files.
        ``uploader``: a GitHubUploads (anything with ``put_file``)."""
        state = self._state()
        n = 0
        try:
            for f in self.pending(now.astimezone(UTC).date()):
                rel = f.relative_to(self.root)
                remote = f"{self.cfg.dir}/{rel.parent.as_posix()}/{f.stem}.jsonl.gz"
                await uploader.put_file(
                    remote, gzip.compress(f.read_bytes()), f"Recording {rel.as_posix()}",
                    self.cfg.branch,
                )  # fmt: skip
                state[str(rel)] = now.isoformat()
                self._save_state(state)
                n += 1
            self.last_upload, self.last_error = now, None
        except Exception as exc:  # noqa: BLE001 - retried next time; shown in the app
            self.last_error = str(exc)[:300]
            log.warning("recording upload failed (will retry): %s", exc)
        self.prune(now)
        return n

    def prune(self, now: datetime) -> None:
        """Delete local files that are uploaded and older than ``keep_days``."""
        cutoff = now.astimezone(UTC).date() - timedelta(days=self.cfg.keep_days)
        state = self._state()
        for f in self.files():
            if date.fromisoformat(f.stem) < cutoff and str(f.relative_to(self.root)) in state:
                f.unlink(missing_ok=True)
