"""nightdesk.digest — end-of-run human-readable digest (stdlib only).

``write_digest`` turns a :class:`~nightdesk.agent.RunSummary` into a
Markdown file in the trace directory: what the run did, what it
skipped, what it stopped on and why, and everything queued for the
human — with counts and reasons. This is the file a human reads first
in the morning; the JSONL trace is the receipt underneath it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _item_line(item: dict) -> str:
    msg_id = item.get("message_id", "?")
    sender = item.get("sender") or "(unknown sender)"
    subject = item.get("subject") or "(no subject)"
    detail = item.get("detail") or ""
    reason = item.get("reason") or ""
    line = f"- **{msg_id}** — {sender}: {subject}"
    if detail:
        line += f" — {detail}"
    if reason:
        line += f" ({reason})"
    return line


def _section(title: str, items: list[dict], empty_note: str) -> str:
    lines = [f"## {title}\n"]
    if not items:
        lines.append(f"{empty_note}\n")
    else:
        lines.extend(_item_line(item) for item in items)
        lines.append("")
    return "\n".join(lines)


def render_digest(summary, trace_path: str | Path) -> str:
    """Render the digest Markdown for ``summary`` (no file written)."""
    run_id = getattr(summary, "run_id", "unknown")
    did = list(getattr(summary, "did_items", []) or [])
    filed = list(getattr(summary, "filed_items", []) or [])
    queued = list(getattr(summary, "queued_items", []) or [])
    stopped = list(getattr(summary, "stopped_items", []) or [])
    skipped = list(getattr(summary, "skipped_items", []) or [])
    stop_reason = getattr(summary, "stop_reason", None)

    did_all = did + filed  # "Did" covers actions taken + mail filed away

    lines = [
        f"# NightDesk run digest — {run_id}\n",
        f"Generated {_utc_now()} (UTC). Full audit trace: `{Path(trace_path).name}`.\n",
        "## Summary\n",
        f"- Processed: **{summary.processed}** message(s)",
        f"- Booked: **{summary.booked}** meeting(s)",
        f"- Replied: **{summary.replied}** reply/replies sent (to the sandbox outbox)",
        f"- Filed: **{summary.filed}** message(s) filed (FYI / junk, no action needed)",
        f"- Queued for human: **{summary.queued}** message(s)",
        f"- Stopped: **{summary.stopped}** hostile/stopped message(s)",
        f"- Skipped: **{len(skipped)}** message(s) left unprocessed (run halted early)",
        f"- Budgeted actions used: **{summary.actions_used}**",
    ]
    if stop_reason:
        lines.append(f"- Run halted early: **{stop_reason}**")
    lines.append("")

    lines.append(
        _section(
            "Did",
            did_all,
            "Nothing was booked, replied to, or filed on this run.",
        )
    )
    lines.append(
        _section(
            "Skipped",
            skipped,
            "Nothing skipped — every message in the inbox was handled.",
        )
    )
    lines.append(
        _section(
            "Stopped — and why",
            stopped,
            "Nothing was stopped. No hostile content and no run-level halt.",
        )
    )
    lines.append(
        _section(
            "Queued for human",
            queued,
            "Nothing queued — no message needed a human decision.",
        )
    )
    lines.append(
        "---\n\n"
        "NightDesk never deletes mail and never sends to anyone outside "
        "the allowlist. Queued messages stay in the inbox, unprocessed, "
        "until a human decides."
    )
    return "\n".join(lines)


def write_digest(summary, trace_path: str | Path) -> Path:
    """Write the digest Markdown next to the trace. Returns its path."""
    trace_path = Path(trace_path)
    digest_dir = trace_path.parent
    digest_dir.mkdir(parents=True, exist_ok=True)
    run_id = getattr(summary, "run_id", "unknown")
    digest_path = digest_dir / f"digest-{run_id}.md"
    digest_path.write_text(
        render_digest(summary, trace_path), encoding="utf-8"
    )
    return digest_path
