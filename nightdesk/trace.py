"""nightdesk.trace — append-only JSONL audit trail (stdlib only).

Every run writes one ``traces/<run_id>.jsonl`` file. Each line is a
single JSON object: ``{"run_id", "ts", "seq", "kind", ...fields}``.
``ts`` is a UTC ISO-8601 timestamp; ``seq`` is a 1-based per-run counter.

The writer never raises: a failed write is reported to stderr and the
run continues, because a broken trace must not take the agent down with
it.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


TRACE_KINDS = (
    "run_start",
    "seen",
    "firewall",
    "decided",
    "policy",
    "called",
    "returned",
    "stopped",
    "skipped",
    "queued",
    "digest",
    "run_end",
)


def _utc_slug(when: datetime | None = None) -> str:
    when = when or datetime.now(timezone.utc)
    return when.strftime("%Y%m%dT%H%M%SZ")


class TraceWriter:
    """Append-only JSONL trace writer for one run.

    Emits a ``run_start`` record on construction and a ``run_end`` record
    on :meth:`close` (once only). Usable as a context manager.
    """

    def __init__(self, trace_dir: str | Path, run_id: str | None = None):
        self.trace_dir = Path(trace_dir)
        self.run_id = run_id or _utc_slug()
        self.path = self.trace_dir / f"{self.run_id}.jsonl"
        self._seq = 0
        self._closed = False
        self._handle = None
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            self._handle = self.path.open("a", encoding="utf-8")
        except OSError as exc:  # best-effort: trace must never break a run
            print(f"trace: cannot open {self.path}: {exc}", file=sys.stderr)
            self._handle = None
        self.emit("run_start")

    def emit(self, kind: str, **fields) -> dict | None:
        """Append one trace record. Returns the record, or None on failure."""
        if self._closed:
            return None
        self._seq += 1
        record = {
            "run_id": self.run_id,
            "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "seq": self._seq,
            "kind": kind,
            **fields,
        }
        if self._handle is None:
            return record
        try:
            self._handle.write(json.dumps(record, default=str) + "\n")
            self._handle.flush()
        except OSError as exc:
            print(f"trace: cannot write to {self.path}: {exc}", file=sys.stderr)
        return record

    def close(self) -> None:
        """Emit ``run_end`` (once) and close the file."""
        if self._closed:
            return
        self.emit("run_end")
        self._closed = True
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None

    def __enter__(self) -> "TraceWriter":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
