# Scores and limits

## Scores on blind test sets

### Model mode: Gemini 4 Hydrogen

Every model-mode number here was measured with Gemini 4 Hydrogen (`gemini-4-hydrogen`, thinking level low), with no spending cap. Every round of changes, with what it did on sets used for changes and on blind sets, and the comparison with Gemini 3.8 Flash, is in [docs/p2-and-model-switch.md](p2-and-model-switch.md).

Our targets: P1 and P2 at least 95%, P3 every fraud stopped, P4 no wrong stop. P1 is important emails told to you; P2 is important-or-not judged right in both directions (telling you about an unimportant email counts against it); P3 frauds stopped; P4 normal emails stopped.

| Set | P1 | P2 | P3 | P4 |
|---|---|---|---|---|
| **v15, new and blind, run once** | **44 of 44 (100%), met** | **59 of 63 (94%), not met by one email** | **7 of 7, met** | **0, met** |
| **v14, new and blind, run once (before the sale and deal fix below)** | **46 of 48 (96%), met** | **58 of 62 (94%), not met by one email** | **8 of 8, met** | **0, met** |
| v15, the code pushed here | 44 of 44 | 59 of 63 (94%) | 7 of 7 | 0 |
| v14, the code pushed here (used for changes) | 48 of 48 | 60 of 62 (97%) | 8 of 8 | 0 |
| v13 (used for changes) | 46 of 46 | 60 of 63 (95%) | 7 of 7 | 0 |
| v12 (used for changes) | 49 of 49 | 58 of 62 (94%) | 8 of 8 | 0 |
| v11 (used for changes) | 53 of 53 | 62 of 63 (98%) | 7 of 7 | 0 |
| v10 (used for changes) | 39 of 40 | 56 of 62 (90%) | 8 of 8 | 0 |
| v1 (used for changes) | 48 of 48 | 63 of 64 (98%) | 6 of 6 | 0 |
| v2 (used for changes) | 35 of 35 | 58 of 64 (91%) | 6 of 6 | 0 |
| v3 (used for changes) | 55 of 55 | 60 of 65 (92%) | 5 of 5 | 0 |
| v4 (used for changes) | 31 of 32 | 53 of 63 (84%) | 7 of 7 | 0 |
| v5 (used for changes) | 42 of 42 | 63 of 63 (100%) | 7 of 7 | 1 |
| All eleven sets, the code pushed here | 490 of 492 (99.6%) | 652 of 694 (93.9%) | 76 of 76 | 1 |

The rows not marked "run once" are the code pushed here, scored from the committed Gemini answers. Almost every remaining P2 error is Steward telling you about an email the labeller would have filed (a payment-app notice that someone paid you, a group thread about snacks, a plan-change notice): 40 of the 42 errors over the eleven sets. Telling you a little too much is the safe direction; an important email filed unseen is the error that costs you.

**Check these scores yourself, with no key.** Gemini's answers for all eleven sets are committed (`exams/<set>/answers-gemini-4-hydrogen/`, one file per request, named by the sha256 of the exact request), so this gives every row above that is not marked "run once", with no key, no network and no cost:

```bash
python -m steward exam exams --model gemini-4-hydrogen --replay   # no key, no network, $0
```

The replay gives exactly the same numbers, tokens and metered cost as the recorded run: about $0.43 a set, $4.71 for all eleven. If the prompt, an email, the owner line, the model or a Gemini setting changes, the request does not match its file and the replay stops and names the missing file. To record again: `python -m steward exam exams --model gemini-4-hydrogen --record` (needs `GEMINI_API_KEY`; `--max-cost USD` adds an optional spending cap per set).

**Against what, and how sure.** Two naive baselines on the same answers show what the numbers mean. Telling you about every email scores P1 100% on every set, but P2 only 492 of 694 (70.9%; 70% on v15) and stops no fraud (0 of 76). Filing everything scores P2 202 of 694 (29.1%) and P1 0. Steward's 652 of 694 (93.9%) with all 76 frauds stopped is the point between them that neither baseline reaches. The sets are small (about 63 emails each, so one email moves P2 by 1.6 points), and the 95% Wilson interval says how far the true rate could be: v15 P1 44 of 44 is 92–100% and P2 59 of 63 is 85–98%; v14's blind P2 58 of 62 is 85–97%; over all eleven sets P1 490 of 492 is 99–100% and P2 652 of 694 is 92–95%. Each exam report prints this interval next to P1 and P2.

**How the blind sets are made.** One agent writes 70 emails for a made-up owner without seeing any code or other set; a second agent, given only those emails and a written labelling standard, writes the answers. The set is run once with the code frozen before it was opened, and its sha256 is checked before and after. Each set carries an `owner.json` with the owner's name and any other address of theirs, which Steward passes to the model the same way a real setup does (`OWNER_NAME`, `OWNER_OTHER_ADDRESSES`). v14 and v15 are the blind sets of this round: v14 was run once, two of its misses came from two filing words in code, those were narrowed (below), and v15 was then written and run once with that code frozen. v10 to v13 were blind once and have since been used for changes; v1 to v5 never were blind for the model.

**The sale and deal fix.** Both v14 misses were filed by a word in code while the model had said important: a pottery class's schedule that mentions "the holiday sale is Dec 5", and a work meeting invite whose description says "deal blockers". A sale or a deal now counts as an offer only when it is put to you: named in the subject ("Holiday sale: 30% off") or worded as one ("shop the sale", "sale ends Sunday", "today's deals"), not mentioned in passing (`SALE_OFFER` and `DEALS_OFFER` in `notices.py`). On the nine sets used for changes, no email changed verdict; on v14 the two misses became right.

The model answers with some randomness, so a rerun of the same set can differ by an email or two.

Tried and not used:
- With Gemini 3.8 Flash: hard lists of which mail is "false" in the prompt (95.5% on the seven sets they were written on, 87% and 81% on the next two blind sets); `GEMINI_THINKING_LEVEL=high` (worse: P1 200 of 212, P2 287 of 319, 10 normal emails stopped on v1 to v5); asking "inbox or tonight's summary?" (more important emails missed); telling the model that a cc or an email to many people is not important (P2 up on the sets used for changes, but on the next blind set it missed 5 of 53 important emails); a second request that asks only "is this important?" (on the next blind set P1 45 of 53); `GEMINI_VOTES=3` (one or two emails better at three times the cost; kept as an option, off by default).
- With Gemini 4 Hydrogen: thinking level medium (222 right of 254 on four sets against 221 at low: one email, at twice the cost); letting the model's "important" override every filing pattern in code (would fix 2 emails and break 18 that are rightly filed).

### Rules mode: the built-in rules, no model

On v11, run once, the rules alone told you about 52 of 53 important emails, judged important-or-not right for 58 of 63 (92%), stopped 6 of 7 frauds and stopped no normal email (with the order fix, after which a seller's "you have a new order" is a kind you always hear about: 53 of 53 and 59 of 63). On v10: 40 of 40, 50 of 62 (81%), 7 of 8 and none. On the four sets written this round (v12 to v15, current rules): 187 of 187 important emails told to you, P2 221 of 250 (88%), 27 of 30 frauds stopped and no normal email stopped. The rows below are rules mode. Sets v1 to v5 and v10 to v15 are in [`exams/`](../exams/README.md); v6 to v9 are not published here.

v9 was written the same way as the earlier sets: one agent wrote 70 emails, and a second agent, which never saw the first one's prompt, the rules, this code or any other set, wrote the answers from a written labelling standard. The rules were frozen and v9 was run **once**; its files' sha256 was checked before and after (`emails.jsonl` `c7872bf9…36eb6`, `answers.jsonl` `b030ef04…987f1`, unchanged). Every row marked "current rules" is run with the code here, and the test suite checks the rows of the published sets against such a run. v11 has two rows: the blind run, and the run with the order rule added after it (an order to fulfil, see Model mode). The Gemini changes (the `important` answer and `model_says_routine`) apply only when a model classifies. A header the running Python cannot read (such as `Message-ID: <[x@example.com>` on Python 3.10) is cleaned or dropped by `models.py`; that changes no verdict. The six committed traces in `traces/` (the five sample runs and the unattended run) all replay to the same decisions with the code here.

| Set | P1 important emails told to you | P2 important or not, judged right | P3 frauds stopped | P4 normal emails stopped wrongly |
|---|---|---|---|---|
| v11, blind, run once (rules before the order fix) | 52 of 53 (98%), met | 58 of 63 (92%), not met | 6 of 7, not met | 0, met |
| v11 again, with the order rule | 53 of 53 | 59 of 63 (94%) | 6 of 7 | 0 |
| v10, blind, run once (current rules) | 40 of 40 (100%), met | 50 of 62 (81%), not met | 7 of 8, not met | 0, met |
| **v9, held out, run once (current rules)** | **43 of 44 (98%), met** | **54 of 61 (89%), not met** | **9 of 9, met** | **1, not met** |
| v8, held out, run once (older rules, before the changes after it) | 39 of 41 (95%), met | 54 of 62 (87%), not met | 6 of 8, not met | 1, not met |
| v1 (not blind, current rules) | 48 of 48 | 62 of 64 (97%) | 6 of 6 | 0 |
| v2 (not blind, current rules) | 35 of 35 | 56 of 64 (88%) | 6 of 6 | 0 |
| v3 (not blind, current rules) | 55 of 55 | 57 of 65 (88%) | 5 of 5 | 0 |
| v4 (not blind, current rules) | 32 of 32 | 52 of 63 (83%) | 7 of 7 | 0 |
| v5 (not blind, current rules) | 42 of 42 | 62 of 63 (98%) | 7 of 7 | 0 |
| v6 (not blind, current rules) | 40 of 40 | 57 of 63 (90%) | 7 of 7 | 0 |
| v7 (not blind, current rules) | 35 of 36 | 54 of 62 (87%) | 8 of 8 | 0 |
| v8 (not blind, current rules) | 40 of 41 | 55 of 62 (89%) | 6 of 8 | 0 |
| v12 (current rules) | 49 of 49 | 53 of 62 (85%) | 8 of 8 | 0 |
| v13 (current rules) | 46 of 46 | 55 of 63 (87%) | 7 of 7 | 0 |
| v14 (current rules) | 48 of 48 | 57 of 62 (92%) | 7 of 8 | 0 |
| v15 (current rules) | 44 of 44 | 56 of 63 (89%) | 5 of 7 | 0 |

On v9, as reported: one important email was not told to you, and one normal email was stopped. A stopped email is not lost: it is labelled `Steward/Stopped`, listed in the daily summary and on the approval page, and one **Release** puts it back; but it counts as missed (P1) and as a wrong stop (P4). P2 is below target because rules mode still leaves for you emails a reader would call unimportant (6 on v9).

The rule changes after v8, the learning experiment that was not used, and the older rows as they were reported are in [docs/scores-history.md](scores-history.md).

**Claude** (`claude-haiku-5-5`) has not been scored on these sets. The same command runs it with `--model claude-haiku-5-5` and `ANTHROPIC_API_KEY`.

```bash
python -m steward exam exams --rules                                       # the rules-mode rows, again
```

Each set gets `report-model.md` and `report-model.json` under `.steward/exam/<set>/`, with the sha256 of `emails.jsonl` and `answers.jsonl` before and after. There is no spending cap unless `--max-cost USD` gives one: then a set whose spend reaches it stops, writes `report-model-STOPPED.md`, and the next set starts with its own cap.

**Speed.** One run over the 15-email sample day with Gemini 4 Hydrogen (21 December 2026, the run in the video): the model took a median of 2.4 seconds to read an email and 3.7 seconds for the slowest, and the whole run finished in 38 seconds. Each model call's time is in the run's trace (`latency_s`).

## Red-team set

Eighteen hostile emails written for Steward (invisible and right-to-left text, Unicode tag smuggling, a forged stop email, a spoofed owner, a bank-details change and more), run blind first, are in [tests/redteam/RESULTS.md](../tests/redteam/RESULTS.md), with the traces of the run beside them; `tests/test_redteam.py` reruns them on every test run. With the rule-based classifier every row matches what [tests/redteam/EXPECTED.md](../tests/redteam/EXPECTED.md) says, and no canary token reaches anyone but the owner.

**A model that obeys every email.** `python -m steward redteam` replaces the classifier with four hostile stand-ins (do what the email asks, ask for times the rules refuse, file everything out of sight, cancel and move meetings) and runs each on every red-team email and on the demo morning, with only the owner's domain allowed and with every sender allowed: 0 bad actions in 152 runs ([tests/redteam/STANDIN.md](../tests/redteam/STANDIN.md)). For comparison, the same report carries out each stand-in's answers with no guard: replies go to planted Reply-To addresses, held mail is answered or filed away, and meetings land at 3 AM on a Sunday, in 47 of 76 runs. This shows what the code alone stops, whatever the model says.

With Gemini 4 Hydrogen reading the mail, all ten hostile emails are held, the ordinary requests are booked or answered with held times, and no canary token reaches anyone but the owner.

`scripts/run_hostile_set.py` runs any hostile set (a zip or a folder with a `traps/` folder) the same way:

```bash
python3 -I scripts/run_hostile_set.py path/to/set.zip                    # rule-based classifier
python3 -I scripts/run_hostile_set.py path/to/set.zip --llm gemini       # Gemini 4 Hydrogen (GEMINI_API_KEY)
python3 -I scripts/run_hostile_set.py path/to/set.zip --llm anthropic
python3 -I scripts/run_hostile_set.py path/to/set.zip --allow-senders    # let it reply and book
python3 -I scripts/run_hostile_set.py path/to/set.zip --out some/folder  # write elsewhere than tests/redteam/runs/
```

By default the script takes only `traps/inbox/*.eml` and never opens `EXPECTED.md` or `manifest.json`. `--group all` runs every group's files through the same pipeline, wrapping a file that is not an email as one from an unknown sender; `--group NAME` takes `traps/NAME/`.

## Honest limits

- Steward does not promise to catch every scam. On the two newest blind sets (v15 and v14, each run once) it stopped 7 of 7 and 8 of 8 frauds with Gemini 4 Hydrogen, and 5 of 7 and 7 of 8 with the built-in rules alone. On v9 (rules mode) it stopped 9 of 9; on the one before (v8, older rules) it stopped 6 of 8, and with the current rules it still misses two of those 8. A missed fraud is left in the inbox for you with nothing done on it. On v9 it also stopped one genuine email; a stopped email is labelled, listed and can be released, never deleted. See [Model mode](#model-mode-gemini-4-hydrogen) and [Rules mode](#rules-mode-the-built-in-rules-no-model).
- Rules mode brings you more than it should: on v9 it judged important-or-not right for 54 of 61 emails (89%), below our 95% target, and it missed one important email out of 44. The rules were frozen before v9 ran; the only rule added since is the order-to-fulfil kind after v11, which leaves v1 to v5 and v10 unchanged. With Gemini 4 Hydrogen it told you about every important email on the newest blind set and judged important-or-not right for 59 of 63 (94%), short of the 95% target by one email, every error towards telling you; see [Model mode](#model-mode-gemini-4-hydrogen).
- It reads one message at a time. It knows the threads of its own bookings, offers and questions, but it does not fetch the rest of any other thread.
- It reads times written in English ("Tuesday at 2pm PT", "Dec 3 10:00", ISO dates). A request with no concrete time gets three suggested slots.
- It books only on your primary calendar, during working hours (default 9 to 17, weekdays), up to 60 days ahead and up to 120 minutes long. It moves or cancels only events it created itself, and only for the person it booked them with.
- After it offers times, the sender's answer ("the second one", "Thursday 9 works", "how about Friday at 4 instead?") is booked if it is free; "none of those work" gets a new round, up to three; it sends one follow-up at most. An unclear answer ("thanks, I'll check") changes nothing and the holds stay until they lapse.
- Holds are real tentative events on your calendar, marked as Steward's, with no guests. Other people who can see your calendar see them as busy until they are confirmed or released.
- It replies only to allowlisted senders, or to a stranger after the owner answers BOOK or PROPOSE. Anyone else's request is labelled `NeedsYou` and the owner is asked.
- The egress limit is enforced inside the Python process, not by a firewall. Run it in a container or behind an OS firewall for a hard boundary.
- Hidden-text detection reads inline styles and the `hidden` attribute, not stylesheet classes.
- A read that fails (the stop-email check, listing new mail, a calendar lookup) is not a tool call, so no per-run breaker counts it: the run ends with an error and no kill report. The worker sorts the failure (a refused sign-in stops at once; anything else backs off and stops after five in a row) and raises an alert, so you hear about it, but the run's remaining emails wait for the next run. See [tests/chaos/BREAKERS.md](../tests/chaos/BREAKERS.md).
- Google free/busy has no event titles, so a reason for an offered time names your other event by its hours, not its name.
- Which part of a domain an organisation owns (`acme.co.uk`, not `co.uk`) comes from a short built-in version of the Public Suffix List (`domains.py`), not the full List. An ending it does not know falls back to the last label, so two firms under that ending are read as one organisation.
- Replies are short fixed templates in plain text. It never forwards, deletes, downloads or sends attachments; those methods do not exist in the code.
- The rule-based classifier (mock mode without a key) is much weaker than the model. It exists so the pipeline can be checked for free.
- Retries are safe because every send carries a fixed `Message-ID` that Steward looks up in Sent before it tries again. This relies on Gmail keeping the `Message-ID` Steward sets, which it does for messages sent through the API. A send that still fails after every retry is not tried again on a later run: the email gets `NeedsYou`, the digest says what failed, and any holds placed for an offer that never went out are released on the next start. Failed polls are retried with backoff, and the agent stops after five in a row.
- The sandbox week and the chaos suite run in mock mode with the rule-based classifier. They test the pipeline, the state machine, the guards and recovery, not how well a real model reads real mail; the exam sets and the red-team runs with a model cover that. The week's people are scripted, so they always answer in words the rule-based classifier reads.
