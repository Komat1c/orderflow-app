"""Session calendar: maps UTC instants to trading "days".

Crypto trades 24/7, so a "day" is a convention. We use a configurable local timezone and
start time (default 00:00 Africa/Cairo). Boundaries are computed in the local zone and
converted to UTC per day, so DST changes are handled correctly:

* Egypt springs forward at local midnight (last Friday of April): 00:00 does not exist,
  so that session starts at the transition instant and is 23h long.
* Egypt falls back at local midnight (end of last Thursday of October): the preceding
  session is 25h long.

All comparisons are made on UTC instants, never on naive local times.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from orderflow.core.config import SessionSettings

_ONE_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Session:
    session_date: date
    start: datetime  # UTC, inclusive
    end: datetime  # UTC, exclusive

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    def contains(self, ts: datetime) -> bool:
        return self.start <= ts < self.end


class SessionCalendar:
    def __init__(self, tz: ZoneInfo, start_time: time) -> None:
        if start_time.tzinfo is not None:
            raise ValueError("start_time must be naive local time")
        self._tz = tz
        self._start_time = start_time
        self._starts: dict[date, datetime] = {}  # session starts are pure functions of the date

    @classmethod
    def from_settings(cls, settings: SessionSettings) -> SessionCalendar:
        return cls(ZoneInfo(settings.timezone), settings.start_time)

    @property
    def tz(self) -> ZoneInfo:
        return self._tz

    def _start_utc(self, d: date) -> datetime:
        # fold=0: a non-existent local time (DST gap) maps to the instant of the
        # transition; an ambiguous one (DST overlap) maps to its first occurrence.
        hit = self._starts.get(d)
        if hit is None:
            local = datetime.combine(d, self._start_time, tzinfo=self._tz)
            hit = self._starts[d] = local.astimezone(UTC)
        return hit

    def session(self, d: date) -> Session:
        return Session(d, self._start_utc(d), self._start_utc(d + _ONE_DAY))

    def session_date(self, ts: datetime) -> date:
        if ts.tzinfo is None:
            raise ValueError("timestamp must be timezone-aware")
        candidate = ts.astimezone(self._tz).date()
        if ts < self._start_utc(candidate):
            candidate -= _ONE_DAY
        elif ts >= self._start_utc(candidate + _ONE_DAY):
            candidate += _ONE_DAY
        return candidate

    def session_for(self, ts: datetime) -> Session:
        return self.session(self.session_date(ts))

    def iter_sessions(self, first: date, last: date) -> Iterator[Session]:
        """Sessions from ``first`` to ``last`` inclusive."""
        d = first
        while d <= last:
            yield self.session(d)
            d += _ONE_DAY

    def lookback(self, ts: datetime, n_sessions: int, *, include_current: bool) -> list[Session]:
        """The ``n_sessions`` most recent sessions relative to ``ts``, oldest first.

        With ``include_current=True`` the session containing ``ts`` (still in progress)
        is the last element; otherwise the window ends with the last *completed* session.
        """
        if n_sessions <= 0:
            raise ValueError("n_sessions must be positive")
        last = self.session_date(ts)
        if not include_current:
            last -= _ONE_DAY
        first = last - timedelta(days=n_sessions - 1)
        return list(self.iter_sessions(first, last))
