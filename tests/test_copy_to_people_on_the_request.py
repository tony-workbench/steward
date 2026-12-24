"""A copy of scheduling news may go to another person on the same request, and to nobody else."""

from steward.config import Settings
from steward.guard import Guard
from steward.models import Action
from tests.helpers import NOW, mail

CC = "Cc: jo@example.com, eve@elsewhere.example\r\n"


def copy(m, to, flag=True):
    info = {"id": "n-1", "copy": True} if flag else {"id": "n-1", "next": "held", "round": 1}
    return Action("send_reply", {"to": to, "subject": "Re: Quick sync", "body": "Hi,\n\nThese times are free.",
                                 "negotiation": info}, m.id)


def guard(allow):
    return Guard(Settings(mode="mock", llm="mock", owner_email="owner@example.com", allowlist=allow), NOW)


def test_a_person_on_the_request_with_a_key_gets_the_copy():
    m = mail(extra=CC)
    assert guard(["priya@example.com", "jo@example.com"]).check(copy(m, "jo@example.com"), m, "meeting_request").allowed


def test_no_key_not_on_the_request_or_not_a_copy_is_refused():
    m = mail(extra=CC)
    g = guard(["priya@example.com", "jo@example.com", "sam@example.com"])
    assert g.check(copy(m, "eve@elsewhere.example"), m, "meeting_request").rule == "reply_to_sender_only"  # no key
    assert g.check(copy(m, "sam@example.com"), m, "meeting_request").rule == "reply_to_sender_only"  # not on it
    assert g.check(copy(m, "jo@example.com", flag=False), m, "meeting_request").rule == "reply_to_sender_only"
    assert g.check(copy(m, "owner@example.com"), m, "meeting_request").rule == "reply_to_sender_only"


def test_an_ok_for_one_stranger_does_not_reach_the_people_that_stranger_copied():
    m = mail(sender="Sam Lee <sam@outside.example.org>", extra="Cc: friend@outside.example.org\r\n")
    g = guard([])
    g.approved.add((m.id, "sam@outside.example.org"))
    g.approved.add((m.id, "friend@outside.example.org"))  # even if an approval were recorded for the copied address
    assert g.check(copy(m, "friend@outside.example.org"), m, "meeting_request").rule == "reply_to_sender_only"


def test_a_domain_key_is_not_enough_to_be_copied():
    m = mail(sender="Priya Shah <priya@example.com>", extra="Cc: team@example.com\r\n")
    g = Guard(Settings(mode="mock", llm="mock", owner_email="owner@example.com", allowlist=["@example.com"]), NOW)
    assert g.check(copy(m, "team@example.com"), m, "meeting_request").rule == "reply_to_sender_only"


def test_one_message_per_person_per_email():
    m = mail(extra=CC)
    g = guard(["priya@example.com", "jo@example.com"])
    first = copy(m, "jo@example.com")
    assert g.check(first, m, "meeting_request").allowed
    g.record(first, m, "meeting_request")
    assert g.check(copy(m, "jo@example.com"), m, "meeting_request").rule == "one_reply_per_email"
