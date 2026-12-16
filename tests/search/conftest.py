from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from orderflow.search.data import Bars


def make_bars(
    rows: list[tuple[int, float, float, float, float]],
    tick: float = 0.1,
    seconds: int = 60,
    value: float = 1e6,
) -> Bars:
    """Bars from (t, o, h, l, c) rows (prices already on the tick grid)."""
    t = np.array([r[0] for r in rows], dtype=np.int64)
    o, h, lo, c = (np.array([r[i] for r in rows], dtype=float) for i in (1, 2, 3, 4))
    return Bars(
        "TEST", tick, seconds, t, o, h, lo, c, np.full(t.size, value), np.zeros(t.size, dtype=bool)
    )


@pytest.fixture
def synthetic_dir(tmp_path: Path) -> Path:
    from orderflow.search.data.synthetic import make_recording

    return make_recording(tmp_path / "rec", seed=3, days=200)
