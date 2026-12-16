"""Bundled synthetic recordings: the search's smoke test and its zero-edge null test.

:func:`make_recording` writes a recording directory in the exact format the replay writes
(``bars-*.npz``, ``setups-*.csv.gz``, ``ticksim-*.csv.gz``) from a seeded random walk.
With ``edge = 0`` nothing in the setups predicts the path (pure noise: the funnel must
reject everything). With ``edge > 0`` setups whose absorption component is high are
followed by an upward drift (a planted edge the funnel should be able to find).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from orderflow.search.data.record import SETUP_COLUMNS, TICKSIM_COLUMNS, write_csv

START = int(datetime(2023, 1, 1, tzinfo=UTC).timestamp())


def make_recording(
    root: Path,
    seed: int = 7,
    days: int = 420,
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT"),
    bar_seconds: int = 60,
    edge: float = 0.0,
    setup_prob: float = 0.08,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    n = days * 86_400 // bar_seconds
    for si, sym in enumerate(symbols):
        tick = 0.1 if si == 0 else 0.01
        price0 = 30_000.0 if si == 0 else 2_000.0
        sigma = 0.0009 * math.sqrt(bar_seconds / 60)
        t = START + np.arange(n, dtype=np.int64) * bar_seconds
        # setups every 5 minutes with some probability (decided before the path)
        scan = np.arange(0, n, max(1, 300 // bar_seconds))
        is_setup = rng.random(scan.size) < setup_prob
        idx = scan[is_setup]
        absorb = rng.random(idx.size)
        drift = np.zeros(n)
        if edge > 0:
            for i in idx[absorb > 0.8]:
                drift[i + 1 : i + 1 + 240] += edge * sigma
            drift -= drift.mean()  # no overall trend: only the planted setups drift up
        rets = rng.normal(0.0, sigma, n) + drift
        close = price0 * np.exp(np.cumsum(rets))
        opn = np.concatenate([[price0], close[:-1]])
        wig = np.abs(rng.normal(0, sigma / 2, n)) * close
        high = np.maximum(opn, close) + wig
        low = np.minimum(opn, close) - wig

        def to_t(x: np.ndarray, tick: float = tick) -> np.ndarray:
            return np.round(x / tick).astype(np.int64)

        np.savez_compressed(
            root / f"bars-{sym}-2023-01-01.npz",
            t=t,
            o=to_t(opn),
            h=to_t(high),
            l=to_t(low),
            c=to_t(close),
            v=rng.uniform(5e4, 5e5, n),
            tick=np.asarray([tick]),
            seconds=np.asarray([bar_seconds]),
        )
        rows = []
        day_bars = 86_400 // bar_seconds
        for j, i in enumerate(idx):
            if i < day_bars or i + 2 >= n:
                continue
            lo_win = int(rng.integers(30, day_bars))
            session_low = float(low[i - lo_win : i + 1].min())
            last = float(close[i])
            atr = float(
                np.std(np.diff(np.log(close[i - day_bars : i]))) * last * math.sqrt(day_bars)
            )
            ts = datetime.fromtimestamp(int(t[i]) + bar_seconds - 1, UTC).isoformat()
            comp = rng.random(8)
            comp[2] = absorb[j]
            score = float(np.clip(comp.mean() + rng.normal(0, 0.05), 0, 1))
            swept, reclaimed = int(rng.random() < 0.6), int(rng.random() < 0.7)
            veto = "price still below the low" if rng.random() < 0.05 else ""
            stop = session_low - 0.2 * atr
            tgt = last + 2 * (last - stop)
            row = {
                "ts": ts,
                "symbol": sym,
                "tick": tick,
                "last": last,
                "atr": atr,
                "rvol": float(rng.uniform(0.5, 2)),
                "session_low": session_low,
                "low_type": "3D",
                "window": 3,
                "at_low": 1 - swept,
                "swept": swept,
                "sweep": "follow_through" if swept else "none",
                "reclaimed": reclaimed,
                "ext_below_atr": float(rng.uniform(0, 0.8)),
                "closes_below": 0,
                "dist_atr": float((last - session_low) / atr) if atr else 0.0,
                "day_type": str(rng.choice(["normal", "trend", "neutral_center"])),
                "state": "balance",
                "behavior": "undetermined",
                "location": "inside_value",
                "reclaimed_val": int(rng.random() < 0.5),
                "absorption": "none",
                "c_failed_sweep": comp[0],
                "c_excess": comp[1],
                "c_absorption": comp[2],
                "c_exhaustion": comp[3],
                "c_divergence": comp[4],
                "c_value_reclaim": comp[5],
                "c_gamma": "",
                "c_invalidation": comp[7],
                "score": score,
                "coverage": 1.0,
                "entry": last,
                "stop": stop,
                "stop_basis": "synthetic",
                "risk": last - stop,
                "rr": 2.0,
                "targets": f"{tgt}:1:synthetic",
                "vetoes": veto,
                "turn15": int(rng.random() < 0.3),
                "turn30": int(rng.random() < 0.25),
                "turn60": int(rng.random() < 0.2),
                "turn240": int(rng.random() < 0.1),
            }
            rows.append([_s(row[c]) for c in SETUP_COLUMNS])
        write_csv(root / f"setups-{sym}-2023-01-01.csv.gz", SETUP_COLUMNS, rows)
        write_csv(root / f"ticksim-{sym}-2023-01-01.csv.gz", TICKSIM_COLUMNS, [])
    return root


def _s(x: object) -> str:
    if isinstance(x, float | np.floating):
        return f"{float(x):.10g}"
    return str(x)
