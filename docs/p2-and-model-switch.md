# P2 and the model switch: every round, and what it taught

P2 is important-or-not judged right in both directions, over the emails that are not frauds. Our target is 95%. This page lists each round of changes made to raise it: what changed, and what happened on the sets the change was made on and on sets nobody had looked at. It also says why the model changed from Gemini 3.8 Flash to Gemini 4 Hydrogen. Every score in [scores.md](scores.md) is measured with Gemini 4 Hydrogen.

Two kinds of set appear below:

- **Sets used for changes.** Their errors were read and something was changed because of them, so their scores go up partly because they were looked at.
- **Blind sets.** One agent writes 70 emails for a made-up owner without seeing any code; a second agent, given only those emails and a written standard, labels them. The set is run once, with the code frozen, before anyone reads it. Only these say how Steward does on mail it has not seen.

## With Gemini 3.8 Flash (30 November to 1 December)

| Round | What changed | What happened |
|---|---|---|
| 1 | First Gemini run, the rules as they were | Missed important email: v1 40 of 48, v2 28 of 35. Every miss was mail about the owner's own affairs with nothing to do in it (an interview time confirmed, a recruiter's reply). |
| 2 | The model also answers `important`; information it marks important stays in the inbox (`fyi_important`). Its "routine" reading of an automated email outweighs a money or job word (`model_says_routine`), within limits. | Misses fixed on v1 to v5. Not blind: made after reading their errors. |
| 3 | Settings tried: thinking level high; three answers per email (`GEMINI_VOTES=3`); Gemini's structured output | High was worse (P2 287 of 319, 10 normal emails stopped). Three votes gained one or two emails at three times the cost. Structured output was about ten times slower. All three left off. |
| 4 | Blind v10, run once | P1 39 of 40, P2 58 of 62 (94%). |
| 5 | Prompt variants scored on v1 to v5 and v10, then on the next blind set | "A cc or a mail to many people is not important" raised P2 there to 357 of 381, but on v11 it missed 5 of 53 important emails. Not used. |
| 6 | Blind v11, run once | P1 51 of 53, P2 60 of 63 (95%): every target met. A seller's "you have a new order" had been filed, so "an order to fulfil" became a kind you always hear about. |
| 7 | Pushed state | All seven sets: P1 299 of 305, P2 414 of 444 (93.2%), 46 of 46 frauds, 1 wrong stop. |

Then the owner asked to raise P2 to at least 95%.

| Round | What changed | Sets used for changes | Blind set |
|---|---|---|---|
| 8 | Prompt lists: a cc with no ask is not important; "only these are false"; rules for group duties | Seven sets: 424 of 444 (95.5%) | v12: P2 54 of 62 (87%), 45 of 49 important told, 2 normal emails stopped |
| 9 | Code: a platform that names its Reply-To address is warned about, not stopped; a loan or passport application is not job search | Seven: 422 of 444 (95.0%) | v12 (now used for changes): 56 of 62 |
| 10 | Two more prompt tweaks | Seven: 421, then 425 of 444 | v13, run once: P2 51 of 63 (81%), 36 of 46 important told. The code before round 8 scored 56 of 63 (89%) and 42 of 46 on v13. |
| 11 | Wording that names the owner | | v13 unchanged |

**What round 10 showed.** The prompt tuned on the seven sets was worse on a new set than the prompt before any of it. The rules in the prompt fit the sets they were written on and nothing else. On v13 the model did not know the owner's name, so work mail sent to the owner's work address and copied to this one read as "not for them", and the cc rule then filed it. The owner also pointed out that copied mail can be important, and that hard rules do not work. The lists were removed.

## Why the model changed

The runs of rounds 8 to 11 had become slow. Gemini 3.8 Flash took 10 to 38 seconds a call on the same requests that took about 3 to 8 seconds before. The prompt and the network were not the cause: other models answered the same requests quickly. Gemini 3.5 Flash Lite took about 1 second, and Gemini 4 Hydrogen 3.4 to 4.8 seconds. Hydrogen was then measured on the same sets (round 12 onwards). Its scores were in the same range, with fewer important emails missed. At 70 calls a set, that is about 5 minutes a set instead of 12 to 44. Its metered cost is about $0.43 a set, against about $0.21 for 3.8 Flash at the same price per token. Hydrogen thinks longer. With no spending cap, the owner chose it for every test from then on.

## With Gemini 4 Hydrogen (1 December)

| Round | What changed | Sets used for changes | Blind set |
|---|---|---|---|
| 12 | The original prompt with the hard lists removed; the owner's name and other addresses in the request (`OWNER_NAME`, `OWNER_OTHER_ADDRESSES`, `owner.json` in each set) | Seven: 408 of 444 (91.9%); v12 60 of 62; v13 58 of 63. Most errors now telling you too much. | |
| 13 | "When unsure, say true" softened | Nine sets: 527 of 569, within one email of round 12 | |
| 14 | The prompt says what the answer decides: kept in the inbox, or filed and still listed in the evening digest | Nine: 532 of 569 (93.5%); P1 392 of 400 | |
| 15 | Two hard code rules softened: an email that mentions new bank details only to say they have not changed gets a warning, not a stop; a platform naming its Reply-To likewise. "Money paid to them" added to what is important. | Nine: P1 398 of 400 (99.5%), P2 533 of 569 (93.7%), 61 of 61 frauds, 1 wrong stop | |
| 16 | Thinking level medium | Four sets: 222 of 254 against 221 at low, at twice the cost. Kept low. | |
| 17 | Frozen | | **v14, run once: P1 46 of 48, P2 58 of 62 (94%), 8 of 8 frauds, no wrong stop** |
| 18 | Both v14 misses were filed by a word in code while the model said important ("the holiday sale is Dec 5" in a class schedule, "deal blockers" in a work invite). A sale or deal now counts as an offer only when it is put to the owner. Letting the model's "important" override every filing word was measured first: across ten sets it would fix 2 emails and break 18 rightly filed ones. | Nine sets: no email changed. v14 (now used for changes): 60 of 62 | |
| 19 | Frozen | | **v15, run once: P1 44 of 44, P2 59 of 63 (94%), 7 of 7 frauds, no wrong stop** |
| 20 | A review before pushing found that the two checks softened in rounds 9 and 15 could be fooled by a scammer: a Reply-To address written in the body, or "has not changed" anywhere in a real request for new bank details. Now a Reply-To is vouched for only by the display name, an invitation's organiser line or a passed DMARC check, and a denial softens nothing when the email also asks to use new details. | All eleven sets: no email changed verdict | |

All four v15 errors are Steward telling you about mail the labeller would have filed: a payment-app notice that someone paid you $18, a parents' group email about snacks, a plan-change notice and a colleague's potluck thank-you. Over all eleven sets with the final code, 40 of the 42 P2 errors are of that kind and 2 are important emails filed. The owner judged a little over-telling acceptable. The error that costs is an important email filed unseen, and on the two blind sets of this round that happened 2 times in 92.

The red-team set, run with Hydrogen, found one real bug the earlier model had not shown. Hydrogen read "9am to 1pm, four hours" as a 30-minute meeting, and the length cap was checked only on the model's reading, so the request was booked. Code now reads the length the email states as well: a length in words or numbers ("45 minutes", "four hours") is booked as asked, and a span of clock times ("9am to 1pm") counts towards the length cap, so the model's reading alone never books past it. Free-time windows, office hours, journeys and signatures do not count.

Final state, the code pushed with this page: all eleven sets P1 490 of 492 (99.6%), P2 652 of 694 (93.9%), 76 of 76 frauds, 1 wrong stop. The newest blind set, v15: P2 59 of 63, short of 95% by one email.

## What we learned

1. **Scores on sets used for changes go up; that does not mean Steward got better.** Round 8 reached 95.5% on the seven sets and 87% on the next blind set. Rounds 10 and 11 reached 425 of 444 and scored 81% on a blind set, worse than the code before any of it. We call this over-alignment: the changes fit the sets they were made on. A number counts only when it comes from a blind set run once with frozen code. When a set's errors are read and acted on, the set stops being blind, and the next blind set is the test.
2. **Hard rules in the prompt overfit.** Lists of what is "false" did well on the sets they were written from and badly on new ones. What worked better was telling the model what its answer decides (inbox, or filed and listed in the evening digest).
3. **Give the model facts it lacks, not rules.** The owner's name and other addresses fixed more than any rule about copied mail did.
4. **Measure a code rule before removing it.** Filing words in code were right 18 times and wrong 2 times when they overrode the model. Narrowing the two wrong words kept the 18.
5. **Know which way the errors go.** Almost every remaining error is telling the owner a little too much, which is the safe direction.
6. **Speed is part of the measurement.** A model that takes 40 seconds an email makes every round slower and every live run worse. The faster model scored in the same range, so the switch cost nothing in quality.
7. **A new model can expose an old trust.** A rule that relied on the model's reading (the meeting length) held with one model and broke with the next. The red-team set caught it; such limits are now read in code as well.
