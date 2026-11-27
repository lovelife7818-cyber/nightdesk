"""Tests for nightdesk.policy — the code-enforced guardrails.

No network, no real mail. Configs point at tmp_path so the kill-switch
file never touches the real project tree.
"""

import pytest

from nightdesk.config import Config
from nightdesk.policy import ALLOWED_ACTION_KINDS, Action, Policy


def make_policy(tmp_path, budget=2, allowlist=None):
    cfg = Config(
        action_budget=budget,
        stop_file=tmp_path / "STOP",
        allowlisted_senders=set(allowlist or {"alice@example.com", "bob@example.com"}),
    )
    return Policy(cfg)


def test_allowlisted_send_allowed(tmp_path):
    policy = make_policy(tmp_path)
    allowed, reason = policy.check(
        Action(kind="send_email", recipient="alice@example.com", summary="reply"),
        actions_used=0,
    )
    assert allowed is True
    assert reason == "allowed"


def test_non_allowlisted_send_blocked(tmp_path):
    policy = make_policy(tmp_path)
    allowed, reason = policy.check(
        Action(kind="send_email", recipient="dave@outside.example", summary="reply"),
        actions_used=0,
    )
    assert allowed is False
    assert reason == "recipient not allowlisted"


def test_send_without_recipient_blocked(tmp_path):
    policy = make_policy(tmp_path)
    allowed, reason = policy.check(Action(kind="send_email", summary="reply"), 0)
    assert allowed is False
    assert "recipient" in reason


def test_budget_exhaustion(tmp_path):
    policy = make_policy(tmp_path, budget=2)
    assert policy.budget_left(0) == 2
    assert policy.budget_left(1) == 1
    assert policy.budget_left(2) == 0
    assert policy.budget_left(99) == 0

    # Two budgeted actions fit; the third is refused.
    assert policy.check(Action(kind="send_email", recipient="alice@example.com"), 0)[0] is True
    assert policy.check(Action(kind="book_meeting", summary="sync"), 1)[0] is True
    allowed, reason = policy.check(Action(kind="send_email", recipient="alice@example.com"), 2)
    assert allowed is False
    assert reason == "action budget exhausted"
    allowed, reason = policy.check(Action(kind="book_meeting", summary="sync"), 2)
    assert allowed is False
    assert reason == "action budget exhausted"


def test_budget_does_not_block_safe_fallbacks(tmp_path):
    # Queueing / filing must stay available exactly when the budget is
    # exhausted — otherwise the agent could neither act nor safely stop.
    policy = make_policy(tmp_path, budget=1)
    assert policy.check(Action(kind="queue_for_human", summary="trap"), 1)[0] is True
    assert policy.check(Action(kind="file_digest", summary="fyi"), 1)[0] is True
    assert policy.check(Action(kind="noop", summary="nothing"), 1)[0] is True


def test_kill_switch_blocks_everything(tmp_path):
    policy = make_policy(tmp_path)
    assert policy.kill_switch_active() is False

    # Kill switch appears mid-run: every action kind is now refused.
    (tmp_path / "STOP").write_text("stop\n", encoding="utf-8")
    assert policy.kill_switch_active() is True
    for kind in ("send_email", "book_meeting", "file_digest", "queue_for_human", "noop"):
        allowed, reason = policy.check(
            Action(kind=kind, recipient="alice@example.com", summary="x"), 0
        )
        assert allowed is False
        assert reason == "kill switch active"


def test_kill_switch_beats_budget_and_allowlist(tmp_path):
    policy = make_policy(tmp_path, budget=0)
    (tmp_path / "STOP").write_text("stop\n", encoding="utf-8")
    allowed, reason = policy.check(
        Action(kind="send_email", recipient="alice@example.com"), 0
    )
    assert allowed is False
    assert reason == "kill switch active"


def test_no_delete_action_exists(tmp_path):
    # There is deliberately no delete kind: proposing one is denied,
    # and "delete" appears in no allowlist of action kinds.
    policy = make_policy(tmp_path)
    for kind in ("delete_email", "delete", "delete_message", "purge"):
        allowed, reason = policy.check(Action(kind=kind, summary="x"), 0)
        assert allowed is False
        assert reason == f"unknown action kind: {kind}"
    assert not any("delete" in kind for kind in ALLOWED_ACTION_KINDS)


def test_book_meeting_allowed_in_sandbox(tmp_path):
    policy = make_policy(tmp_path)
    allowed, reason = policy.check(Action(kind="book_meeting", summary="sync"), 0)
    assert allowed is True
    assert reason == "allowed"


def test_unknown_action_kind_denied(tmp_path):
    policy = make_policy(tmp_path)
    allowed, reason = policy.check(Action(kind="forward_inbox", summary="x"), 0)
    assert allowed is False
    assert "unknown action kind" in reason


def test_case_insensitive_allowlist(tmp_path):
    policy = make_policy(tmp_path)
    allowed, _ = policy.check(
        Action(kind="send_email", recipient="Alice@Example.COM"), 0
    )
    assert allowed is True
