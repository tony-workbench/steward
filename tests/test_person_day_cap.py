"""One person gets at most MAX_REPLIES_PER_PERSON_PER_DAY replies in any 24 hours, across runs and conversations."""

import json
from datetime import timedelta

from steward.config import Settings
from steward.guard import Guard
from steward.ledger import Ledger
from steward.models import Action
from tests.helpers import NOW, mail


def reply(m):
    return Action("send_reply", {"to": m.from_addr, "subject": "Re: Quick sync", "body": "Tuesday at 2 PM works."}, m.id)


def settings(**kw):
    return Settings(mode="mock", llm="mock", owner_email="owner@example.com", allowlist=["priya@example.com"],
                    max_replies_per_person_per_day=2, **kw)


def test_the_reply_over_the_cap_is_refused_and_an_older_one_no_longer_counts(tmp_path):
    ledger = Ledger(tmp_path)
    guard = Guard(settings(), NOW, sent=ledger.sent)
    assert guard.check(reply(mail(msg_id="a")), mail(msg_id="a"), "meeting_request").allowed
    ledger.note_sent("priya@example.com", (NOW - timedelta(hours=30)).isoformat())  # yesterday: not counted
    ledger.note_sent("priya@example.com", (NOW - timedelta(hours=3)).isoformat())
    assert guard.check(reply(mail(msg_id="b")), mail(msg_id="b"), "meeting_request").allowed
    ledger.note_sent("priya@example.com", (NOW - timedelta(minutes=5)).isoformat())
    verdict = guard.check(reply(mail(msg_id="c")), mail(msg_id="c"), "meeting_request")
    assert not verdict.allowed and verdict.rule == "person_day_cap"


def test_another_person_is_not_affected_and_old_times_are_dropped(tmp_path):
    ledger = Ledger(tmp_path)
    for hours in (80, 2, 1):
        ledger.note_sent("priya@example.com", (NOW - timedelta(hours=hours)).isoformat())
    assert len(ledger.sent["priya@example.com"]) == 2  # the 80-hour-old one was dropped
    s = settings()
    s.allowlist.append("sam@example.com")
    other = mail(sender="Sam Lee <sam@example.com>", msg_id="d")
    assert Guard(s, NOW, sent=ledger.sent).check(reply(other), other, "meeting_request").allowed


def test_replies_let_through_earlier_in_the_same_run_count_before_the_ledger_knows_them(tmp_path):
    guard = Guard(settings(), NOW, sent=Ledger(tmp_path).sent)
    for name in ("a", "b"):
        m = mail(msg_id=name)
        assert guard.check(reply(m), m, "meeting_request").allowed
        guard.record(reply(m), m, "meeting_request")
    m = mail(msg_id="c")
    assert guard.check(reply(m), m, "meeting_request").rule == "person_day_cap"


def test_replies_an_earlier_run_left_in_the_undo_window_count(tmp_path):
    from steward.outbox import Outbox

    outbox, m = Outbox(tmp_path), mail(msg_id="a")
    (tmp_path / "outbox_queue.json").write_text(json.dumps(
        [{"id": f"b-{i}", "status": "queued", "actions": [reply(m).to_json()]} for i in range(2)]))
    assert outbox.replies_waiting(m.from_addr) == 2
    guard = Guard(settings(), NOW, sent=Ledger(tmp_path).sent, waiting=outbox.replies_waiting)
    assert guard.check(reply(m), m, "meeting_request").rule == "person_day_cap"


def test_a_queued_reply_is_checked_again_against_what_went_out_meanwhile(tmp_path):
    ledger = Ledger(tmp_path)
    for minutes in (1, 2):  # two replies went out after this one was queued
        ledger.note_sent("priya@example.com", (NOW + timedelta(minutes=minutes)).isoformat())
    m = mail(msg_id="c")
    assert Guard(settings(), NOW, sent=ledger.sent).check(reply(m), m, "meeting_request", counting=False).rule == "person_day_cap"
