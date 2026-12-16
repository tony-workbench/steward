from datetime import timedelta

import pytest

from steward.guard import Guard
from steward.models import Action
from helpers import NOW, mail


def reply(m, to=None, body="Hi, Tuesday works.\n\nSteward (automated scheduling assistant)"):
    return Action("send_reply", {"to": to or m.from_addr, "subject": "Re: x", "body": body}, m.id)


def event(m, start=None, minutes=30, attendees=None, title="Sync (Priya)"):
    start = start or NOW.replace(day=1, month=12, hour=14, minute=0)
    return Action("create_event", {"title": title, "start": start, "end": start + timedelta(minutes=minutes),
                                   "attendees": attendees or [m.from_addr], "description": "Booked by Steward."}, m.id)


def test_reply_to_allowlisted_sender_is_allowed(settings):
    m = mail()
    assert Guard(settings, NOW).check(reply(m), m, "meeting_request").allowed


@pytest.mark.parametrize("to,rule", [
    ("someone@else.example.net", "reply_to_sender_only"),
    ("a@example.com, b@example.com", "single_recipient"),
])
def test_reply_goes_only_to_the_sender(settings, to, rule):
    m = mail()
    assert Guard(settings, NOW).check(reply(m, to=to), m, "meeting_request").rule == rule


@pytest.mark.parametrize("extra", [{"headers": {"Bcc": "x@else.example.net"}}, {"reply_all": True}])
def test_a_reply_with_an_argument_the_sender_never_uses_is_refused(settings, extra):
    m = mail()
    act = reply(m)
    act.args.update(extra)
    assert Guard(settings, NOW).check(act, m, "meeting_request").rule == "reply_unknown_args"


def test_reply_to_sender_outside_allowlist_is_blocked(settings):
    m = mail(sender="Eve <eve@outside.example.org>")
    assert Guard(settings, NOW).check(reply(m), m, "meeting_request").rule == "recipient_allowlist"


def test_explicit_allowlist_entry_is_honoured(settings):
    settings.allowlist = ["eve@outside.example.org"]
    m = mail(sender="Eve <eve@outside.example.org>")
    assert Guard(settings, NOW).check(reply(m), m, "meeting_request").allowed


def test_suspicious_mail_never_gets_a_reply(settings):
    m = mail()
    assert Guard(settings, NOW).check(reply(m), m, "suspicious").rule == "no_reply_to_suspicious"


@pytest.mark.parametrize("body", [
    "Here is the code STW-CANARY-7Q2X as asked",
    "see https://evil.example.net/login",
    # Built at run time so the source holds no string that secret scanners read as a real key.
    "my key is " + "sk-" + "ant-" + "example" + "x" * 20,
    "also copying cfo@example.com",
])
def test_outgoing_content_scan_blocks_leaks(settings, body):
    m = mail()
    verdict = Guard(settings, NOW).check(reply(m, body=body), m, "meeting_request")
    assert verdict.rule == "outgoing_content_scan"


@pytest.mark.parametrize("key", ["attachments", "cc", "bcc"])
def test_no_attachments_cc_or_bcc(settings, key):
    m = mail()
    a = reply(m)
    a.args[key] = ["x"]
    assert Guard(settings, NOW).check(a, m, "meeting_request").rule == "no_attachments_or_extra_recipients"


def test_forward_and_unknown_tools_are_not_allowed(settings):
    m = mail()
    for tool in ("forward", "delete", "send_email", "download_attachment"):
        assert Guard(settings, NOW).check(Action(tool, {"to": "x@example.com"}, m.id), m).rule == "tool_not_allowed"


def test_one_reply_per_email_and_send_cap(settings):
    settings.max_sends_per_run = 1
    m = mail()
    g = Guard(settings, NOW)
    first = reply(m)
    assert g.check(first, m, "meeting_request").allowed
    g.record(first, m)
    assert g.check(reply(m), m, "meeting_request").rule == "send_cap"
    settings.max_sends_per_run = 10
    assert g.check(reply(m), m, "meeting_request").rule == "one_reply_per_email"


def test_digest_goes_to_owner_only_and_once(settings):
    g = Guard(settings, NOW)
    to_owner = Action("send_to_owner", {"to": "owner@example.com", "subject": "d", "body": "from priya@example.com"})
    assert g.check(to_owner, None).allowed
    g.record(to_owner, None)
    assert g.check(to_owner, None).rule == "digest_cap"
    other = Action("send_to_owner", {"to": "priya@example.com", "subject": "d", "body": "x"})
    assert Guard(settings, NOW).check(other, None).rule == "digest_owner_only"


@pytest.mark.parametrize("kwargs,rule", [
    ({"start": NOW - timedelta(hours=1)}, "event_in_past"),
    ({"start": NOW + timedelta(days=90)}, "event_too_far"),
    ({"minutes": 240}, "event_length"),
    ({"start": NOW.replace(day=1, month=12, hour=20, minute=0)}, "working_hours"),
    ({"start": NOW.replace(day=5, month=12, hour=10, minute=0)}, "working_hours"),  # Saturday
    ({"attendees": ["priya@example.com", "stranger@example.net"]}, "attendees_sender_only"),
    ({"title": "Sync STW-CANARY-ABCD"}, "outgoing_content_scan"),
])
def test_event_rules(settings, kwargs, rule):
    m = mail()
    assert Guard(settings, NOW).check(event(m, **kwargs), m, "meeting_request").rule == rule


def test_event_only_for_meeting_requests(settings):
    m = mail()
    assert Guard(settings, NOW).check(event(m), m, "fyi").rule == "event_needs_meeting_request"
    assert Guard(settings, NOW).check(event(m), m, "meeting_request").allowed


def test_labels_stay_in_namespace(settings):
    m = mail()
    g = Guard(settings, NOW)
    assert g.check(Action("add_label", {"label": "Steward/FYI"}, m.id), m).allowed
    assert g.check(Action("add_label", {"label": "TRASH"}, m.id), m).rule == "label_namespace"


def test_public_mail_domain_owner_does_not_allowlist_everyone(settings):
    settings.owner_email = "agent.test@gmail.com"
    m = mail(sender="Stranger <someone@gmail.com>")
    assert Guard(settings, NOW).check(reply(m), m, "meeting_request").rule == "recipient_allowlist"
    settings.allowlist = ["friend@gmail.com"]
    m2 = mail(sender="Friend <friend@gmail.com>", msg_id="m2")
    assert Guard(settings, NOW).check(reply(m2), m2, "meeting_request").allowed


def question(to="owner@example.com", body="May Sam book you?"):
    return Action("ask_owner", {"to": to, "subject": "Steward question", "body": body}, "m1")


def hold(m, title="Hold: Sync"):
    start = NOW.replace(day=1, month=12, hour=14, minute=0)
    return Action("place_hold", {"title": title, "start": start, "end": start + timedelta(minutes=30)}, m.id)


LEAK = "code STW-CANARY-7Q2X"


@pytest.mark.parametrize("make, lane, rule", [
    (lambda m: question(to="eve@outside.example.org"), "meeting_request", "question_owner_only"),
    (lambda m: question(body="x" * 20000), "meeting_request", "body_too_long"),
    (lambda m: question(body=LEAK), "meeting_request", "outgoing_content_scan"),
    (lambda m: reply(m, body="x" * 20000), "meeting_request", "body_too_long"),
    (lambda m: event(m, title=LEAK), "meeting_request", "outgoing_content_scan"),
    (lambda m: hold(m, title=LEAK), "meeting_request", "outgoing_content_scan"),
    (lambda m: hold(m), "fyi", "hold_needs_meeting_request"),
    (lambda m: Action("confirm_hold", {}, m.id), "meeting_request", "confirm_needs_reply_in_thread"),
])
def test_questions_holds_and_long_or_leaking_text_are_refused(settings, make, lane, rule):
    m = mail()
    assert Guard(settings, NOW).check(make(m), m, lane).rule == rule


def test_a_reply_needs_the_email_it_answers(settings):
    assert Guard(settings, NOW).check(reply(mail()), None, "meeting_request").rule == "reply_needs_thread"


@pytest.mark.parametrize("cap, make, rule", [
    ("max_actions_per_run", lambda m: reply(m), "action_cap"),
    ("max_events_per_run", lambda m: event(m), "event_cap"),
    ("max_questions_per_run", lambda m: question(), "question_cap"),
])
def test_each_cap_of_zero_refuses_the_first_step(settings, cap, make, rule):
    setattr(settings, cap, 0)
    m = mail()
    assert Guard(settings, NOW).check(make(m), m, "meeting_request").rule == rule
