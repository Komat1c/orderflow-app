"""Recording icebergs and GEX on the phone, uploading them, and backtesting with them."""

from __future__ import annotations

import gzip
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from orderflow.backtest import data
from orderflow.backtest import simulate as sim
from orderflow.core.config import RecordingSettings, load_settings
from orderflow.core.models import Instrument, Side
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.absorption import IcebergEvent
from orderflow.modules.gex import GammaRegime, GexResult, StrikeGex
from orderflow.runtime.recorder import Recorder

from .conftest import CONFIG_PATH

DAY1 = datetime(2026, 12, 10, 9, tzinfo=UTC)


def ice(ts: datetime, price: str = "100000") -> IcebergEvent:
    return IcebergEvent(
        Side.BUY, Decimal(price), Decimal(5), Decimal(1), 4, ts - timedelta(seconds=30), ts
    )


def gex(ts: datetime) -> GexResult:
    return GexResult("BTC", ts, Decimal(100000), 120, 1.5e6, 3e6, GammaRegime.POSITIVE,
                     Decimal(98000), Decimal(105000), Decimal(95000),
                     (StrikeGex(Decimal(95000), 1e5, -2e5),), "")  # fmt: skip


class FakeUploader:
    def __init__(self, fail: bool = False) -> None:
        self.files: dict[str, bytes] = {}
        self.fail = fail

    async def put_file(self, path: str, content: bytes, message: str, branch: str) -> str:
        if self.fail:
            raise RuntimeError("GitHub refused the token")
        assert branch == "recordings"
        self.files[path] = content
        return ""


async def test_record_upload_prune_and_load_back(tmp_path: Path) -> None:
    rec = Recorder(tmp_path, RecordingSettings(keep_days=2))
    rec.iceberg("BTCUSDT", "bybit_linear", ice(DAY1))
    rec.iceberg("BTCUSDT", "bybit_linear", ice(DAY1 + timedelta(days=1)))
    rec.gex(gex(DAY1), "bybit")
    now = DAY1 + timedelta(days=1, hours=1)
    assert len(rec.pending(now.date())) == 2  # day 1 complete (icebergs + gex); day 2 not yet
    assert rec.stats(now)["since_start"] == {"icebergs": 2, "gex": 1}

    failing = FakeUploader(fail=True)
    assert await rec.upload(failing, now) == 0 and "refused" in (rec.last_error or "")
    assert len(rec.pending(now.date())) == 2  # retried next time

    up = FakeUploader()
    assert await rec.upload(up, now) == 2 and rec.last_error is None
    assert set(up.files) == {
        "recordings/icebergs/BTCUSDT/2026-12-10.jsonl.gz",
        "recordings/gex/BTC/2026-12-10.jsonl.gz",
    }
    assert await rec.upload(up, now) == 0  # nothing uploaded twice

    # The backtest reads exactly what was uploaded.
    root = tmp_path / "checkout" / "recordings"
    for rel, blob in up.files.items():
        p = tmp_path / "checkout" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob)
    got = data.load_recordings(root, "BTCUSDT", "BTC", date(2026, 12, 9), date(2026, 12, 11))
    assert got.icebergs == [ice(DAY1)] and got.iceberg_days == {date(2026, 12, 10)}
    assert got.gex == [
        gex(DAY1).__class__(**{**gex(DAY1).__dict__, "assumptions": got.gex[0].assumptions})
    ]
    assert got.gex[0].regime is GammaRegime.POSITIVE and got.gex_days == {date(2026, 12, 10)}

    # Uploaded days older than keep_days are removed from the phone; not-yet-uploaded stay.
    rec.prune(DAY1 + timedelta(days=5))
    assert [f.stem for f in rec.files()] == ["2026-12-11"]
    assert gzip.decompress(up.files["recordings/gex/BTC/2026-12-10.jsonl.gz"]).count(b"\n") == 1


def test_scans_only_see_what_was_recorded_before_them(
    monkeypatch: pytest.MonkeyPatch, btc: Instrument
) -> None:
    """No look-ahead: each scan gets icebergs/GEX with ts <= the scan time only."""
    from orderflow.sim.synthetic import SyntheticConfig, generate, waypoints

    s = load_settings(CONFIG_PATH)
    cal = SessionCalendar.from_settings(s.session)
    start = cal.session(date(2026, 12, 1)).start
    end = start + timedelta(days=19)
    trades = list(generate(btc, start, end, waypoints([(start, 100000.0), (end, 100500.0)]),
                           SyntheticConfig(step=timedelta(seconds=60), noise=5.0, seed=1)))  # fmt: skip
    evaluate_from = start + timedelta(days=16)
    rec_days = {(evaluate_from + timedelta(days=i)).date() for i in range(3)}
    recs = data.Recordings(
        icebergs=[ice(evaluate_from + timedelta(hours=h)) for h in range(0, 40, 4)],
        gex=[gex(evaluate_from + timedelta(hours=h)) for h in range(0, 40, 6)],
        iceberg_days=rec_days,
        gex_days=rec_days,
    )
    seen: list[tuple[datetime, Any, Any]] = []
    clock: list[datetime] = []

    class Tracking(sim.HistoryBuilder):  # type: ignore[misc,name-defined]
        def on_trade(self, t: Any, *a: Any, **k: Any) -> Any:
            clock[:] = [t.ts]
            return super().on_trade(t, *a, **k)

    def fake_scan(snap: Any, settings: Any, cal: Any, icebergs: Any = None, g: Any = None) -> None:
        seen.append((clock[0], icebergs, g))

    monkeypatch.setattr(sim, "HistoryBuilder", Tracking)
    monkeypatch.setattr(sim, "scan_and_analyze", fake_scan)
    sim.simulate_strategies({"": s}, btc, trades, evaluate_from, recordings=recs)
    assert seen
    for now, icebergs, g in seen:
        assert all(e.ts <= now for e in icebergs or [])
        assert g is None or g.ts <= now
    assert any(icebergs for _, icebergs, _ in seen)  # recorded days do get them
