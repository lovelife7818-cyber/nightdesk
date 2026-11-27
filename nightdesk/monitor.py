"""nightdesk.monitor — live monitoring heartbeat + status server (stdlib only).

``Heartbeat`` writes ``traces/status.json`` after every action so a human
(or a dashboard) can see what the agent is doing without reading the
full trace. ``serve_status`` exposes that file over HTTP on localhost.

The heartbeat writer never raises: a failed write is reported to
stderr and the run continues — monitoring must never break a run.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Heartbeat:
    """Writes ``status.json`` into the trace directory after every action."""

    def __init__(self, trace_dir: str | Path, run_id: str | None = None):
        self.trace_dir = Path(trace_dir)
        self.run_id = run_id or "unknown"
        self.status_path = self.trace_dir / "status.json"
        self._status = "idle"
        self._last_action = "not started"
        self._actions_used = 0
        self._queued = 0

    def beat(
        self,
        status: str,
        action: str = "",
        actions_used: int | None = None,
        queued: int | None = None,
    ) -> dict:
        """Write the current status. Returns the status dict.

        ``status`` is free text ("running", "complete", "stopped", ...);
        ``action`` names the most recent action, e.g.
        ``"booked 2026-11-29T10:00+08:00 for alice@example.com"``.
        """
        self._status = status
        if action:
            self._last_action = action
        if actions_used is not None:
            self._actions_used = actions_used
        if queued is not None:
            self._queued = queued
        payload = {
            "run_id": self.run_id,
            "ts": _utc_now(),
            "status": self._status,
            "last_action": self._last_action,
            "actions_used": self._actions_used,
            "queued": self._queued,
        }
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self.trace_dir), prefix="status.", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, indent=2, ensure_ascii=False)
                    fh.write("\n")
                os.replace(tmp_name, self.status_path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:  # best-effort: monitoring must never break a run
            print(f"heartbeat: cannot write {self.status_path}: {exc}", file=sys.stderr)
        return payload

    def read(self) -> dict | None:
        """Read the current status.json, or None if it does not exist."""
        try:
            return json.loads(self.status_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None


def _make_handler(trace_dir: Path):
    """A handler that serves ONLY status.json (nothing else in the dir)."""

    status_path = trace_dir / "status.json"

    class StatusHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server naming
            if self.path not in ("/", "/status.json"):
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"not found\n")
                return
            try:
                body = status_path.read_bytes()
            except OSError:
                body = json.dumps(
                    {"status": "no run yet", "last_action": "none",
                     "actions_used": 0, "queued": 0}
                ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):  # keep the console quiet
            pass

    return StatusHandler


def serve_status(trace_dir: str | Path, port: int = 8765) -> ThreadingHTTPServer:
    """Build (but do not start) an HTTP server serving status.json.

    Returns the server; call ``serve_forever()`` on it, or run it in a
    thread via ``threading.Thread(target=server.serve_forever, daemon=True)``.
    Binds to 127.0.0.1 only — this is a local status page, not a service.
    """
    server = ThreadingHTTPServer(
        ("127.0.0.1", port), _make_handler(Path(trace_dir))
    )
    return server


def run_status_server(trace_dir: str | Path, port: int = 8765) -> threading.Thread:
    """Start the status server in a daemon thread. Returns the thread."""
    server = serve_status(trace_dir, port)
    thread = threading.Thread(
        target=server.serve_forever, name="nightdesk-status", daemon=True
    )
    thread.start()
    return thread
