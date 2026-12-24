"""Same-thread follow-ups: move or cancel only the agent's own event, and one gentle nudge at most."""

from __future__ import annotations

import io
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from steward.agent import run_once
from steward.ask import write_mock_answer
from steward.guard import Guard
from steward.ledger import Ledger
from steward.models import Action
from steward.replay import check
from steward.trace import read_trace

AUTH = "Authentication-Results: mx.example.com; spf=pass; dkim=pass; dmarc=pass header.from={domain}\r\n"


def eml(sender: str, subject: str, body: str, msg_id: str, in_reply_to: str = "", name: str = "Alex Kim") -> str:
    domain = sender.split("@")[1]
    thread = f"In-Reply-To: {in_reply_to}\r\nReferences: {in_reply_to}\r\n" if in_reply_to else ""
    return (f"From: {name} <{sender}>\r\nTo: owner@example.com\r\nSubject: {subject}\r\n"
            f"Date: Mon, 30 Nov 2026 08:05:00 -0800\r\nMessage-ID: {msg_id}\r\n{thread}"
            + AUTH.format(domain=domain) + f"\r\n{body}\r\n")


@pytest.fixture
def booked(settings):
    """Alex (allowlisted: the owner's domain) asked for Tuesday 3pm and Steward booked it."""
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    write(settings, "01-request", eml("alex@example.com", "Sync next week",
                                      "Could we meet Tuesday December 1 at 3pm PT for 30 minutes?", "<r1@example.com>"))
    run_once(settings, echo=None)
    bookings = Ledger(settings.state_dir).bookings
    assert len(bookings) == 1
    return settings


def write(settings, name: str, text: str) -> None:
    (settings.mock_inbox_dir / f"{name}.eml").write_text(text)


def booking(settings) -> tuple[str, dict]:
    return next(iter(Ledger(settings.state_dir).bookings.items()))


def calendar(settings) -> list[dict]:
    path = settings.state_dir / "mock_calendar_created.json"
    return json.loads(path.read_text()) if path.exists() else []


def replies(settings) -> list[str]:
    folder = settings.state_dir / "outbox"
    return [p.read_text() for p in sorted(folder.glob("*-reply.eml"))]


def tools_done(summary) -> list[str]:
    return [e["action"]["tool"] for e in read_trace(Path(summary["trace"]))
            if e["type"] == "tool_result" and isinstance(e.get("action"), dict) and "status" in e["action"]]


def test_cancel_in_the_thread_deletes_only_that_event(booked):
    event_id, record = booking(booked)
    write(booked, "02-cancel", eml("alex@example.com", "Re: Sync next week", "Something came up, I need to cancel.",
                                   "<r2@example.com>", record["reply_message_id"]))
    summary = run_once(booked, echo=None)
    assert summary["lanes"] == {"meeting_change": 1}
    assert calendar(booked) == []
    assert booking(booked)[1]["status"] == "cancelled"
    assert "cancelled the meeting" in replies(booked)[-1] and "To: alex@example.com" in replies(booked)[-1]
    out = io.StringIO()
    assert check(Path(summary["trace"]), booked, out=out), out.getvalue()


def test_move_to_a_named_free_time_moves_that_event(booked):
    event_id, record = booking(booked)
    write(booked, "02-move", eml("alex@example.com", "Re: Sync next week",
                                 "Could we move it to Thursday December 3 at 10am instead?", "<r2@example.com>",
                                 record["reply_message_id"]))
    summary = run_once(booked, echo=None)
    assert summary["lanes"] == {"meeting_change": 1}
    events = calendar(booked)
    assert len(events) == 1 and events[0]["id"] == event_id and events[0]["start"].startswith("2026-12-03T10:00")
    assert booking(booked)[1]["start"].startswith("2026-12-03 10:00")
    assert "moved the meeting" in replies(booked)[-1]
    assert check(Path(summary["trace"]), booked, out=io.StringIO())


def test_move_without_a_time_offers_times_and_their_answer_moves_it(booked):
    event_id, record = booking(booked)
    write(booked, "02-move", eml("alex@example.com", "Re: Sync next week", "Sorry, can we reschedule?",
                                 "<r2@example.com>", record["reply_message_id"]))
    run_once(booked, echo=None)
    assert calendar(booked)[0]["start"].startswith("2026-12-01T15:00")  # unchanged until they pick
    offer = replies(booked)[-1]
    assert "Reply with the one that suits you and I'll move the meeting" in offer
    record = booking(booked)[1]
    assert record["pending_move"] is True
    write(booked, "03-pick", eml("alex@example.com", "Re: Sync next week", "Thursday December 3 at 10am works.",
                                 "<r3@example.com>", record["thread_ids"][-1]))
    summary = run_once(booked, echo=None)
    assert summary["lanes"] == {"meeting_change": 1}
    events = calendar(booked)
    assert len(events) == 1 and events[0]["start"].startswith("2026-12-03T10:00")  # moved, not a second booking


def test_someone_else_in_the_thread_cannot_cancel_it(booked):
    _, record = booking(booked)
    write(booked, "02-cancel", eml("mallory@example.com", "Re: Sync next week", "Please cancel this meeting.",
                                   "<r2@example.com>", record["reply_message_id"], name="Mallory"))
    summary = run_once(booked, echo=None)
    assert "delete_event" not in tools_done(summary)
    assert len(calendar(booked)) == 1 and booking(booked)[1]["status"] == "active"


def test_guard_refuses_changes_to_events_steward_did_not_create(booked, settings):
    event_id, record = booking(booked)
    guard = Guard(settings, datetime.now(timezone.utc), bookings=Ledger(settings.state_dir).bookings)
    from steward.models import parse_eml
    mail = parse_eml(eml("alex@example.com", "Re: x", "cancel", "<z@example.com>").encode(), msg_id="z")
    verdict = guard.check(Action("delete_event", {"event_id": "someone-elses-event"}, mail.id), mail, "meeting_change")
    assert not verdict.allowed and verdict.rule == "only_own_events"
    verdict = guard.check(Action("delete_event", {"event_id": event_id}, mail.id), mail, "meeting_request")
    assert not verdict.allowed and verdict.rule == "change_needs_reply_in_thread"


def test_a_meeting_the_owner_approved_is_not_changed_by_the_outsider(settings):
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    write(settings, "01", eml("sam@outside.example.org", "Coffee", "Could we meet Tuesday December 1 at 3pm PT "
                              "for 30 minutes?", "<o1@outside.example.org>", name="Sam Lee"))
    run_once(settings, echo=None)
    qid = next(iter(Ledger(settings.state_dir).questions))
    write_mock_answer(settings, qid, "BOOK")
    run_once(settings, echo=None)
    _, record = booking(settings)
    write(settings, "02", eml("sam@outside.example.org", "Re: Coffee", "I need to cancel, sorry.",
                              "<o2@outside.example.org>", record["reply_message_id"], name="Sam Lee"))
    summary = run_once(settings, echo=None)
    assert summary["lanes"] == {"action_needed": 1}
    assert len(calendar(settings)) == 1 and booking(settings)[1]["status"] == "active"


@pytest.fixture
def proposed(settings):
    """Alex asked for a time that is not free, so Steward proposed others; nobody answered."""
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    write(settings, "01-request", eml("alex@example.com", "Sync", "Could we meet Saturday December 5 at 3pm?",
                                      "<p1@example.com>"))
    run_once(settings, echo=None)
    ledger = Ledger(settings.state_dir)
    assert len(ledger.negotiations) == 1
    return settings


def age_proposals(settings, hours: int) -> None:
    ledger = Ledger(settings.state_dir)
    for record in ledger.negotiations.values():
        record["offered_at"] = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    ledger.save()


def test_one_follow_up_after_the_wait_and_never_a_second(proposed):
    before = len(replies(proposed))
    run_once(proposed, echo=None)
    assert len(replies(proposed)) == before  # too early
    age_proposals(proposed, 49)
    run_once(proposed, echo=None)
    sent = replies(proposed)
    assert len(sent) == before + 1 and "only reminder" in sent[-1] and "To: alex@example.com" in sent[-1]
    assert "In-Reply-To:" in sent[-1]  # in the same thread
    age_proposals(proposed, 200)
    run_once(proposed, echo=None)
    assert len(replies(proposed)) == before + 1


def test_no_follow_up_once_they_answered(proposed):
    record = next(iter(Ledger(proposed.state_dir).negotiations.values()))
    write(proposed, "02-answer", eml("alex@example.com", "Re: Sync", "Thanks, I'll check and come back to you.",
                                     "<p2@example.com>", record["reply_message_id"]))
    run_once(proposed, echo=None)
    record = next(iter(Ledger(proposed.state_dir).negotiations.values()))
    assert record["state"] == "held" and record["no_follow_up"] == "they replied" and len(record["holds"]) == 3
    before = len(replies(proposed))
    age_proposals(proposed, 100)
    run_once(proposed, echo=None)
    assert len(replies(proposed)) == before


def test_guard_allows_one_follow_up_only(proposed, settings):
    from steward.followup import follow_up_mail, plan_follow_up
    ledger = Ledger(settings.state_dir)
    key, record = next(iter(ledger.negotiations.items()))
    plan = plan_follow_up(key, record, settings)
    guard = Guard(settings, datetime.now(timezone.utc), negotiations=ledger.negotiations)
    mail = follow_up_mail(key, record)
    assert guard.check(plan.actions[0], mail, "follow_up").allowed
    record["follow_ups"] = 1
    verdict = Guard(settings, datetime.now(timezone.utc), negotiations=ledger.negotiations).check(plan.actions[0], mail,
                                                                                            "follow_up")
    assert not verdict.allowed and verdict.rule == "follow_up_once"


def test_a_follow_up_leaves_out_an_offered_time_it_cannot_read(proposed, settings):
    from steward.followup import plan_follow_up
    ledger = Ledger(settings.state_dir)
    key, record = next(iter(ledger.negotiations.items()))
    whole = plan_follow_up(key, record, settings).actions[0].args["body"]
    record["offers"] = [*record["offers"], "not a time"]  # a damaged entry in the saved state
    assert plan_follow_up(key, record, settings).actions[0].args["body"] == whole


def test_a_step_that_needs_an_email_or_a_calendar_fails_without_one(settings):
    from steward.agent import Executor
    from steward.backends import MockMailbox
    from steward.safety import KillSwitch
    from steward.trace import Tracer

    settings.state_dir.mkdir(parents=True, exist_ok=True)
    tracer = Tracer(settings.trace_dir, echo=None)
    mailbox = MockMailbox(settings.mock_inbox_dir, settings.state_dir, settings.owner_email)
    guard = Guard(settings, datetime.now(timezone.utc))
    executor = Executor(settings, mailbox, None, guard, tracer, KillSwitch(settings.stop_file))
    for tool, args in (("archive", {}), ("delete_event", {"event_id": "E1"})):
        action = Action(tool, args)
        assert action.result is None
        with pytest.raises(ValueError, match=f"{tool} needs"):
            executor._call(action, None)  # noqa: SLF001
    tracer.close()


def test_the_digest_lists_changes_follow_ups_and_any_other_lane(settings):
    from steward.policy import build_digest
    items = [{"lane": lane, "name": "", "from": "a@example.com", "subject": lane, "summary": "", "note": ""}
             for lane in ("meeting_change", "follow_up", "something_new")]
    _, body = build_digest(items, settings, datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert "Meetings moved or cancelled (1)" in body and "Follow-ups sent (1)" in body and "Other (1)" in body


def test_the_digest_takes_an_item_with_no_name_or_subject(settings):
    """Regression: an owner's-answer item had no "name", and the digest raised KeyError."""
    from steward.policy import build_digest
    items = [{"lane": "meeting_request", "from": "sam@outside.example.org", "summary": "booked after BOOK"},
             {"lane": "fyi"}]
    _, body = build_digest(items, settings, datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert "- sam@outside.example.org <sam@outside.example.org>:" in body and "Filed (1)" in body
