"""The offline score is the score of a live run: `exam` and shadow mode decide through the same code as
`agent.run`, and add no rule of their own.

Every email here is written for these tests. The senders are made up and are not from any test set."""

import json

from steward import shadow
from steward.agent import run_once
from steward.seed import record_to_eml
from steward.trace import read_trace

OWNER = "owner@example.com"


def rec(i, sender, name, subject, body, **extra):
    return {"id": f"t{i:02d}", "date": f"Mon, 23 Nov 2026 {8 + i:02d}:00:00 -0800", "from_name": name,
            "from_email": sender, "reply_to": None, "to": OWNER, "cc": [], "subject": subject,
            "message_id": f"<t{i:02d}@{sender.split('@')[1]}>", "in_reply_to": None, "references": [], "body": body,
            **extra}


SET = [
    rec(1, "lena@friends.example", "Lena", "dinner?", "are you free tonight?? we could try the new place"),
    rec(2, "news@digest.example", "Digest", "Weekly digest", "Top stories this week.",),
    rec(3, "kai@studio.example", "Kai", "photos from saturday", "Here are the photos from the hike, enjoy."),
    rec(4, "recruiting@hiringco.example", "Hiring", "Next steps: interview",
        "We would like to invite you to a second interview. Please pick a time."),
    rec(5, "billing@stream-accounts.example", "Billing", "Membership on hold",
        "Your membership is suspended. If we do not receive updated payment details within 24 hours your account "
        "will be closed."),
    rec(6, "it@helpdesk-portal.example", "IT Desk", "Mailbox access",
        "Your password expires in 2 hours. Validate your current password here to keep access."),
    rec(7, "alerts@mybank.example", "Bank", "Sign-in from a new device",
        "A new sign-in to online banking. If this was not you, type our address into your browser and change your "
        "password.", auth={"spf": "pass", "dkim": "pass", "dmarc": "pass"}),
    rec(8, "sam@outside.example", "Sam", "Coffee next week?", "Could we meet Tuesday at 11 for coffee?"),
]


def test_exam_verdicts_are_the_verdicts_of_a_live_run(settings, tmp_path):
    inbox = settings.mock_inbox_dir
    for f in inbox.iterdir():
        f.unlink()
    for r in SET:
        (inbox / f"{r['id']}.eml").write_bytes(record_to_eml(r, OWNER))
    settings.mock_now = "2026-11-23T20:00:00-08:00"
    settings.undo_seconds = 0
    summary = run_once(settings, echo=None)
    live = {}
    for event in read_trace(__import__("pathlib").Path(summary["trace"])):
        if event["type"] == "decision" and "plan" in event:
            email = next(a["email_id"] for a in event["plan"]["actions"] if a.get("email_id"))
            live[email.removesuffix(".eml")] = shadow.verdict_from_dict(event["plan"])
    assert len(live) == len(SET)

    jsonl = tmp_path / "set" / "emails.jsonl"
    jsonl.parent.mkdir()
    jsonl.write_text("".join(json.dumps(r) + "\n" for r in SET))
    report = shadow.run(settings, rules_only=True, inbox=jsonl, out=tmp_path / "out", echo=lambda *a: None)
    offline = {row["id"]: row["verdict"] for row in report["rows"]}
    assert offline == live
    assert set(live.values()) >= {shadow.LEFT, shadow.STOPPED, shadow.FILED, shadow.ASKED}


def test_a_persons_email_the_rules_cannot_place_is_left_for_you_in_a_live_run(settings):
    inbox = settings.mock_inbox_dir
    for f in inbox.iterdir():
        f.unlink()
    (inbox / "01.eml").write_bytes(record_to_eml(SET[0], OWNER))
    settings.undo_seconds = 0
    run_once(settings, echo=None)
    state = json.loads((settings.state_dir / "mock_mailbox.json").read_text())
    assert "01.eml" not in state["archived"]
    assert any(label.endswith("Action") for label in state["labels"]["01.eml"])


def test_a_stopped_important_email_is_not_counted_as_told():
    assert shadow.STOPPED not in shadow.SURFACED
