# Steward

[![check](https://github.com/tony-workbench/steward/actions/workflows/check.yml/badge.svg)](https://github.com/tony-workbench/steward/actions/workflows/check.yml)

**You come back from a day away to meeting requests waiting on you, and a "new bank details" invoice among them.** Steward looks after one Gmail inbox and its Google Calendar while you are away: it books the meetings people ask for, asks you before it writes to anyone new, files the rest and stops scams.

[![Steward's first screen: one person waits for your yes; 15 emails, 6 handled, 1 asked you, 4 scams stopped, 4 left for you](docs/media/steward-home.png)](https://tony-workbench.github.io/steward/demo/)

**15 emails in, 1 needed you.** One unattended run, no person touching anything: 6 handled alone, 4 scams stopped, 4 left for you.

▶ **[Video (1.5 min)](demo/steward-demo.mp4)** · **[Try it live, no key](https://tony-workbench.github.io/steward/demo/)** · **[Start here: 1, 5 or 15 minutes](START_HERE.md)**

- **Gmail and Google Calendar:** the mailbox it reads and labels and the calendar it books on, through Google's APIs, with a sign-in you start from a button on its page.
- **Gemini 4 Hydrogen:** reads each email and returns one classification. It has no tools; every number below names it.
- **Plain Python:** decides every send and booking, behind a deny-by-default guard, an undo window and one kill switch.

## Why use it

- **You come back to a short list.** Meetings are booked or offered, newsletters filed, scams held. Only new people and real decisions reach you.
- **A stranger costs you one tap.** You approve one person, in one conversation, with a time limit. Anything outside that is asked again or refused.
- **Nothing leaves at once.** Every reply and booking waits in an undo window, and one Stop cancels everything queued.
- **The model only reads.** It never forwards, deletes or sends attachments, and you can replay why it did each thing.

## How it works

```mermaid
flowchart LR
  G[Gmail] --> S[signals<br/>code]
  S --> M[Gemini 4 Hydrogen<br/>classify, no tools]
  M --> P[plan<br/>code templates]
  P --> R[guard<br/>deny by default]
  R --> U[undo window]
  U --> K{kill switch<br/>+ guard again}
  K --> X[Gmail reply<br/>Calendar booking]
  X --> T[hash-chained trace]
```

[AGENT.md](AGENT.md) has each stage and file; [SAFETY.md](SAFETY.md) has the guardrails, the kill switch and the audit trail.

## Try it

Needs Python 3.10 or newer. No account, key or network.

```bash
git clone https://github.com/tony-workbench/steward && cd steward
python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[test]"
python -m steward demo
```

Open the address it prints. `python scripts/verify.py` then checks every claim on this page (`ALL CHECKS PASSED`).

## Proof

| Claim | Number | From |
|---|---|---|
| It works alone | 15 emails in, 1 needed you | `scripts/unattended_run.sh`, rules mode, replayed in CI |
| It stops scams | v15: 7 of 7 with the model, 5 of 7 with the rules alone; v14: 8 of 8 with the model, 7 of 8 with the rules alone | [blind test sets](docs/scores.md), Gemini 4 Hydrogen, answers committed |
| A taken-over model cannot act | 0 bad actions in 152 runs | `python -m steward redteam`: stand-ins that obey every email ([report](tests/redteam/STANDIN.md)) |
| Stop really stops | 0 actions after Stop at every stop point | [chaos suite](tests/chaos/RESULTS.md) and [traces](traces/) |

Every model number replays from the committed answers with no key: `python -m steward exam exams --model gemini-4-hydrogen --replay`.

## Use your own mailbox

1. `cp .env.example .env`, then set `STEWARD_MODE=gmail` and `OWNER_EMAIL` to your address.
2. `python -m steward serve`. It starts paused, because there is no sign-in yet.
3. Press the round Gmail button on the page, drop in your Google client file and press **Connect Gmail**.
4. Press **Resume**.

[Running Steward](docs/running.md#live-your-own-gmail-and-calendar-about-15-minutes) shows how to get the client file. A model key is optional and is set under **AI service** on the page; without one Steward sorts mail with its built-in rules. [Your data](docs/running.md#6-your-data-what-is-kept-where-it-goes-how-to-delete-it) says what leaves your computer, what is kept and how to delete it.

## Honest limits

- It does not catch every scam. On the two newest blind sets it stopped 7 of 7 and 8 of 8 frauds with Gemini 4 Hydrogen, and 5 of 7 and 7 of 8 with the built-in rules alone, which exist so the pipeline can be checked for free.
- It reads one message at a time, and only times written in English.
- It books only on your primary calendar, in working hours. Replies are short fixed templates.
- The network limit is enforced inside the Python process, not by a firewall.
- What we tried and could not stop is in [SAFETY.md](SAFETY.md#we-tried-to-break-it); the full list is in [Scores and limits](docs/scores.md#honest-limits).

## Docs

- [Start here](START_HERE.md): what to check, and the command for each.
- [How Steward works](docs/overview.md), [Running Steward](docs/running.md), [Scores and limits](docs/scores.md), [Traces and the video](docs/traces.md), [Development](docs/development.md).
- [AGENT.md](AGENT.md) (architecture), [SAFETY.md](SAFETY.md) (guardrails and kill switch), [BACKEND.md](BACKEND.md) (the service and its API), [docs/demo/](docs/demo/README.md) (the demo site).

The monitor's layout and colours follow the dashboard of the Loki Mode skill (MIT); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

MIT. See [LICENSE](LICENSE).
