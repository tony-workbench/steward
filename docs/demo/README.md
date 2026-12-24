# Steward demo site

`index.html` shows two of Steward's real screens in the browser, with no server:

- the phone approval page (the `/inbox` page of `steward serve`) as a click-through: the Waiting, Stopped,
  Permissions and This week tabs, and every button (approve or decline with a scope, release a stopped email,
  revoke one permission, revoke all, Start over);
- the app's home screen, **Your week**, on a sandbox week, opened on the finished week.

**All data here is simulated.** The mail was written for the demo (every address is on a reserved
`.example` domain); none of it comes from a real mailbox. The page is not connected to any mailbox or
server, and nothing is sent.

## What the page shows

The page opens on what waits for you: "1 person is waiting for your yes". On a wide screen the day's summary
is on the left and the approval page on the right; on a phone the approval page comes first.

1. **Try the approval page**: the canonical unattended run, interactive: Sam Lee's request waits for your
   answer, the 4 scams are under Stopped, and This week counts the same 15 emails.
2. **While you were away**: the same run, read from `traces/unattended-run.jsonl` (15 emails, 6 handled for
   you, 4 scams stopped, 4 left for you to do, 1 waiting for your approval), as one bar and four tiles, with
   each email's rule and evidence from the trace in the list under them. *Time saved* is an estimate, not a
   measurement: 120 s per reply or booking, 20 s per email filed, 60 s per scam stopped, 15 s per email
   labelled and left, 0 s for a question to you (2×120 + 4×20 + 4×60 + 4×15 = 620 s ≈ 10 min).
3. **A sandbox week**: the app's own page, scripts and styles (`week.html`, the six scripts `helpers.js` to `app.js`, `tokens.css`, `app.css`) on the sandbox
   week of `python -m steward simulate --week`: 22 emails over a virtual week, one dot per email along its lane
   to the calendar, the Waiting tray or the Stopped tray. It opens on the finished week; Replay the week plays
   it again from the first email, and the scrubber and the speed button work as in the app. On a phone the
   picture is stacked: the inbox and the two trays on top, the calendar under them.
   It is read-only: a meeting can be picked up, but the move is refused and it goes back; the outbox with
   Undo, the cards that answer a question, Now and the sandbox's "Ring the bell" are not on the static page.
4. **One key, or small keys**: the drawing of Gmail's one sign-in against Steward's key for each request.

The week and the day are two different samples: a week of 22 emails, and one day of 15.

## How it works

- `week.json` holds what the week screen's `/api/v1` GETs (story, calendar, outbox, requests, open questions,
  status) answered after a sandbox week that `scripts/export_demo_site.py` ran in a temporary folder.
  `week.html` is `src/steward/ui/index.html` with its files loaded from this folder; its six scripts (`helpers.js`, `words.js`, `screens.js`, `week.js`,
  `settings.js`, `app.js`), `tokens.css` and `app.css` are copied unchanged. `week-demo.js` stands in for the server: it answers the page's GETs from `week.json` and
  refuses every POST. `week-demo.css` puts away everything but the week screen.
- `data.json` holds real `/api/v1` responses, captured by the same script from the state the
  unattended run left in `.steward/unattended/` (no account, no key, no network). The script checks that this
  state belongs to the run in `traces/unattended-run.jsonl`, so the tiles and the approval page are one run.
  For each answer the waiting question offers, a copy of that state had the answer pressed and the next run
  done, so the page shows what the answer really turns into (for example the permission ALWAYS adds).
  Addresses outside reserved example domains (a look-alike such as `examp1e.com`) are shown as their domain only.
- `inbox.js`, `inbox.css` and `tokens.css` (the one palette and type scale of every page) are copied unchanged
  from `src/steward/ui/`. `demo.js` stands in for the
  server: it answers the page's `fetch("/api/v1/...")` calls from `data.json` and keeps the state in
  `localStorage` (or in memory where storage is blocked). Answers are applied at once, as if the next run
  had already happened.
- The round Gmail button plays a connect and shows "Simulated": it makes no request and involves no account.
  `demo.js` also gives `inbox.js` the sample data's clock, so each permission's time-limit bar is drawn against it.
- `demo.css` is this page's own style, loaded after `tokens.css` and `inbox.css`; it takes every colour and font
  size from `tokens.css`. The page shows no calendar dates and no clock
  times: days read as weekdays, meetings as names (`STEWARD_NO_DATES`, read by `inbox.js` and `week.js`).
- `away.js` draws the tiles: they arrive one after another, the bar draws from the left and the numbers count
  up; with reduced motion they are drawn finished.

## Regenerate

From the repository root (under a minute):

```bash
OUT=traces bash scripts/unattended_run.sh          # the run, recorded again into traces/
PYTHONPATH=src python scripts/export_demo_site.py   # the whole page: that run, and a fresh sandbox week
```

This rewrites `data.json`, `week.json` and `week.html`, and recopies the app's own files (`tokens.css`,
`inbox.js`, `inbox.css`, `app.css` and the monitor's six scripts). Two smaller runs: `--week-only` rewrites only the week picture (`week.json`, `week.html` and the
copied files; it runs the sandbox week itself and needs no unattended run), and `--away-only` only re-reads
the trace into `data.json`. After a change to `src/steward/ui/`, run `--week-only`.

The pages read their data with `fetch`, so open them through a web server, not as files: preview with
`python3 -m http.server -d docs` and open `http://localhost:8000/demo/`.

## The video, and recording a walk-through

The video is [`demo/steward-demo.mp4`](../../demo/steward-demo.mp4) (1.5 min; voice by Gemini 3.8 Flash TTS, denoised and loudness-normalised; narration and what each scene shows in [`demo/narration.md`](../../demo/narration.md)). Between its two title cards, every screen is a recording of the real pages in a headless browser: Connect Gmail, the sandbox week played on Your week, an approval on the phone page, Stopped, STOP, fifteen emails read with Gemini 4 Hydrogen, and the Safety and Runs & audit screens. Google's consent page cannot be recorded, so the Gmail scene's sign-in is a stand-in and the scene says so.

To record a walk-through yourself (mock mode on one laptop, no account and no key), after `pip install -e .`:

1. **The week.** Run `python -m steward demo` and open the address it prints. On **Your week**, press **Replay the week**: a dot leaves the inbox for each email, meetings land on the calendar, and the **For you** and **Stopped** trays count up.
2. **A day's mail.** Stop the demo and start an empty sandbox: `STATE_DIR=rec/state TRACE_DIR=rec/traces STOP_FILE=rec/state/STOP MOCK_CALENDAR_FILE=examples/inbox-day/calendar.json python -m steward serve --mock --mock-llm --inbox rec/inbox` (make the folder `rec/inbox` first). Copy `examples/inbox-day/*.eml` into `rec/inbox` and press **Run now**: on **Your week** the replies wait 15 seconds, each with **Undo**.
3. **STOP.** To show the kill switch, press **STOP** while they wait: they read "not sent" and the picture dims. Press **Resume** to go on. Skip this step to keep Sam's question for the next one (STOP cancels it with the rest).
4. **One approval.** Once the replies have gone, open **Approvals** (the `/inbox` page) in a narrow window or on a phone. On Sam's request, tap an answer to see what it opens and tap it again to approve; the key goes to **Permissions**, where its time bar and **Revoke** are. **Stopped** lists the four scams with their reasons.
5. **The record.** Back on the monitor, open **Safety**, then **Runs & audit**, and pick the run: its hash chain is verified and every step is in its timeline.

## The approvals page in its states

| Waiting | Stopped | Nothing waiting | 320 px wide |
|---|---|---|---|
| ![One request waiting for an answer](../media/approvals-waiting.png) | ![Four stopped emails, each with the kinds of reason as chips](../media/approvals-stopped.png) | ![The empty Waiting tab](../media/approvals-empty.png) | ![The Stopped tab on a narrow phone](../media/approvals-narrow.png) |
