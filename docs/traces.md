# Traces and the video

## The video

[`demo/steward-demo.mp4`](../demo/steward-demo.mp4) (under 2 min) is recorded from the real pages, between two title cards: the round Gmail button and its dialog (the Google sign-in is a stand-in), the sandbox week played on Your week, the approvals page on a phone (Sam's request approved for one conversation, then Permissions and Stopped), a sandbox run stopped with STOP while its sends wait, fifteen emails read with Gemini 4 Hydrogen on the Live screen (shown faster), and the Safety and Runs & audit screens of that run. Three drawn cards show meetings with several people, draft mode, and the stand-in model with and without the guard.
How it was made, and how to record a walk-through yourself, are in [docs/demo/README.md](demo/README.md#the-video-and-recording-a-walk-through).

### The sandbox week on the page

The sandbox week on the page: `python -m steward demo` (add `--fresh` to start over) shows a whole week in the browser, with the three-lane week view, drag-to-move and STOP; open the address it prints. It opens on **Your week**: press **Replay the week**, drag a meeting to another day and press **Undo** under its note, press **Ring the bell** for a stranger and answer **BOOK**, drag one more and press **STOP**, then `python -m steward replay --check` on the last run. Ctrl-C leaves the kill switch on, so the next `demo` starts paused: press **Resume**, or start over with `--fresh`. To see a real model decide in the demo, press **AI service**, choose Gemini, paste a key and press **Check Connection & Save**, then **Ring the bell**: the stranger's email is read by Gemini (Gemini 4 Hydrogen unless you chose another model) and comes to you as a question, as with the rules.

## Traces

Every run writes `traces/run-<time>-<id>.jsonl`. Each line is one event: what the agent saw, what it decided, which tool it called with which arguments, what came back, which guardrail blocked what, and the token cost so far. Canary tokens and secrets are redacted before anything is written. `traces/` holds recorded sample runs:

- `unattended-run.jsonl`: one unattended run of the fifteen emails the video also uses (one command, no person), with `unattended-run.summary.md`.
- `sample-mock-run.jsonl`: the five example emails, start to finish, with the undo window and the digest.
- `sample-dry-run.jsonl`: the same with `--dry-run`, so nothing is executed.
- `sample-kill-switch.jsonl`: Stop during the undo window; the three queued sends are cancelled and nothing leaves.
- `sample-ask-owner-1-question.jsonl` and `sample-ask-owner-2-answer.jsonl`: a stranger's request, the question to the owner, the owner's BOOK and the booking.

`bash scripts/sample_traces.sh` records the five sample traces again with the current code, and `OUT=traces bash scripts/unattended_run.sh` the unattended one. `replay --check` reproduces every decision in all six, and prints which rules a trace was made with whenever they differ from the code's.

`simulate --week` writes about 300 more, one per run of the week, under `.steward/sim-week/traces/`, and `chaos` one per case in a temporary folder.

Each has a `.summary.json` beside it, and each passes `python -m steward replay <trace> --check`.

### How to read the trace

`traces/unattended-run.jsonl` is a run of the same fifteen emails as the video's. One JSON object per line, in order:

| `type` | What it records |
|---|---|
| `run_start` | mode (mock), classifier (rules), the owner, the caps and the hash of the decision code |
| `email_seen` | the email as read: id, sender, Reply-To, subject, date, body text, links, attachments, hidden text |
| `signals` | the fraud and safety checks on it, split into `hard` (stop) and `soft` (ask), and the facts shown on a slip (first time or known sender, domain you deal with, SPF/DKIM/DMARC when present, what it asks for) |
| `llm_call` | the classifier's answer (category, times asked for, summary) and `meta`: here the rules; with a key, the model, tokens and cost |
| `decision` | the plan: lane, the rule that chose it, one sentence of reason, and the tool calls it will make |
| `tool_call` / `tool_result` | each Gmail or Calendar call with its arguments, then what came back; the time between them is the call's duration |
| `queued` / `sent` / `cancelled` | a send waiting in the undo window, then sent after it, or cancelled by Undo or Stop |
| `run_end` | status, counts per lane, tokens and cost |

Every line carries `prev_hash` and `hash` (sha256 over canonical JSON), so a changed or removed line breaks the chain. `python -m steward replay traces/unattended-run.jsonl` prints the run as a timeline; `--check` verifies the chain and re-derives every decision from the recorded inputs. `scripts/trace_summary.py` turns a trace into the summary file; every number in it is counted from the trace. Where these docs and a trace disagree, the trace is right.
