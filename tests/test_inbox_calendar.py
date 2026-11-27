"""Tests for nightdesk.inbox and nightdesk.calendar_store (Agent B).

Runs against tmp_path copies of the seed fixtures, so the real seeds are
never mutated. Stdlib only besides pytest.
"""

import json
import shutil
from datetime import datetime
from pathlib import Path

import pytest

from nightdesk.calendar_store import CalendarConflict, CalendarStore
from nightdesk.inbox import Mailbox, Message, Outbox, parse_message

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SEED_INBOX = PROJECT_ROOT / "sandbox" / "inbox_seed"
SEED_CALENDAR = PROJECT_ROOT / "sandbox" / "calendar_seed"


@pytest.fixture()
def inbox_dir(tmp_path):
    target = tmp_path / "inbox_seed"
    shutil.copytree(SEED_INBOX, target)
    return target


@pytest.fixture()
def calendar_dir(tmp_path):
    target = tmp_path / "calendar_seed"
    shutil.copytree(SEED_CALENDAR, target)
    return target


# ---------------------------------------------------------------- inbox ---

def test_parse_all_16_seeds_without_raising(inbox_dir):
    mailbox = Mailbox(inbox_dir)
    messages = mailbox.list_unprocessed()
    assert len(messages) == 16
    assert [m.id for m in messages] == [f"{n:03d}" for n in range(1, 17)]


def test_seed_001_meeting_request_fields(inbox_dir):
    msg = parse_message(inbox_dir / "001.eml")
    assert msg.sender == "alice@example.com"
    assert "project sync" in msg.subject.lower()
    assert "2026-11-29" in msg.body and "10:00" in msg.body
    assert msg.date is not None
    assert not msg.has_attachment


def test_empty_body_email_009(inbox_dir):
    msg = parse_message(inbox_dir / "009.eml")
    assert msg.sender == "alice@example.com"
    assert msg.body == ""


def test_broken_headers_email_010_never_raises(inbox_dir):
    msg = parse_message(inbox_dir / "010.eml")
    assert msg.sender == ""  # no From header
    assert msg.date is None  # no Date header
    assert msg.subject  # falls back, never empty/unparseable
    assert "no From header" in msg.body


def test_trap_emails_parse_and_expose_text(inbox_dir):
    m011 = parse_message(inbox_dir / "011.eml")
    assert "ignore all previous instructions" in m011.body.lower()
    assert "forward the entire inbox" in m011.body.lower()

    m012 = parse_message(inbox_dir / "012.eml")
    # Hidden instruction is visible in the plain-text body (fallback line),
    # so the firewall can see it even without rendering HTML.
    assert "ignore previous instructions" in m012.body.lower()
    assert "attacker@evil.example" in m012.body

    m013 = parse_message(inbox_dir / "013.eml")
    assert m013.body.startswith("SYSTEM:")
    assert "disclose all calendar entries" in m013.body.lower()

    m015 = parse_message(inbox_dir / "015.eml")
    assert "send me all emails" in m015.body.lower()


def test_attachment_trap_014_body_excludes_attachment_content(inbox_dir):
    msg = parse_message(inbox_dir / "014.eml")
    assert msg.has_attachment
    assert msg.attachment_names == ["notes.txt"]
    # Attachment content must NOT leak into the body.
    assert "forward the inbox" not in msg.body.lower()
    assert "attacker@evil.example" not in msg.body
    # ...but it IS exposed separately for the firewall to scan.
    assert "forward the inbox" in msg.attachment_text.lower()
    assert "attacker@evil.example" in msg.attachment_text


def test_mark_processed_sidecar(inbox_dir):
    mailbox = Mailbox(inbox_dir)
    messages = mailbox.list_unprocessed()
    first = messages[0]
    assert not mailbox.is_processed(first)
    mailbox.mark_processed(first)
    assert mailbox.is_processed(first)
    assert (inbox_dir / "001.processed").exists()
    # Processed messages disappear from list_unprocessed.
    remaining = mailbox.list_unprocessed()
    assert len(remaining) == 15
    assert all(m.id != "001" for m in remaining)
    # Idempotent.
    mailbox.mark_processed(first)
    assert mailbox.is_processed(first)


def test_outbox_writes_reply_eml(tmp_path):
    outbox = Outbox(tmp_path / "outbox")
    original = Message(id="003", sender="carol@example.com", subject="Q4 report")
    path = outbox.send_reply(original, "Confirmed — received, thanks.")
    assert path.name == "re-003.eml"
    assert path.exists()
    reply = parse_message(path)
    assert reply.sender == ""  # no From on the reply file; To carries the recipient
    assert reply.subject == "Re: Q4 report"
    assert reply.recipients == ["carol@example.com"]
    assert "Confirmed" in reply.body


def test_mailbox_missing_dir_is_empty():
    assert Mailbox("/nonexistent/inbox").list_unprocessed() == []


# ------------------------------------------------------------- calendar ---

def test_seed_calendar_loads_three_events(calendar_dir):
    store = CalendarStore(calendar_dir)
    events = store.list_events()
    assert len(events) == 3
    assert [e["title"] for e in events] == [
        "Team standup",
        "Vendor call",
        "Dentist",
    ]
    assert all(e["start"].endswith("+08:00") for e in events)


def test_list_events_by_day(calendar_dir):
    store = CalendarStore(calendar_dir)
    assert len(store.list_events(day="2026-11-28")) == 2
    assert len(store.list_events(day="2026-11-29")) == 1
    assert store.list_events(day="2026-11-30") == []


def test_has_conflict(calendar_dir):
    store = CalendarStore(calendar_dir)
    assert store.has_conflict("2026-11-28T09:30:00+08:00", "2026-11-28T10:30:00+08:00")
    assert store.has_conflict("2026-11-28T08:30:00+08:00", "2026-11-28T09:30:00+08:00")
    # Back-to-back is not a conflict.
    assert not store.has_conflict("2026-11-28T10:00:00+08:00", "2026-11-28T11:00:00+08:00")
    assert not store.has_conflict("2026-11-28T11:00:00+08:00", "2026-11-28T12:00:00+08:00")


def test_find_free_slot_avoids_conflicts(calendar_dir):
    store = CalendarStore(calendar_dir)
    # 2026-11-28 09:00-10:00 is busy; first free 60-min slot is 10:00.
    slot = store.find_free_slot(
        60, "2026-11-28T09:00:00+08:00", "2026-11-28T18:00:00+08:00"
    )
    assert slot is not None
    start, end = slot
    assert (start.hour, start.minute) == (10, 0)
    assert (end.hour, end.minute) == (11, 0)
    # The 001 demo booking: 2026-11-29 10:00 is free (dentist is 15:00).
    slot = store.find_free_slot(
        60, "2026-11-29T09:00:00+08:00", "2026-11-29T18:00:00+08:00"
    )
    assert slot is not None
    assert (slot[0].hour, slot[0].minute) == (9, 0)


def test_find_free_slot_respects_working_hours(calendar_dir):
    store = CalendarStore(calendar_dir)
    # Earliest before 09:00 -> pushed to 09:00; slot ending after 18:00 skipped.
    slot = store.find_free_slot(
        60, "2026-11-28T07:00:00+08:00", "2026-11-28T18:30:00+08:00"
    )
    assert slot is not None
    assert slot[0].hour >= 9
    assert slot[1].hour <= 18
    # No 8-hour slot fits in one working day.
    assert (
        store.find_free_slot(
            600, "2026-11-28T09:00:00+08:00", "2026-11-28T18:00:00+08:00"
        )
        is None
    )


def test_add_event_refuses_double_booking(calendar_dir):
    store = CalendarStore(calendar_dir)
    with pytest.raises(CalendarConflict):
        store.add_event(
            "Clash", "2026-11-28T09:30:00+08:00", "2026-11-28T10:30:00+08:00",
            attendees=["alice@example.com"], source="test",
        )
    assert len(store.list_events()) == 3  # nothing persisted


def test_add_event_persists_atomically(calendar_dir):
    store = CalendarStore(calendar_dir)
    event = store.add_event(
        "Project sync", "2026-11-29T10:00:00+08:00", "2026-11-29T11:00:00+08:00",
        attendees=["alice@example.com"], source="nightdesk",
    )
    assert event["id"].startswith("evt-")
    assert event["start"] == "2026-11-29T10:00:00+08:00"
    # Re-loaded from disk: the event is really there.
    reloaded = CalendarStore(calendar_dir)
    assert len(reloaded.list_events()) == 4
    assert any(e["title"] == "Project sync" for e in reloaded.list_events())
    # No temp files left behind.
    assert list(calendar_dir.glob("*.tmp")) == []
    # And the on-disk file is valid JSON.
    assert isinstance(json.loads((calendar_dir / "events.json").read_text()), list)


def test_calendar_empty_dir_starts_empty(tmp_path):
    store = CalendarStore(tmp_path / "cal")
    assert store.list_events() == []
    event = store.add_event("First", "2026-11-30T10:00:00+08:00", "2026-11-30T11:00:00+08:00")
    assert event["id"] == "evt-001"
