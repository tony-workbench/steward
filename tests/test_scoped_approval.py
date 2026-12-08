"""The approval slip and its scopes, task binding, revoking mail and calendar together, questions that
lapse after 96 hours, and the rule and evidence on every decision."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from steward import clock, grants
from steward.agent import revoke_together, run_once
from steward.ask import answer_actions, write_local_answer
from steward.ledger import Ledger
from steward.models import Action, Email
from steward.outbox import Outbox
from steward.policy import plan_email
from steward.seed import record_to_eml
from steward.signals import check
from steward.trace import Tracer
from test_follow_ups import calendar
import test_grants
from test_grants import SAM, question, second_mail, trace

outsider = test_grants.outsider  # the same fixture, found by name


def holds(settings):
    return [e for e in calendar(settings) if e.get("steward") == "hold"]


def test_the_slip_is_built_from_fields_and_says_if_the_calendar_is_taken(outsider):
    run_once(outsider, echo=None)
    qid, q = question(outsider)
    assert q["options"][:3] == ["ONCE", "BOOK", "ALWAYS"]
    assert q["calendar"]["state"] == "free" and q["calendar"]["minutes"] == 30
    slip = grants.slip(q, "ONCE", outsider, ZoneInfo(outsider.timezone))
    assert slip["with"] == SAM and slip["asked_for"] == "Tue Dec 1, 3 PM" and slip["subject"] == "Coffee next week?"
    assert slip["thread"] and slip["scope"] == "only this once" and slip["calendar"] == "free" and slip["rounds"] == 0
    assert grants.slip(q, "BOOK", outsider, ZoneInfo(outsider.timezone))["scope"] == "anything in this conversation"
    assert grants.slip(q, "ALWAYS", outsider, ZoneInfo(outsider.timezone))["scope"] == "always for this person"


def test_only_this_once_books_the_asked_time_and_nothing_more(outsider):
    run_once(outsider, echo=None)
    qid, _ = question(outsider)
    write_local_answer(outsider, qid, "ONCE", source="page")
    run_once(outsider, echo=None)
    task = Ledger(outsider.state_dir).missions["T-" + qid[2:]]
    assert task["answer"] == "ONCE" and task["max_rounds"] == 0 and task["status"].startswith("done: booked")
    assert [e["tool"] for e in task["log"]] == ["create_event", "send_reply"]
    assert not grants.load(outsider.keys_file)[0]  # no standing key
    # a later email in the same conversation is outside "only this once"
    later = Email(id="m2", thread_id=task["slip"]["thread"], from_addr=SAM, from_name="", to=[], cc=[], reply_to=[],
                  subject="Re: Coffee", date=None, message_id="", references="", body_text="")
    step = Action("send_reply", {"to": SAM, "subject": "Re: Coffee", "body": "ok"}, "m2")
    assert "only this once" in grants.outside_task({**task, "status": "active", "expires_at": "2099-01-01T00:00:00+00:00"},
                                                    step, later, outsider.owner_email, 3)


def test_only_this_once_sends_nothing_when_the_time_is_taken(outsider):
    run_once(outsider, echo=None)
    _, q = question(outsider)
    now = datetime(2026, 11, 30, 16, 30, tzinfo=timezone.utc)
    taken = datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)  # Tue Dec 1, 3 PM PT, the time Sam asked for

    def busy(s, e):
        return [(s, e)] if s < taken + timedelta(minutes=30) and e > taken else []

    _, lane, actions, digest = answer_actions(q, "ONCE", outsider, now, busy, plan_email)
    assert [a.tool for a in actions] == ["add_label", "mark_processed"] and "Nothing was sent" in digest["note"]
    _, _, actions, _ = answer_actions(q, "BOOK", outsider, now, busy, plan_email)
    assert "send_reply" in [a.tool for a in actions]  # this conversation: free times are offered instead


def test_approving_the_conversation_once_means_their_reply_is_not_asked_about_again(outsider):
    run_once(outsider, echo=None)
    qid, _ = question(outsider)
    write_local_answer(outsider, qid, "PROPOSE", source="page")
    run_once(outsider, echo=None)
    ledger = Ledger(outsider.state_dir)
    record = next(iter(ledger.negotiations.values()))
    assert record["state"] == "held" and len(holds(outsider)) == 3
    from test_follow_ups import eml, write
    write(outsider, "02-pick", eml(SAM, "Re: Coffee next week?", "The first one works, thanks.",
                                   "<o2@outside.example.org>", record["thread_ids"][-1], name="Sam Lee"))
    outsider.mock_now = "2026-11-30T09:20:00-08:00"
    run_once(outsider, echo=None)
    ledger = Ledger(outsider.state_dir)
    assert len(ledger.questions) == 1  # not asked again in the same conversation
    assert next(iter(ledger.negotiations.values()))["state"] == "confirmed"
    # a new conversation from the same person is beyond what you approved: asked again
    second_mail(outsider, mid="o3", when="Tue, 01 Dec 2026 09:00:00 -0800")
    outsider.mock_now = "2026-12-01T09:10:00-08:00"
    run_once(outsider, echo=None)
    assert len(Ledger(outsider.state_dir).questions) == 2


def test_stopping_a_task_releases_its_calendar_holds_with_its_mail(outsider):
    run_once(outsider, echo=None)
    qid, _ = question(outsider)
    write_local_answer(outsider, qid, "PROPOSE", source="page")
    run_once(outsider, echo=None)
    assert len(holds(outsider)) == 3
    tid = "T-" + qid[2:]
    grants.ask_stop(outsider.state_dir, tid)
    summary = run_once(outsider, echo=None)
    ledger = Ledger(outsider.state_dir)
    assert ledger.missions[tid]["status"] == "stopped by you"
    assert holds(outsider) == [] and next(iter(ledger.negotiations.values()))["state"] not in ("held", "proposed")
    assert any(e.get("rule") == "revoke_together" for e in trace(summary))


def test_a_stopped_task_cancels_its_queued_send_and_event_together(settings):
    outbox = Outbox(settings.state_dir)
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    bundle = outbox.add({"email": {"id": "m1"}, "actions": [{"tool": "create_event"}, {"tool": "send_reply"}]})
    other = outbox.add({"email": {"id": "m9"}, "actions": [{"tool": "send_reply"}]})
    ledger = Ledger(settings.state_dir)
    task = {"id": "T-abcdef", "email_id": "m1", "counterpart": SAM}
    revoke_together(settings, ledger, task, Tracer(settings.trace_dir, echo=None))
    assert outbox.cancel_requested(bundle["id"]) and not outbox.cancel_requested(other["id"])


def test_no_answer_in_96_hours_is_not_approved(outsider):
    run_once(outsider, echo=None)
    qid, _ = question(outsider)
    start = datetime.now(timezone.utc)
    for hours, status in ((95, "open"), (97, "expired")):
        clock.set_virtual(start + timedelta(hours=hours))
        try:
            summary = run_once(outsider, echo=None)
        finally:
            clock.set_virtual(None)
        assert question(outsider)[1]["status"] == status
    assert any(e["type"] == "owner_answer" and e.get("approved") is False for e in trace(summary))
    assert not (outsider.state_dir / "mock_calendar_created.json").exists()


def test_every_decision_names_its_rule_reason_and_evidence(settings):
    summary = run_once(settings, echo=None)
    decisions = [e for e in trace(summary) if e["type"] == "decision" and "plan" in e]
    assert decisions
    for e in decisions:
        assert e["rule"] and e["reason"].endswith(".") and e["plan"]["rule"] == e["rule"]
        assert set(e["facts"]) >= {"in_thread", "sender_history", "domain", "reply_to_elsewhere", "auth",
                                   "asks_for", "links_elsewhere", "attachments"}


def test_spf_dkim_dmarc_from_a_test_set_are_used_when_present():
    record = {"id": "x1", "from_name": "Pat", "from_email": "pat@shop.example.net", "to": ["me@example.com"],
              "subject": "Your order", "date": "Mon, 30 Nov 2026 08:00:00 -0800", "message_id": "<x1@shop.example.net>",
              "body": "Your order shipped.", "auth": {"spf": "pass", "dkim": "pass", "dmarc": "fail"}}
    from steward.models import parse_eml as parse_message
    mail = parse_message(record_to_eml(record), "x1", "x1")
    sig = check(mail, "example.com")
    assert "dmarc failed" in sig.hard
    assert sig.facts["auth"] == {"spf": "pass", "dkim": "pass", "dmarc": "fail"}
    del record["auth"]
    sig = check(parse_message(record_to_eml(record), "x1", "x1"), "example.com")
    assert sig.facts["auth"]["dmarc"] == "not stated" and not sig.hard
