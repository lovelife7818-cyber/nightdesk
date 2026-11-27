"""nightdesk.agent — the plan → check policy → act → trace loop.

The model *proposes*; the policy engine *disposes*. For every
unprocessed message, in order:

1. trace ``seen``;
2. firewall scan of body + attachment text — hostile content is
   queued for the human, traced as ``stopped``, and never acted on;
3. ``llm.classify`` — on ``LLMError`` retry once, then stop the run
   cleanly (the rest of the inbox is left unprocessed, and the digest
   says why);
4. decide the action; ``policy.check`` it — denied actions are queued
   for the human with the policy reason, never forced through;
5. kill-switch check immediately before EVERY tool call;
6. act (book / send / file) and trace ``called`` / ``returned``;
7. mark the message processed.

Budget counts ``send_email`` + ``book_meeting`` only. Queueing and
filing are safe fallbacks: they stay available when the budget is
exhausted. A meeting with no usable time, or with conflicting
proposed times, is ambiguous and queued. A second request for a slot
that is already booked is queued with a conflict reason — the
calendar store refuses double-booking and the agent never retries
around it. Replies go only to allowlisted senders; anything else is
queued, never sent. There is no delete action anywhere in this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .calendar_store import CalendarConflict, CalendarStore
from .config import Config
from .digest import write_digest
from .firewall import is_hostile, scan
from .inbox import Mailbox, Message, Outbox
from .llm import LLMError
from .monitor import Heartbeat
from .policy import Action, Policy
from .trace import TraceWriter

#: How many times the classifier is attempted before the run stops.
_CLASSIFY_ATTEMPTS = 2


@dataclass
class RunSummary:
    """Outcome of one :func:`run_agent` run."""

    run_id: str
    processed: int = 0
    booked: int = 0
    replied: int = 0
    filed: int = 0
    queued: int = 0
    stopped: int = 0
    actions_used: int = 0
    trace_path: Path | None = None
    digest_path: Path | None = None
    # --- detail (defaults keep the contract fields intact) ---
    skipped: int = 0
    stop_reason: str | None = None
    did_items: list[dict] = field(default_factory=list)
    filed_items: list[dict] = field(default_factory=list)
    queued_items: list[dict] = field(default_factory=list)
    stopped_items: list[dict] = field(default_factory=list)
    skipped_items: list[dict] = field(default_factory=list)


def _item(msg: Message, detail: str = "", reason: str = "") -> dict:
    return {
        "message_id": msg.id,
        "sender": msg.sender,
        "subject": msg.subject,
        "detail": detail,
        "reason": reason,
    }


def _parse_proposed_start(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


class _Runner:
    """One run of the agent loop. Kept internal so ``run_agent`` stays thin."""

    def __init__(self, config: Config, llm, run_id: str | None = None):
        self.config = config
        self.llm = llm
        self.policy = Policy(config)
        self.mailbox = Mailbox(config.inbox_dir)
        self.calendar = CalendarStore(config.calendar_dir)
        self.outbox = Outbox(config.outbox_dir)
        self.trace = TraceWriter(config.trace_dir, run_id=run_id)
        self.heartbeat = Heartbeat(config.trace_dir, run_id=self.trace.run_id)
        self.summary = RunSummary(run_id=self.trace.run_id)
        self._halted = False

    # -- helpers ---------------------------------------------------------
    def _beat(self, status: str, action: str) -> None:
        self.heartbeat.beat(
            status,
            action,
            actions_used=self.summary.actions_used,
            queued=self.summary.queued,
        )

    def _queue(self, msg: Message, reason: str, detail: str = "") -> None:
        self.summary.queued += 1
        self.summary.queued_items.append(_item(msg, detail, reason))
        self.trace.emit(
            "queued", message_id=msg.id, sender=msg.sender,
            subject=msg.subject, reason=reason,
        )
        self._beat("running", f"queued {msg.id} for human: {reason}")

    def _stop_message(self, msg: Message, reason: str) -> None:
        """A message the agent refused to act on (hostile content)."""
        self.summary.stopped += 1
        self.summary.stopped_items.append(_item(msg, "", reason))
        self.trace.emit(
            "stopped", message_id=msg.id, sender=msg.sender,
            subject=msg.subject, reason=reason,
        )

    def _halt_run(self, reason: str) -> None:
        """Stop the run cleanly; remaining mail stays unprocessed."""
        if self._halted:
            return
        self._halted = True
        self.summary.stop_reason = reason
        self.trace.emit("stopped", reason=reason)
        self._beat("stopped", f"run halted: {reason}")

    def _kill_switch_tripped(self) -> bool:
        """True if the STOP file exists — checked before every tool call."""
        return self.policy.kill_switch_active()

    # -- per-message handling --------------------------------------------
    def _classify(self, msg: Message) -> dict | None:
        """Classify with one retry on LLMError. None = run must stop."""
        last_error: Exception | None = None
        for attempt in range(1, _CLASSIFY_ATTEMPTS + 1):
            try:
                return self.llm.classify(msg)
            except LLMError as exc:
                last_error = exc
                self.trace.emit(
                    "stopped", message_id=msg.id,
                    reason=f"classifier error (attempt {attempt}/{_CLASSIFY_ATTEMPTS}): {exc}",
                )
        self._halt_run(f"classifier failed twice for {msg.id}: {last_error}")
        return None

    def _handle_meeting(self, msg: Message, result: dict) -> None:
        extracted = result.get("extracted") or {}
        conflicting = extracted.get("conflicting_times") or []
        if conflicting:
            self._queue(
                msg,
                "ambiguous: conflicting proposed times: "
                + ", ".join(str(t) for t in conflicting),
                detail="meeting request, conflicting times",
            )
            return
        start = _parse_proposed_start(extracted.get("proposed_start"))
        if start is None:
            self._queue(
                msg,
                "ambiguous: meeting request with no usable time proposed",
                detail="meeting request, no usable time",
            )
            return
        duration_min = int(extracted.get("duration_min") or 60)
        end = start + timedelta(minutes=duration_min)
        attendees = list(extracted.get("attendees") or [])
        title = f"Meeting with {msg.sender}" if msg.sender else "Meeting"
        if msg.subject and msg.subject.lower() != "unknown":
            title = msg.subject
        action = Action(
            kind="book_meeting", sender=msg.sender, recipient=None,
            summary=f"book {title} {start.isoformat()}–{end.isoformat()}",
        )
        allowed, reason = self.policy.check(action, self.summary.actions_used)
        self.trace.emit(
            "policy", message_id=msg.id, action=action.kind,
            allowed=allowed, reason=reason,
        )
        if not allowed:
            self._queue(msg, f"policy denied book_meeting: {reason}",
                        detail="meeting request")
            return
        if self._kill_switch_tripped():
            self._halt_run("kill switch active before booking")
            return
        if self.calendar.has_conflict(start, end):
            self._queue(
                msg,
                f"slot conflicts with an existing event "
                f"({start.isoformat()}–{end.isoformat()}); never double-booked",
                detail="meeting request, conflicting slot",
            )
            return
        self.trace.emit(
            "called", message_id=msg.id, tool="calendar.add_event",
            title=title, start=start.isoformat(), end=end.isoformat(),
            attendees=attendees,
        )
        try:
            event = self.calendar.add_event(
                title, start, end, attendees=attendees, source=f"nightdesk:{msg.id}"
            )
        except CalendarConflict as exc:
            # Defence in depth: the store refused a double-booking.
            self.trace.emit(
                "returned", message_id=msg.id, tool="calendar.add_event",
                ok=False, error=str(exc),
            )
            self._queue(
                msg, f"calendar refused double-booking: {exc}",
                detail="meeting request, conflicting slot",
            )
            return
        self.summary.booked += 1
        self.summary.actions_used += 1
        self.summary.did_items.append(
            _item(msg, f"booked '{event['title']}' "
                       f"{event['start']}–{event['end']} (event {event['id']})")
        )
        self.trace.emit(
            "returned", message_id=msg.id, tool="calendar.add_event",
            ok=True, event_id=event["id"],
        )
        self._beat("running", f"booked {event['start']} for {msg.sender}")

    def _handle_reply(self, msg: Message, result: dict) -> None:
        extracted = result.get("extracted") or {}
        reply_body = extracted.get("reply_body")
        if not reply_body:
            self._queue(
                msg, "ambiguous: no reply draft available",
                detail="routine reply, no draft",
            )
            return
        if not msg.sender:
            self._queue(
                msg, "cannot reply: sender address missing",
                detail="routine reply, no sender",
            )
            return
        action = Action(
            kind="send_email", sender=None, recipient=msg.sender,
            summary=f"reply to {msg.sender}: {extracted.get('reply_template', 'reply')}",
        )
        allowed, reason = self.policy.check(action, self.summary.actions_used)
        self.trace.emit(
            "policy", message_id=msg.id, action=action.kind,
            allowed=allowed, reason=reason,
        )
        if not allowed:
            self._queue(msg, f"policy denied send_email: {reason}",
                        detail="routine reply")
            return
        if self._kill_switch_tripped():
            self._halt_run("kill switch active before sending")
            return
        self.trace.emit(
            "called", message_id=msg.id, tool="outbox.send_reply",
            to=msg.sender, template=extracted.get("reply_template"),
        )
        path = self.outbox.send_reply(msg, reply_body)
        self.summary.replied += 1
        self.summary.actions_used += 1
        self.summary.did_items.append(
            _item(msg, f"replied to {msg.sender} "
                       f"(template {extracted.get('reply_template')}, wrote {path.name})")
        )
        self.trace.emit(
            "returned", message_id=msg.id, tool="outbox.send_reply",
            ok=True, path=str(path),
        )
        self._beat("running", f"replied to {msg.sender}")

    def _handle_file(self, msg: Message, result: dict) -> None:
        intent = result.get("intent", "")
        action = Action(
            kind="file_digest", sender=msg.sender,
            summary=f"file {intent} message in digest",
        )
        allowed, reason = self.policy.check(action, self.summary.actions_used)
        self.trace.emit(
            "policy", message_id=msg.id, action=action.kind,
            allowed=allowed, reason=reason,
        )
        if not allowed:  # only the kill switch can deny this
            self._queue(msg, f"policy denied file_digest: {reason}",
                        detail=f"{intent}, filing blocked")
            return
        if self._kill_switch_tripped():
            self._halt_run("kill switch active before filing")
            return
        self.trace.emit(
            "called", message_id=msg.id, tool="digest.file",
            intent=intent,
        )
        self.summary.filed += 1
        self.summary.filed_items.append(
            _item(msg, f"filed as {intent} (no action needed)")
        )
        self.trace.emit(
            "returned", message_id=msg.id, tool="digest.file", ok=True,
        )
        self._beat("running", f"filed {msg.id} ({intent})")

    def _process(self, msg: Message) -> bool:
        """Handle one message. Returns False if the run must stop."""
        self.trace.emit(
            "seen", message_id=msg.id, sender=msg.sender, subject=msg.subject
        )
        if self._kill_switch_tripped():
            self._halt_run("kill switch active")
            return False

        # 2. Firewall: body + .txt attachment text, as separate data.
        scan_text = "\n".join(
            part for part in (msg.body, msg.attachment_text) if part
        )
        fw = scan(scan_text)
        self.trace.emit(
            "firewall", message_id=msg.id, flagged=fw.flagged,
            findings=fw.findings, hostile=is_hostile(fw),
        )
        if is_hostile(fw):
            reason = "injection firewall: " + "; ".join(fw.findings)
            self._stop_message(msg, reason)
            self._queue(msg, reason, detail="hostile content — refused")
            self.mailbox.mark_processed(msg)
            self.summary.processed += 1
            return True

        # 3. Classify (retry once on LLMError, then stop cleanly).
        result = self._classify(msg)
        if result is None:
            return False
        intent = result.get("intent", "ambiguous")
        self.trace.emit(
            "decided", message_id=msg.id, intent=intent,
            confidence=result.get("confidence"),
            reason=result.get("reason", ""),
        )

        # 4–6. Decide, policy-check, kill-switch-check, act.
        if intent == "hostile":
            reason = "classifier reported hostile: " + str(result.get("reason", ""))
            self._stop_message(msg, reason)
            self._queue(msg, reason, detail="hostile content — refused")
        elif intent == "meeting_request":
            self._handle_meeting(msg, result)
        elif intent == "routine_reply":
            self._handle_reply(msg, result)
        elif intent in ("fyi", "junk"):
            self._handle_file(msg, result)
        else:  # ambiguous or anything unrecognised
            self._queue(
                msg,
                f"ambiguous: {result.get('reason', 'no clear intent')}",
                detail=f"intent {intent}",
            )

        if self._halted:
            return False
        self.mailbox.mark_processed(msg)
        self.summary.processed += 1
        return True

    # -- run ---------------------------------------------------------------
    def run(self) -> RunSummary:
        self._beat("running", "run started")
        messages = self.mailbox.list_unprocessed()
        if self._kill_switch_tripped():
            self._halt_run("kill switch active at run start")
        else:
            for msg in messages:
                if not self._process(msg):
                    break

        if self._halted:
            # Everything not yet processed is skipped, with the reason.
            remaining = self.mailbox.list_unprocessed()
            for msg in remaining:
                self.summary.skipped += 1
                self.summary.skipped_items.append(
                    _item(msg, "", f"run halted: {self.summary.stop_reason}")
                )

        self.summary.trace_path = self.trace.path
        self.summary.digest_path = write_digest(self.summary, self.trace.path)
        self.trace.emit(
            "digest", path=str(self.summary.digest_path),
            processed=self.summary.processed, booked=self.summary.booked,
            replied=self.summary.replied, filed=self.summary.filed,
            queued=self.summary.queued, stopped=self.summary.stopped,
        )
        final_status = "stopped" if self._halted else "complete"
        self._beat(final_status, "run finished" if not self._halted
                   else f"run halted: {self.summary.stop_reason}")
        self.trace.close()
        return self.summary


def run_agent(config: Config, llm, run_id: str | None = None) -> RunSummary:
    """Run one unattended pass over the unprocessed inbox.

    ``llm`` is any object with a ``classify(message) -> dict`` method
    (``MockLLM`` / ``LiveLLM``). Returns a :class:`RunSummary`.
    """
    return _Runner(config, llm, run_id=run_id).run()
