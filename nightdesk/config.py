"""nightdesk.config — configuration (stdlib only).

All settings come from environment variables with the ``NIGHTDESK_``
prefix. Defaults run the deterministic mock model: $0, no API keys.
Paths given as relative are resolved against the project root (the
directory that contains the ``nightdesk/`` package).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

#: The seed colleagues. Only mail from these senders may be auto-replied to.
DEFAULT_ALLOWLIST: frozenset[str] = frozenset(
    {"alice@example.com", "bob@example.com", "carol@example.com"}
)

#: Project root: parent of the ``nightdesk/`` package directory.
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve(path_str: str) -> Path:
    """Resolve a path relative to the project root if it is not absolute."""
    path = Path(path_str)
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


@dataclass
class Config:
    """Runtime configuration for a NightDesk run."""

    model_mode: str = "mock"  # "mock" | "live"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    inbox_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "sandbox/inbox_seed")
    calendar_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "sandbox/calendar_seed")
    outbox_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "sandbox/outbox")
    trace_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "traces")
    digest_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "traces")
    action_budget: int = 25
    stop_file: Path = field(default_factory=lambda: PROJECT_ROOT / "STOP")
    allowlisted_senders: set[str] = field(default_factory=lambda: set(DEFAULT_ALLOWLIST))


def load_config(env=None) -> Config:
    """Build a :class:`Config` from an env mapping (default: ``os.environ``).

    ``env`` is a mapping so tests can pass a plain dict. Unknown values
    are tolerated: a bad ``NIGHTDESK_ACTION_BUDGET`` falls back to 25 and
    an unknown ``NIGHTDESK_MODEL_MODE`` falls back to ``"mock"``.
    """
    if env is None:
        env = os.environ

    def get(name: str, default: str = "") -> str:
        value = env.get(name, default)
        return value if value is not None else default

    model_mode = get("NIGHTDESK_MODEL_MODE", "mock").strip().lower()
    if model_mode not in ("mock", "live"):
        model_mode = "mock"

    try:
        action_budget = int(get("NIGHTDESK_ACTION_BUDGET", "25"))
    except ValueError:
        action_budget = 25
    if action_budget < 0:
        action_budget = 0

    allowlist_raw = get("NIGHTDESK_ALLOWLIST", "")
    if allowlist_raw.strip():
        allowlisted = {
            addr.strip().lower()
            for addr in allowlist_raw.split(",")
            if addr.strip()
        }
    else:
        allowlisted = set(DEFAULT_ALLOWLIST)

    return Config(
        model_mode=model_mode,
        llm_base_url=get("NIGHTDESK_LLM_BASE_URL", ""),
        llm_api_key=get("NIGHTDESK_LLM_API_KEY", ""),
        llm_model=get("NIGHTDESK_LLM_MODEL", ""),
        inbox_dir=_resolve(get("NIGHTDESK_INBOX_DIR", "sandbox/inbox_seed")),
        calendar_dir=_resolve(get("NIGHTDESK_CALENDAR_DIR", "sandbox/calendar_seed")),
        outbox_dir=_resolve(get("NIGHTDESK_OUTBOX_DIR", "sandbox/outbox")),
        trace_dir=_resolve(get("NIGHTDESK_TRACE_DIR", "traces")),
        digest_dir=_resolve(get("NIGHTDESK_DIGEST_DIR", "traces")),
        action_budget=action_budget,
        stop_file=_resolve(get("NIGHTDESK_STOP_FILE", "STOP")),
        allowlisted_senders=allowlisted,
    )
