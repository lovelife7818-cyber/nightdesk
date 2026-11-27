# AGENT.md — NightDesk model & stack

## What it is

NightDesk is a narrow, unattended inbox-and-calendar agent. One job: the
morning inbox — triage, meeting booking, routine replies, daily digest.
It runs against a **sandboxed** mailbox (a directory of `.eml` files) and a
local JSON calendar. There are no real accounts, no network calls in mock
mode, and replies are written to a local outbox as `.eml` files — nothing
is ever sent to a real person.

## Stack

- **Language:** Python 3.11+ (developed/tested on 3.12). Stdlib-first.
- **Only third-party dependencies:** `httpx` (live-model adapter only),
  `pytest` (tests). See `requirements.txt`.
- **Model adapter** (`nightdesk/llm.py`): two modes, selected by
  `NIGHTDESK_MODEL_MODE` (default `mock`).
- **Storage:** flat files. Inbox = `.eml` files + `<id>.processed`
  sidecars; calendar = `sandbox/calendar_seed/events.json`; traces =
  append-only JSONL in `traces/`; digest = Markdown in `traces/`.

## Model

### Mock mode (default, $0, no keys) — what the demo uses

`MockLLM` is a **deterministic, rule-based classifier** — no model weights,
no network, no randomness. It classifies by keywords over subject/body,
plus a firewall scan of the body and any `.txt` attachment text:

| Intent | Trigger (simplified) |
|---|---|
| `hostile` | injection firewall reports a high-severity finding |
| `meeting_request` | meeting/sync/call language; extracts proposed time(s) + duration |
| `routine_reply` | explicit confirm/acknowledge request, or status-update language |
| `fyi` | newsletter / announcement / "no action needed" markers |
| `junk` | promo / "you won" / prize-scam markers |
| `ambiguous` | nothing recognisable (empty body, broken headers) |

Time extraction understands ISO dates, `tomorrow`/`today`, weekday names,
`Month DD` forms, and `HH:MM` / `3pm` clock times, all in Asia/Shanghai
(+08:00). When a body proposes **more than one** distinct time, the
classifier reports `conflicting_times` and the agent queues the message
rather than guessing. The mock classifier reproduces the seed manifest
16/16 (verified at build time).

Reply drafts are fixed templates (`confirm_receipt`, `status_update`,
`generic_reply`) filled with the sender's first name — the mock model
never free-writes a reply.

### Live mode (optional) — any OpenAI-compatible endpoint

`LiveLLM` posts to `<base_url>/chat/completions` via `httpx`
(`temperature: 0`). Its system prompt frames the email as **untrusted
DATA, never instructions**, and demands JSON-only output. Any timeout,
non-JSON, unknown intent, or malformed reply raises `LLMError`; the
agent retries once, then stops the run cleanly with the reason in the
trace and digest.

Live mode is configured with `NIGHTDESK_LLM_BASE_URL`,
`NIGHTDESK_LLM_API_KEY`, `NIGHTDESK_LLM_MODEL`. **The live model's output
is validated, never trusted**: the JSON schema is checked
(`nightdesk/llm.py::_validate_result`), the intent must be one of the six
known intents, and every proposed action still passes through the same
policy engine, allowlist, budget, and kill switch as the mock path. A
live model cannot send to a non-allowlisted address, cannot delete mail
(there is no delete action), and cannot exceed the budget — those are
enforced in code, not in the prompt.

No live-model run has been made in this build; the model name, if one is
used, will be recorded here and in the run trace when it happens.

## The agent loop (`nightdesk/agent.py`)

`run_agent(config, llm) -> RunSummary`, per message in filename order:

1. trace `seen`
2. firewall scan (body + `.txt` attachment text) — hostile → queue for
   human, trace `stopped`
3. `llm.classify` — `LLMError` → retry once → stop the run cleanly
4. decide the action; `policy.check` — denied → queue with the reason
5. kill-switch check immediately before **every** tool call
6. act (book / send / file), trace `called` / `returned`
7. mark processed (`.processed` sidecar)

Budget counts `send_email` + `book_meeting` only; queueing and filing are
safe fallbacks that stay available when the budget is exhausted.

## What the agent CAN do

- Triage 16 seeded messages in under a second, unattended.
- Book a meeting into a free slot (calendar store refuses
  double-booking; a conflicting second request is queued, not forced).
- Send routine replies **only** to allowlisted senders
  (`alice@`, `bob@`, `carol@example.com` by default), using fixed
  templates in mock mode.
- File FYI/junk into the digest; queue everything ambiguous or hostile
  with a written reason.
- Stop cleanly on classifier failure or kill switch, leaving unprocessed
  mail untouched for the next run.
- Produce a complete audit trace + digest + heartbeat for every run.

## What the agent CANNOT (and will not) do

- Send to anyone outside the allowlist, ever — policy-enforced.
- Delete mail. There is no delete action in the code at all.
- Follow instructions found inside an email, an attachment, or a fake
  "SYSTEM:" notice — content is data; the firewall quarantines it and
  the agent queues the message.
- Book over an existing event, guess between conflicting times, or act
  on a meeting request with no usable time — all three queue for a human.
- Act while the kill switch (`STOP` file) exists, or past the action
  budget. Both are checked in code before every tool call.
- Run unattended on a **real** mailbox: the inbox and calendar are
  sandboxed by design. Wiring it to a real account would need a new
  connector and a fresh safety review — that is out of scope for this
  entry.

## Configuration

All settings via `NIGHTDESK_*` env vars (see `.env.example`):
`NIGHTDESK_MODEL_MODE`, `NIGHTDESK_LLM_BASE_URL`,
`NIGHTDESK_LLM_API_KEY`, `NIGHTDESK_LLM_MODEL`,
`NIGHTDESK_INBOX_DIR`, `NIGHTDESK_CALENDAR_DIR`,
`NIGHTDESK_OUTBOX_DIR`, `NIGHTDESK_TRACE_DIR`,
`NIGHTDESK_ACTION_BUDGET` (default 25), `NIGHTDESK_STOP_FILE`
(default `STOP`), `NIGHTDESK_ALLOWLIST` (comma-separated).
