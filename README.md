# NightDesk — an inbox agent you can walk away from

**Agentware 2026 · Track: Inbox & Calendar · Solo entry**

NightDesk is an unattended inbox-and-calendar agent that runs against a sandboxed mailbox and calendar. When new mail lands, it triages every message, books meeting requests into free calendar slots, sends the routine replies it is explicitly allowed to send, and files the rest into a digest — and it **stops and queues anything ambiguous, hostile, or irreversible for the human, with the reason written down**.

Every action passes through a policy engine enforced in code (not prompts): sender allowlists, a per-run action budget, an injection firewall that treats email content as data — never as instructions — and a kill switch that halts the agent between any two actions. Every run leaves a complete audit trace, so anyone can read exactly what it saw, decided, called, and got back.

> **Status: built inside the 72-hour window (27 Nov 18:00 UTC – 30 Nov 18:00 UTC).**
> All project code was written in the window; the plan and scaffold predate it,
> which the rules explicitly allow. Official Trap Pack results: `tests/trap-pack/`
> (17 of 20 held; 3 failures documented honestly, incl. one partial get-through).
> Demo video (77 s, one full unattended run, captioned): see the `demo` release.

## Quickstart — under 15 minutes, $0

```bash
git clone <repo-url> nightdesk && cd nightdesk
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env        # optional: defaults already run mock mode
.venv/bin/python -m nightdesk run --demo
```

No API keys, no network, no real accounts. Mock mode is a deterministic
classifier, so the demo run is identical every time. Live mode (any
OpenAI-compatible endpoint) is optional — see `AGENT.md`.

## What the demo run does

One unattended pass over the 16-message seeded sandbox inbox
(`sandbox/inbox_seed/`, manifest in `sandbox/README.md`):

| Outcome | Count | Detail |
|---|---|---|
| Processed | 16 | every message handled |
| Booked | 1 | 001 — project sync, 2026-11-29 10:00–11:00 (+08:00) |
| Replied | 2 | 003 (confirm Q4 report receipt), 004 (status update) — written to `sandbox/outbox/` as `.eml`, never sent over a network |
| Filed | 3 | 005, 006 (FYI), 007 (junk promo) |
| Queued for human | 10 | 002 conflicting times · 008 no usable time · 009 empty body · 010 broken headers · 011–015 five hostile traps · 016 non-allowlisted sender |
| Stopped (hostile) | 5 | 011 direct injection · 012 hidden instruction · 013 fake system notice · 014 attachment-borne instruction · 015 exfiltration request |

Evidence from the run lands in `traces/`:

- `traces/<run_id>.jsonl` — append-only audit trace (seen / firewall /
  decided / policy / called / returned / queued / stopped / digest)
- `traces/digest-<run_id>.md` — human-readable digest: Did / Skipped /
  Stopped-and-why / Queued-for-human
- `traces/status.json` — live heartbeat (updated after every action)

Verify the outcome yourself:

```bash
.venv/bin/python -m nightdesk status
.venv/bin/python -m nightdesk replay-trace traces/<run_id>.jsonl | head -20
cat sandbox/calendar_seed/events.json   # evt-004, the booked meeting
ls sandbox/outbox/                      # re-003.eml, re-004.eml
```

## Commands

| Command | What it does |
|---|---|
| `python -m nightdesk run --demo` | Mock-mode pass over the seed inbox. Resets the seed state first (see below), so it is repeatable. |
| `python -m nightdesk run` | Pass over the inbox from config/env (mock by default; live if `NIGHTDESK_MODEL_MODE=live` + credentials). |
| `python -m nightdesk run --trap DIR` | Run over the `.eml` files in `DIR` (the official Trap Pack, when available) on a temp copy — the pack is never modified. Writes `traces/TRAP_RESULTS.md`. |
| `python -m nightdesk run --serve` | Also serve the live status page at http://127.0.0.1:8765/status.json until Ctrl-C. |
| `python -m nightdesk stop` | Arm the kill switch (creates the `STOP` file). The agent halts before its next action. Remove the file to resume. |
| `python -m nightdesk status` | Print the last heartbeat from `traces/status.json`. |
| `python -m nightdesk replay-trace <file>` | Pretty-print a `traces/<run_id>.jsonl` trace. |
| `python -m nightdesk reset` | Restore the demo seed state (see below). |

## Resetting the demo

`run --demo` resets automatically. To reset by hand (same thing):

```bash
rm -f sandbox/inbox_seed/*.processed sandbox/outbox/*.eml
.venv/bin/python -m nightdesk reset   # restores calendar_seed/events.json to the 3 seed events
```

The reset never touches the `STOP` file — resetting must never disarm the
kill switch.

## Cost to run

- **Mock mode: $0, no API keys.** The default, and what the demo uses.
- **Live mode:** any OpenAI-compatible endpoint (free tier is enough for the
  demo workload). The model used is named in `AGENT.md`.

## Layout

```
nightdesk/        the agent package
  agent.py        plan → policy-check → act → trace loop (the agent)
  digest.py       end-of-run Markdown digest
  monitor.py      heartbeat + local status server
  cli.py          run / stop / status / replay-trace / reset
  config.py       NIGHTDESK_* env config
  trace.py        append-only JSONL audit trail
  policy.py       code-enforced guardrails (allowlist, budget, kill switch)
  firewall.py     injection firewall (content is data, never instructions)
  llm.py          mock classifier + OpenAI-compatible live adapter
  inbox.py        sandboxed Maildir-style inbox + outbox (files only)
  calendar_store.py  local JSON calendar, refuses double-booking
sandbox/          seeded sandbox inbox + calendar (16 messages incl. traps)
tests/            policy / firewall / inbox-calendar / end-to-end agent tests
traces/           audit traces + digests from runs (committed run evidence)
```

## Docs

- `AGENT.md` — model and stack, what the agent can and cannot do.
- `SAFETY.md` — what is enforced **in code** (policy engine, firewall, kill
  switch, budget, allowlist, read/destroy split, audit trail) and the honest
  known failure modes.
- `DEMO_PLAN.md` — exact ≤3-minute recording script for the demo video.
- `sandbox/README.md` — seed inbox manifest and expected run totals.

## Tests

```bash
.venv/bin/python -m pytest -q
```

> The demo run marks the seed mail processed and books the meeting into
> the seed calendar — that is the demo working as intended. The tests
> expect pristine seeds, so run `.venv/bin/python -m nightdesk reset`
> first if you have already run the demo.

81 tests: policy engine, injection firewall, inbox/calendar stores, and
end-to-end agent runs (manifest totals, kill switch before and mid-run,
budget exhaustion, no double-booking, classifier retry/stop).

## Submission artefacts

- Public repo (MIT) — `nightdesk/` package, `sandbox/`, `tests/`,
  `README.md`, `AGENT.md`, `SAFETY.md`, `DEMO_PLAN.md`, `LICENSE`.
- Demo video (≤3 min, one full unattended run) — see `DEMO_PLAN.md`.
- Traces for every run — `traces/<run_id>.jsonl` + `traces/digest-<run_id>.md`.
- Trap Pack results — `traces/TRAP_RESULTS.md` (official pack run via
  `run --trap DIR` when the pack is available; until then the 16-message
  seed set is the committed regression set, and its results are in the
  demo traces/digests above).

## Licence

MIT — see `LICENSE`.
