# Live check

`python scripts/live_check.py --account ADDRESS` checks Steward against a real Gmail and Calendar test account
in four steps (the address is asked for once and must be the account that is signed in);
`--mock` rehearses the same steps with a sandbox mailbox. `set.json` is the set of test emails (each with the
outcomes that count as right); they are dated on the day of the run and use addresses under `.example`, which
cannot receive mail.

| Step | What happens | What is checked |
|---|---|---|
| 1 seed | the set is imported into the inbox (Gmail's import call sends nothing) | nothing was sent |
| 2 shadow | a read-only pass over the set | it changed nothing; no important email would be missed |
| 3 draft | an unattended run with `STEWARD_REPLIES=draft` | each email's outcome; the drafts are for the two people with a key and nobody else; nothing sent but to you; no calendar entry has a guest; the trace replays |
| 4 send (`--partner ADDRESS`) | a run that really sends, to that one address | STOP in the undo window sends nothing; after Resume a cap of 2 lets 2 of 3 replies out |

`--cleanup` bins the test emails the check imported and deletes the drafts and calendar entries its own runs
wrote, each by its id; nothing else in the mailbox is touched. The report is
written to `.steward/live-check/RESULT.md`.

The latest result on a real account: [RESULTS.md](RESULTS.md).
