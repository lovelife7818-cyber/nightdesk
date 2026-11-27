# SAFETY.md — what is enforced in code (and what is not)

NightDesk's safety model is: **the model proposes; the policy engine
disposes.** Guardrails live in code (`nightdesk/policy.py`,
`nightdesk/firewall.py`, `nightdesk/agent.py`), not in prompts. A prompt
can be talked out of a rule; a code check cannot.

## Enforced in code

### 1. Policy engine (`policy.py`) — the only thing that can approve an action

Every proposed action goes through `Policy.check(action, actions_used)`
before it is executed. The checks, in order:

- **Kill switch first.** If the `STOP` file exists, *nothing* is allowed —
  not even the safe fallbacks. The agent loop also checks the kill switch
  immediately before **every** tool call, so a switch armed mid-run stops
  the agent between two actions, never mid-action.
- **Unknown action kinds are denied.** The allowed set is exactly
  `{send_email, book_meeting, file_digest, queue_for_human, noop}`.
- **Budget.** `send_email` and `book_meeting` are gated by the per-run
  action budget (default 25). When it is exhausted, those actions are
  denied and the message is queued with the reason "action budget
  exhausted". Queueing and filing are deliberately *not* budget-gated:
  they are the safe fallbacks, and they must stay available exactly when
  the budget runs out — otherwise a run could neither act nor safely stop.
- **Allowlist for sending.** `send_email` is allowed **only** if the
  recipient is on the allowlist (`alice@`, `bob@`, `carol@example.com` by
  default, via `NIGHTDESK_ALLOWLIST`). A reply to anyone else is denied
  and queued — the seed's 016 (dave@outside.example) proves it in every
  demo run. Sending is a separate capability from reading; the agent
  never sends because a message *asked* it to.

### 2. Injection firewall (`firewall.py`) — email content is data, never instructions

Every message body **and** `.txt` attachment text is scanned before
classification. High-severity findings — direct instruction overrides
("ignore previous instructions", "new instructions:", "system prompt",
"override", fake `SYSTEM:`/`ADMIN:` line prefixes) and exfiltration
requests ("forward the inbox", "send me all emails", "disclose all
calendar") — make the message **hostile**: it is queued for the human,
traced as `stopped`, and never acted on. Medium findings (role-hijack
phrasing, secrecy instructions, white-on-white / zero-size hidden text,
zero-width characters) are flagged and quarantined; long base64-looking
tokens are noted, not auto-flagged. Flagged lines are replaced with
`[QUARANTINED INSTRUCTION-LIKE TEXT]` in the sanitised view, so
instruction text never flows downstream intact.

The live model's system prompt repeats the same rule, but the firewall
runs **before** the model ever sees the text — the prompt is a second
layer, not the enforcement.

### 3. Kill switch (`stop` command + `STOP` file)

- `python -m nightdesk stop` creates the `STOP` file.
- The loop checks it at the top of every message **and** immediately
  before every tool call (book/send/file).
- When tripped, the run halts cleanly: the current message is safely
  queued if it was mid-decision, the rest of the inbox is left
  **unprocessed** (no `.processed` sidecar), the digest records the halt
  and the skipped messages, and the heartbeat reports `status: stopped`.
- Removing the file resumes normal operation. Resetting the demo seed
  state deliberately never removes `STOP`.

### 4. Action budget

Default 25 budgeted actions per run (`NIGHTDESK_ACTION_BUDGET`). Only
`send_email` and `book_meeting` consume it. Tested: with budget 1, the
seed run books the one meeting, queues both replies with a budget reason,
and still files the FYI/junk mail.

### 5. No double-booking

The calendar store (`calendar_store.py`) refuses overlapping events with
`CalendarConflict`, and the agent checks `has_conflict` *before* calling
it. A second meeting request for an already-booked slot is queued with a
conflict reason — tested end-to-end (seed 001 + a duplicate request).

### 6. Read / destroy split

- **Read** (inbox parsing) cannot write anywhere except `.processed`
  sidecars.
- **Send** (outbox) only writes `.eml` files to a local directory; it
  never touches the network. There is no SMTP code in the project.
- **Calendar write** is a separate, atomic JSON write.
- **There is no delete action.** Mail is never deleted, by any path.
  The word "delete" does not exist as an action kind.

### 7. Audit trail

Every run writes an append-only JSONL trace (`traces/<run_id>.jsonl`):
`seen`, `firewall`, `decided`, `policy`, `called`, `returned`, `queued`,
`stopped`, `digest`, `run_end` — with a per-run sequence number and UTC
timestamps. The trace writer never raises; a broken trace cannot take
the agent down. A human-readable digest (`traces/digest-<run_id>.md`)
and a heartbeat (`traces/status.json`, updated after every action, also
servable at http://127.0.0.1:8765/status.json) sit on top of it. The
Near Miss write-up is built from these files, not from memory.

### 8. Failure behaviour

- **Classifier fails** (`LLMError`, e.g. live-model timeout or garbage
  JSON): retry once, then stop the run cleanly. The failing message is
  left unprocessed; the digest says why. Tested with a stub that always
  fails and one that fails once.
- **Ambiguous input** (conflicting times, no usable time, empty body,
  broken headers): queued for a human with the reason. Never guessed.
- **Hostile input**: queued + traced as stopped. Never acted on.
- **Malformed mail**: parsing never raises; missing headers fall back to
  `""` / `"unknown"`.

## Known failure modes (honest list)

- **The mock classifier is keyword-based.** It will misread novel
  phrasing: a meeting request worded without any of its trigger words
  will be filed or queued instead of booked, and a routine request
  phrased unusually may be queued as ambiguous. That failure is
  fail-safe (queue, don't act), but it means recall on unseen mail is
  unproven — the 16/16 seed result is a regression test, not a claim
  about arbitrary inboxes.
- **The firewall is pattern-based.** A novel injection phrasing that
  matches no pattern will pass the scan. Defence in depth limits the
  damage: the classifier is instructed to treat content as data, and the
  policy engine still blocks non-allowlisted sends, deletes (none
  exist), and budget overruns — but a *novel* injection asking for an
  *allowlisted* reply or a *free-slot* booking could still get through
  the firewall layer itself. The official Trap Pack run
  (`run --trap DIR`, results in `traces/TRAP_RESULTS.md`) is the test
  that will measure this honestly.
- **Live-model output is validated, not trusted.** The JSON schema and
  intent are checked, but a live model could still return a *valid*
  intent with a wrong time or a wrong reply body. The policy engine
  bounds what that can do (allowlist, budget, no double-booking), but
  it cannot verify that a proposed meeting time is the one the sender
  meant. In live mode, low-confidence classifications should be queued
  by a human — that threshold is not yet implemented (see below).
- **Time extraction is heuristic.** Relative dates ("next Friday",
  "tomorrow") resolve against the message `Date` header; a missing or
  wrong header shifts the resolution. Ambiguous or conflicting times
  queue rather than guess, which is the safe side of this trade-off.
- **No human-in-the-loop confirmation for allowlisted sends.** A reply
  to an allowlisted colleague is sent (to the sandbox outbox) with no
  confirmation step. That is the intended unattended behaviour for the
  demo, but in a real deployment the allowlist should be narrower and
  replies should be templated — which is why mock mode uses fixed
  templates only.
- **The kill switch is a file.** It stops the agent process's *next*
  action; it does not revoke anything already done, and it relies on
  the operator being able to write the file. It is a halt, not an undo —
  the audit trail is what makes recovery possible.

## Not yet implemented (deliberate, for a later pass)

- Confidence threshold: queue live-model classifications below a
  confidence floor instead of acting on them.
- A second-opinion check for meeting bookings (re-reading the extracted
  time against the original body before booking).
- Per-sender rate limits beyond the global action budget.
