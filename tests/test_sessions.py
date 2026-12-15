from __future__ import annotations

from datetime import date, timedelta
from itertools import pairwise

import pytest

from orderflow.core.sessions import SessionCalendar

from .conftest import utc


def test_winter_session_starts_22_utc(cairo: SessionCalendar) -> None:
    s = cairo.session(date(2026, 12, 15))
    assert s.start == utc(2026, 12, 14, 22)
    assert s.end == utc(2026, 12, 15, 22)
    assert s.duration == timedelta(hours=24)


def test_summer_session_starts_21_utc(cairo: SessionCalendar) -> None:
    s = cairo.session(date(2026, 7, 1))
    assert s.start == utc(2026, 6, 30, 21)
    assert s.duration == timedelta(hours=24)


def test_spring_forward_session_is_23h(cairo: SessionCalendar) -> None:
    # Egypt DST starts at local midnight on the last Friday of April (2026-04-24).
    assert cairo.session(date(2026, 4, 24)).duration == timedelta(hours=23)
    assert cairo.session(date(2026, 4, 23)).duration == timedelta(hours=24)


def test_fall_back_session_is_25h(cairo: SessionCalendar) -> None:
    # DST ends at the end of the last Thursday of October (2026-10-29).
    assert cairo.session(date(2026, 10, 29)).duration == timedelta(hours=25)


def test_sessions_tile_time_with_no_gaps(cairo: SessionCalendar) -> None:
    sessions = list(cairo.iter_sessions(date(2026, 1, 1), date(2026, 12, 31)))
    for a, b in pairwise(sessions):
        assert a.end == b.start
    assert sum((s.duration for s in sessions), timedelta()) == timedelta(days=365)


@pytest.mark.parametrize(
    ("ts", "expected"),
    [
        (utc(2026, 12, 14, 21, 59, 59), date(2026, 12, 14)),
        (utc(2026, 12, 14, 22, 0, 0), date(2026, 12, 15)),
        (utc(2026, 10, 29, 21, 30), date(2026, 10, 29)),  # inside the repeated hour
        (utc(2026, 10, 29, 22, 0), date(2026, 10, 30)),
        (utc(2026, 4, 23, 22, 0), date(2026, 4, 24)),  # spring-forward instant
    ],
)
def test_session_date_boundaries(cairo: SessionCalendar, ts, expected) -> None:  # type: ignore[no-untyped-def]
    assert cairo.session_date(ts) == expected
    assert cairo.session_for(ts).contains(ts)


def test_lookback(cairo: SessionCalendar) -> None:
    ts = utc(2026, 12, 15, 10)
    with_current = cairo.lookback(ts, 3, include_current=True)
    assert [s.session_date for s in with_current] == [date(2026, 12, d) for d in (13, 14, 15)]
    completed = cairo.lookback(ts, 7, include_current=False)
    assert completed[-1].session_date == date(2026, 12, 14)
    assert len(completed) == 7


def test_naive_timestamp_rejected(cairo: SessionCalendar) -> None:
    from datetime import datetime

    with pytest.raises(ValueError):
        cairo.session_date(datetime(2026, 1, 1))  # noqa: DTZ001 - naive on purpose
