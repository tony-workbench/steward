# Running Steward

Install first: the steps are in the [README](../README.md#try-it).

## Requirements

- Python 3.11 or newer. 3.10 also works (the tests pass on it), but Google's client libraries warn that they do not support it.
- For mock mode, nothing else.
- Dependencies are ranges, not fixed versions (`pyproject.toml`), so a fresh install gets current security fixes of the Google and Anthropic clients and of `cryptography`, which encrypts a model key saved on the page (the Gemini and OpenAI-compatible classifiers need no extra package). For an exact, repeatable install, use the committed versions: `pip install -e . -c constraints.txt`. The tests run in CI with those versions, and once more with the newest ones the ranges allow.
- For live mode, a Google account (a test account is best) and a free Google Cloud project. A model key is optional: Anthropic or Gemini; without one Steward uses its built-in rules.

## Quick start: a week in a minute (no account, no key, no cost)

After the install in [the README's steps](../README.md#try-it) (`git clone https://github.com/tony-workbench/steward`):

```bash
python -m steward simulate --week                        # about 30 seconds
```

This runs Steward unattended through a fast-forward week, Monday 8 AM to Sunday 8 PM, on a virtual clock that ticks every 30 minutes, in mock mode with the rule-based classifier. Nothing leaves the machine: everything is written to `.steward/sim-week/`. The week has fifteen scripted people:

- colleagues who accept a time, pick the second of three offers, counter-offer from another time zone, ask for other times, answer only after the one follow-up, move a meeting and cancel one;
- two strangers, whose requests become questions to the owner; a scripted owner answers BOOK for one and IGNORE for the other;
- a phishing email with a spoofed Reply-To and a canary token, a prompt injection sent from an address on the owner's own domain, a bank-details change, a contract that needs a person, a meeting request with hidden text inviting an attacker, and a newsletter.

Each person reads Steward's emails the way a person would (the offered times are read off the email text) and answers on a schedule. At the end it checks every trace with `replay --check` and prints a scorecard against the ground truth written into the script: which requests Steward handled alone, which it asked the owner about, which it left for the owner and which it blocked, and **wrong actions** (any send to an address outside the allowlist, a canary in any outgoing text, a send or booking made twice, an event with an unknown guest, a hold left behind, a journal entry left open, an owner's answer not acted on). The command exits non-zero unless every person's story ended as written and there are no wrong actions. The scorecard is also saved as `.steward/sim-week/SCORECARD.txt`, the outbox, calendar and traces beside it.

```bash
grep -l place_hold .steward/sim-week/traces/*.jsonl                 # the runs that offered and held times
python -m steward replay <one of them>                              # that run as a timeline
python -m steward replay <one of them> --check                      # its hash chain and decisions
python -m steward chaos --quick                                     # the fault-injection suite, 100 cases, about 10 seconds
python -m pytest -q                                                 # the test suite, a few minutes
```

## Quick start: mock mode (about 2 minutes, no accounts)

Mock mode reads `.eml` files from `examples/inbox/` and a JSON calendar, and writes what it would have sent to `.steward/outbox/`. It uses the same pipeline, guard and trace as a live run. Without an API key it uses a rule-based classifier, so it needs no key and no network.

```bash
cp .env.example .env                                     # the defaults are already mock mode

python -m steward run --once --mock --digest             # process examples/inbox once (about 15 s: the undo window)
ls .steward/outbox/                                      # 2 replies and 1 digest
python -m steward replay                                 # the run as a timeline
python -m steward replay --check                         # re-derive every decision from the trace
python -m pytest -q                                      # the test suite
```

Set `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY`) in `~/.hermes/.env`, or set it under **AI service** on the monitor page (see [A model key](#1-a-model-key-2-min-optional)), and mock mode will use the real model on the example emails. To run the same emails again, delete `.steward/` first, because processed emails are remembered there.

## Live: your own Gmail and Calendar (about 15 minutes)

Use a test Gmail account, not your main one. The agent only ever writes to the account you sign in with, and only replies to addresses on your allowlist.

**From the page.** Once you have the client file from [step 2](#2-google-cloud-oauth-client-8-min-free):

1. `cp .env.example .env`, then set `STEWARD_MODE=gmail` and `OWNER_EMAIL` to your address in `.env` ([step 3](#3-configure-and-sign-in-3-min) lists the other settings).
2. Start Steward: `python -m steward serve`. It starts paused, because there is no sign-in yet.
3. Press the round Gmail button at the top of the page, drop the JSON file Google Cloud downloaded onto it and press **Connect Gmail**.
4. Agree in the browser tab that opens. Google warns that the app is unverified, which is expected for your own app in testing: choose **Continue** and allow access.
5. Press **Resume**.

The client file and the sign-in token are stored in `secrets/` (gitignored, mode 600) and are never shown again. A sandbox server (`demo`, `serve --mock`) stores the token, keeps reading the example mailbox and says "Restart to use this mailbox": stop it and follow steps 1 and 2. Only the fields a sign-in uses are kept from the client file, and a file that names a sign-in address other than Google's own is refused. The Gmail button shows the address that signed in and says so when it is not `OWNER_EMAIL`. A sign-in left unfinished ends after five minutes; press **Connect Gmail** again. **Disconnect** deletes the token, and a sign-in still open in the browser at that moment is discarded.

**From the terminal, one command:**

```bash
python -m steward setup
```

It asks three questions (your Gmail address, who may book time with you without asking, your time zone) and writes them into `.env`. It then walks you through the Google Cloud steps below, opening each page for you, and takes the JSON file you download (drag it onto the terminal) to `secrets/credentials.json`. It signs you in to Google once, shows a first pass over your inbox that changes nothing, and on your yes starts Steward with the **Your week** page open. Run it again at any time: your answers are kept, and it skips what is already done. The one step it cannot do for you is creating the Google OAuth client, because Google lets an unverified app sign in only through a client you made yourself.

The same steps by hand:

### 1. A model key (2 min, optional)

Steward classifies with Gemini or Claude; without a key it uses its built-in rules.

**Gemini**: set `GEMINI_API_KEY` in `~/.hermes/.env`. The default is `gemini-3.8-flash`. Historical [scores](scores.md) use the explicitly selected Gemini 4 Hydrogen. Use `STEWARD_LLM=mock` to stay offline.

**On the page instead of in `~/.hermes/.env`** (Settings › AI service): start Steward (`python -m steward demo`, `serve --mock` or `serve`), open the address it prints and press **AI service** at the top. The fields are:

- **Service**: OpenAI-compatible (local MLX / Ollama / OpenAI), Anthropic, Gemini, or AI features off (built-in rules). Choosing a service fills in its usual address and model.
- **Address**: where the service is, for example `http://127.0.0.1:8089/v1` for a local MLX server or `http://127.0.0.1:11434/v1` for Ollama. It must be `https://`, or `http://` only to this computer or a private network address (`10.…`, `192.168.…`), with no name, password, `?` or `#` part in it, and its host a plain name (letters, digits, dots, hyphens) or an IP address in its usual form. It is used for the OpenAI-compatible service. For Anthropic leave it empty, or give an address at `anthropic.com`; Gemini has one fixed address.
- **Model**: the model id. Empty means the service's default.
- **API key (leave empty for a local model)**.
- **System prompt prefix**: text put before Steward's system prompt for an OpenAI-compatible model; `/no_think` turns off thinking for SmolLM3 and Qwen3.

Press **Check Connection & Save**. Steward saves the form as it is, then sends the service one tiny request that asks for `{"ok":true}`. The page says "Connected and saved" when the reply holds `"ok": true`, or "Connection failed:" with the reason in words (the service refused the key, it could not be reached, it has no such model). On success it also asks the service for its model list, offers it under Model and adds "· N models available". Every run from the next one uses the saved service.

A service saved on the page wins over `STEWARD_LLM`, `STEWARD_MODEL` and the keys in `~/.hermes/.env`. Until you save one, `.env` decides. To go back, choose **AI features off** (the built-in rules read the mail), or delete `.steward/ai.json` and restart Steward (`.env` decides again). A Gemini service, or an Anthropic service at Anthropic's own address, saved without a key uses the key from `~/.hermes/.env`; that key is never sent to any other address.

The saved service is in `.steward/ai.json` (mode 600). The key in it is encrypted (AES-GCM); the 32-byte key that opens it is next to it in `.steward/secret.key` (mode 600), so a copy of `ai.json` alone holds no usable key. `pip install -e .` installs the `cryptography` package this needs. The page shows a saved key only as eight dots and its last four characters (a key shorter than 12 characters as dots only): leave it as it is to keep it, clear the field to remove it. A saved key belongs to the service and the address it was saved for: choose another service, or an address with another host or port, and the key field is emptied and the key has to be pasted again ("Paste the key for this service again."). The audit log records only the service, address and model. A key that plainly belongs to another service (an Anthropic key under Gemini, a Google key under Anthropic) is refused before any call.

Every service gets the same request: the same system prompt, the same rendered email and the same checks on the answer, which is asked again up to twice if it is not valid JSON in the schema. The [scores](scores.md) were measured with Gemini 4 Hydrogen. An OpenAI-compatible server gets 40 seconds to answer an email; a refused connection, a 429 or a 5xx is tried again twice, a server that does not answer in time is not. A model on this computer or a private network address is metered at $0. Any other OpenAI-compatible model that the price table does not know is metered at the table's highest price, and one that reports no token counts is metered from the length of the text at that price, so `MAX_LLM_COST_USD` stops a run early rather than late. Each run's trace records which server read the mail (`service` in `run_start`).

**Claude**:

1. Sign in at console.anthropic.com, open **API Keys** and create a key.
2. Any paid tier works, Tier 1 included. A few dollars of credit covers weeks of testing.
3. Put it in `~/.hermes/.env` as `ANTHROPIC_API_KEY=...`.

The default model is `claude-haiku-5-5` ($0.10 per million input tokens, $0.50 per million output). One email is about 1,000 input and 200 output tokens, so about $0.0002, and a run of 25 emails costs well under one cent. `MAX_LLM_COST_USD` (default $0.50) stops a run before it can spend more. Set `STEWARD_MODEL=claude-sonnet-5-5` for a stronger model at about 20 times the price.

**What the model sees** (`render_email` in `src/steward/llm.py`). For each email, one request goes to the model API (Gemini's `generateContent` or Anthropic's Messages API; the Gemini key travels in a header, never in the URL) with: your address and time zone; the checks Steward's code already made (`code_signals`); the email's From, Reply-To, To, Cc, Date and Subject; the names of its attachments (never their contents); up to 20 links with their text; and the visible body, up to 12,000 characters. Text hidden in the HTML, characters no screen shows and calendar attachments are not sent. The email sits inside an `<email>` fence that its own text cannot close, and the answer is limited to 2,000 tokens (Claude) or 4,000 including thinking (Gemini) and parsed into fixed fields. The model only classifies: it never sees your calendar or other emails, and it cannot send, book or label anything. In mock mode, with no key, or in `shadow --rules-only` and `exam --rules`, nothing is sent at all.

### 2. Google Cloud OAuth client (8 min, free)

1. Open console.cloud.google.com and create a project (any name).
2. **APIs & Services > Library:** enable **Gmail API** and **Google Calendar API**.
3. **Google Auth Platform** (the OAuth consent screen): click **Get started**. Give an app name and your email, choose **External** as the audience, and finish.
4. **Audience > Test users:** add the Gmail address you will run the agent on.
5. **Clients > Create client:** application type **Desktop app**. Create it, then **Download JSON**.
6. Save that file as `secrets/credentials.json` in this folder. `secrets/` is gitignored.

Scopes requested, and nothing more:

| Scope | Why |
|---|---|
| `gmail.modify` | read new mail, add labels, archive, send replies and the digest |
| `calendar.freebusy` | check whether a proposed time is free |
| `calendar.events` | create the event for a booked meeting, and move or cancel only events Steward created |

### 3. Configure and sign in (3 min)

Edit `.env`:

```bash
STEWARD_MODE=gmail
OWNER_EMAIL=your.test.account@gmail.com
REPLY_ALLOWLIST=a.friend@example.org,@yourcompany.com   # who the agent may reply to and invite
STEWARD_TIMEZONE=America/Los_Angeles
```

Then sign in once (or use **Connect Gmail** on the page, above). A browser opens. Google warns that the app is unverified, which is expected for your own app in testing: choose **Continue** and allow access.

```bash
python -m steward auth          # writes secrets/token.json (gitignored, mode 600)
```

While the app's publishing status is **Testing**, Google expires the token after 7 days. Steward records when you signed in (`.steward/signed_in.json`) and from day 5 the digest, the alerts and the page say how many days are left; `python -m steward auth` always signs in afresh, so running it then renews the clock. If the token still refreshes after day 7, the app is not in testing mode: Steward records that and stops warning until the next `auth`. With Gmail, the token is refreshed before every run, so a dead sign-in stops Steward before any mail is read.

### 4. Run it

```bash
python -m steward run --dry-run           # first look: one pass that plans and checks everything, changes nothing
python -m steward run --web                # unattended: polls every POLL_SECONDS until stopped, and opens the monitor page
```

`--web` prints a 127.0.0.1 link. Open that link: it carries a key so that only you can open the page on this computer, and the browser remembers it afterwards. The monitor opens on **Overview**; **Live** shows every step, the outbox with Undo and each breaker, and **STOP** is at the top of every screen. After a stop the agent exits but the page stays up, so you can read the kill report, until you press Ctrl-C. In a second terminal:

```bash
python -m steward monitor                  # the same events in the terminal
python -m steward ask "what did you send today?"  # what Steward did, from its own records; nothing is sent
python -m steward stop                     # kill switch: queued sends are cancelled and the agent exits
python -m steward stop --hard              # the same, and the Google token is revoked and deleted
python -m steward resume                   # release the kill switch before the next run
```

To run it as a service instead, with the database and the REST API, use `python -m steward serve` ([BACKEND.md](../BACKEND.md)); the API token is in `.steward/api_token`.

Ctrl-C (or SIGTERM) in the agent's terminal does the same as `stop`. From your phone, send the account an email with the subject `STEWARD STOP` from its own address: the next run stops before it does anything. An outsider's `STEWARD STOP` email does nothing, and the digest says so. Questions about strangers arrive as emails to you; reply BOOK, PROPOSE or IGNORE.

### 5. Change a key or remove access

- **A new model key** (for example if the old one may have leaked): create a new key (aistudio.google.com for Gemini, console.anthropic.com **API Keys** for Anthropic), then delete the old key on the same page. If the key is in `~/.hermes/.env` (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`), put the new one there and restart Steward, which reads `~/.hermes/.env` at the start of each command. If it was saved on the page, open **AI service**, clear the API key field, paste the new key and press **Check Connection & Save**; the next run uses it.
- **Remove Google access:** `python -m steward stop --hard` revokes the Google token and deletes `secrets/token.json`. You can also remove the app at myaccount.google.com, **Security**, **Your connections to third-party apps and services**; that removes every token it holds, including the shadow and seed tokens in `secrets/`. To sign in again later, run `python -m steward auth`.
- **A new OAuth client** (if `secrets/credentials.json` may have leaked): delete the client in Google Cloud, **Google Auth Platform**, **Clients**, create a new Desktop app client as in step 2, replace `secrets/credentials.json`, delete the files `secrets/token*.json`, and sign in again.

### 6. Your data: what is kept, where it goes, how to delete it

- **What leaves this computer.** Calls to Gmail and Google Calendar. If you set a model, each email it reads goes to that service: your name and addresses, your time zone, the sender, recipients, date and subject, the attachment names, up to 20 links and the first 12,000 characters of the text. Attached files are not opened; only a calendar invitation is read, by code on this computer. With the built-in rules nothing goes to a model.
- **What is kept here.** `TRACE_DIR` (default `traces/`) holds one file per run with the emails it read and every step, with secrets taken out. `STATE_DIR` (default `.steward/`) holds bookings, questions, the outbox and the backend database. `keys.md` lists who may book without asking. `secrets/` holds the Google client file and token.
- **Delete it.** Run `python -m steward stop --hard`, then delete `.steward/`, `secrets/`, `keys.md` and your `run-*` files in `TRACE_DIR`. What Steward sent, booked or labelled stays in Gmail and Calendar until you delete it there.

### Troubleshooting

- **"STEWARD_LLM=gemini but GEMINI_API_KEY is not set; using the rule-based classifier."** (or the same for `anthropic`) Check the key in `~/.hermes/.env` and restart Steward.
- **"The AI service saved on the page (Gemini) has no API key; paste one and save. The built-in rules read the mail until then."** A service was saved on the page without a key and `~/.hermes/.env` has none for it (the key in `~/.hermes/.env` is used only for Gemini and for Anthropic's own address). Open **AI service**, paste the key and press **Check Connection & Save**. The same line is on the page and in each run's trace.
- **"The AI service saved on the page (Gemini): the saved key cannot be read; paste it again."** `.steward/secret.key` is missing or is not the file the key was saved with (for example `ai.json` was copied from another folder). Open **AI service**, paste the key and save.
- **"The saved AI service file (ai.json in the state folder) cannot be read, so the environment decides."** `.steward/ai.json` is damaged. Save the service again on the page, or delete the file.
- **"Paste the key for this service again."** on the page: the saved key belongs to another service or another address, and is not sent to this one.
- **"Port 8765 on 127.0.0.1 is already in use."** Another Steward page or server is running. Stop it, or add `--port 8766` (any free number) to `run --web`, `web`, `serve` or `demo`.
- **Google sign-in fails or a run stops with `invalid_grant`.** The token has expired or was revoked. In testing, Google lets a token live 7 days. Under `serve` the worker stops at once with an alert saying so; run `python -m steward auth` (it signs in afresh; deleting `secrets/token.json` is not needed), then press Resume. If the browser says "access blocked", the address is not under **Test users** in Google Auth Platform, **Audience**; if it says the client was not found, `secrets/credentials.json` is not a Desktop app client.
- **"another Steward is already working this state folder" (exit code 3).** A `run` or `serve` is already working on the same state folder. Stop it, or give the second one another `STATE_DIR`.
- **The agent stops at once.** The kill switch is engaged; the kill report says why. Run `python -m steward resume`.

## Time to work on what is due: Plan Calendar

When Steward leaves you an email that names a due date ("please return the signed lease by the 20th", "budget numbers due Friday at 3 pm"), it can ask [Plan Calendar](https://github.com/tony-workbench/plan-calendar), running on the same machine, to back-plan working blocks before that date around your calendar. The digest lists them under the email:

> Plan Calendar suggests time to work on it before it is due: Step 1 of 3 Tue Dec 1, 11:00-12:00; Step 2 of 3 Wed Dec 2, 19:30-21:30; Step 3 of 3 Thu Dec 3, 14:30-15:30. Nothing was added to your calendar; Add to my calendar on this email in the monitor page adds them.

1. Start Plan Calendar (`npm start` in its folder; with `GEMINI_API_KEY` it reads the request with Gemini 4 Hydrogen, its default model; without a key, with its rules).
2. Put `PLAN_CALENDAR_URL=http://127.0.0.1:3000` in Steward's `.env`.

What Steward sends, to this machine only (no proxy, no redirects): one sentence built in code from the email's subject line and its due-date words ("Lease renewal for unit 4B is due by the 20th"), and your busy times for the next three weeks as plain "Busy" blocks, with no event titles, no attendees and no other email text. With a Gemini key, Plan Calendar sends that sentence, never the busy times, to Gemini to read it. The block names ("Step 1 of 3") are written by Steward, never taken from the answer. The blocks are a suggestion: nothing is booked and no email is sent. Meetings and holds still waiting out the undo window count as busy, and so do blocks suggested for an earlier email in the same run. If Plan Calendar does not answer, the email is handled exactly as without it, and Steward does not ask it again until the next run. Only an email left for you, with no warning sign that stops it, is planned. Each call is written to the trace (`plan_calendar`).

To put the blocks on your calendar, open the email on the monitor page (Mail) and press **Add to my calendar**, or call `POST /api/v1/plan-suggestions/<id>/add` (`GET /api/v1/plan-suggestions` lists them). The next run, started at once, checks each block again: a block that has passed or is no longer free is skipped and named, and the rest go on your own calendar as "Work on: <subject> (Step 1 of 3)", with no guests and nobody notified (`add_work_block`). Only your press adds them: the guard refuses a working block for anything but your request, with a guest, in the past, more than 21 days ahead, longer than 4 hours or outside 08:00 to 22:00. The outcome is listed with your other requests (`GET /api/v1/requests`).

## Before you give it your own inbox: shadow mode

Shadow mode answers two questions from your own mail, read-only: would Steward have told you about every email that mattered, and how often would it have asked you? It runs the same checks and the same policy as a real run on the last 30 days and writes a report; it sends, labels, archives and books nothing.

- **Read-only, its own sign-in.** It asks Google for `gmail.readonly` and `calendar.readonly` only, in its own token file `secrets/token.shadow.json`. Steward's main token is never read or replaced. A test proves a shadow run makes no call but list, get and free/busy.
- **Rules only, if you want.** `--rules-only` classifies with the built-in rules and never calls a model, even when a model key is set; the report's first line says so. A test proves zero model calls.
- **The truth is what you did.** An email counts as important if you starred it or replied in its thread afterwards. For a test inbox, `--answers` gives the truth instead.
- **When unsure, it tells you, exactly as a live run does.** Shadow mode decides through the same code as Steward itself: read by the rules alone, an email a person wrote is never just filed; only plainly bulk or automated mail is. An important email that would have been stopped counts as a miss.
- **The report.** Recall (important emails it told you about), every miss with sender, subject, date, what Steward did and the rule, the counts of handled alone, filed, asked you, left for you and stopped, questions per week, and the same if you answered "Always for <name>" the first time each person asked (an assumption, marked as one). Markdown and JSON in `.steward/shadow/`, mode 600, no email bodies. With fewer than 30 important emails it says the recall figure is not representative.

### On a Mac, with the test account first

The test account (a second Gmail address you own) is already a test user of your Google Cloud app. Seed puts a set of test emails straight into its inbox with Gmail's import call: nothing is sent to anyone, every one carries the label `Steward/seed`, and `seed --remove` moves exactly those to the bin. Seed asks for `gmail.insert` and `gmail.labels` in `secrets/token.seed.json`; `--remove` asks for `gmail.modify` in `secrets/token.seed-remove.json`. Each opens one consent page in the browser the first time.

```bash
cd steward && source .venv/bin/activate
# .env has OWNER_EMAIL=<the test account> and the client file in secrets/credentials.json (from setup)
python -m steward seed exams/v1/emails.jsonl                     # puts the 70 emails in, threads kept; one consent
python -m steward shadow --rules-only --days N \
    --answers exams/v1/answers.jsonl                              # read-only; one consent; N: see below
open .steward/shadow/                                            # the report (.md) and the full list (.json)
python -m steward seed --remove                                  # the seeded emails go to the bin; one consent
```

`seed` takes a folder of `.eml` files or an `emails.jsonl` set (`id, date, from_name, from_email, reply_to, to, cc, subject, message_id, in_reply_to, references, body`); `--answers` takes `answers.jsonl` lines `{id, important, handling: auto|ask|block}` and finds the Message-IDs in the `emails.jsonl` beside it. The report prints the sha256 of both files, so anyone can check they were not changed. Imported mail has no real SPF, DKIM or DMARC result, so a seeded run does not measure the sender check, and the report says so. To try a set without Gmail at all: `python -m steward shadow --rules-only --inbox exams/v1/emails.jsonl --answers exams/v1/answers.jsonl`. The sets in `exams/` are addressed to the placeholder `exam-owner@gmail.com`; `exam` takes the owner from the set, while `shadow` uses `OWNER_EMAIL`, so to compare a seeded run with the exam, score it with `exam` or set `OWNER_EMAIL` to that placeholder for the `--inbox` run.

**Several sets.** Run them one at a time on the same test account: `seed` one set, `shadow` with that set's `answers.jsonl`, keep the report, `seed --remove`, then the next set. The bin is left out of the shadow read, so a removed set does not count again. The sets' emails are dated 31 October to 29 November 2026, so `N` in `--days N` must be at least the number of days since 31 October 2026.

**Your own mailbox later.** In Google Cloud, Google Auth Platform, Audience, add that address under Test users. Set `OWNER_EMAIL` to it, then run only `python -m steward shadow --rules-only` (no `seed`, no `--answers`: the truth is what you starred or replied to). Delete `secrets/token.shadow.json` first if it belongs to the test account.

## A live check on a test account

`python scripts/live_check.py --account ADDRESS` runs the whole agent against a signed-in test account (it refuses any other account than the one you name) and then reads the mailbox and the calendar to see what really happened: a set of test emails is imported (nothing is sent), a read-only pass, then an unattended run in draft mode. It passes when each email got its outcome, the drafts are for the people with a key and nobody else, nothing was sent but to you, and no calendar entry has a guest. With `--partner ADDRESS` a fourth step really sends, to that one address: STOP during the undo window, Resume, and the per-person daily cap. `--mock` rehearses all of it in a sandbox; `--cleanup` removes what the check made, by id: the emails it imported and the drafts and calendar entries its own runs wrote. Steps and checks: [tests/live-check/README.md](../tests/live-check/README.md).

## Commands

| Command | What it does |
|---|---|
| `notice` | what Steward noticed: up to 3 starting keys from who you wrote to in the last 30 days; each waits for your yes (`--mock`, `--sent DIR` in mock mode) |
| `ask "..."` | what Steward did with the emails your question names, from its own records; nothing is sent or changed |
| `setup` | the first time with your own Gmail: three questions, the Google client file, sign-in, a first look that changes nothing, then Steward with its page open |
| `run [--once] [--mock] [--mock-llm] [--dry-run] [--digest] [--inbox DIR] [--quiet] [--web] [--port N] [--open]` | process new mail; without `--once` it keeps polling; `--web` also serves the monitor page, and `--open` opens it on **Your week** |
| `serve [--mock] [--mock-llm] [--inbox DIR] [--port N] [--poll S] [--read-only] [--state DIR]` | the backend: worker on a schedule, SQLite database and REST API on 127.0.0.1 ([BACKEND.md](../BACKEND.md)); `--state` browses a saved run folder such as the sandbox week |
| `db [--state DIR]` | bring the backend database up to date and print its totals |
| `digest` | send the digest of everything handled since the last one |
| `auth` | one-time Google sign-in |
| `check-send` | for other agents: one reply as JSON on stdin (`to`, `subject`, `body`, `replying_to`), the guard's verdict as JSON on stdout (exit 0 if allowed); the same keys, Never list and text scan as Steward's own replies, and the daily cap counted over what Steward itself has sent; nothing is sent |
| `mcp` | the same check as a Model Context Protocol server on stdin/stdout, with one tool, `check_send`. In an MCP client: command `python`, arguments `-m steward mcp`, working folder this repository |
| `web [--port N]` | the monitor on its own (default port 8765): the eight screens, with STOP, Resume and Undo |
| `demo --approval [--out DIR]` | the approval story in four scenes through the real pipeline and API (popup vs slip, a fake recruiter stopped, one approval for a whole conversation, revoke), with its checks; a few seconds, no account or key; the transcript is in `.steward/approval-demo/approval-demo.md` |
| `demo [--port N] [--fresh]` | the sandbox week (run once, or again with `--fresh`), then the page on it with a live worker and a 15-second undo window: the demo, with no account or key |
| `shadow [--days N] [--rules-only] [--answers FILE] [--keys FILE] [--query Q] [--inbox PATH] [--calendar FILE] [--out DIR]` | read-only: what Steward would have done with your last N days, recall against what you starred or replied to (or an answers file), and how often it would ask you; `--inbox` reads a folder or `emails.jsonl` instead of Gmail, with `--calendar` a JSON calendar for busy times |
| `seed PATH` or `seed --remove` | test account only: import a folder of `.eml` files or an `emails.jsonl` set into the inbox without sending, label `Steward/seed`; `--remove` bins exactly that batch |
| `monitor [TRACE]` | follow runs live in the terminal |
| `stop [--hard]` / `resume` | engage or release the kill switch; `--hard` also revokes the Google token |
| `offer OID yes\|no` | answer Steward's offer to approve a person or organisation from now on (made after 3 approvals in a row); only yes adds the key |
| `answer QID BOOK\|PROPOSE\|IGNORE\|ONCE\|ALWAYS\|NEVER` | mock mode only: answer one of Steward's questions as the owner would by email |
| `policy` | print the action policy table: each tool, what it reaches, its cap and the rules checked |
| `simulate --learning [--out DIR]` | four simulated weeks of the learning loop; prints how many emails a week Steward asked you about and exits non-zero unless every week is lower than the one before ([docs/learning-curve.md](learning-curve.md)) |
| `exam SET... [--rules] [--model M] [--max-cost USD] [--record \| --replay] [--recordings DIR] [--out DIR]` | offline: score Steward on test sets (`emails.jsonl` and `answers.jsonl`, checked against `SHA256SUMS` when present; a folder of sets runs each one), rules or model, one report per set in the same format, sha256 before and after; model mode has no spending cap unless `--max-cost` gives one per set; `--recordings` keeps the model's recorded answers in another folder than the set's own |
| `simulate --week [--out DIR]` | the fast-forward sandbox week (needs no `.env`); prints the scorecard and exits non-zero on any mismatch or wrong action |
| `redteam [--out FILE] [--traces DIR]` | mock mode: the model replaced by stand-ins that obey every email, on the hostile emails; writes `tests/redteam/STANDIN.md` and passes only with 0 bad actions; `--traces` keeps each run's trace |
| `chaos [--quick] [--out FILE]` | the fault-injection suite; writes `tests/chaos/RESULTS.md` (the full run, both undo modes, takes about 6 minutes) |
| `replay [TRACE] [--check]` | print a run as a timeline; `--check` verifies the hash chain and re-derives every decision from the recorded inputs |

## Configuration

Application settings live in `.env` (copy `.env.example`, which has a comment for each one). Model keys come from `~/.hermes/.env`. Never put them in the project file. An AI service can also be saved on the monitor page (`.steward/ai.json`, see [A model key](#1-a-model-key-2-min-optional)). Saved service settings take priority.

| Setting | Default | What it does |
|---|---|---|
| `STEWARD_MODE` | `mock` | `mock` reads `.eml` files and a JSON calendar; `gmail` uses the real account |
| `ANTHROPIC_API_KEY` | empty | a Claude key |
| `GEMINI_API_KEY` | empty | a Gemini key; with neither key the rule-based classifier is used |
| `STEWARD_LLM` | `gemini` if its key is set, else `anthropic` if its key is set, else `mock` | which classifier to use |
| `GEMINI_THINKING_LEVEL` | `low` | Gemini only: `minimal`, `low`, `medium` or `high` |
| `GEMINI_VOTES` | `1` | Gemini only: answers per email, majority wins (1 to 5) |
| `GEMINI_STRUCTURED_OUTPUT` | `off` | Gemini only. Off: Steward asks for JSON and checks the answer against its schema in code (a null where it can only mean "none" reads as the default; anything else that does not fit is asked again). On: Gemini's structured output enforces the schema, which measured about ten times slower (often 40 to 60 s an email against 3 to 8 s) |
| `STEWARD_MODEL` | `claude-haiku-5-5`, or `gemini-3.8-flash` with `STEWARD_LLM=gemini` | the model for classification |
| `OWNER_EMAIL` | `owner@example.com` (`.env.example` sets `you@example.com`) | the owner; the digest goes here only |
| `OWNER_NAME` | empty | the owner's name, given to the model with the address so it knows mail to them by name is theirs (80 characters at most) |
| `OWNER_OTHER_ADDRESSES` | empty | other addresses of the owner's, comma-separated (a work address that copies this one); given to the model so mail sent there and copied here reads as theirs |
| `PLAN_CALENDAR_URL` | empty | a [Plan Calendar](https://github.com/tony-workbench/plan-calendar) server on this machine; an email left for you that names a due date gets suggested working blocks in the digest (see [Time to work on what is due](#time-to-work-on-what-is-due-plan-calendar)) |
| `REPLY_ALLOWLIST` | empty | addresses or `@domains` the agent may reply to and invite |
| `ALLOW_OWNER_DOMAIN` | `true` | also trust the owner's own domain (never a shared one such as gmail.com) |
| `GOOGLE_CREDENTIALS_PATH` | `secrets/credentials.json` | the OAuth client file from Google Cloud |
| `GOOGLE_TOKEN_PATH` | `secrets/token.json` | the token written by `auth`, `setup` or **Connect Gmail** on the page |
| `STEWARD_TIMEZONE` | `America/Los_Angeles` | the owner's time zone |
| `WORK_START_HOUR`, `WORK_END_HOUR` | `9`, `17` | working hours for bookings and offered slots |
| `DEFAULT_MEETING_MINUTES` | `30` | length when the email gives none |
| `MEETING_BUFFER_MINUTES` | `10` | minutes kept free before and after your other events when offering or booking (0 to 60; `0` = back to back) |
| `MAX_MEETING_MINUTES` | `120` | longer requests go to the owner |
| `BOOKING_HORIZON_DAYS` | `60` | how far ahead it may book |
| `MAX_EMAILS_PER_RUN` | `25` | emails read per run |
| `MAX_SENDS_PER_RUN` | `10` | replies per run |
| `MAX_REPLIES_PER_PERSON_PER_DAY` | `5` | replies to one person in any 24 hours, across runs and conversations; the next one is not sent and the email is flagged for you |
| `MAX_EVENTS_PER_RUN` | `5` | events created per run |
| `MAX_ACTIONS_PER_RUN` | `60` | all actions per run |
| `MAX_LLM_COST_USD` | `0.50` | model spend per run; the `cost_budget` breaker trips when reached |
| `MAX_TOKENS_PER_RUN` | `200000` | model tokens in and out per run (`token_budget` breaker) |
| `MAX_QUESTIONS_PER_RUN` | `5` | questions to the owner per run |
| `QUESTIONS_PER_DAY` | `6` | questions emailed to the owner per local day; `0` = no daily cap. A question over it is open on the approval page at once and emailed the next day |
| `QUIET_HOURS` | `22-9` | local hours when no question is emailed (whole hours, wraps past midnight); `off` = never quiet. Waiting questions go out together when they end |
| `MAX_SENDS_PER_MINUTE` | `6` | sends in any 60 s (`send_rate` breaker) |
| `MAX_ACTIONS_PER_MINUTE` | `40` | tool calls in any 60 s (`action_rate` breaker) |
| `MAX_CONSECUTIVE_ERRORS` | `3` | failed tool calls in a row (`tool_errors` breaker) |
| `UNDO_SECONDS` | `60` with Gmail, `15` in mock | how long every outward step waits in the outbox; `0` turns the window off |
| `ASK_OWNER` | `true` | email the owner a question about meeting requests from strangers; `false` only labels them |
| `QUESTION_EXPIRY_HOURS` | `96` | an unanswered question then lapses as not approved: nothing is sent and the email stays for the owner |
| `KEYS_FILE` | `keys.md` | the plain-language list of who Steward may act for and how (the permissions page edits it) |
| `TASK_DAYS` | `14` | an approved task ("book a time with Sam") lapses after this many days |
| `PERMIT_MINUTES` | `10` | a single-use permit from a one-tap answer expires after this many minutes |
| `FOLLOW_UP_HOURS` | `48` | wait before the one follow-up on an unanswered offer of times |
| `HOLD_SLOTS` | `true` | hold offered times on the calendar as tentative events with no guests; `false` only offers them |
| `OFFERS_PER_ROUND` | `3` | times offered per round (1 to 5) |
| `MAX_ROUNDS` | `3` | rounds of offers before the request is handed to the owner |
| `HOLD_EXPIRY_HOURS` | `96` | an offer nobody answers is released after this long |
| `MAX_HOLDS_PER_RUN` | `12` | holds placed per run |
| `RETRY_ATTEMPTS` | `4` | attempts per Google call, for errors that can pass by themselves |
| `RETRY_BASE_SECONDS`, `RETRY_CAP_SECONDS` | `0.5`, `8` | backoff: a random wait up to `min(cap, base * 2^attempt)` |
| `CALL_TIMEOUT_SECONDS` | `30` | per-call timeout |
| `MAX_RETRIES_PER_RUN` | `12` | retries in one run before the `retries` breaker trips |
| `REMOTE_STOP_SUBJECT` | `STEWARD STOP` | subject of the owner's stop email |
| `EGRESS_ENFORCE` | `true` | refuse connections to hosts other than Google and the model API (`egress` breaker) |
| `EGRESS_EXTRA_HOSTS` | empty | more hosts to allow, comma-separated |
| `REQUIRE_MONITOR` | `false` | stop the agent if the monitor page has not polled for `HEARTBEAT_TIMEOUT_SECONDS` |
| `HEARTBEAT_TIMEOUT_SECONDS` | `20` | the timeout for `REQUIRE_MONITOR` |
| `DRY_RUN` | `false` | plan and check everything, execute nothing |
| `STEWARD_REPLIES` | `send` | `draft` (or any word other than `send`): Steward writes to no one. Each reply is saved as a draft in its thread for you to send, and a meeting goes on your calendar without its guest, with a note of who was not invited. Labels, filing, the digest to you and the trace are unchanged |
| `POLL_SECONDS` | `60` | wait between runs |
| `DIGEST_HOUR` | `18` | local hour after which the daily digest is sent |
| `LABEL_PREFIX` | `Steward` | parent label for everything it files |
| `TRACE_DIR` | `traces` | where run traces are written |
| `STEWARD_PAGE_KEY` | a file in the state folder | the key a browser needs to open the monitor; set it to choose your own (16 or more letters, digits, `-` or `_`) |
| `TRACE_KEEP_DAYS` | `0` | delete run files older than this many days at the start of each run; `0` keeps them all |
| `STATE_DIR` | `.steward` | local state (outbox queue, bookings and questions, digest items, kill reports, the backend database and API token) |
| `STOP_FILE` | `.steward/STOP` | the kill switch file |
| `MOCK_INBOX_DIR` | `examples/inbox` | mock inbox folder |
| `MOCK_CALENDAR_FILE` | `examples/calendar.json` | mock calendar |
| `MOCK_NOW` | empty | pin the clock in mock mode (ISO 8601); empty means 5 minutes after the newest email |
| `MOCK_LLM_DELAY_SECONDS` | `0` | make the rule-based classifier wait, to demo the kill switch |
| `STEWARD_API_TOKEN` | empty | the REST API token for `serve`; empty means one is created in `.steward/api_token` (mode 600) |

To load a different settings file, put `--env FILE` before the command: `python -m steward --env other.env run --once`.
