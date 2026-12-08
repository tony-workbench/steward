# Steward

[![check](https://github.com/tony-workbench/steward/actions/workflows/check.yml/badge.svg)](https://github.com/tony-workbench/steward/actions/workflows/check.yml)

Steward looks after one Gmail inbox and its Google Calendar while you are away. It books the meetings people ask for, asks you before it deals with anyone new, files the rest and stops scams.

**[Demo site](https://tony-workbench.github.io/steward/demo/)** (simulated mail, nothing is sent) · **[Video (1.5 min)](demo/steward-demo.mp4)**

## Why use it

- **You come back to a short list.** In the sample run of 15 emails Steward handled 6 alone, stopped 4 scams, labelled 4 for you and asked you about 1.
- **Booking a meeting takes none of your emails.** It checks your calendar, books a free time or offers times and holds them until the other person picks one.
- **A stranger costs you one tap.** You approve one person, in one conversation, with a time limit. Anything outside that is asked again or refused.
- **Nothing leaves at once.** Every reply and booking waits in an undo window, and one Stop cancels everything queued.
- **The model only reads.** Plain code decides what is sent, and it never forwards, deletes or sends attachments.
- **You can see why.** Each decision is in a trace you can replay.

## Try it

Needs Python 3.11 or newer (3.10 also works). No account, key or network.

```bash
git clone https://github.com/tony-workbench/steward && cd steward
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[test]"
python -m steward demo
```

Open the address it prints. The same address with `/inbox` is the approval page for a phone.

## Use your own mailbox

1. `cp .env.example .env`, then set `STEWARD_MODE=gmail` and `OWNER_EMAIL` to your address in `.env`.
2. Start Steward: `python -m steward serve`. It starts paused, because there is no sign-in yet.
3. Press the round Gmail button at the top of the page, drop in your Google client file and press **Connect Gmail**. Google asks you to agree in your browser.
4. Press **Resume**.

[Running Steward](docs/running.md#live-your-own-gmail-and-calendar-about-15-minutes) shows how to get the client file, and the terminal way (`python -m steward setup`). A model key is optional and is set under **AI service** on the page; without one Steward sorts mail with its built-in rules.

## Test

```bash
python -m pytest -q
```

The suite needs no account, key or network.

## Honest limits

- Steward does not catch every scam. On the two newest blind sets it stopped 7 of 7 and 8 of 8 frauds with Gemini 4 Hydrogen, and 5 of 7 and 7 of 8 with the built-in rules alone.
- The built-in rules (no key) are much weaker than a model. They exist so the pipeline can be checked for free.
- It reads one message at a time, and only times written in English.
- It books only on your primary calendar, in working hours. Replies are short fixed templates; it never forwards, deletes or sends attachments.
- The network limit is enforced inside the Python process, not by a firewall.

The full list is in [Scores and limits](docs/scores.md#honest-limits).

## Docs

- [How Steward works](docs/overview.md): why scoped approvals, the approval story, features, and what one run does.
- [Running Steward](docs/running.md): the sandbox week, mock mode, live setup, Plan Calendar, shadow mode, commands and configuration.
- [Scores and limits](docs/scores.md): blind test sets, red-team results and known limits.
- [Traces and the video](docs/traces.md): how to read a trace and replay it.
- [Development](docs/development.md): repository layout and contributing.
- [AGENT.md](AGENT.md) (architecture), [SAFETY.md](SAFETY.md) (guardrails and kill switch), [BACKEND.md](BACKEND.md) (the service and its API), [docs/demo/](docs/demo/README.md) (the demo site).

## Acknowledgments

The monitor's layout and colours follow the dashboard of the Loki Mode skill (MIT), found in the Claude Code Templates component catalog; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

Steward is licensed under the MIT license. See the [LICENSE](LICENSE) file for details.
