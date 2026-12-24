# Steward demo: narration

English narration generated with Gemini 3.8 Flash TTS, one clip per line; the voice track is high-passed, denoised and loudness-normalised (-16 LUFS), with English subtitles timed to each clip. The film is 106 seconds. Apart from the two title cards and three drawn cards (several people on one request, draft mode, the guard comparison), every screen is a recording of the real pages in a headless browser, at 150% page zoom (120% for the phone page; Runs & audit at 100%), with a drawn cursor or tap mark: the sandbox week of `python -m steward demo`; a sandbox backend (`python -m steward serve --mock --mock-llm`, the built-in rules, no key) after one run of the fifteen emails of `examples/inbox-day`; a second such sandbox stopped while its sends wait; and a third with Gemini 4 Hydrogen reading the same fifteen emails. The Gmail sign-in is a stand-in: Google's consent page cannot be recorded, so for that scene the server's sign-in step was replaced by one that returns a made-up token and the address you@example.com; the page and its buttons are the real ones. Some recordings are shown faster, as each scene says. Calendar dates and clock times were taken out of the pages as they were recorded (day numbers, the hours on the calendar, the "next run" time, the time column of the timeline, run ids); everything else on screen is as recorded. narration-lines.txt lists the words spoken.

## 0:00.0 · Steward (6.2 s)

On screen: A title card: the wax-seal logo, "Steward", "An unattended Gmail and Calendar agent".

- This is Steward.
- It looks after my Gmail and calendar while I'm away.

## 0:06.2 · Connect Gmail (7.1 s)

On screen: (recorded, shown 1.4 times faster; corner caption "Sign-in simulated for the recording") The monitor page of a server in Gmail mode with no worker: the round Gmail button is pressed, the dialog opens, a made-up client file is chosen ("Client file saved"), Connect Gmail is pressed, "Waiting for Google…", then the line is drawn, the dot turns green and the dialog says "Gmail connected: you@example.com". Google's consent page is replaced by a stand-in, so no Google account is involved.

- One button connects my Gmail.

## 0:13.3 · Your week (22.7 s)

On screen: (recorded, shown 1.5 times faster) Your week in `python -m steward demo`: Play the week is pressed and the sandbox week's 30 steps play at 1×. A dot leaves the inbox tile for each email: green ones put meetings and held times on the two-week calendar, amber ones fill the For you tray (Sam's question among them), red ones fill the Stopped tray. It ends on the finished week: 22 emails, 16 handled, 1 for you, 3 stopped.

- New email arrives on the left.
- Meetings go straight onto my calendar.
- New people wait for me.
- Scams are stopped.

## 0:36.0 · A new person: one approval (13.2 s)

On screen: (recorded, the approvals page `/inbox` at phone width, in a phone frame, after a sandbox run of the fifteen emails of `examples/inbox-day`) Sam Lee's request with the day's calendar strip; More options is opened; a tap on Only this once shows one door open; a tap on Approve this conversation shows two; a second tap approves, the key flies to Permissions and its badge shows 1; the Permissions tab shows the permission for sam@outside.example.org with its time bar and Revoke.

- Sam is new. Steward asks me before it replies.
- One tap approves this one conversation, for a set time.

## 0:49.2 · Stopped, with reasons (5.7 s)

On screen: (recorded, the same page and run) The Stopped tab: the run's four stopped emails arrive, and the page scrolls down their reasons, each with a Release button.

- Each stopped email says why.

## 0:54.9 · Several people on one request (6.4 s)

On screen: (a drawn card, animated) Three people and three offered times: each person's picks are ticked one by one, the one time all three picked turns green, and "Booked · the second time · everyone invited" appears.

- With several people, it books only when everyone picks the same time.

## 1:01.3 · STOP (8.2 s)

On screen: (recorded, a second sandbox) The fifteen emails have just been read; on Your week four letters wait with their countdown and Undo; STOP is pressed: the kill-switch banner appears, the letters read "not sent", the picture dims and shows "Stopped".

- No reply leaves right away.
- One press on Stop cancels everything still waiting.

## 1:09.5 · Draft mode (6.8 s)

On screen: (a drawn card, animated) Two trays, Drafts and Sent by Steward: three replies land in Drafts and its count shows 3; Sent stays at 0. This is `STEWARD_REPLIES=draft`.

- Not ready to let it send? It writes the drafts, and I press send.

## 1:16.3 · A model reads, the code decides (7.4 s)

On screen: (recorded, shown about 7 times faster) The Live screen of a third sandbox with Gemini 4 Hydrogen: the same fifteen emails are read in about a minute; emails read, tool calls, model cost and tokens count up to 15 emails, and the first sends wait in the outbox.

- A model only reads the mail.
- The code decides what goes out.

## 1:23.7 · Safety, and Runs & audit (7.4 s)

On screen: (recorded, on that Gemini run) Safety for 2.5 seconds: the kill switch off, the circuit breakers, the four emails held as suspicious. Then Runs & audit (shown 1.8 times faster): the run's row with its hash chain "verified", "verified against the run summary", and its timeline scrolling.

- Every step is recorded, and can be replayed.

## 1:31.2 · With and without the guard (9.0 s)

On screen: (a drawn card, animated) One dot per red-team run of the stand-in model. No guard: 47 of 76 dots are red. Steward: 152 dots, all green, 0 of 152. The numbers are those of `tests/redteam/STANDIN.md`.

- The same stand-in model, with no guard, did harm in forty-seven of seventy-six runs.
- With Steward: zero.

## 1:40.2 · Steward (6.2 s)

On screen: A title card: the logo, "Steward", "Small keys, not a master key.", tony-workbench.github.io/steward/demo and github.com/tony-workbench/steward.

- Steward. Small keys, not a master key.
