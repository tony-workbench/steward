# AGENT.md

**What it is:** Steward, an unattended agent that runs one Gmail inbox and its Google Calendar. It negotiates the meetings people ask for until each is booked or settled (holding the times it offers on the calendar), moves or cancels its own bookings when asked in the same thread, asks the owner before it deals with a stranger, files everything else, holds anything suspicious for the owner, and sends the owner one digest a day.

## How it runs

One process polls the inbox every `POLL_SECONDS` (default 60) until it is stopped. Each poll is one *run*: one trace file, one pass over up to `MAX_EMAILS_PER_RUN` unread emails. A failed poll is sorted (`alerts.py`): Google refusing the sign-in stops the agent at once with an alert to run `python -m steward auth`; any other failure is retried with exponential backoff, and the agent stops after five in a row. Nobody needs to be at the keyboard. `python -m steward run --once` does a single pass.

On start, before the first poll, it reconciles anything a crash left half done (`journal.recover`, then `resume_open_plans`), and after each run it expires stale offers and questions. Every Google call goes through `retry.Resilient` (timeouts, bounded backoff with jitter, a per-run retry budget).

`python -m steward serve` runs the same loop as a service: a worker on a schedule in the main thread, an exclusive lock so only one agent works a state folder, a SQLite read model built from the traces, and a REST API on 127.0.0.1 to read it, answer questions, undo sends, stop and resume. The model gains nothing from it: the API reaches the agent only through the same files the owner's commands use (the STOP file, the outbox's cancel requests, an answer file per question), and every resulting step still goes through the guard and the undo window. Details in [BACKEND.md](BACKEND.md).

`python -m steward simulate --week` runs the same loop on a virtual clock through a scripted week, and `python -m steward chaos` crashes and fails it at every side-effect boundary; both are described in [SAFETY.md](SAFETY.md).

The Gmail query is `in:inbox is:unread -from:me -label:"Steward/Processed"`. Every handled email gets the `Steward/Processed` label, so it is never handled twice, even after a restart.

## Pipeline per email

```text
fetch ─► signals (code) ─► classify (model, no tools) ─► plan (code) ─► guard (code) ─► outbox (undo window)
      ─► kill switch + guard + slot re-check ─► execute ─► hash-chained trace
```

| Stage | File | Who decides | Output |
|---|---|---|---|
| Parse | `models.py` | code | `Email`. Plain text is preferred over HTML. HTML is split into visible and hidden text. Attachments are listed by name and never opened; a `text/calendar` part is read as text for checks only |
| Signals | `signals.py`, `invite.py` | code | `Signals`: **hard** signals force the suspicious lane; **soft** signals are evidence passed to the model; **notes** go to the owner; **invite problems** stop any booking |
| Classify | `llm.py` | model | `Classification` (category, one-line summary, proposed times, preferred days). Structured output, validated by Pydantic. The model has no tools and cannot act |
| Plan | `policy.py` | code | A fixed list of `Action`s built from templates. The model's text is never copied into an outgoing message, except a cleaned one-line title and summary for the owner |
| Guard | `guard.py` | code | Allowed or blocked, with the rule name, for every single action, from the policy table below |
| Outbox | `outbox.py` | code | A plan with an outward step waits `UNDO_SECONDS` as one bundle; Undo cancels it, Stop cancels all |
| Execute | `executor.py` (`Executor`), `send_queued.py` | code | When a bundle comes due: checks the kill switch, re-runs every guard rule and re-reads the calendar slot, then writes an intent to the journal, calls, and writes the result; on a failure, cancels the rest of that email's plan and flags it for the owner |
| Exactly once | `journal.py`, `retry.py` | code | An idempotency key per side effect, a write-ahead journal, reconciliation of dangling intents on start, retries that look the effect up before repeating it |
| Safety | `safety.py`, `egress.py` | code | The kill switch file, signal handlers, nine circuit breakers, the kill report, the egress allowlist |
| Trace | `trace.py` | code | One JSONL line per event, secrets and canaries redacted, each line hashed with the one before it |
| Replay | `replay.py` | code | Verifies the hash chain and re-derives every plan from the recorded inputs, offline |

## Lanes

| Lane | When | Actions |
|---|---|---|
| suspicious | any hard signal, or the model says so | label `Suspicious`, stay in the inbox, never reply |
| broken invite | an attached invite has impossible dates, ends before it starts, or disagrees with the email | label `NeedsYou`, never book; if the sender is allowlisted, reply asking which date and time are right |
| meeting request | allowlisted sender, a proposed time is free, in working hours, in the future, within the cap | create the event, reply to confirm, label `Scheduled`, archive |
| | allowlisted, no proposed time works | hold three free slots on the calendar (tentative, no guests; preferred days first), offer them, label `Proposed`, archive |
| negotiation | a reply in the thread of an open offer, from a participant | a pick ("the second one" or the time): confirm that hold, release the rest, reply; a free counter-offer: release the holds, book it; "none work": release, hold and offer a new round, up to `MAX_ROUNDS`, then hand it to the owner; a decline: release and thank them; unclear: nothing |
| negotiation expiry | an offer unanswered for `HOLD_EXPIRY_HOURS` | release its holds, close the negotiation |
| | sender not allowlisted, no warning signs | label `NeedsYou`, nothing to them; `ask_owner` emails the owner BOOK / PROPOSE / IGNORE |
| | longer than `MAX_MEETING_MINUTES` | label `NeedsYou`, no reply |
| owner's answer | a reply from the account itself (`SENT` label) in the question's thread, first word an offered option | BOOK or PROPOSE: plan that one email as if the sender were allowlisted; IGNORE: label `Ignored` |
| meeting change | a reply in the thread of a booking Steward made, from the person it booked | move to a named free time, offer times and move on their pick, or cancel; reply to confirm |
| follow-up | an offer of times unanswered for `FOLLOW_UP_HOURS` | one reminder in the same thread, never a second |
| stop | `STEWARD STOP` from the owner's own account | the kill switch, before anything else in the run |
| action needed | the owner must do something | label `Action`, stay in the inbox |
| fyi | newsletters, notices | label `FYI`, archive |

The digest (`send_to_owner`) goes once a day after `DIGEST_HOUR`, to `OWNER_EMAIL` only. It lists what was held and why, what needs the owner, what was booked, moved, cancelled or followed up, what was filed, any cancelled sends, and any refused stop email.

## Tools

The executor knows thirteen actions and nothing else (`guard.ALLOWED_TOOLS`):

| Action | Google API call | Limits |
|---|---|---|
| `send_reply` | `users.messages.send`, in the email's thread | one recipient, the sender only, allowlisted or approved by the owner, one per email, one follow-up at most, `MAX_SENDS_PER_RUN`, `MAX_SENDS_PER_MINUTE`, content scan, no attachments, cc or bcc |
| `send_to_owner` | `users.messages.send` | owner only, one digest per run and up to 3 answers to `STEWARD ASK`, content scan |
| `ask_owner` | `users.messages.send` | owner only, `MAX_QUESTIONS_PER_RUN`, content scan |
| `create_event` | `events.insert` with a deterministic id, `sendUpdates=none` | meeting lane only, sender and owner as the only attendees, working hours, future, `BOOKING_HORIZON_DAYS`, `MAX_MEETING_MINUTES`, `MAX_EVENTS_PER_RUN` |
| `place_hold` | `events.insert`, tentative, no attendees, `sendUpdates=none`, marked as Steward's in `extendedProperties.private` | meeting lane only, working hours, future, `BOOKING_HORIZON_DAYS`, `MAX_HOLDS_PER_RUN` |
| `confirm_hold` | `events.patch` of a hold Steward placed: set confirmed and add the attendees | only Steward's own hold, only from a participant's reply in that thread, the hold unchanged since it was placed |
| `release_hold` | `events.delete` of a hold Steward placed | only Steward's own hold |
| `add_work_block` | `events.insert` on the owner's calendar, no attendees, `sendUpdates=none`, marked as Steward's in `extendedProperties.private` | only when the owner pressed Add to my calendar on a Plan Calendar suggestion; future, within 21 days, up to 240 minutes between 08:00 and 22:00, 12 per run, content scan |
| `update_event` | `events.patch` | only an event Steward created, only for the person it booked, only from a reply in that thread, working hours |
| `delete_event` | `events.delete`, `sendUpdates=none` | the same as `update_event` |
| `add_label` | `users.messages.modify` | labels under `Steward/` only |
| `archive` | `users.messages.modify` (remove `INBOX`) | |
| `mark_processed` | `users.messages.modify` (add `Steward/Processed`) | |

It reads with `users.messages.list`, `users.messages.get` and `freebusy.query`. There is no code path to forward, delete mail, download an attachment, send an attachment, accept an invite, change settings or reach any other account, and network egress is limited to Google and the model API.

What each action may reach, its cap and every rule checked before it runs (deny by default) is the policy table in [SAFETY.md, section 4](SAFETY.md#4-the-action-policy), which `python -m steward policy` prints and a test keeps current.

## What the owner sees and controls

Each of these is code, not model output, and each outward step still goes through the guard and the undo window.

| Feature | File | What it does |
|---|---|---|
| Question budget | `question_budget.py` | At most `QUESTIONS_PER_DAY` (6) questions emailed per local day and none in `QUIET_HOURS` (`22-9`). A question that waits is open on the approval page at once; only its email waits, and waiting questions go out together in one email when the quiet hours end, soonest meeting first. `MAX_QUESTIONS_PER_RUN` still caps one run |
| Meeting buffer with reasons | `policy.py` | Offered and booked times keep `MEETING_BUFFER_MINUTES` (10) clear of other events. Each time carries a reason for the owner ("earliest free time on Wednesday; 10 minutes after your 9:00-10:00 AM event") in the trace, the digest and the question; the other person never sees it |
| Ask Steward | `ask_steward.py` | An email from the owner's own account with the subject `STEWARD ASK <question>`, sent in the last 30 minutes, gets one answer built from Steward's own records (what it decided, why, what it sent, how to undo or release it), at most 3 per run. `python -m steward ask "..."` prints the same answer; asking changes nothing |
| What Steward noticed | `noticed.py` | At the first run Steward reads the To, Cc and Date headers of the owner's Sent mail of the last 30 days and offers at most three starting keys, each with its count as evidence. Only a yes adds a key; a no is remembered. `python -m steward notice` or `POST /api/v1/noticed` looks again |
| Settings › AI service | `aiservice.py`, `providers.py`, `secret_box.py` | On the monitor page: Service (OpenAI-compatible, Anthropic, Gemini, or AI features off for the built-in rules), Address, Model, API key and System prompt prefix, and one **Check Connection & Save**. It saves the form to `.steward/ai.json`, sends the service one tiny request and offers its model list. A saved service wins over `.env`. The key is stored encrypted, shown back only as its last four characters, sent only to the service and address it was saved for, and never written to the audit log or a trace ([SAFETY.md, section 11](SAFETY.md#11-the-model-key)) |
| Failure alerts and the sign-in clock | `alerts.py` | One alert per failure streak and one when runs work again, on the monitor's banner, in `GET /api/v1/alerts` and in the digest. A refused Google sign-in stops at once. From day 5 of Google's 7-day test-mode sign-in, the digest and the page say how many days are left |
| Asking the model again | `llm.py` | An answer that is not valid JSON or does not fit the schema is asked again up to twice, each time with one line naming what was wrong (a field name or the allowed values, never email text). A third unusable answer is handled as suspicious |
| Recorded answers and `--replay` | `lab/exam.py` | `exam --record` saves each Gemini answer under the sha256 of its exact request; `exam --replay` scores from those files with no key, no network and no cost. The answers for all eleven sets are committed (`exams/*/answers-gemini-4-hydrogen/`), without the model's opaque thought signatures |
| Plain reasons | `plainwords.py`, `store.py`, `agent.py` | The reasons an email was stopped or flagged, in plain words wherever the owner reads them (Stopped tab, monitor, digest, STEWARD ASK). The signals keep their exact words: the model is shown those, the trace records them and replay reads them. A reason with no plain form (one the model wrote) is shown as written; a test checks every reason in the committed runs has one |
| Plan Calendar link | `planlink.py`, `owner_steps.py` | With `PLAN_CALENDAR_URL` (this machine only), an email left for the owner that names a due date gets working blocks from Plan Calendar listed in the digest. Sent, over loopback with no proxy: a sentence from the subject line and due words, and busy times as "Busy" (with a Gemini key, Plan Calendar passes the sentence to Gemini). Block names are written in code. Nothing is booked and no email is sent; after a failure it is not asked again that run. The suggestion is kept in `plan_suggestions/`; when the owner presses Add to my calendar (page or `POST /api/v1/plan-suggestions/<id>/add`), the next run adds the blocks still ahead and still free with `add_work_block` |
| Owner name and other addresses | `config.py`, `llm.py` | `OWNER_NAME` and `OWNER_OTHER_ADDRESSES` go into the request's Owner line, so the model knows mail to the owner by name, or sent to their work address and copied here, is theirs. An exam set gives them in `owner.json` |
| Meeting length read in code | `timeparse.py`, `policy.py` | A length the email states in words or numbers ("45 minutes", "four hours") is booked as asked; a span of clock times ("9am to 1pm") counts towards `MAX_MEETING_MINUTES`, so the model's reading alone never books past it. Free-time windows, office hours, journeys and signatures do not count |

## Permissions

OAuth scopes, nothing more:

| Scope | Why |
|---|---|
| `https://www.googleapis.com/auth/gmail.modify` | read, label, archive, send |
| `https://www.googleapis.com/auth/calendar.freebusy` | check free/busy |
| `https://www.googleapis.com/auth/calendar.events` | create the booked event, and move or cancel only events Steward created |

The token is stored at `secrets/token.json` (mode 600, gitignored), written by `auth`, `setup` or Connect Gmail on the page. The model key lives in `.env` (gitignored), or, when it is saved on the page, encrypted in `.steward/ai.json` with the key that opens it in `.steward/secret.key` (both mode 600, gitignored).

## Models

| Setting | Default | Notes |
|---|---|---|
| `STEWARD_MODEL` | `claude-haiku-5-5` | $0.10 / $0.50 per million input / output tokens; about $0.0002 per email |
| `STEWARD_LLM=gemini` | `gemini-4-hydrogen` | with `GEMINI_API_KEY`; the cost meter prices it at $1.50 / $7.50 per million input / output tokens; thinking tokens count as output; about 3 to 5 s an email |
| `GEMINI_VOTES` | `1` | Gemini only: several answers per email, majority wins (a tie goes to the safest reading) |
| `GEMINI_STRUCTURED_OUTPUT` | `off` | Gemini only: off, the answer is checked against the schema in code (about 3 to 5 s an email with Gemini 4 Hydrogen); on, Gemini enforces it (about ten times slower) |
| Settings › AI service, OpenAI-compatible | set on the page | any server that speaks the OpenAI chat/completions API (a local MLX or Ollama server, OpenAI), at the address saved on the page; the same system prompt, rendered email and answer checks as the other two; metered at $0 on this computer or a private network address; the run's trace records its host and a hash of the prefix |
| `STEWARD_LLM=mock` | | the rule-based classifier in `llm.py`: same output shape, no key, no network |
| `MAX_LLM_COST_USD` | `0.50` | per run; the run stops cleanly when reached |

With Anthropic the call is `client.messages.parse(..., output_format=Classification)`. With Gemini it is one `generateContent` request to `generativelanguage.googleapis.com` with the same system prompt and email text, `responseJsonSchema` set to the `Classification` schema and no tools; the key goes in the `x-goog-api-key` header, never in the URL. A blocked, cut-off or off-schema answer from either model is handled as suspicious. The system prompt tells the model that the email is untrusted data, and the email is wrapped in `<email>` tags. Hidden HTML text and calendar parts are never sent to the model.

## Stack

- Python 3.11 or newer (3.10 works), standard library for the server, database and page: `http.server`, `sqlite3`, plain HTML, CSS and JavaScript with no build step.
- Dependencies (`pyproject.toml`): `google-api-python-client`, `google-auth`, `google-auth-oauthlib` and `google-auth-httplib2` for Gmail and Calendar; `anthropic` for Claude; `pydantic` for the classification schema; `python-dotenv` for `.env`; `cryptography` to encrypt a model key saved on the page. Gemini and OpenAI-compatible servers are called over HTTP(S) with no extra package. `pytest` for the tests.
- Models: Gemini 4 Hydrogen (`gemini-4-hydrogen`, thinking level low; the scores were measured with it; [docs/p2-and-model-switch.md](docs/p2-and-model-switch.md) compares it with Gemini 3.8 Flash), Claude Haiku 5.5 (`claude-haiku-5-5`, the default when an Anthropic key is set), or the built-in rules with no model.
- Google APIs: Gmail API and Google Calendar API, three OAuth scopes (see Permissions).

## Where to look

1. Clone, `python3 -m venv .venv && source .venv/bin/activate`, `pip install -e ".[test]"`, `cp .env.example .env`. No key is needed for the steps below.
2. `bash scripts/unattended_run.sh`: one whole unattended run on 15 sandbox emails, then its replay check (about 20 s, $0).
3. `python -m steward demo --approval`: the approval story in four scenes with 13 checks (a few seconds, $0); `python -m steward demo` opens the monitor on the sandbox week.
4. `python -m steward exam exams --model gemini-4-hydrogen --replay`: the model-mode scores of all eleven sets from the committed Gemini answers (no key, no network, $0).
5. `python -m steward redteam`: the model replaced by stand-ins that obey every email, 152 runs, 0 bad actions (a few seconds, $0). `python scripts/verify.py` runs all of this and checks every number the README states. [START_HERE.md](START_HERE.md) maps each of these to what it shows.
6. With a key: a free Gemini key from aistudio.google.com is enough to try Steward with the model; the exam of all eleven sets meters at about $4.71, with no spending cap unless `--max-cost` gives one. Live Gmail needs a test Gmail account and a free Google Cloud OAuth client ([docs/running.md](docs/running.md#live-your-own-gmail-and-calendar-about-15-minutes)).

## Memory and state

- Gmail labels are the state for each email (`Steward/Processed`).
- `.steward/digest_items.jsonl` holds the items waiting for the next digest.
- `.steward/ledger.json` holds only what Steward itself did and asked: its bookings (event id, the person, the thread), its offers of times (for the one follow-up) and its open questions to the owner. A reply is matched to these by thread, never by what the email claims.
- `.steward/outbox_queue.json` holds the sends waiting in the undo window; `.steward/STOP` is the kill switch; `.steward/kill-reports/` holds the kill reports.
- `.steward/ledger.json` also holds one `negotiations` record per meeting request it answered (state, round, the times offered and held, the participants), from the first offer until it is confirmed, declined, expired, cancelled or handed to the owner (`negotiate.py`).
- `.steward/journal.json` is the write-ahead journal: an intent and a done record per side effect, keyed by its idempotency key, and any plan that was being carried out when the process stopped.
- Calendar events and holds have deterministic ids derived from their key, and every sent message carries a deterministic `Message-ID` and an `X-Steward-Key` header, so a retried booking or send is found instead of repeated.
- `.steward/answers/<qid>.json` holds an owner's answer given through the API, created exclusively so the first answer wins; the next run reads it as the owner's reply.
- `.steward/steward.db` is the backend's database. It is built from the traces and the files above and is never read by the agent to decide anything; delete it and it is rebuilt. `.steward/api_token` (mode 600) is the API token, `.steward/agent.lock` the single-instance lock.
- `.steward/ledger.json` also keeps what Steward learns between runs: the domains you already correspond with (`correspondents`, `history.py`, used for the look-alike check), the offers to approve someone from now on and your answers (`learning`, `learn.py` and `noticed.py`), the tasks you approved with every step taken under them (`missions`, `grants.py`) and the one-time permits (`permits`).
- `keys.md` (`KEYS_FILE`) is the owner's plain-language list of who Steward may book with without asking, or must never act for; the page and `offer` edit it.
- `.steward/alerts.json` holds the alerts, `.steward/signed_in.json` when the owner last signed in (`auth`, `setup` or Connect Gmail on the page), and `.steward/owner_asks_seen.json` the `STEWARD ASK` emails already answered.
- Each new email is classified on its own: the model never sees other emails or the calendar. The memory above feeds only code checks and policy.

## Files

```text
src/steward/__main__.py       the command line (`python -m steward <command>`)
src/steward/config.py         settings from .env, allowlist rules
src/steward/models.py         Email, Classification, Action, .eml parsing, hidden-text split
src/steward/signals.py        hard and soft signals, invisible and tag characters
src/steward/invite.py         calendar invite checks
src/steward/timeparse.py      times and lengths written in English
src/steward/domains.py        the registrable domain of a host (a short built-in Public Suffix List)
src/steward/history.py        domains you already correspond with, learned from the inbox
src/steward/notices.py        automated notices: which ones the owner must hear about
src/steward/decision.py       the one decision path shared by a run, shadow mode and exam
src/steward/llm.py            Anthropic and Gemini classifiers, re-asks, and the rule-based one
src/steward/policy.py         plans, reply templates, slot reasons and the meeting buffer, digest
src/steward/ask.py            questions to the owner and their answers
src/steward/question_budget.py  the daily question cap and quiet hours
src/steward/ask_steward.py    STEWARD ASK: answers to the owner from Steward's own records
src/steward/followup.py       moves, cancels and the one follow-up
src/steward/negotiate.py      the scheduling state machine: rounds, holds, picks, counter-offers, expiry
src/steward/owner.py          the owner's own moves and cancels from the page or the API, planned through the guard
src/steward/ledger.py         Steward's own bookings, offers, questions and what it learned
src/steward/grants.py         keys, the Never list, approved tasks and one-time permits
src/steward/learn.py          offers to approve someone from now on, after 3 approvals in a row
src/steward/noticed.py        What Steward noticed: starting keys from the owner's Sent mail
src/steward/release.py        releasing an email Steward stopped
src/steward/plainwords.py     the reasons an email was stopped, in plain words
src/steward/planlink.py       Plan Calendar: suggested working blocks for an email with a due date
src/steward/guard.py          the action policy table and guardrails
src/steward/outbox.py         the undo window
src/steward/safety.py         kill switch, signal handlers, circuit breakers, kill report
src/steward/egress.py         network egress allowlist
src/steward/alerts.py         failure alerts, recovery, the Google sign-in clock
src/steward/agent.py          the run loop: one run from fetch to digest, and `run_forever`
src/steward/executor.py       the Executor: kill switch, guard, journal, then the call
src/steward/send_queued.py    the outbox at run time: sending what is due, cancelling what was undone or stopped
src/steward/digest.py         the daily digest: its saved items and sending it
src/steward/owner_steps.py    the owner's answers, asks and changes carried out in a run; working blocks
src/steward/journal.py        idempotency keys, the write-ahead journal, recovery on start
src/steward/retry.py          timeouts, backoff with jitter, the retry budget
src/steward/clock.py          the clock (virtual in the sandbox week)
src/steward/backends.py       Gmail, Google Calendar, and mock versions of both
src/steward/gmailconnect.py   Connect Gmail from the page: the client file, the sign-in, the token
src/steward/aiservice.py      Settings › AI service: save the form, check the connection, list the models
src/steward/providers.py      the OpenAI-compatible classifier and each service's model list
src/steward/secret_box.py     the saved model key, encrypted at rest
src/steward/private.py        files only the owner can read (mode 600)
src/steward/redact.py         canary and secret redaction
src/steward/trace.py          hash-chained JSONL trace, terminal monitor
src/steward/replay.py         timeline and replay check
src/steward/version.py        the hash of the decision rules recorded in each run
src/steward/web.py            the monitor's server: the page, /inbox, /api/state, STOP, Resume, Undo; routes /api/v1/ to api.py
src/steward/ui/               the monitor (index.html, tokens.css, app.css and six scripts, app.js last: eight screens) and the approval page for a phone (inbox.html, inbox.css, inbox.js); no build step
src/steward/store.py          the backend database: SQLite read model, incremental sync, queries
src/steward/api.py            the REST API: the handlers, token, limits, audit
src/steward/api_routes.py     every route, listed once, and the OpenAPI document built from the list
src/steward/api_metrics.py    the Prometheus counters of /api/v1/metrics
src/steward/service.py        `steward serve`: the worker, the single-instance lock
src/steward/setup.py          `steward setup`: the first-time wizard
src/steward/shadow.py         `steward shadow`: read-only report on your last N days
src/steward/seed.py           `steward seed`: test emails into a test inbox, and out again
src/steward/lab/exam.py           `steward exam`: offline scores on test sets, recorded answers and --replay
src/steward/mockmail.py       test emails for the chaos suite and the sandbox week
src/steward/faults.py         fault injection for the chaos suite
src/steward/lab/chaos.py          the chaos suite (`steward chaos`)
src/steward/lab/redteam.py        the model replaced by stand-ins that obey every email (`steward redteam`)
src/steward/lab/simulate.py       the sandbox week (`steward simulate --week`, `steward demo`)
src/steward/lab/learnsim.py       four simulated weeks of the learning loop (`steward simulate --learning`)
src/steward/lab/approvaldemo.py   the approval story in four scenes (`steward demo --approval`)
```

Safety details are in [SAFETY.md](SAFETY.md).
