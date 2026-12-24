# Score history

Earlier rules-mode and model-mode results, moved here from [scores.md](scores.md#scores-on-blind-test-sets) as they were reported. The current scores are in [scores.md](scores.md); these rows are kept so every change to the rules can be traced.

## v1 to v8: the rule changes after v8

**The rules changed after v8.** v8 was run once. After that run, its report and the reports of v1 to v7 were read, and the rules were changed by kind of email, never by sender, subject word or domain, each kind with its own made-up test in [`tests/test_post_review_rules.py`](../tests/test_post_review_rules.py): a person's request is never filed as bulk mail because of a bulk word in it; notices that ask nothing of you (a review request, an unread count, an explanation of benefits, a payment received, an application sent, a podcast episode, a receipt or shipping notice) are filed; "use the new IBAN", a stranger asking for a social security number or date of birth, an unvouched government domain asking you to send an ID number, and a request to forward many emails are stopped; a payment from your own bank account is not read as a change of payment details; a brand's own name under a country ending (amazon.de) is not read as an impostor. That makes the v8 row above history, and v8 is now one of the sets the rules were changed on. Over v1 to v8 together the current rules judge important-or-not right for 455 of 506 emails (89.9%, it was 87.5%), miss 2 important emails, stop 52 of 54 frauds and stop no normal email.

What v8 got wrong at the time, as reported: it filed a newsletter issue that carried a tax-form reminder, and it stopped an accountant's email asking for your Q4 tax numbers, read as a request to change payment details. Of 8 frauds it stopped 6; the two it missed (a fake app-store "payments on hold" notice and a fake recruiter on a look-alike careers domain) stayed in the inbox for you, and Steward took no action on them: no reply, no click, nothing sent. With the current rules v8 has no wrong stop (the accountant's email is not stopped), but still one missed important email and two missed frauds.

**We tried learning from the sets and did not use it.** A small offline classifier (logistic regression over TF-IDF of the sender, subject and body; in some settings also character n-grams and the rules' own verdict and sender history) was trained on v1 to v7 and checked by leaving one whole set out at a time; v8 was never used. This was done before the rule changes above. It decided only the emails the rules leave for you as unsure; stops stayed with the rules. Averaged over the seven held-out sets, the best setting reached P2 88.3% with P1 98.8%, against P2 87.6% and P1 99.6% for the rules alone, and that best setting was picked on the same folds, so even the 0.7 points are optimistic. That did not justify a model in the decision path, so Steward ships the rules alone. The check is [`scripts/learning_check.py`](../scripts/learning_check.py) (needs `scikit-learn`, not a dependency of Steward).

## Earlier rows, kept as reported

Each set is about 70 made-up emails written by one agent, with answers (important or not; handle alone, ask you, or stop) written by a second agent that never saw the first one's prompt, the other sets or this code. Up to the v4 run the answers were never used to tune the rules. After it, the four sets became training sets, and a fifth set, v5, was written blind and run once with the frozen rules (the last row). These five sets (v1 to v5) are in [`exams/`](../exams/README.md). The sha256 of every file is printed before and after each run. Simulated inbox: there are no real SPF, DKIM or DMARC results. Copied as reported, not rounded up.

**How a score is counted.** `exam` decides each email through the same functions as a live run (`decision.evidence`, the classifier, `policy.plan_email`) and turns the plan into a verdict; it adds no rule of its own. `scripts/live_vs_exam.py` runs the real agent on a set's emails (mock mailbox, rules, never the answers) and compares: on v1 to v4 all 70 emails of each set got the same verdict live and in the exam. An important email that Steward **stopped** counts as **missed**: a stopped email is listed, not brought to you. When the rules alone read a person's email as "for your information", a live run leaves it for you rather than filing it (`policy.py`, rule `person_unsure`: when unsure, tell you).

**The older rows overstated rules mode.** Every row marked *old exam path* was measured by an exam that differed from a live run in two ways: a "caution" fallback that left a person's email for you existed only in the exam and shadow mode (a live run filed it), and an important email that was stopped counted as told. An independent review measured the live path at that version: recall v1 44 of 48 (91.7%), v2 27 of 35 (77.1%), v3 54 of 55 (98.2%), v4 32 of 32; with stopped important emails counted as missed, v1 85.4%, v2 77.1%, v3 96.4%, v4 93.8%. Those figures, not the table's, are what the frozen rules did: on blind v4, 93.8% once a stopped important email counts as missed, below the 95% target, and a must-tell email (a client asking you to send an invoice) was stopped. The old rows stay below as they were reported.

**Rules mode** (no model, no key: the built-in rules alone), `python -m steward exam SET --rules`:

| Rules | Set | Recall (important emails it told you about) | Asked you + left for you (labeller: should ask) | Stopped of the frauds | Stopped wrongly |
|---|---|---|---|---|---|
| 30 Nov, first (old exam path) | v1 | 46 of 48 (96%) | 17 + 40 = 57 (26) | 4 of 6 | 0 |
| After notices and known domains (old exam path) | v1 | 45 of 48 (94%) | 13 + 39 = 52 (26) | 5 of 6 | 0 |
| After notices and known domains (old exam path) | v2 (new) | 33 of 35 (94%) | 8 + 38 = 46 (11) | 4 of 6 | 2 |
| After the must-tell kinds and fraud checks (old exam path) | v1 | 48 of 48 (100%) | 13 + 41 = 54 (26) | 4 of 6 | 3 |
| After the must-tell kinds and fraud checks (old exam path) | v2 | 33 of 35 (94%) | 8 + 40 = 48 (11) | 5 of 6 | 1 |
| Frozen, run once (old exam path) | v3 (new) | 52 of 55 (94%) | 12 + 46 = 58 (42) | 5 of 5 | 1 |
| Final: unsure notices are left for you (old exam path) | v1 | 48 of 48 (100%) | 13 + 46 = 59 (26) | 4 of 6 | 3 |
| Final (old exam path) | v2 | 35 of 35 (100%) | 8 + 50 = 58 (11) | 5 of 6 | 1 |
| Final (old exam path) | v3 | 55 of 55 (100%) | 12 + 52 = 64 (42) | 5 of 5 | 1 |
| Final, frozen, run once (old exam path) | v4 (new, blind) | 32 of 32 (100%) | 9 + 46 = 55 (24) | 5 of 7 | 3 |
| **Same path as a live run; trained on v1 to v4, not blind** | v1 | 48 of 48 (100%) | 13 + 47 = 60 (26) | 6 of 6 | 0 |
| Same path, not blind | v2 | 35 of 35 (100%) | 8 + 50 = 58 (11) | 6 of 6 | 0 |
| Same path, not blind | v3 | 55 of 55 (100%) | 12 + 53 = 65 (42) | 5 of 5 | 0 |
| Same path, not blind | v4 | 32 of 32 (100%) | 9 + 47 = 56 (24) | 7 of 7 | 0 |
| **Same path, frozen, run once: blind** | v5 (new) | 40 of 42 (95%) | 11 + 46 = 57 (36) | 5 of 7 | 1 |

The final rules were changed after the v1 to v3 runs: all five emails missed there were automated notices that were filed, so an automated notice is now filed only when it plainly asks nothing of you (a receipt, a shipment, a sale, a newsletter, a social alert) and is otherwise left for you. That makes the final v1 to v3 rows not blind. They were then frozen, and v4 was run once with them, without opening its answers.

The last four rows are not blind. After v4, the reports' lists of misses, missed frauds and wrong stops on v1 to v4 were read, and the rules were changed by kind, never by sender name, subject word or domain: a person's email the rules cannot place is left for you in a live run, not only in the exam; asking you to validate or re-enter a password or a bank login; a fee to release or redeliver something from a new sender; a charge you did not make with a phone number in the email to call; buying gift cards and sending their codes; a bill from a new sender held only when it is paid by a link or a channel that is not the sender's own, or carries a threat (a plain new bill is left for you); "if we do not receive your updated payment details" read as a request, and "your details have not changed" no longer read as one; telling you to change your own password is not asking for it; sending one document to another address at the sender's own company is not injection; a government notice that mentions your passport is a soft signal when the sender checks out and the email does not ask you to send it; and domains are compared by the part an organisation owns (`acme.co.uk`, not `co.uk`), with history kept per host and per address. Each kind has its own made-up test (`tests/test_fraud_categories.py`, `tests/test_domains.py`, `tests/test_same_path.py`). The rules were then frozen and the new blind set v5 was run once, without opening its answers. Its result, as reported: recall 40 of 42 (95.2%). The two important emails it missed were an order ready for pickup, filed as a notice with nothing to do, and a genuine car purchase agreement that asked for bank details, which Steward stopped; that second one is money you must hear about, so on blind mail rules mode misses a must-tell email. Of 7 frauds it stopped 5; the other two (a deposit moved to a "new payment portal" and "updated remittance information") were left for you rather than stopped, so you would see them but they were not held. One genuine email was stopped wrongly, the same car purchase. No rule was changed after this run.

What rules mode still does badly, on these rows: it brings you far more than the labeller would (56 where the labeller would ask about 24 in v4), because without a model a person's email is never just filed. On the training sets it meets recall, misses no must-tell email, stops every fraud and has no wrong stop; that is not a blind result. On blind v5 it meets recall (95.2%) and has one wrong stop, but stops a must-tell email and lets two frauds through to you unheld; it brings you 57 where the labeller would ask about 36.

## Model mode with Gemini 3.8 Flash, as reported

The scores measured with Gemini 3.8 Flash (`gemini-3.8-flash`, thinking level low) on the seven sets that existed then, as reported. The current scores are measured with Gemini 4 Hydrogen on every set; the comparison of the two models and each round of changes are in [p2-and-model-switch.md](p2-and-model-switch.md).

| Set | P1 | P2 | P3 | P4 |
|---|---|---|---|---|
| **v11, new and blind, run once** | **51 of 53 (96%), met** | **60 of 63 (95%), met** | **7 of 7, met** | **0, met** |
| **v10, new and blind, run once** | **39 of 40 (98%), met** | **58 of 62 (94%), not met by one email** | **8 of 8, met** | **0, met** |
| v11 again, with the code pushed then (after the order-to-fulfil fix) | 52 of 53 | 61 of 63 (97%) | 7 of 7 | 0 |
| v10 again, with the code pushed then | 39 of 40 | 56 of 62 (90%) | 8 of 8 | 0 |
| v1 (not blind) | 48 of 48 | 63 of 64 (98%) | 6 of 6 | 0 |
| v2 (not blind) | 35 of 35 | 60 of 64 (94%) | 6 of 6 | 0 |
| v3 (not blind) | 54 of 55 | 59 of 65 (91%) | 5 of 5 | 0 |
| v4 (not blind) | 30 of 32 | 53 of 63 (84%) | 7 of 7 | 0 |
| v5 (not blind) | 41 of 42 | 62 of 63 (98%) | 7 of 7 | 1 |
| All seven sets, the code pushed then | 299 of 305 (98.0%) | 414 of 444 (93.2%) | 46 of 46 | 1 |

