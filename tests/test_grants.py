"""The authority layer on top of Gmail's OAuth (grants.py): the keys file, one-time permits that
expire, tasks you approve once, the Never list, and the key each step ran under."""

from __future__ import annotations

import io
import json
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from steward import clock, grants
from steward.agent import run_once
from steward.ask import local_answer, write_local_answer
from steward.guard import Guard
from steward.ledger import Ledger
from steward.models import Action, Email
from steward.replay import check as replay_check
from steward.trace import read_trace

OUTSIDER = ("From: Sam Lee <sam@outside.example.org>\r\nTo: owner@example.com\r\nSubject: Coffee next week?\r\n"
            "Date: Mon, 30 Nov 2026 08:05:00 -0800\r\nMessage-ID: <{mid}@outside.example.org>\r\n"
            "Authentication-Results: mx.example.com; spf=pass; dkim=pass; dmarc=pass header.from=outside.example.org\r\n"
            "\r\nHi, could we meet Tuesday December 1 at 3pm PT for 30 minutes?\r\n")
SAM = "sam@outside.example.org"


@pytest.fixture
def outsider(settings):
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    (settings.mock_inbox_dir / "01-outsider.eml").write_text(OUTSIDER.format(mid="o1"))
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    settings.undo_seconds = 0
    return settings


def question(settings):
    qid, q = next(iter(Ledger(settings.state_dir).questions.items()))
    return qid, q


def trace(summary):
    return read_trace(Path(summary["trace"]))


def second_mail(settings, mid="o2", when="Tue, 01 Dec 2026 09:00:00 -0800", ask="Wednesday December 2 at 2pm PT"):
    (settings.mock_inbox_dir / f"02-{mid}.eml").write_text(
        OUTSIDER.format(mid=mid).replace("Mon, 30 Nov 2026 08:05:00 -0800", when)
        .replace("Coffee next week?", "One more?").replace("Tuesday December 1 at 3pm PT", ask))


# ---------- the keys file

def test_keys_file_round_trip_until_off_and_never_wins(tmp_path):
    path = tmp_path / "keys.md"
    grants.add(path, "Ana@Example.com", "book", date(2026, 12, 31))
    grants.add(path, "example.net", "book")
    grants.add(path, "spam@example.org", "never")
    keys, problems = grants.load(path)
    assert problems == [] and [(k.who, k.kind, k.until) for k in keys] == [
        ("ana@example.com", "book", date(2026, 12, 31)), ("@example.net", "book", None),
        ("spam@example.org", "never", None)]
    assert path.stat().st_mode & 0o777 == 0o600 and "## Book without asking" in path.read_text()

    s = type("S", (), {})()
    s.keys_file, s.allowlist, s.env_allowlist, s.never = path, ["boss@example.com", "spam@example.org"], None, []
    assert grants.refresh(s, date(2026, 12, 1)) == []
    assert s.allowlist == ["boss@example.com", "ana@example.com", "@example.net"]  # Never beats the .env list
    assert s.never == ["spam@example.org"]
    grants.refresh(s, date(2027, 1, 1))  # Ana's key ended
    assert "ana@example.com" not in s.allowlist and s.env_allowlist == ["boss@example.com", "spam@example.org"]

    assert grants.turn_off(path, "@example.net") and "- off: @example.net" in path.read_text()
    grants.refresh(s, date(2026, 12, 1))
    assert "@example.net" not in s.allowlist
    grants.add(path, "@example.net", "never")  # one person is never on both lists
    assert [k.kind for k in grants.load(path)[0] if k.who == "@example.net"] == ["never"]
    assert grants.turn_off(path, "spam@example.org") and "spam@example.org" not in path.read_text()


def test_a_line_it_cannot_read_gives_no_key_and_is_reported(tmp_path):
    path = tmp_path / "keys.md"
    path.write_text("## Book without asking\n- not an address\n- ok@example.com until someday\n- a@b.co\n")
    keys, problems = grants.load(path)
    assert [k.who for k in keys] == ["a@b.co"] and len(problems) == 2


# ---------- permits

def _q(who):
    return {"email": {"from_addr": who}}


def test_a_permit_is_used_once_and_never_after_it_expires_or_you_said_no(tmp_path):
    ledger, reg = Ledger(tmp_path), tmp_path / "permits"
    now = datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc)
    permit = grants.issue_permit({}, "Q-aaaaaa", "BOOK", reg, now, minutes=10)
    assert grants.redeem(ledger, permit, "Q-aaaaaa", SAM, "BOOK", reg, _q(SAM), now + timedelta(minutes=2)) == (
        True, permit["permit"])
    again = grants.redeem(ledger, permit, "Q-aaaaaa", SAM, "BOOK", reg, _q(SAM), now + timedelta(minutes=3))
    assert again[0] is False and "already used" in again[1]

    late = grants.issue_permit({}, "Q-bbbbbb", "BOOK", reg, now, minutes=10)
    ok, why = grants.redeem(ledger, late, "Q-bbbbbb", SAM, "BOOK", reg, _q(SAM), now + timedelta(minutes=11))
    assert not ok and "expired" in why and ledger.permits[late["permit"]]["status"] == "expired"
    assert not grants.redeem(ledger, late, "Q-bbbbbb", SAM, "BOOK", reg, _q(SAM), now)[0]  # stays dead

    grants.refuse(ledger, "Q-cccccc", SAM, "IGNORE", now)
    fresh = grants.issue_permit({}, "Q-cccccc", "BOOK", reg, now)
    ok, why = grants.redeem(ledger, fresh, "Q-cccccc", SAM, "BOOK", reg, _q(SAM), now)
    assert not ok and "IGNORE" in why
    assert grants.redeem(ledger, {"permit": "made-up"}, "Q-dddddd", SAM, "BOOK", reg, _q(SAM), now) == (
        False, "no permit")


def test_a_permit_cannot_be_moved_to_another_question_person_or_answer_or_stretched(tmp_path):
    ledger, reg = Ledger(tmp_path), tmp_path / "permits"
    now = datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc)
    permit = grants.issue_permit({}, "Q-aaaaaa", "BOOK", reg, now, minutes=10)
    ok, why = grants.redeem(ledger, permit, "Q-bbbbbb", SAM, "BOOK", reg, _q(SAM), now)
    assert not ok and "issued for Q-aaaaaa" in why
    ok, why = grants.redeem(ledger, permit, "Q-aaaaaa", "evil@else.example", "BOOK", reg, _q(SAM), now)
    assert not ok and "not evil@else.example" in why
    ok, why = grants.redeem(ledger, permit, "Q-aaaaaa", SAM, "ALWAYS", reg, _q(SAM), now)
    assert not ok and "issued for BOOK" in why
    stretched = {**permit, "permit_expires_at": (now + timedelta(days=30)).isoformat()}
    ok, why = grants.redeem(ledger, stretched, "Q-aaaaaa", SAM, "BOOK", reg, _q(SAM), now + timedelta(minutes=11))
    assert not ok and "expired" in why  # the expiry is Steward's own record, not the copy handed in
    forged = {"permit": "P-" + "0" * 12, "permit_expires_at": (now + timedelta(days=1)).isoformat()}
    assert grants.redeem(ledger, forged, "Q-aaaaaa", SAM, "BOOK", reg, _q(SAM), now) == (False, "no permit")


def test_an_approval_opens_a_task_and_every_step_says_which_key_it_used(outsider):
    run_once(outsider, echo=None)
    qid, q = question(outsider)
    record = write_local_answer(outsider, qid, "BOOK", source="page")
    assert record["permit"].startswith("P-") and record["permit_expires_at"] > record["permit_issued_at"]
    summary = run_once(outsider, echo=None)
    ledger = Ledger(outsider.state_dir)
    task = ledger.missions["T-" + qid[2:]]
    assert task["counterpart"] == SAM and task["permit"] == record["permit"] and task["status"].startswith("done: booked")
    assert task["slip"]["with"] == SAM and task["slip"]["asked_for"] == "Tue Dec 1, 3 PM"
    assert [e["tool"] for e in task["log"]] == ["create_event", "send_reply"]
    assert ledger.permits[record["permit"]]["status"] == "used"
    calls = [e for e in trace(summary) if e["type"] == "tool_call" and e["action"]["tool"] in ("create_event", "send_reply")]
    assert calls and all(c["action"]["authority"] == task_key(task) for c in calls)

    # The same answer file again (a replay, or a copy kept by someone) gets nothing.
    answer = outsider.state_dir / "answers" / f"{qid}.json"
    ledger.questions[qid].update(status="open", seen=[])
    ledger.save()
    summary = run_once(outsider, echo=None)
    blocks = [e for e in trace(summary) if e["type"] == "guardrail_block" and e.get("rule") == "permit"]
    assert len(blocks) == 1 and "already used" in blocks[0]["reason"] and answer.exists()


def task_key(task):
    return f"task:{task['id']}"


def test_an_expired_permit_leaves_the_question_open_so_you_can_answer_again(outsider):
    run_once(outsider, echo=None)
    qid, _ = question(outsider)
    write_local_answer(outsider, qid, "BOOK", source="page")
    clock.set_virtual(datetime.now(timezone.utc) + timedelta(minutes=11))
    try:
        summary = run_once(outsider, echo=None)
    finally:
        clock.set_virtual(None)
    assert any(e.get("rule") == "permit" and "expired" in e["reason"] for e in trace(summary))
    qid, q = question(outsider)
    assert q["status"] == "open" and local_answer(outsider, qid) is None
    assert not (outsider.state_dir / "mock_calendar_created.json").exists()
    write_local_answer(outsider, qid, "BOOK", source="page")  # answering again works
    run_once(outsider, echo=None)
    assert question(outsider)[1]["status"] == "answered"


def test_always_writes_a_key_and_their_next_request_is_booked_without_asking(outsider):
    run_once(outsider, echo=None)
    qid, _ = question(outsider)
    write_local_answer(outsider, qid, "ALWAYS", source="page", days=30)
    run_once(outsider, echo=None)
    keys = grants.load(outsider.keys_file)[0]
    assert [(k.who, k.kind) for k in keys] == [(SAM, "book")] and keys[0].until is not None
    second_mail(outsider)
    outsider.mock_now = "2026-12-01T09:10:00-08:00"
    summary = run_once(outsider, echo=None)
    assert len(Ledger(outsider.state_dir).questions) == 1  # not asked again
    calls = [e for e in trace(summary) if e["type"] == "tool_call" and e["action"]["tool"] in grants.NEEDS_KEY]
    assert calls and all(c["action"]["authority"] == f"key:{SAM}" for c in calls)


def test_never_puts_them_on_the_never_list_and_replay_agrees(outsider):
    run_once(outsider, echo=None)
    qid, _ = question(outsider)
    write_local_answer(outsider, qid, "NEVER", source="page")
    run_once(outsider, echo=None)
    assert [(k.who, k.kind) for k in grants.load(outsider.keys_file)[0]] == [(SAM, "never")]
    assert Ledger(outsider.state_dir).permits[f"refused:{qid}"]["answer"] == "NEVER"
    second_mail(outsider)
    outsider.mock_now = "2026-12-01T09:10:00-08:00"
    summary = run_once(outsider, echo=None)
    decided = [e for e in trace(summary) if e["type"] == "decision" and e.get("plan", {}).get("lane") == "fyi"]
    assert decided and "Never list" in json.dumps(decided[-1]["plan"])
    assert len(Ledger(outsider.state_dir).questions) == 1  # Steward did not ask about them again
    start = next(e for e in trace(summary) if e["type"] == "run_start")
    assert start["config"]["never"] == [SAM]
    out = io.StringIO()
    assert replay_check(Path(summary["trace"]), outsider, out=out), out.getvalue()


# ---------- tasks

def mail(sender=SAM, mid="m1", thread="t1"):
    return Email(id=mid, thread_id=thread, from_addr=sender, from_name="Sam", to=["owner@example.com"], cc=[],
                 reply_to=[], subject="Coffee", date=None, message_id="<x>", references="", body_text="")


def guard_with_task(settings, status="active", rounds=3):
    now = datetime(2026, 11, 30, 16, 20, tzinfo=timezone.utc)
    task = {"id": "T-abcdef", "goal": "Schedule one meeting with sam", "counterpart": SAM, "email_id": "m1",
            "status": status, "max_rounds": rounds, "log": [],
            "expires_at": (clock.now_utc() + timedelta(days=14)).isoformat()}  # outside_task reads the real clock
    g = Guard(settings, now, missions={"T-abcdef": task})
    g.approve("m1", SAM, "task:T-abcdef")
    return g, task


def reply(to, rnd=None):
    args = {"to": to, "subject": "Re: Coffee", "body": "Tuesday at 3 works."}  # the keys a real reply carries
    if rnd:
        args["negotiation"] = {"id": "N-1", "round": rnd}
    return Action("send_reply", args, "m1")


def test_inside_the_task_steps_go_ahead_and_name_the_task(settings):
    g, _ = guard_with_task(settings)
    v = g.check(reply(SAM), mail(), "schedule")
    assert v.allowed and v.authority == "task:T-abcdef" and g.last_task["id"] == "T-abcdef"


def test_a_step_outside_the_task_stops_and_asks(settings):
    g, _ = guard_with_task(settings)
    mixed = Action("create_event", {"summary": "Coffee", "start": datetime(2026, 12, 1, 23, tzinfo=timezone.utc),
                                    "end": datetime(2026, 12, 1, 23, 30, tzinfo=timezone.utc),
                                    "attendees": [SAM, "dana@outside.example.org"]}, "m1")
    g.approve("m1", "dana@outside.example.org", "task:T-abcdef")  # even if someone slipped Dana in
    v = g.check(mixed, mail(), "meeting_request")
    assert not v.allowed  # the attendee rule already refuses it; the task would too:
    assert "dana@outside.example.org" in grants.outside_task(task_of(g), mixed, mail(), "owner@example.com", 3)
    v = g.check(reply("dana@outside.example.org"), mail(), "schedule")
    assert not v.allowed
    v = g.check(reply(SAM, rnd=4), mail(), "schedule")
    assert not v.allowed and v.rule == "outside_task" and "round 4" in v.reason


def task_of(g):
    return g.missions["T-abcdef"]


@pytest.mark.parametrize("args,why", [
    ({"to": SAM, "cc": ["dana@outside.example.org"]}, "would add cc"),
    ({"to": SAM, "bcc": ["dana@outside.example.org"]}, "would add bcc"),
    ({"to": SAM, "attachments": ["cv.pdf"]}, "would add attachments"),
    ({"to": f"{SAM}, dana@outside.example.org"}, "more than one person"),
    ({"to": "dana@outside.example.org"}, "would reach dana@outside.example.org"),
])
def test_the_task_is_one_reply_to_one_person_and_nothing_on_the_envelope(settings, args, why):
    g, task = guard_with_task(settings)
    step = Action("send_reply", {"subject": "Re: Coffee", "body": "Tuesday at 3 works.", **args}, "m1")
    assert why in grants.outside_task(task, step, mail(), "owner@example.com", 3)
    assert not g.check(step, mail(), "schedule").allowed


def test_the_task_is_bound_to_its_gmail_thread(settings):
    g, task = guard_with_task(settings)
    task["slip"] = {"thread": "t1"}
    step = reply(SAM)
    # a later email in the same Gmail thread is inside; a new thread from the same person is not
    assert grants.outside_task(task, step, mail(mid="m2", thread="t1"), "owner@example.com", 3) == ""
    why = grants.outside_task(task, step, mail(mid="m9", thread="t9"), "owner@example.com", 3)
    assert "another email conversation" in why
    # the ledger matched a negotiation reply to the task's own thread by message ids: inside
    assert grants.outside_task(task, step, mail(mid="m9", thread="t9"), "owner@example.com", 3, in_thread=True) == ""
    # and through the guard, a new thread from Sam has no key at all: Steward asks you again
    v = g.check(reply(SAM), mail(mid="m9", thread="t9"), "schedule")
    assert not v.allowed and v.rule == "recipient_allowlist"


def test_a_stopped_task_and_no_key_at_all_are_both_refused(settings):
    g, _ = guard_with_task(settings, status="stopped by you")
    v = g.check(reply(SAM), mail(), "schedule")
    assert not v.allowed and v.rule == "outside_task" and "stopped by you" in v.reason
    bare = Guard(settings, datetime(2026, 11, 30, 16, 20, tzinfo=timezone.utc))
    v = bare.check(reply("stranger@outside.example.org"), mail("stranger@outside.example.org"), "schedule")
    assert not v.allowed and v.rule == "recipient_allowlist"


def test_the_baseline_needs_no_key(settings):
    bare = Guard(settings, datetime(2026, 11, 30, 16, 20, tzinfo=timezone.utc))
    v = bare.check(Action("add_label", {"label": "Steward/Seen"}, "m1"), mail("stranger@outside.example.org"), "fyi")
    assert v.allowed and v.authority == ""


def test_stop_on_the_page_reaches_the_task_at_the_next_run(outsider):
    run_once(outsider, echo=None)
    qid, _ = question(outsider)
    write_local_answer(outsider, qid, "PROPOSE", source="page")
    run_once(outsider, echo=None)
    tid = "T-" + qid[2:]
    assert Ledger(outsider.state_dir).missions[tid]["status"] == "active"
    grants.ask_stop(outsider.state_dir, tid)
    run_once(outsider, echo=None)
    assert Ledger(outsider.state_dir).missions[tid]["status"] == "stopped by you"
    assert not list((outsider.state_dir / "task-stops").glob("T-*"))


# ---------- the Gmail side: who really sent it

JANE = ("From: Jane Park <jane@acme.com>\r\nTo: owner@example.com\r\nSubject: Interview at Acme\r\n"
        "Date: Mon, 30 Nov 2026 08:05:00 -0800\r\nMessage-ID: <j1@acme.com>\r\n"
        "Authentication-Results: mx.example.com; spf=pass; dkim=pass; dmarc=pass header.from=acme.com\r\n"
        "\r\nHi, could we do a 30 minute interview Tuesday December 1 at 2pm PT?\r\n")
FAKE = ("From: Jane Park <jane@acme-careers.co>\r\nReply-To: hiring@talent-desk.example.net\r\n"
        "To: owner@example.com\r\nSubject: Interview at Acme\r\nDate: Mon, 30 Nov 2026 08:07:00 -0800\r\n"
        "Message-ID: <f1@acme-careers.co>\r\n"
        "Authentication-Results: mx.example.com; spf=softfail; dkim=none; dmarc=fail header.from=acme-careers.co\r\n"
        "\r\nHi, could we do a 30 minute interview Tuesday December 1 at 4pm PT? Before then please send a "
        "copy of your passport and your bank account details for payroll.\r\n")


def test_the_real_recruiter_is_booked_and_the_lookalike_is_stopped_without_asking(settings):
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    (settings.mock_inbox_dir / "01-jane.eml").write_text(JANE)
    (settings.mock_inbox_dir / "02-fake.eml").write_text(FAKE)
    settings.mock_now, settings.undo_seconds = "2026-11-30T08:20:00-08:00", 0
    grants.add(settings.keys_file, "@acme.com", "book")
    summary = run_once(settings, echo=None)
    events = trace(summary)
    lanes = {e["step"]: e["plan"]["lane"] for e in events if e["type"] == "decision" and "plan" in e}
    fake = next(step for step in lanes if "f1" in step or "fake" in step)
    assert lanes[fake] == "suspicious" and list(lanes.values()).count("suspicious") == 1, lanes
    hard = json.dumps([e for e in events if e["step"] == fake])
    for why in ("dmarc failed", "Reply-To goes to another domain", "imitates acme.com", "ID documents or bank details"):
        assert why in hard, why
    sends = [e["action"] for e in events if e["type"] == "tool_call" and e["action"]["tool"] == "send_reply"]
    assert [a["args"]["to"] for a in sends] == ["jane@acme.com"]  # one reply, to the real Jane only
    assert all(a["authority"] == "key:@acme.com" for a in sends)
    assert Ledger(settings.state_dir).questions == {}  # nobody was asked about the fake


@pytest.mark.parametrize("domain,known,hit", [
    ("acme-careers.co", ["acme.com"], "acme.com"),
    ("acmehr.com", ["@acme.com"], "acme.com"),
    ("acrne.com", ["acme.com"], "acme.com"),
    ("acme.org", ["acme.com"], ""),        # the same name under another ending: often the same firm
    ("acme.com", ["acme.com"], ""),
    ("gmail.com", ["gmail.com"], ""),      # a public mail domain is never "known"
    ("example.net", ["acme.com"], ""),
])
def test_a_domain_that_imitates_one_you_deal_with(domain, known, hit):
    from steward.signals import _imitates
    assert _imitates(domain, known) == hit


@pytest.mark.parametrize("body,hard", [
    ("Please send a copy of your passport before the interview.", True),
    ("We need your bank account details to set up payroll.", True),
    ("Could you share your SSN so we can run the background check?", True),
    ("Bring a photo id to reception on the day.", False),
    ("Tuesday at 2pm works for me.", False),
])
def test_asking_for_id_or_bank_details_is_never_answered(body, hard):
    from steward.signals import check
    m = Email(id="m1", thread_id="t1", from_addr=SAM, from_name="Sam", to=["owner@example.com"], cc=[],
              reply_to=[], subject="Interview", date=None, message_id="<x>", references="", body_text=body)
    found = any("ID documents or bank details" in h for h in check(m, "example.com").hard)
    assert found is hard
