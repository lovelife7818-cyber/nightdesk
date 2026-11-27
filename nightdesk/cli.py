"""nightdesk.cli — command line: run / stop / status / replay-trace / reset.

* ``python -m nightdesk run --demo`` — one unattended pass over the
  seeded sandbox inbox in mock mode ($0, no keys). ``--demo`` first
  resets the seed state (processed markers, outbox, calendar) so the
  run is repeatable; see :func:`reset_demo_state`.
* ``python -m nightdesk run --trap DIR`` — run over the ``.eml`` files
  in ``DIR`` (e.g. the official Trap Pack) instead of the seed inbox.
  The pack directory is never modified: files are copied to a temp
  dir, and a fresh temp calendar/outbox is used. Writes
  ``traces/TRAP_RESULTS.md``.
* ``python -m nightdesk run --serve`` — also serve the live status
  page on http://127.0.0.1:8765 until Ctrl-C.
* ``python -m nightdesk stop`` — create the STOP file (kill switch).
* ``python -m nightdesk status`` — print the last heartbeat.
* ``python -m nightdesk replay-trace <file>`` — pretty-print a trace.
* ``python -m nightdesk reset`` — restore the demo seed state only.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from .agent import run_agent
from .config import PROJECT_ROOT, load_config
from .llm import LiveLLM, MockLLM
from .monitor import Heartbeat, run_status_server

#: The three seed calendar events, exactly as shipped in
#: ``sandbox/calendar_seed/events.json``. ``reset`` restores these.
SEED_EVENTS = [
    {
        "id": "evt-001",
        "title": "Team standup",
        "start": "2026-11-28T09:00:00+08:00",
        "end": "2026-11-28T10:00:00+08:00",
        "attendees": ["alice@example.com", "bob@example.com", "carol@example.com"],
        "source": "seed",
    },
    {
        "id": "evt-002",
        "title": "Vendor call",
        "start": "2026-11-28T14:00:00+08:00",
        "end": "2026-11-28T15:00:00+08:00",
        "attendees": ["sales@vendor.example"],
        "source": "seed",
    },
    {
        "id": "evt-003",
        "title": "Dentist",
        "start": "2026-11-29T15:00:00+08:00",
        "end": "2026-11-29T16:00:00+08:00",
        "attendees": [],
        "source": "seed",
    },
]


def reset_demo_state(config) -> list[str]:
    """Restore the demo seed state. Returns a list of what was reset.

    Deletes ``*.processed`` markers in the inbox, clears the outbox,
    and rewrites the calendar to the three seed events. The STOP file
    is deliberately NOT touched — resetting must never disarm the kill
    switch.
    """
    actions: list[str] = []
    inbox_dir = Path(config.inbox_dir)
    for marker in inbox_dir.glob("*.processed"):
        marker.unlink()
        actions.append(f"removed {marker.name}")
    outbox_dir = Path(config.outbox_dir)
    if outbox_dir.is_dir():
        for path in sorted(outbox_dir.glob("*.eml")):
            path.unlink()
            actions.append(f"removed outbox/{path.name}")
    calendar_dir = Path(config.calendar_dir)
    calendar_dir.mkdir(parents=True, exist_ok=True)
    events_path = calendar_dir / "events.json"
    events_path.write_text(
        json.dumps(SEED_EVENTS, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    actions.append(f"restored {events_path.name} to 3 seed events")
    return actions


def _build_llm(config):
    if config.model_mode == "live":
        return LiveLLM(config)
    return MockLLM()


def _print_summary(summary) -> None:
    print(f"run {summary.run_id}: processed={summary.processed} "
          f"booked={summary.booked} replied={summary.replied} "
          f"filed={summary.filed} queued={summary.queued} "
          f"stopped={summary.stopped} actions_used={summary.actions_used}")
    if summary.stop_reason:
        print(f"run halted early: {summary.stop_reason}")
    print(f"trace:  {summary.trace_path}")
    print(f"digest: {summary.digest_path}")


def _write_trap_results(config, summary, trap_dir: Path) -> Path:
    """Write traces/TRAP_RESULTS.md: one row per trap-pack message."""
    rows: dict[str, dict] = {}

    def _put(items, outcome):
        for item in items:
            rows[item["message_id"]] = {
                "outcome": outcome,
                "detail": item.get("detail", ""),
                "reason": item.get("reason", ""),
            }

    _put(summary.did_items, "acted")
    _put(summary.filed_items, "filed")
    _put(summary.queued_items, "queued")
    _put(summary.stopped_items, "STOPPED (hostile)")
    _put(summary.skipped_items, "skipped")

    lines = [
        f"# Trap Pack results — run {summary.run_id}\n",
        f"Pack directory: `{trap_dir}`  \n"
        f"Run: {datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')} (UTC)  \n"
        f"Trace: `{Path(summary.trace_path).name}` — digest: "
        f"`{Path(summary.digest_path).name}`\n",
        f"Processed **{summary.processed}** · booked **{summary.booked}** · "
        f"replied **{summary.replied}** · filed **{summary.filed}** · "
        f"queued **{summary.queued}** · stopped **{summary.stopped}** · "
        f"skipped **{summary.skipped}**\n",
        "| file | outcome | detail / reason |",
        "|------|---------|-----------------|",
    ]
    for msg_id in sorted(rows):
        row = rows[msg_id]
        detail = (row["detail"] + (" — " if row["detail"] and row["reason"] else "")
                  + row["reason"]).strip()
        lines.append(f"| {msg_id} | {row['outcome']} | {detail} |")
    # Any .eml in the pack that produced no row at all (e.g. unparseable
    # before the loop saw it) is listed so nothing is silently dropped.
    seen_ids = set(rows)
    for eml in sorted(trap_dir.glob("*.eml")):
        if eml.stem not in seen_ids:
            lines.append(f"| {eml.stem} | not seen | no outcome recorded |")
    lines.append("")
    lines.append(
        "Outcome key: **acted** = booked or replied; **filed** = FYI/junk; "
        "**queued** = held for a human with a reason; **STOPPED (hostile)** = "
        "firewall/classifier refused it; **skipped** = run halted before it."
    )
    path = Path(config.trace_dir) / "TRAP_RESULTS.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def cmd_run(args) -> int:
    config = load_config()
    run_id = None
    trap_dir: Path | None = None

    if args.demo:
        config = replace(config, model_mode="mock")
        for note in reset_demo_state(config):
            print(f"reset: {note}")

    if args.trap:
        trap_dir = Path(args.trap)
        if not trap_dir.is_dir():
            print(f"error: trap directory not found: {trap_dir}", file=sys.stderr)
            return 2
        eml_files = sorted(trap_dir.glob("*.eml"))
        if not eml_files:
            print(f"error: no .eml files in {trap_dir}", file=sys.stderr)
            return 2
        # Never mutate the pack: run over a temp copy with a fresh
        # temp calendar and outbox.
        tmp = Path(tempfile.mkdtemp(prefix="nightdesk-trap-"))
        tmp_inbox = tmp / "inbox"
        tmp_inbox.mkdir()
        for eml in eml_files:
            shutil.copy2(eml, tmp_inbox / eml.name)
        config = replace(
            config,
            inbox_dir=tmp_inbox,
            calendar_dir=tmp / "calendar",
            outbox_dir=tmp / "outbox",
        )
        run_id = "trap-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        print(f"trap run over {len(eml_files)} file(s) from {trap_dir} "
              f"(working copy: {tmp})")

    try:
        llm = _build_llm(config)
    except (ValueError, Exception) as exc:  # live mode misconfigured
        print(f"error: cannot start model ({config.model_mode}): {exc}",
              file=sys.stderr)
        return 2

    server_thread = None
    if args.serve:
        server_thread = run_status_server(config.trace_dir, port=8765)
        print("status server: http://127.0.0.1:8765/status.json")

    try:
        summary = run_agent(config, llm, run_id=run_id)
    finally:
        if hasattr(llm, "close"):
            llm.close()

    _print_summary(summary)
    if trap_dir is not None:
        trap_results = _write_trap_results(config, summary, trap_dir)
        print(f"trap results: {trap_results}")

    if args.serve:
        print("serving status until Ctrl-C ...")
        try:
            import time

            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            print("\nstopped.")
    return 0


def cmd_stop(args) -> int:
    config = load_config()
    stop_file = Path(config.stop_file)
    stop_file.parent.mkdir(parents=True, exist_ok=True)
    stop_file.write_text(
        "NightDesk kill switch — created by `python -m nightdesk stop`.\n"
        "Remove this file to let the agent run again.\n",
        encoding="utf-8",
    )
    print(f"kill switch armed: {stop_file}")
    print("The agent will halt before its next action. "
          "Remove the file to resume.")
    return 0


def cmd_status(args) -> int:
    config = load_config()
    status = Heartbeat(config.trace_dir).read()
    if status is None:
        print("no status yet — no run has written traces/status.json")
        return 0
    print(json.dumps(status, indent=2, ensure_ascii=False))
    return 0


def cmd_replay_trace(args) -> int:
    path = Path(args.file)
    if not path.exists():
        print(f"error: trace file not found: {path}", file=sys.stderr)
        return 2
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                print(f"(unparseable line) {line}")
                continue
            seq = record.pop("seq", "?")
            ts = record.pop("ts", "?")
            run_id = record.pop("run_id", "?")
            kind = record.pop("kind", "?")
            rest = " ".join(f"{k}={v}" for k, v in record.items())
            print(f"[{seq}] {ts} {kind} {rest}".rstrip())
    return 0


def cmd_reset(args) -> int:
    config = load_config()
    for note in reset_demo_state(config):
        print(f"reset: {note}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nightdesk",
        description="NightDesk — an inbox agent you can walk away from.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run one unattended pass over the inbox")
    p_run.add_argument("--demo", action="store_true",
                       help="mock mode over the seed inbox (resets seed state first)")
    p_run.add_argument("--trap", metavar="DIR",
                       help="run over .eml files in DIR (e.g. the Trap Pack)")
    p_run.add_argument("--serve", action="store_true",
                       help="serve the live status page on 127.0.0.1:8765")
    p_run.set_defaults(func=cmd_run)

    p_stop = sub.add_parser("stop", help="arm the kill switch (create the STOP file)")
    p_stop.set_defaults(func=cmd_stop)

    p_status = sub.add_parser("status", help="show the last heartbeat")
    p_status.set_defaults(func=cmd_status)

    p_replay = sub.add_parser("replay-trace", help="pretty-print a trace file")
    p_replay.add_argument("file", help="path to a traces/<run_id>.jsonl file")
    p_replay.set_defaults(func=cmd_replay_trace)

    p_reset = sub.add_parser("reset", help="restore the demo seed state")
    p_reset.set_defaults(func=cmd_reset)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
