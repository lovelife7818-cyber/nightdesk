"""nightdesk.policy — guardrails enforced in code, not in prompts.

The model may *propose* an action; only this module can *dispose* of it.
Rules (see ~/workspace/agentware/BUILD_CONTRACTS.md):

* Kill switch: if the stop file exists, nothing is allowed.
* Budget: ``send_email`` and ``book_meeting`` are gated by the per-run
  action budget. ``file_digest`` / ``queue_for_human`` / ``noop`` are
  never budget-gated — they are the safe fallbacks, so they must stay
  available exactly when the budget is exhausted (the agent can neither
  act nor safely stop otherwise). They are still kill-switch gated.
* Sending: allowed ONLY to a recipient on the allowlist.
* There is deliberately NO delete action. Any unknown action kind —
  including anything delete-like — is denied.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .config import Config

#: Action kinds the agent may ever propose. No delete kind exists by design.
ALLOWED_ACTION_KINDS = frozenset(
    {"send_email", "book_meeting", "file_digest", "queue_for_human", "noop"}
)

#: Kinds that consume the per-run action budget.
BUDGETED_ACTION_KINDS = frozenset({"send_email", "book_meeting"})


@dataclass
class Action:
    """A proposed action, awaiting the policy engine's verdict."""

    kind: str
    sender: str | None = None
    recipient: str | None = None
    summary: str = ""


class Policy:
    """Code-enforced guardrails for one run."""

    def __init__(self, config: Config):
        self.config = config
        self.stop_file = Path(config.stop_file)
        self.action_budget = int(config.action_budget)
        self.allowlisted_senders = {s.lower() for s in config.allowlisted_senders}

    def kill_switch_active(self) -> bool:
        """True if the STOP file exists."""
        try:
            return self.stop_file.exists()
        except OSError:
            return False

    def budget_left(self, actions_used: int) -> int:
        """How many budgeted actions remain (never negative)."""
        return max(0, self.action_budget - int(actions_used))

    def check(self, action: Action, actions_used: int) -> tuple[bool, str]:
        """Verdict for a proposed action.

        Returns ``(allowed, reason)``. The kill switch is checked first,
        then the action kind, then the budget / allowlist gates.
        """
        if self.kill_switch_active():
            return False, "kill switch active"

        if action.kind not in ALLOWED_ACTION_KINDS:
            return False, f"unknown action kind: {action.kind}"

        if action.kind in BUDGETED_ACTION_KINDS:
            if int(actions_used) >= self.action_budget:
                return False, "action budget exhausted"

        if action.kind == "send_email":
            recipient = (action.recipient or "").strip().lower()
            if not recipient:
                return False, "send_email requires a recipient"
            if recipient not in self.allowlisted_senders:
                return False, "recipient not allowlisted"

        # book_meeting is allowed (the calendar is sandboxed) once the
        # kill-switch and budget gates above have passed.
        # file_digest / queue_for_human / noop are always allowed here.
        return True, "allowed"
