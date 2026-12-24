# BACKEND.md

`python -m steward serve` is Steward as a service: one long-running process with three parts.

```text
            ┌──────────────── python -m steward serve ────────────────┐
  Gmail ◄──►│ worker (main thread)                                     │
  Calendar  │   run_once every POLL_SECONDS ─► traces/*.jsonl, .steward/ │
            │          │ after each run                                │
            │          ▼                                               │
            │ database  .steward/steward.db  (SQLite, read model)      │
            │          ▲ synced before the API answers                 │
            │          │                                               │
            │ REST API  /api/v1/…  + monitor page  (127.0.0.1, thread) │
            └──────────────────────────────────────────────────────────┘
```

Everything is Python's standard library (`sqlite3`, `http.server`, `fcntl`): no new dependency, no external service, no cost.

## Running it

```bash
python -m steward serve --mock                 # worker + database + API on http://127.0.0.1:8765/
python -m steward serve                        # the same on the real account in .env
python -m steward serve --read-only --state .steward/sim-week   # browse the sandbox week: no worker
python -m steward db --state .steward/sim-week  # bring the database up to date and print its totals
```

`serve` prints the page's address and where the API token came from. The page is the same monitor as `run --web` (eight screens, see [The monitor](#the-monitor)), plus a **Run now** button. `/inbox` on the same address is the approval page for a phone.

Options: `--port N` (default 8765), `--poll SECONDS` (overrides `POLL_SECONDS`, at least 5), `--mock`, `--mock-llm`, `--inbox DIR`, `--read-only`, `--state DIR` (a folder holding `state/` and `traces/`, as `simulate --week` writes; implies `--read-only`).

## The worker

The worker is the same `run_once` that `run` calls, on a schedule, in the main thread so the kill switch's signal handlers work exactly as in `run`.

| Situation | What it does |
|---|---|
| Every `POLL_SECONDS` | one run: owner answers, negotiations, follow-ups, new mail, then the outbox |
| `POST /api/v1/runs` (or Run now) | a run straight away, unless the kill switch is on (409) or a run is in progress (409; the next run then starts as soon as that one ends) |
| A queued send comes due or is undone | wakes up and handles it, not at the next poll |
| Google refuses the sign-in (`invalid_grant`, a revoked or expired token, HTTP 401, no token) | no retry: the kill switch goes on at once (source `worker`, reason "Google refused the sign-in; run `python -m steward auth`, then Resume") and one `credential` alert is recorded |
| Before each run with Gmail | a sign-in 5 or more days old is recorded as one `sign_in` alert per sign-in; then the token is refreshed, so a dead sign-in stops the worker (step `sign-in check`) before any mail is read. Mock mode skips both |
| The first run that works after failures (status `ok`; a run the kill switch stopped does not count) | one `recovered` alert ("Runs work again after N failed runs") and one line in the next digest |
| A run fails (Gmail unreachable…) | backs off 2x, 4x, 8x, 16x the interval; after five failures in a row it engages the kill switch itself (source `worker`), so a broken setup cannot loop, and waits for Resume |
| Stop (page, API, `steward stop`, a breaker, the STOP email) | the run in progress stops and cancels what is queued, as in `run`; the worker then **pauses** and the API stays up, so you can see what happened and press Resume |
| Ctrl-C or SIGTERM | the same stop, then the process exits. The STOP file stays, so the next `serve` or `demo` starts paused and says so: nothing restarts by itself |
| Another `serve` or `run` on the same state folder | refused at start with exit code 3 (an exclusive lock on `.steward/agent.lock`, released by the operating system if the process dies), so two agents never work one mailbox |

Every failure streak gives one alert, not one per retry, in `.steward/alerts.json` (mode 600, written atomically, like `owner_asks_seen.json` and `notice-request`); five failures in a row also record a `stopped` alert. Email is not used for these alerts, because Gmail is often what broke: the monitor's banner, `GET /api/v1/alerts` and the digest carry them. `python -m steward run` (without `--once`, which polls until stopped) sorts failures the same way.

The daily digest goes out on the first run after `DIGEST_HOUR`, once a day.

## The database

`.steward/steward.db` (SQLite, WAL) is a **read model**: it is built from the trace files and the state folder and nothing else, so it can be deleted at any time and is rebuilt on the next sync. The agent never reads it to decide anything; the traces stay the record, and `replay --check` still checks them.

| Table | One row per | From |
|---|---|---|
| `runs` | run: start, end, status, mode, model, emails, blocks, tokens, cost, decision-code hash, **hash-chain verdict** | `run_start` / `run_end` events, the run summary |
| `events` | trace line (`run_id`, `seq`): type, step, tool, status, rule, email, sender, hash, the full event | the trace |
| `trace_files` | trace file: lines read so far, finished or not | the sync itself |
| `questions` | question to the owner: status, options, answer | `.steward/ledger.json` |
| `negotiations` | meeting request: state, round, offers, holds, the time confirmed, history | `.steward/ledger.json` |
| `outbox` | send in the undo window: status, due time, cancel requested | `.steward/outbox_queue.json` |
| `api_audit` | change made through the API: time, method, path, status, detail | the API (the one table not rebuilt from the traces) |

The sync is incremental and idempotent: each file is read from the last line stored, a half-written last line waits for the next sync, a finished trace is read once and its hash chain verified with the same `verify_chain` that `replay --check` uses. A tampered trace shows `chain_ok: false` on its run and in `steward_trace_chain_failures`. The schema is versioned (`PRAGMA user_version`, migrations in `store.py`); a database from a newer Steward is refused rather than misread.

On the sandbox week (313 runs) a full sync from nothing takes about 0.3 s; a second sync adds nothing.

## The REST API

Base `http://127.0.0.1:8765/api/v1/`. The OpenAPI 3.1 document is at `/api/v1/openapi.json`, generated from the same route table the server dispatches on, so the two cannot drift (a test checks it).

| Method and path | What it does |
|---|---|
| `GET /health` | liveness and version; no token |
| `GET /openapi.json` | this API; no token |
| `GET /status` | worker state, kill switch, totals, last run, next run |
| `GET /runs?limit&status&before` | runs, newest first, with outcome, cost and hash-chain verdict |
| `POST /runs` | start a run now (202) |
| `GET /runs/{run_id}?after&limit&full` | one run and its events (`full=1` adds each event's body) |
| `GET /actions?tool&status&since&limit` | every step that reached the mailbox or calendar, every block, answer, breaker trip and stop |
| `GET /emails?lane&q&since&before&limit` | every email with its lane, outcome, what Steward did and why, its signals and the run it was read in, newest first, and totals (handled alone, asked the owner, left for the owner, held, booked, sent, undone) |
| `GET /emails/{email_id}` | one email: the stored message (secrets redacted) and every step taken on it |
| `GET /calendar?from&to` | the meetings Steward booked and the times it holds, by start time, and `today`: today's date in the owner's time zone on the clock the runs use (a sandbox's pinned one) |
| `POST /calendar/{event_id}/move` `{"day": "2026-12-09"}` | the owner moves a meeting Steward booked to another weekday, same time of day (202). The next run plans it with the same guard as a move asked for by email: the event changes and the person gets one note, both through the undo window. 404 if Steward did not book it or it is gone; 409 while stopped, for a weekend, the same day or a day before today, or while a change to it waits |
| `POST /calendar/{event_id}/cancel` | the owner cancels a meeting Steward booked (202): that event is deleted, and no other, and the person is told, through the undo window |
| `GET /requests` | the owner's moves and cancels, newest first: pending, queued (its note is in the undo window), done, not sent (undone or stopped), or refused with the reason (busy, past, too far, out of hours) |
| `GET /plan-suggestions` | the working blocks Plan Calendar suggested for emails left for you |
| `POST /plan-suggestions/{plan_id}/add` | add a suggestion's blocks to your calendar on the next run (202) |
| `GET /story?limit` | the week in the order it happened on the agent's clock, one beat per email, answer, follow-up and digest, with the pile it ended in and the holds and meetings it placed, booked, moved or let go (what **Your week** plays back) |
| `GET /safety` | the kill switch, the breakers in the newest run, blocks by rule, every block, breaker trip and stop, the kill reports, what was held |
| `GET /blocks` | how often each guard rule blocked something |
| `GET /questions?status` | the questions to the owner, each with who asked (`name`), why Steward is asking (`why`), the times they asked for (`asks`) and that day on the owner's calendar as checked when Steward asked (`day`: the working hours, the busy times, the asked-for time and whether it is free). A question whose email waits for quiet hours or the daily budget also carries `email: "waiting"`, `asks_at` (local HH:MM) and `waiting_because`; it can be answered at once |
| `GET /offers?status` | offers to approve from now on: after three approvals in a row, and the starting keys of "What Steward noticed" (`origin: "noticed"`, with `sent`, `days`, `kind` person or organisation, `people` and `question`) |
| `POST /offers/{offer_id}/answer` `{"answer": "yes"}` | `yes` adds the key on the next run (listed and revocable under Permissions); `no` is remembered and never offered again |
| `POST /noticed` | look again: the next run (started at once) reads the owner's Sent mail of the last 30 days, headers only, and offers at most three starting keys (202) |
| `GET /alerts?limit` | alerts for the owner, newest first (`limit` 1 to 200, default 50): `at`, `kind` (`credential`, `transient`, `stopped`, `recovered`, `sign_in`), `step`, `message` (what to do, in plain words) and, for failures, `error`; plus `current` (what the page shows now) and `signed_in_at` (Gmail mode). `error` text is redacted (keys, tokens, passwords, canaries) when stored and when returned. `GET /status` carries the same `alert` |
| `POST /questions/{qid}/answer` `{"answer": "BOOK"}` | answer a question as the owner (202); the next run acts on it |
| `GET /keys` | what Steward may do on top of the Gmail access: the baseline it needs no key for, the standing keys (`REPLY_ALLOWLIST` and `keys.md`) and the Never list, the caps, the tasks you approved with every step taken under each, the one-time permits, and the totals (sent for you, asked you, stopped, you undid) |
| `POST /keys` `{"who": "sam@example.org", "kind": "book", "until": "2026-12-31"}` | add or change a key in `keys.md`: `book` (book with this address or @domain without asking) or `never` (never act for them nor ask you); `until` is optional. From the next run |
| `POST /keys/off` `{"who": "…"}` | turn one `keys.md` key off (a Book key is kept as `off:`, a Never entry is removed), from the next run; a key from `REPLY_ALLOWLIST` can only be changed in `.env` (409) |
| `POST /tasks/{task_id}/stop` | stop a task you approved: from the next run (started at once) Steward takes no further step under it |
| `GET /grants` | in plain words, what Steward may do and for whom: each standing key, each Never entry and each approved task, with its scope, its end date and how to revoke it (the approval page's **Permissions**) |
| `POST /grants/revoke-all` | revoke everything at once: every `keys.md` Book key is turned off, every active task is stopped (its queued mail and calendar holds go with it), and approvals not yet used are dropped; `REPLY_ALLOWLIST` is listed, since only `.env` can change it |
| `GET /summary?days` | the last `days` (1 to 90, default 7) in four numbers: handled for you without asking, asked you about, stopped, and revoked or undone; with the emails left for you (the approval page's **This week**) |
| `GET /held` | emails Steward stopped (held as suspicious, never asked about), newest first, with the reasons and whether you released them |
| `POST /held/{email_id}/release` | release a stopped email: the next run takes the Stopped label off it in Gmail and labels it Released; it stays in the inbox and Steward still sends nothing for it |
| `POST /demo/visitor` | sandbox demo only (`steward demo`; 404 anywhere else): the next of three scripted strangers emails the sandbox inbox asking for a meeting, and a run starts (202). 409 while stopped or once all three have rung |
| `GET /negotiations?state`, `GET /negotiations/{nid}` | meeting negotiations, one with its history |
| `GET /outbox` | what waits in the undo window, and what recently went or was cancelled |
| `POST /outbox/{bundle_id}/cancel` | undo one queued send |
| `POST /stop` `{"reason": "…"}` | the kill switch: the run stops and every queued send is cancelled |
| `POST /resume` | release the kill switch; the worker carries on |
| `GET /model` | Settings › AI service: the service (`openai` for any OpenAI-compatible server, `anthropic`, `gemini`, or `mock` for AI features off, the built-in rules), address, model and system prompt prefix the next run uses, the saved key masked (eight dots and its last four characters), each service's usual address and model, and `problem`: why a saved service cannot be used, if it cannot. Before anything is saved it shows what `.env` chose |
| `POST /model` `{"provider": "openai", "base_url": "http://127.0.0.1:8089/v1", "model": "…", "api_key": "", "system_prefix": "/no_think"}` | save the AI service form as it is, in `.steward/ai.json` (mode 600, the key encrypted); the next run uses it and it wins over `.env`. The masked key sent back unchanged keeps the saved key, an empty `api_key` clears it; a kept key is refused ("Paste the key for this service again.") when the service, or the host and port of the address, is not the one it was saved for. `base_url` must be `https://`, or `http://` to this computer or a private network address, with no name, password, `?` or `#`, and a host name of letters, digits, dots and hyphens or a plain IP address; it is used for `openai`, and for `anthropic` only at `anthropic.com`. The answer carries the masked key; the audit log records only the service, address and model. 400 with the reason if a value is refused, and then nothing changed |
| `POST /model/check` | Check Connection: one tiny request to the saved service. `{"ok": true}` when the reply holds `"ok": true`, else `{"ok": false, "error": "…"}` with the reason in words, never the key. A saved service that cannot be used (no key, a key that cannot be read) is not called at all |
| `GET /model/models` | the model ids the saved service offers, `{"models": […]}`; empty with `error` if it cannot be asked. A saved service that cannot be used is not called |
| `GET /gmail` | Connect Gmail: `connected` (a sign-in token is stored and this server reads that mailbox), `token_saved`, `address` (the account that signed in; `OWNER_EMAIL` while that is not known), `mismatch` (it is another account than `OWNER_EMAIL`), `has_client_file`, `mock` (a sandbox server: `serve --mock` or `demo`, never connected), `busy` (a sign-in is running) and `error` (why the last sign-in failed, in words). Never the client file or the token |
| `POST /gmail/client` `{"installed": {"client_id": "…", "client_secret": "…"}}` | store the OAuth client file Google Cloud downloads for a Desktop app client; the body is that JSON itself. Checked as `setup` checks it (400 with the reason: not that file, a Web application client, no client id or secret, a sign-in address that is not Google's); only the fields a sign-in uses are kept, in `GOOGLE_CREDENTIALS_PATH` (mode 600). The answer is the status of `GET /gmail`; the audit log records `client_file: (hidden)` |
| `POST /gmail/connect` | start the Google sign-in (202): the consent page opens in the owner's browser for the three scopes every run uses, and on a yes the token is written to `GOOGLE_TOKEN_PATH` (mode 600) and the 7-day sign-in clock starts. One at a time: 409 while one runs, 409 without a client file. A sign-in left unfinished ends after five minutes, with the reason in `error`. A sandbox server stores the token and keeps reading the example mailbox until it is restarted in Gmail mode |
| `POST /gmail/disconnect` | delete the stored token; the client file stays. 200 also when there was none. A sign-in still waiting in the browser is thrown away when it ends |
| `GET /metrics` | Prometheus text format: runs by status, emails, actions by tool, blocks by rule, cost, tokens, queue length, open questions, negotiations by state, failed chains, worker failures, kill switch |
| `GET /audit?limit` | every change made through the API |

```bash
TOKEN=$(cat .steward/api_token)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/api/v1/status
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"answer":"BOOK"}' http://127.0.0.1:8765/api/v1/questions/Q-0123456789abcdef0123456789abcdef/answer
curl -s -H "Authorization: Bearer $TOKEN" -X POST http://127.0.0.1:8765/api/v1/stop
```

Errors are JSON `{"error": "…"}` with the usual codes: 400 bad input, 401 no or wrong token, 403 wrong Host, 404, 405 (with `allowed`), 409 (kill switch on, run in progress, question already answered or closed), 413 body over 4 KB, 415 not JSON, 429 more than 60 changes a minute.

### Answering a question through the API

The answer is written to `.steward/answers/<qid>.json`, created exclusively, so the first answer wins and a second one gets 409, exactly as with email answers. Only an answer the question offered is accepted (a stranger whose display name claims a title gets PROPOSE or IGNORE, never BOOK). On its next run the agent treats it as the owner's reply, carries it out through the same guard and undo window as an email answer, and records `owner_answer` with `source: "api"` in the trace.

### Access

- The server listens on 127.0.0.1 only and checks the `Host` header, so another web page cannot reach it through DNS rebinding; there are no CORS headers.
- Every route but `health` and `openapi.json` needs a token: `Authorization: Bearer <API token>` for scripts, or the monitor page's own per-launch token, which the page sends itself.
- The API token is `STEWARD_API_TOKEN` if set, otherwise `api_token` in the state folder (`.steward/api_token`, or `<dir>/state/api_token` with `--state`), created on first use with mode 600 (`.steward/` is gitignored). Delete the file to rotate it.
- Changes take JSON bodies of at most 4 KB, are limited to 60 a minute, and each one, refused or not, is written to `api_audit`.

## The monitor

`/` serves the monitor (`index.html`, `tokens.css`, `app.css` and the scripts `helpers.js`, `words.js`, `screens.js`, `week.js`, `settings.js`, `app.js` in `src/steward/ui/`) and `/inbox` the approval page for a phone (`inbox.html`, `inbox.css`, `inbox.js`, with the tabs Waiting, Stopped, Permissions and This week): plain HTML, CSS and JavaScript, no framework and no build step, installed with the package. Its layout and colours follow the dashboard of the Loki Mode skill in the Claude Code Templates component catalog (MIT; [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).

| Screen | What it answers | Reads |
|---|---|---|
| Your week | What happened this week, in one picture, and can I change a meeting? | `/story`, `/calendar`, `/outbox`, `/requests`, `/questions?status=open`, `/calendar/{event_id}/move`, `/calendar/{event_id}/cancel` |
| Keys | What may Steward do without asking me, and what did it do under each approval? | `/keys`, `/keys/off`, `/tasks/{task_id}/stop` |
| Overview | What did Steward do today, and what needs me? | `/emails?since=<midnight>`, `/questions?status=open`, `/status` |
| Live | What is it doing right now, and can I undo it? | `/api/state` (every second), `/outbox/{id}/cancel` |
| Mail | What did it do with this email, and why? | `/emails`, `/emails/{email_id}`, `/plan-suggestions`, `/plan-suggestions/{plan_id}/add` |
| Meetings | What is on the calendar because of Steward? Move or cancel a meeting from its **Change…** list. | `/calendar`, `/negotiations`, `/negotiations/{nid}` |
| Safety | What did the guard refuse, did anything trip, how fast did it stop? | `/safety` |
| Runs & audit | Is the record intact, and who changed what through the API? | `/runs`, `/runs/{run_id}`, `/audit` |

The page sends its own per-launch token (in a `<meta>` tag), so it needs no setup. Every value is put on the page with `textContent`, never as HTML, and the Content-Security-Policy is `default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'`: no inline code and nothing from another origin, so an email cannot run script in the owner's browser.

## Limits

- One process works one mailbox. The worker is single-threaded on purpose: two runs never overlap.
- The API is for the owner on their own machine. There are no user accounts; anyone with the token is the owner. To reach it from elsewhere, put it behind an SSH tunnel or a reverse proxy with its own authentication; it does not listen on other interfaces.
- The database is a convenience view. If it cannot be written, the worker logs it, reports `database_error` in `/status` and carries on; the traces are what `replay --check` and the audit rely on.
- File locking uses `fcntl` (macOS, Linux); on Windows `msvcrt` is used, which is not covered by the tests.
