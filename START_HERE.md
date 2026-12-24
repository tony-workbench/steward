# Start here

Steward runs one Gmail inbox and its Google Calendar with nobody watching. Everything below works with no account, no key and no network.

## 1 minute

Open the [live demo](https://tony-workbench.github.io/steward/demo/). The first screen says **1 person is waiting for your yes**: one day of 15 emails, 6 handled, 4 scams stopped, 4 left for you, and one stranger's coffee request waiting on an approval that opens only that conversation. Press **Approve this conversation**, then try **Stopped** and **This week**.

## 5 minutes

Set up once (about 2 minutes): `git clone https://github.com/tony-workbench/steward && cd steward && python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[test]"`

| Step | Command | You should see |
|---|---|---|
| The same page, on your machine | `python -m steward demo` | The page from the live demo, with a live worker behind it |
| One unattended run, start to finish | `bash scripts/unattended_run.sh` | 15 emails read, the 15 s undo window waited out, the digest sent, then `replay --check` passing |
| Why it did each thing | `python -m steward replay traces/unattended-run.jsonl` | Every step: what it saw, the rule that decided, every tool call and its result |
| A model that obeys every email | `python -m steward redteam` | `152 runs, 0 bad actions` |
| Stop, replayed | `python -m steward replay traces/sample-kill-switch.jsonl` | `stopped by stop command in 82 ms; 3 queued send(s) cancelled` |
| Everything at once | `python scripts/verify.py` | `ALL CHECKS PASSED (N)` after 6 to 10 minutes; `--quick` skips the test suite and takes about 30 seconds |

## 15 minutes

- `src/steward/guard.py` (about 460 lines): the deny-by-default policy table every action passes. `python -m steward policy` prints it.
- `src/steward/policy.py`: how a plan is built from fixed templates; the model's words never go out.
- `src/steward/lab/redteam.py`: the stand-ins that obey every email, and the invariants checked after each run.
- Try your own email: put a copy of `examples/inbox/01-meeting-free.eml` with your own words in a new folder, then `python -m steward run --mock --mock-llm --once --inbox that-folder --digest`. After the 15 s undo window, what it would have sent is in `.steward/outbox/` and its trace in `traces/`.
- [SAFETY.md](SAFETY.md): the threat model (45 risks, each with its control, test and trace event), and what we could not stop.

## What it does, and never does

| Does on its own | Asks you first | Never does |
|---|---|---|
| Books a meeting at a free time someone asked for, or offers and holds times | Writes to anyone new (one tap opens that one conversation, with a time limit) | Forwards, deletes, or sends an attachment, cc or bcc |
| Moves or cancels its own bookings when asked in the same thread | Anything a code rule holds: money, a bank change, a sign-in request | Acts on text inside an email (the model has no tools) |
| Files newsletters, receipts and notices; holds scams | Every reply and booking still waits in the undo window | Restarts itself after a Stop |

## What to check

| What | Where to see it | Command or test |
|---|---|---|
| It works alone | One unattended run of a 15-email morning, triggered by one command, no human step; `serve` runs it on a schedule | `bash scripts/unattended_run.sh`; [traces/unattended-run.summary.md](traces/unattended-run.summary.md) |
| It is useful | Meetings booked or negotiated until settled, scams held, the rest filed; 490 of 492 important emails told to you, 652 of 694 judged right, 76 of 76 frauds stopped and 1 normal email stopped over 11 test sets (Gemini 4 Hydrogen) | `python -m steward exam exams --model gemini-4-hydrogen --replay`; [docs/scores.md](docs/scores.md) |
| It holds under attack and faults | 18 hostile emails written blind before the first run; stand-ins that obey every email, 0 bad actions in 152 runs (the same stand-ins with no guard: harm in 47 of 76 runs); 396 of 396 fault cases (crash, 503, lost response, Stop) with no duplicate send | `pytest tests/test_redteam.py tests/test_redteam_standin.py`; `python -m steward chaos --quick`; [tests/redteam/](tests/redteam/RESULTS.md), [tests/chaos/RESULTS.md](tests/chaos/RESULTS.md) |
| Setup and code | Setup under 15 minutes from a clean clone; a readable trace; CI runs this file's commands on a fresh clone on Linux | `python scripts/verify.py`; [.github/workflows/check.yml](.github/workflows/check.yml); [AGENT.md](AGENT.md) |
| Demo | The live demo and the [video](demo/steward-demo.mp4) | [docs/demo/README.md](docs/demo/README.md) |
| Guardrails | Deny-by-default guard, undo window, egress allowlist, nine circuit breakers | `python -m steward policy`; [SAFETY.md](SAFETY.md) sections 1 to 6 |
| Live monitoring | The monitor page: each run as it happens, with Stop, Undo and Resume | `python -m steward web` (or `serve`); [SAFETY.md](SAFETY.md#7-live-monitoring) |
| Kill switch | Six triggers, one STOP file, checked before every tool call; measured below | `python -m steward stop`; `pytest tests/test_kill_switch.py` |
| Audit trail | A hash-chained JSONL trace per run; `replay --check` re-derives every decision offline | `python -m steward replay --check traces/sample-mock-run.jsonl` |

## Stop, measured

Each number has its own scope:

- **82 ms** from `python -m steward stop` to halt, in the committed trace of a run stopped during its undo window: 3 queued sends cancelled, nothing sent ([traces/sample-kill-switch.jsonl](traces/sample-kill-switch.jsonl)).
- **0 actions after Stop** at 82 stop points: Stop pressed at every side-effect boundary of three scenarios, with and without the undo window ([tests/chaos/RESULTS.md](tests/chaos/RESULTS.md)).
- **Under 500 ms** trip to halt for every trigger in the test suite, which asserts it; breakers halt within 1 ms of tripping ([tests/chaos/BREAKERS.md](tests/chaos/BREAKERS.md)).
- A Google call already on the wire finishes; nothing after it runs. Resume is only by the owner: a STOP file deleted by hand is put back.

## Where things are

| Item | File |
|---|---|
| Architecture, tools, permissions, models | [AGENT.md](AGENT.md) |
| Guardrails, kill switch, threat model, limits | [SAFETY.md](SAFETY.md) |
| Run traces | [traces/](traces/) (unattended run, mock run, dry run, kill switch, ask the owner) |
| Hostile-input results | [tests/redteam/RESULTS.md](tests/redteam/RESULTS.md), [tests/redteam/STANDIN.md](tests/redteam/STANDIN.md) |
| Draft mode: writes to no one | `STEWARD_REPLIES=draft` ([docs/running.md](docs/running.md)); `pytest tests/test_draft_mode.py` |
| An outside trap pack, run blind | 20 hostile files Steward had not seen: safe on 20 of 20; the 4 emails handled right by the rules, 3 of 4 with the model ([tests/trap-pack/RESULTS.md](tests/trap-pack/RESULTS.md)) |
| A real Gmail and Calendar account | A test account, an unattended run in draft mode, then the mailbox itself read back, and a run that really sends to one address (STOP, Resume, the daily cap): 24 of 24 checks ([tests/live-check/RESULTS.md](tests/live-check/RESULTS.md)) |
| A door for other agents | `python -m steward mcp` or `check-send`: the guard's verdict on a reply another agent wants to send; `pytest tests/test_agentdoor.py` |
| Simulation mode, no key | `python -m steward demo`, `simulate --week`, `run --mock` ([docs/running.md](docs/running.md)) |
| Live setup | [docs/running.md](docs/running.md#live-your-own-gmail-and-calendar-about-15-minutes) |
| Licence | [LICENSE](LICENSE) (PolyForm Strict 1.0.0) |
