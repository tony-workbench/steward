"""Scheduling negotiated to closure: holds, rounds, counter-offers, declines, expiry, many people."""

from __future__ import annotations

import io
import shutil
from datetime import datetime, timedelta, timezone

import pytest

from steward.agent import run_once
from steward.ask import write_mock_answer
from steward.guard import Guard
from steward.ledger import Ledger
from steward.models import Action
from steward.replay import check
from test_follow_ups import calendar, eml, write
from test_follow_ups import replies as raw_replies


def replies(settings) -> list[str]:
    """Outbox replies with quoted-printable soft breaks undone, so phrases can be matched."""
    import quopri
    return [quopri.decodestring(r.encode()).decode("utf-8", "replace") for r in raw_replies(settings)]


def only(settings) -> tuple[str, dict]:
    negotiations = Ledger(settings.state_dir).negotiations
    assert len(negotiations) == 1
    return next(iter(negotiations.items()))


def holds(settings) -> list[dict]:
    return [e for e in calendar(settings) if e.get("steward") == "hold"]


def booked(settings) -> list[dict]:
    return [e for e in calendar(settings) if e.get("steward") != "hold"]


def answer(settings, name: str, body: str, sender: str = "alex@example.com", person: str = "Alex Kim") -> dict:
    _, record = only(settings)
    write(settings, name, eml(sender, "Re: Sync", body, f"<{name}@example.com>", record["thread_ids"][-1], name=person))
    return run_once(settings, echo=None)


@pytest.fixture
def held(settings):
    """Alex asked for Saturday (not a working day), so Steward offered three times and held them."""
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    write(settings, "01-request", eml("alex@example.com", "Sync", "Could we meet Saturday December 5 at 3pm?",
                                      "<p1@example.com>"))
    run_once(settings, echo=None)
    key, record = only(settings)
    assert record["state"] == "held" and record["round"] == 1 and len(record["holds"]) == 3
    assert [h["state"] for h in record["history"]] == ["new", "proposed", "held"]
    assert len(holds(settings)) == 3 and not booked(settings)
    assert all(not h["attendees"] and h["status"] == "tentative" and h["negotiation"] == key for h in holds(settings))
    assert "holding these on the calendar" in replies(settings)[-1]
    return settings


def test_picking_an_offered_time_by_position_confirms_that_hold_and_releases_the_rest(held):
    _, before = only(held)
    second = before["holds"][1]
    summary = answer(held, "02-pick", "The second one works for me, thanks!")
    assert summary["lanes"] == {"negotiation": 1}
    key, record = only(held)
    assert record["state"] == "confirmed" and record["event_id"] == second["event_id"] and record["holds"] == []
    assert [e["id"] for e in booked(held)] == [second["event_id"]] and holds(held) == []
    event = booked(held)[0]
    assert event["attendees"] == ["alex@example.com"] and event["status"] == "confirmed"
    assert "Booked:" in replies(held)[-1]
    booking = Ledger(held.state_dir).bookings[second["event_id"]]
    assert booking["status"] == "active" and booking["negotiation"] == key
    # the meeting happens: the negotiation closes
    booking_end = datetime.fromisoformat(booking["end"])
    from steward import negotiate
    ledger = Ledger(held.state_dir)
    assert negotiate.close_finished(ledger, booking_end + timedelta(minutes=1)) == [key]
    assert ledger.negotiations[key]["state"] == "closed" and ledger.negotiations[key]["outcome"] == "met"


def test_repeating_an_offered_time_picks_it_too(held):
    _, before = only(held)
    first = datetime.fromisoformat(before["holds"][0]["start"])
    answer(held, "02-pick", f"Let's do {first.strftime('%A %B')} {first.day} at {first.hour % 12 or 12}"
                            f"{'am' if first.hour < 12 else 'pm'}.")
    _, record = only(held)
    assert record["state"] == "confirmed" and record["event_id"] == before["holds"][0]["event_id"]


def test_a_free_counter_offer_is_booked_and_all_holds_released(held):
    answer(held, "02-counter", "None of those suit me, but how about Thursday December 3 at 2pm?")
    _, record = only(held)
    assert record["state"] == "confirmed" and holds(held) == []
    assert len(booked(held)) == 1 and booked(held)[0]["start"].startswith("2026-12-03T14:00")
    assert "works" in replies(held)[-1]


def test_none_of_those_work_starts_a_new_round_with_new_holds(held):
    _, before = only(held)
    old = {h["start"] for h in before["holds"]}
    answer(held, "02-none", "Sorry, none of those times work for me.")
    _, record = only(held)
    assert record["state"] == "held" and record["round"] == 2 and len(record["holds"]) == 3
    assert not ({h["start"] for h in record["holds"]} & old)  # new times, the old holds released
    assert len(holds(held)) == 3 and not booked(held)
    assert [h.get("round") for h in record["history"] if h["state"] == "held"] == [1, 2]
    # and the busy counter-offer case does the same
    answer(held, "03-busy", "Could we do Wednesday December 2 at 10am instead?")
    _, record = only(held)
    assert record["round"] == 3 and "taken" in replies(held)[-1]


def test_the_round_cap_hands_it_to_the_owner(held):
    held.max_rounds = 2
    answer(held, "02-none", "None of those times work for me.")
    answer(held, "03-none", "None of those work either, sorry.")
    _, record = only(held)
    assert record["state"] == "closed" and record["outcome"] == "handed to the owner"
    assert holds(held) == [] and not booked(held)
    assert "reach out to you directly" in replies(held)[-1]


def test_a_decline_releases_everything(held):
    answer(held, "02-decline", "Actually we no longer need to meet, thanks anyway.")
    _, record = only(held)
    assert record["state"] == "declined" and holds(held) == [] and not booked(held)
    assert "released the times" in replies(held)[-1]


def test_unanswered_holds_expire_after_one_follow_up(held):
    def age(hours: int) -> None:
        ledger = Ledger(held.state_dir)
        for record in ledger.negotiations.values():
            record["offered_at"] = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        ledger.save()

    before = len(replies(held))
    age(49)
    run_once(held, echo=None)
    assert len(replies(held)) == before + 1 and "only reminder" in replies(held)[-1]
    age(97)
    run_once(held, echo=None)
    _, record = only(held)
    assert record["state"] == "expired" and holds(held) == [] and len(replies(held)) == before + 1
    run_once(held, echo=None)
    assert len(replies(held)) == before + 1  # nothing more, ever


def test_a_cancel_after_confirming_cancels_the_negotiation(held):
    answer(held, "02-pick", "The first one is perfect.")
    key, record = only(held)
    write(held, "03-cancel", eml("alex@example.com", "Re: Sync", "I need to cancel, sorry.", "<c3@example.com>",
                                 record["thread_ids"][-1]))
    run_once(held, echo=None)
    assert Ledger(held.state_dir).negotiations[key]["state"] == "cancelled" and booked(held) == []


def test_everyone_with_a_key_on_the_request_gets_the_offer_and_all_must_pick_the_same_time(settings):
    settings.allowlist = [*settings.allowlist, "jo@example.com"]  # a key in Jo's own name
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    request = eml("alex@example.com", "Sync", "Could the three of us meet Saturday December 5 at 3pm?",
                  "<m1@example.com>").replace("To: owner@example.com\r\n",
                                              "To: owner@example.com\r\nCc: jo@example.com, eve@elsewhere.example\r\n")
    write(settings, "01-request", request)
    run_once(settings, echo=None)
    _, record = only(settings)
    assert record["participants"] == ["alex@example.com", "jo@example.com"]  # eve is not on the allowlist
    offers = replies(settings)
    assert sorted(to_of(r) for r in offers) == ["alex@example.com", "jo@example.com"]  # one message each, never eve
    assert all("once everyone on the request has picked the same time" in r for r in offers)
    assert all("eve@" not in r and "Cc:" not in r for r in offers)
    jo_copy = next(r for r in offers if to_of(r) == "jo@example.com")
    assert "alex@example.com" not in jo_copy.split("\n\n", 1)[1]  # no one else's address in the text

    # Jo picks the third time: noted, not booked; Alex is asked about that time.
    answer(settings, "02-jo", "The third one works for me.", sender="jo@example.com", person="Jo Park")
    _, record = only(settings)
    assert record["state"] == "held" and booked(settings) == [] and len(holds(settings)) == 3
    assert record["picks"] == {"jo@example.com": record["offers"][2]}
    latest = replies(settings)[len(offers):]
    assert sorted(to_of(r) for r in latest) == ["alex@example.com", "jo@example.com"]
    assert "Jo picked" in next(r for r in latest if to_of(r) == "alex@example.com")

    # Alex picks another time: still not booked, Jo is asked about Alex's time.
    answer(settings, "03-alex", "The first one works for me.")
    _, record = only(settings)
    assert record["state"] == "held" and booked(settings) == []

    # Jo moves to Alex's time: now everyone has picked it, so it is booked and both are invited.
    answer(settings, "04-jo", "OK, the first one works for me too.", sender="jo@example.com", person="Jo Park")
    _, record = only(settings)
    assert record["state"] == "confirmed" and holds(settings) == []
    assert booked(settings)[0]["attendees"] == ["alex@example.com", "jo@example.com"]
    assert booked(settings)[0]["start"] == record["offers"][0]
    assert sorted(to_of(r) for r in replies(settings)[-2:]) == ["alex@example.com", "jo@example.com"]

    # someone not in the thread cannot settle or change it
    write(settings, "05-eve", eml("eve@elsewhere.example", "Re: Sync", "The first one.", "<e3@example.com>",
                                  record["thread_ids"][-1], name="Eve"))
    run_once(settings, echo=None)
    assert len(booked(settings)) == 1


def to_of(raw: str) -> str:
    return next(line for line in raw.splitlines() if line.startswith("To: ")).removeprefix("To: ").strip()


def test_times_are_shown_in_the_requesters_zone_too(settings):
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    write(settings, "01", eml("alex@example.com", "Sync", "I'm in New York (ET). Could we meet Saturday at 3pm ET?",
                              "<z1@example.com>"))
    run_once(settings, echo=None)
    reply = replies(settings)[-1]
    assert "PST (" in reply and "EST for you)" in reply
    _, record = only(settings)
    assert record["requester_tz"] == "America/New_York"


def test_holds_are_off_with_hold_slots_false(settings):
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    settings.hold_slots = False
    write(settings, "01", eml("alex@example.com", "Sync", "Could we meet Saturday December 5 at 3pm?", "<h1@example.com>"))
    run_once(settings, echo=None)
    _, record = only(settings)
    assert record["state"] == "proposed" and calendar(settings) == []
    answer(settings, "02-pick", "The second one works.")
    _, record = only(settings)
    assert record["state"] == "confirmed" and len(booked(settings)) == 1


def test_an_owner_approved_stranger_can_finish_the_negotiation(settings):
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    write(settings, "01", eml("sam@outside.example.org", "Coffee", "Could we meet Saturday at 3pm?",
                              "<s1@outside.example.org>", name="Sam Lee"))
    run_once(settings, echo=None)
    qid = next(iter(Ledger(settings.state_dir).questions))
    write_mock_answer(settings, qid, "PROPOSE")
    run_once(settings, echo=None)
    _, record = only(settings)
    assert record["state"] == "held" and record["approved"] == ["sam@outside.example.org"]
    answer(settings, "02", "The second one works.", sender="sam@outside.example.org", person="Sam Lee")
    _, record = only(settings)
    assert record["state"] == "confirmed" and booked(settings)[0]["attendees"] == ["sam@outside.example.org"]


def test_every_negotiation_decision_replays(held):
    answer(held, "02-none", "None of those times work for me.")
    answer(held, "03-pick", "The last one works.")
    for trace in sorted(held.trace_dir.glob("*.jsonl")):
        out = io.StringIO()
        assert check(trace, held, out), out.getvalue()


def test_the_guard_confirms_and_releases_only_steward_holds(held):
    key, record = only(held)
    ledger = Ledger(held.state_dir)
    guard = Guard(held, datetime.fromisoformat("2026-11-30T08:20:00-08:00"), negotiations=ledger.negotiations)
    from test_follow_ups import eml as make
    from steward.models import parse_eml
    mail = parse_eml(make("alex@example.com", "Re: Sync", "x", "<g1@example.com>").encode(), "g1")
    hold = record["holds"][0]
    start, end = datetime.fromisoformat(hold["start"]), datetime.fromisoformat(hold["end"])
    ok = Action("confirm_hold", {"negotiation": key, "event_id": hold["event_id"], "start": start, "end": end,
                                 "title": "Sync", "attendees": ["alex@example.com"], "description": "Booked."}, "g1")
    assert guard.check(ok, mail, "negotiation").allowed
    other = Action("confirm_hold", {**ok.args, "event_id": "someone-elses-event"}, "g1")
    assert guard.check(other, mail, "negotiation").rule == "only_own_holds"
    moved = Action("confirm_hold", {**ok.args, "start": start + timedelta(hours=1), "end": end + timedelta(hours=1)}, "g1")
    assert guard.check(moved, mail, "negotiation").rule == "hold_unchanged"
    extra = Action("confirm_hold", {**ok.args, "attendees": ["alex@example.com", "mallory@example.com"]}, "g1")
    assert guard.check(extra, mail, "negotiation").rule == "attendees_participants_only"
    assert guard.check(Action("release_hold", {"negotiation": key, "event_id": "not-ours"}, "g1"), mail,
                       "negotiation").rule == "only_own_holds"
    invite = Action("place_hold", {"negotiation": key, "round": 2, "start": start, "end": end, "title": "Hold",
                                   "attendees": ["alex@example.com"]}, "g1")
    assert guard.check(invite, mail, "meeting_request").rule == "hold_invites_no_one"
    stranger = parse_eml(make("mallory@elsewhere.example", "Re: Sync", "x", "<g2@example.com>").encode(), "g2")
    assert guard.check(ok, stranger, "negotiation").rule == "only_participants"


def test_a_free_time_asked_for_by_one_of_several_is_offered_to_all_not_booked(settings):
    settings.allowlist = [*settings.allowlist, "jo@example.com"]
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    request = eml("alex@example.com", "Sync", "Could the three of us meet Thursday December 3 at 9am?",
                  "<m1@example.com>").replace("To: owner@example.com\r\n", "To: owner@example.com\r\nCc: jo@example.com\r\n")
    write(settings, "01-request", request)
    run_once(settings, echo=None)
    _, record = only(settings)
    assert booked(settings) == [] and record["state"] in ("held", "proposed")  # Jo has not agreed yet
    assert list(record["picks"]) == ["alex@example.com"] and record["picks"]["alex@example.com"] == record["offers"][0]
    assert sorted(to_of(r) for r in replies(settings)) == ["alex@example.com", "jo@example.com"]


def test_counter_offers_by_several_people_count_as_rounds_and_each_new_time_is_held(settings):
    settings.allowlist = [*settings.allowlist, "jo@example.com"]
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    request = eml("alex@example.com", "Sync", "Could the three of us meet Thursday December 3 at 9am?",
                  "<m1@example.com>").replace("To: owner@example.com\r\n", "To: owner@example.com\r\nCc: jo@example.com\r\n")
    write(settings, "01-request", request)
    run_once(settings, echo=None)
    _, first = only(settings)
    answer(settings, "02", "How about Friday December 4 at 10am instead?", sender="jo@example.com", person="Jo")
    _, record = only(settings)
    assert record["round"] == first["round"] + 1 and len(record["offers"]) == len(first["offers"]) + 1
    assert record["offers"][-1] in [h["start"] for h in record["holds"]]  # the new time is held, not only offered
    key, _ = only(settings)
    for n in range(3, 3 + settings.max_rounds):  # they cannot go back and forth without end
        if Ledger(settings.state_dir).negotiations[key]["state"] not in ("held", "proposed"):
            break
        answer(settings, f"{n:02d}", f"Or Friday December 4 at {n - 2}pm?",
               sender="alex@example.com" if n % 2 else "jo@example.com", person="Alex" if n % 2 else "Jo")
    record = Ledger(settings.state_dir).negotiations[key]
    assert record["state"] not in ("held", "proposed") and record["round"] <= settings.max_rounds
    assert booked(settings) == []
