"""nightdesk.calendar_store — local JSON calendar (stdlib only).

Events are stored in ``events.json`` as a list of
``{id, title, start, end, attendees, source}``. Times are ISO 8601 with
timezone (seed data uses +08:00, Asia/Shanghai working hours 09:00-18:00).

Writes are atomic: the file is written to a temp file in the same
directory and then renamed over ``events.json``, so a crash mid-write
cannot leave a half-written calendar behind.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
WORK_START = time(9, 0)
WORK_END = time(18, 0)


class CalendarConflict(Exception):
    """Raised when add_event would double-book an overlapping event."""


def _parse_dt(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SHANGHAI)
    return dt


def _overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


class CalendarStore:
    """Local JSON-backed calendar."""

    def __init__(self, calendar_dir: str | Path):
        self.calendar_dir = Path(calendar_dir)
        self.calendar_dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.calendar_dir / "events.json"
        self._events: list[dict] = self._load()

    # -- persistence ----------------------------------------------------
    def _load(self) -> list[dict]:
        if not self.events_path.exists():
            return []
        try:
            data = json.loads(self.events_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        return [e for e in data if isinstance(e, dict)]

    def _save(self) -> None:
        """Atomically persist events.json (write temp file + rename)."""
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.calendar_dir), prefix="events.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._events, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp_name, self.events_path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _next_id(self) -> str:
        existing = {str(e.get("id", "")) for e in self._events}
        n = len(self._events) + 1
        while f"evt-{n:03d}" in existing:
            n += 1
        return f"evt-{n:03d}"

    # -- queries --------------------------------------------------------
    def list_events(self, day=None) -> list[dict]:
        """All events, or only those starting on ``day`` (a date or ISO date str)."""
        events = sorted(self._events, key=lambda e: str(e.get("start", "")))
        if day is None:
            return list(events)
        if isinstance(day, str):
            day = datetime.fromisoformat(day).date() if "T" in day else datetime.strptime(day, "%Y-%m-%d").date()
        return [
            e
            for e in events
            if _parse_dt(e["start"]).date() == day
        ]

    def has_conflict(self, start: str | datetime, end: str | datetime) -> bool:
        start_dt, end_dt = _parse_dt(start), _parse_dt(end)
        for event in self._events:
            try:
                ev_start = _parse_dt(event["start"])
                ev_end = _parse_dt(event["end"])
            except (KeyError, ValueError):
                continue
            if _overlaps(start_dt, end_dt, ev_start, ev_end):
                return True
        return False

    def find_free_slot(
        self,
        duration_min: int,
        earliest: str | datetime,
        latest: str | datetime,
        step_min: int = 30,
    ) -> tuple[datetime, datetime] | None:
        """First free slot of ``duration_min`` minutes within [earliest, latest].

        Defaults to working hours 09:00-18:00 Asia/Shanghai: candidate
        starts are clipped into working hours and slots that would run
        past 18:00 are skipped. Returns ``(start, end)`` datetimes with
        tzinfo, or ``None`` when no slot fits.
        """
        earliest_dt, latest_dt = _parse_dt(earliest), _parse_dt(latest)
        duration = timedelta(minutes=duration_min)
        step = timedelta(minutes=step_min)
        candidate = earliest_dt

        while candidate + duration <= latest_dt:
            day_start = datetime.combine(candidate.date(), WORK_START, tzinfo=SHANGHAI)
            day_end = datetime.combine(candidate.date(), WORK_END, tzinfo=SHANGHAI)
            if candidate < day_start:
                candidate = day_start
            if candidate + duration > day_end:
                # Jump to next working day.
                next_day = candidate.date() + timedelta(days=1)
                candidate = datetime.combine(next_day, WORK_START, tzinfo=SHANGHAI)
                continue
            end = candidate + duration
            if not self.has_conflict(candidate, end):
                return candidate, end
            candidate += step
        return None

    def add_event(
        self,
        title: str,
        start: str | datetime,
        end: str | datetime,
        attendees: list[str] | None = None,
        source: str = "nightdesk",
    ) -> dict:
        """Add an event, persisting to events.json.

        Raises CalendarConflict on any overlap with an existing event.
        """
        start_dt, end_dt = _parse_dt(start), _parse_dt(end)
        if end_dt <= start_dt:
            raise ValueError("event end must be after start")
        if self.has_conflict(start_dt, end_dt):
            raise CalendarConflict(
                f"conflicts with an existing event: {start_dt.isoformat()}–{end_dt.isoformat()}"
            )
        event = {
            "id": self._next_id(),
            "title": title,
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
            "attendees": list(attendees or []),
            "source": source,
        }
        self._events.append(event)
        self._save()
        return event
