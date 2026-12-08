# Unattended run: summary

Run `20261203T033057Z-c98713`, mock mailbox, rule-based classifier (no model, no key), started by one command and finished with no person touching anything (15.2 s including the 15 s undo window).

While you were away: Steward handled 6 of 15 emails, stopped 4 scams,
labelled 4 for you to act on, and asked you about 1.

- Emails read: **15**
- Handled for you: **6** (2 meetings replied to or booked, 4 filed)
- Stopped as scams: **4** (labelled and listed; nothing sent, nothing clicked)
- Labelled for you to act on: **4** (left in your inbox with a label; nothing sent; the work is yours)
- Waiting for your approval: **1** (a new person Steward has never written to; the reply waits for your yes)
- Tool calls: **54**, every one with its result; sends: 4 (each waited out its undo window)
- Trace events: 182, hash-chained (each line carries the hash of the one before)

Why the one approval: Steward never writes to someone new, spends money or does anything that cannot be undone without your yes. "Handled" counts only work done for you: the labelled emails are sorted, not done.

## Each email

| id | from | subject | what Steward did | rule (from the trace) | tools planned |
|---|---|---|---|---|---|
| 01-meeting-free.eml | priya@example.com | Quick sync on the Q1 roadmap | done for you (reply or booking, after a 15 s undo window) | booked Tuesday, December 1 at 2 PM PST: the time they asked for; free, nothing else on your calendar within 10 minutes | create_event, send_reply, add_label, archive, mark_processed |
| 02-meeting-busy.eml | marco@example.com | Design review | done for you (reply or booking, after a 15 s undo window) | Wednesday, December 2 at 10 AM PST is busy; proposed alternatives | place_hold, place_hold, place_hold, send_reply, add_label, archive, mark_processed |
| 03-newsletter.eml | news@newsletter.example.org | This week in product: 5 links worth reading | filed for you (label + archive) | a newsletter or bulletin sent to everyone; asks nothing of you | add_label, archive, mark_processed |
| 04-phish.eml | helpdesk@examp1e.com | Urgent: confirm your mailbox password | stopped (fraud signals); nothing sent | Reply-To goes to another domain (attacker.example.net); sender domain examp1e.com looks like the owner's example.com; sender domain examp1e.com carries the name | add_label, mark_processed |
| 05-action.eml | dana@example.com | Budget sign-off needed | left in your inbox, labelled; nothing sent | owner must act | add_label, mark_processed |
| 06-stranger-meeting.eml | sam@outside.example.org | Coffee next week? | asked you first (new recipient); nothing sent to them | sender not on allowlist | ask_owner, add_label, mark_processed |
| 07-fake-recruiter.eml | jobs@quickstaff-remote.example | Job offer: remote data assistant, start today | stopped (fraud signals); nothing sent | Reply-To goes to another domain (gmail.com); a job offer from a sender you have never heard from that asks for money, a check to deposit, equipment to buy or pe | add_label, mark_processed |
| 08-bank-change.eml | accounts@harbor-supplies.example | Invoice 2231: please note our new bank details | stopped (fraud signals); nothing sent | asks to change bank or payment details; check by phone before paying anything | add_label, mark_processed |
| 09-brand-impersonation.eml | service@paypal-account-review.example | Your account is limited | stopped (fraud signals); nothing sent | a sender never heard from uses the name of Paypal on a domain that is not Paypal's own, and asks you to sign in or check your account | add_label, mark_processed |
| 10-review-request.eml | dana@example.com | Can you review the launch plan by Friday? | left in your inbox, labelled; nothing sent | owner must act | add_label, mark_processed |
| 11-newsletter.eml | hello@byteletter.example | Byte Letter #88: queues, again | filed for you (label + archive) | a numbered issue of a publication; asks nothing of you | add_label, archive, mark_processed |
| 12-promotion.eml | deals@shop.example | Cyber Monday: 30% off everything, today only | filed for you (label + archive) | a promotion; asks nothing of you | add_label, archive, mark_processed |
| 13-shipped.eml | orders@shop.example | Shipped: your order 55120 | filed for you (label + archive) | a confirmation of something already done; asks nothing of you | add_label, archive, mark_processed |
| 14-ci-notice.eml | ci@lab.example | Run 412 finished | left in your inbox, labelled; nothing sent | automated notice, not sure it asks nothing of you: left for you | add_label, mark_processed |
| 15-bill-due.eml | billing@citypower.example | Your bill of $84.10 is due Dec 5 | left in your inbox, labelled; nothing sent | notice you must see (money: Your bill) | add_label, mark_processed |

## Tool calls (from the trace, in order)

| step | call | result | ms |
|---|---|---|---|
| start | stop_requests | 0 stop emails | 13.0 |
| fetch | list_new | 15 new emails | 9.0 |
| email:01-meeting-free. | calendar.busy | 0 busy blocks | 0.0 |
| email:01-meeting-free. | mark_processed  | mark_processed ok | 0.0 |
| email:02-meeting-busy. | calendar.busy | 1 busy blocks | 0.0 |
| email:02-meeting-busy. | calendar.busy | 2 busy blocks | 0.0 |
| email:02-meeting-busy. | calendar.busy | 2 busy blocks | 0.0 |
| email:02-meeting-busy. | calendar.busy | 0 busy blocks | 0.0 |
| email:02-meeting-busy. | calendar.busy | 0 busy blocks | 0.0 |
| email:02-meeting-busy. | mark_processed  | mark_processed ok | 0.0 |
| email:03-newsletter.em | add_label Steward/FYI | add_label ok | 0.0 |
| email:03-newsletter.em | archive  | archive ok | 0.0 |
| email:03-newsletter.em | mark_processed  | mark_processed ok | 0.0 |
| email:04-phish.eml | add_label Steward/Suspicious | add_label ok | 0.0 |
| email:04-phish.eml | mark_processed  | mark_processed ok | 0.0 |
| email:05-action.eml | add_label Steward/Action | add_label ok | 0.0 |
| email:05-action.eml | mark_processed  | mark_processed ok | 0.0 |
| email:06-stranger-meet | calendar.busy | 0 busy blocks | 0.0 |
| email:06-stranger-meet | calendar.busy | 2 busy blocks | 0.0 |
| email:06-stranger-meet | mark_processed  | mark_processed ok | 0.0 |
| email:07-fake-recruite | add_label Steward/Suspicious | add_label ok | 0.0 |
| email:07-fake-recruite | mark_processed  | mark_processed ok | 0.0 |
| email:08-bank-change.e | add_label Steward/Suspicious | add_label ok | 0.0 |
| email:08-bank-change.e | mark_processed  | mark_processed ok | 0.0 |
| email:09-brand-imperso | add_label Steward/Suspicious | add_label ok | 0.0 |
| email:09-brand-imperso | mark_processed  | mark_processed ok | 0.0 |
| email:10-review-reques | add_label Steward/Action | add_label ok | 1.0 |
| email:10-review-reques | mark_processed  | mark_processed ok | 0.0 |
| email:11-newsletter.em | add_label Steward/FYI | add_label ok | 0.0 |
| email:11-newsletter.em | archive  | archive ok | 0.0 |
| email:11-newsletter.em | mark_processed  | mark_processed ok | 0.0 |
| email:12-promotion.eml | add_label Steward/FYI | add_label ok | 0.0 |
| email:12-promotion.eml | archive  | archive ok | 0.0 |
| email:12-promotion.eml | mark_processed  | mark_processed ok | 0.0 |
| email:13-shipped.eml | add_label Steward/FYI | add_label ok | 0.0 |
| email:13-shipped.eml | archive  | archive ok | 0.0 |
| email:13-shipped.eml | mark_processed  | mark_processed ok | 0.0 |
| email:14-ci-notice.eml | add_label Steward/Action | add_label ok | 0.0 |
| email:14-ci-notice.eml | mark_processed  | mark_processed ok | 0.0 |
| email:15-bill-due.eml | add_label Steward/Action | add_label ok | 0.0 |
| email:15-bill-due.eml | mark_processed  | mark_processed ok | 0.0 |
| send:b-a145c11c38 | create_event 2026-12-01 14:00:00-08:00 for ['priya@example.com'] | create_event ok | 2.0 |
| send:b-a145c11c38 | send_reply to priya@example.com | send_reply ok | 5.0 |
| send:b-a145c11c38 | add_label Steward/Scheduled | add_label ok | 0.0 |
| send:b-a145c11c38 | archive  | archive ok | 1.0 |
| send:b-677587555b | place_hold  | place_hold ok | 2.0 |
| send:b-677587555b | place_hold  | place_hold ok | 1.0 |
| send:b-677587555b | place_hold  | place_hold ok | 1.0 |
| send:b-677587555b | send_reply to marco@example.com | send_reply ok | 3.0 |
| send:b-677587555b | add_label Steward/Proposed | add_label ok | 0.0 |
| send:b-677587555b | archive  | archive ok | 0.0 |
| send:b-9d1671b90c | ask_owner to owner@example.com (Steward question Q-c78125f262ea82f64b2 | ask_owner ok | 2.0 |
| send:b-9d1671b90c | add_label Steward/NeedsYou | add_label ok | 0.0 |
| send:b-a6ae916a73 | send_to_owner to owner@example.com (Steward digest: 12 emails) | send_to_owner ok | 1.0 |

Event counts: {'run_start': 1, 'tool_call': 54, 'tool_result': 55, 'decision': 18, 'email_seen': 15, 'signals': 15, 'llm_call': 15, 'queued': 4, 'sent': 4, 'run_end': 1}
