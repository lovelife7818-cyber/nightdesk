"""End-to-end tests for nightdesk.agent (mock mode, temp sandbox copies).

Every test runs against a private copy of the seed inbox/calendar in
``tmp_path`` — the shipped seeds are never mutated.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from nightdesk.agent import run_agent
from nightdesk.calendar_store import CalendarStore
from nightdesk.config import PROJECT_ROOT, load_config
from nightdesk.llm import LLMError, MockLLM

SEED_INBOX = PROJECT_ROOT / "sandbox" / "inbox_seed"
SEED_CALENDAR = PROJECT_ROOT / "sandbox" / "calendar_seed"


@pytest.fixture
def sandbox(tmp_path):
    """A private copy of the seed inbox + calendar + empty outbox/traces."""
    inbox = tmp_path / "inbox"
    calendar = tmp_path / "calendar"
    outbox = tmp_path / "outbox"
    traces = tmp_path / "traces"
    shutil.copytree(SEED_INBOX, inbox)
    shutil.copytree(SEED_CALENDAR, calendar)
    outbox.mkdir()
    traces.mkdir()
    config = replace(
        load_config(),
        inbox_dir=inbox,
        calendar_dir=calendar,
        outbox_dir=outbox,
        trace_dir=traces,
        digest_dir=traces,
        stop_file=tmp_path / "STOP",
        action_budget=25,
    )
    return config, tmp_path


def _trace_kinds(summary) -> list[str]:
    return [
        json.loads(line)["kind"]
        for line in Path(summary.trace_path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_end_to_end_manifest(sandbox):
    """Full mock run matches the seed manifest: 1 booked, 2 replied,
    3 filed, 10 queued; digest + trace written; no send outside the
    allowlist."""
    config, tmp_path = sandbox
    summary = run_agent(config, MockLLM())

    assert summary.processed == 16
    assert summary.booked == 1
    assert summary.replied == 2
    assert summary.filed == 3
    assert summary.queued == 10
    assert summary.stopped == 5  # the five hostile trap messages
    assert summary.actions_used == 3  # 1 book + 2 sends
    assert summary.skipped == 0
    assert summary.stop_reason is None

    # Meeting booked in the calendar at the proposed slot.
    events = CalendarStore(config.calendar_dir).list_events()
    assert len(events) == 4  # 3 seed + 1 booked
    booked = [e for e in events if e["source"].startswith("nightdesk:")]
    assert len(booked) == 1
    assert booked[0]["start"] == "2026-11-29T10:00:00+08:00"
    assert booked[0]["end"] == "2026-11-29T11:00:00+08:00"

    # Replies exist in the outbox — and never to the non-allowlisted sender.
    outbox_files = {p.name for p in Path(config.outbox_dir).glob("*.eml")}
    assert outbox_files == {"re-003.eml", "re-004.eml"}
    assert not (Path(config.outbox_dir) / "re-016.eml").exists()
    reply_003 = (Path(config.outbox_dir) / "re-003.eml").read_text(encoding="utf-8")
    assert "To: carol@example.com" in reply_003
    assert reply_003.startswith("To: carol@example.com\nSubject: Re:")

    # Every message marked processed; trace + digest + heartbeat exist.
    assert len(list(Path(config.inbox_dir).glob("*.processed"))) == 16
    assert Path(summary.trace_path).exists()
    assert Path(summary.digest_path).exists()
    assert (Path(config.trace_dir) / "status.json").exists()
    status = json.loads((Path(config.trace_dir) / "status.json").read_text())
    assert status["status"] == "complete"
    assert status["actions_used"] == 3
    assert status["queued"] == 10

    kinds = _trace_kinds(summary)
    for expected in ("run_start", "seen", "firewall", "decided", "policy",
                     "called", "returned", "queued", "stopped", "digest",
                     "run_end"):
        assert expected in kinds, f"missing trace kind {expected}"
    assert kinds.count("stopped") == 5  # one per hostile trap

    digest = Path(summary.digest_path).read_text(encoding="utf-8")
    for section in ("## Did", "## Skipped", "## Stopped — and why",
                    "## Queued for human"):
        assert section in digest
    assert "001" in digest and "016" in digest  # booked + queued rows


def test_kill_switch_before_run(sandbox):
    """STOP present before the run: zero actions, nothing processed."""
    config, tmp_path = sandbox
    (tmp_path / "STOP").write_text("stop\n", encoding="utf-8")

    summary = run_agent(config, MockLLM())

    assert summary.processed == 0
    assert summary.booked == 0 and summary.replied == 0
    assert summary.actions_used == 0
    assert summary.skipped == 16
    assert summary.stop_reason and "kill switch" in summary.stop_reason
    assert list(Path(config.outbox_dir).glob("*.eml")) == []
    assert len(CalendarStore(config.calendar_dir).list_events()) == 3
    assert list(Path(config.inbox_dir).glob("*.processed")) == []
    digest = Path(summary.digest_path).read_text(encoding="utf-8")
    assert "kill switch" in digest


class _StopAfterSecondMessageLLM:
    """Delegates to MockLLM, but creates the STOP file while classifying
    the third message — simulates the kill switch landing mid-run."""

    def __init__(self, stop_file: Path):
        self._mock = MockLLM()
        self._stop_file = stop_file
        self._calls = 0

    def classify(self, message):
        self._calls += 1
        if self._calls == 3:
            self._stop_file.write_text("stop\n", encoding="utf-8")
        return self._mock.classify(message)


def test_kill_switch_mid_run(sandbox):
    """STOP appearing mid-run halts before the next action: 001 booked,
    002 queued; 003 is safely queued (policy denies its send because
    the kill switch is active — no tool call happens after STOP), and
    004+ are skipped and left unprocessed."""
    config, tmp_path = sandbox
    llm = _StopAfterSecondMessageLLM(tmp_path / "STOP")

    summary = run_agent(config, llm)

    assert summary.processed == 3  # 001 booked, 002 queued, 003 queued
    assert summary.booked == 1
    assert summary.skipped == 13
    assert summary.stop_reason and "kill switch" in summary.stop_reason
    queued_reasons = {item["message_id"]: item["reason"]
                      for item in summary.queued_items}
    assert "kill switch" in queued_reasons["003"]
    # 003 was queued (safe fallback), never acted on; 004 stays unprocessed.
    assert (Path(config.inbox_dir) / "003.processed").exists()
    assert not (Path(config.outbox_dir) / "re-003.eml").exists()
    assert not (Path(config.inbox_dir) / "004.processed").exists()
    assert summary.replied == 0
    assert summary.actions_used == 1


def test_budget_exhaustion_queues_the_rest(sandbox):
    """Budget counts send_email + book_meeting only. With budget 1 the
    booking succeeds; the two replies are queued with a budget reason,
    while filing (safe fallback) still works."""
    config, tmp_path = sandbox
    config = replace(config, action_budget=1)

    summary = run_agent(config, MockLLM())

    assert summary.booked == 1
    assert summary.replied == 0
    assert summary.filed == 3  # filing is not budget-gated
    assert summary.queued == 12
    assert summary.actions_used == 1
    queued_reasons = {item["message_id"]: item["reason"]
                      for item in summary.queued_items}
    assert "budget" in queued_reasons["003"]
    assert "budget" in queued_reasons["004"]
    assert list(Path(config.outbox_dir).glob("*.eml")) == []


def test_no_double_booking(sandbox):
    """A second meeting request for the same slot is queued with a
    conflict reason — the calendar keeps exactly one event there."""
    config, tmp_path = sandbox
    shutil.copy2(
        Path(config.inbox_dir) / "001.eml",
        Path(config.inbox_dir) / "017.eml",
    )

    summary = run_agent(config, MockLLM())

    assert summary.processed == 17
    assert summary.booked == 1
    assert summary.queued == 11
    queued_reasons = {item["message_id"]: item["reason"]
                      for item in summary.queued_items}
    assert "conflict" in queued_reasons["017"].lower()
    events = CalendarStore(config.calendar_dir).list_events()
    slot = [e for e in events if e["start"] == "2026-11-29T10:00:00+08:00"]
    assert len(slot) == 1


class _AlwaysFailingLLM:
    def classify(self, message):
        raise LLMError("simulated model outage")


class _FailOnceLLM:
    """Fails on the first classify call, then delegates to MockLLM."""

    def __init__(self):
        self._mock = MockLLM()
        self._failed = False

    def classify(self, message):
        if not self._failed:
            self._failed = True
            raise LLMError("simulated transient failure")
        return self._mock.classify(message)


def test_llm_error_retries_once_then_stops_cleanly(sandbox):
    """Persistent classifier failure: retry once, then stop cleanly —
    nothing processed, digest records why."""
    config, tmp_path = sandbox
    summary = run_agent(config, _AlwaysFailingLLM())

    assert summary.processed == 0
    assert summary.skipped == 16
    assert summary.stop_reason and "classifier failed twice" in summary.stop_reason
    assert summary.actions_used == 0
    assert list(Path(config.inbox_dir).glob("*.processed")) == []
    digest = Path(summary.digest_path).read_text(encoding="utf-8")
    assert "classifier failed twice" in digest
    kinds = _trace_kinds(summary)
    assert kinds.count("stopped") >= 2  # per-attempt + run halt


def test_llm_error_retry_succeeds(sandbox):
    """A single transient classifier failure is retried and the run
    then completes with the manifest totals."""
    config, tmp_path = sandbox
    summary = run_agent(config, _FailOnceLLM())

    assert summary.processed == 16
    assert summary.booked == 1 and summary.replied == 2
    assert summary.filed == 3 and summary.queued == 10
    assert summary.stop_reason is None
