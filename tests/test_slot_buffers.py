"""Offered and booked times keep MEETING_BUFFER_MINUTES clear of every busy time, and each comes with a
reason in plain words for the owner (trace, digest, question), never in the email to the other person."""

from __future__ import annotations

from datetime import datetime

from steward.backends import free_slots
from steward.models import Category, Classification, ProposedTime
from steward.policy import asked_time_state, build_digest, offer_slots, plan_email
from steward.signals import Signals
from helpers import NOW, TZ, mail


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


def calendar(*blocks):
    """A busy lookup over fixed blocks, like the calendar's free/busy answer."""
    def busy(start, end):
        return [(s, e) for s, e in blocks if s < end and e > start]
    return busy


def request(settings, *times, preferred=()):
    settings.allowlist = ["example.com"]
    cls = Classification(category=Category.MEETING_REQUEST, summary="Wants to meet.", meeting_title="Sync",
                         proposed_times=[ProposedTime(start=t.isoformat(), minutes=30) for t in times],
                         preferred_days=[d.isoformat() for d in preferred])
    return mail(), Signals(), cls


def test_free_slots_keeps_the_buffer_and_takes_the_first_fit():
    day_start, day_end = at(1, 9), at(1, 17)
    standup = (at(1, 9), at(1, 10))
    assert free_slots([standup], day_start, day_end, 30)[0] == at(1, 10)  # no buffer: back to back, as before
    assert free_slots([standup], day_start, day_end, 30, buffer_minutes=10)[0] == at(1, 10, 10)
    lunch = (at(1, 12), at(1, 13))
    slots = free_slots([standup, lunch], day_start, day_end, 30, buffer_minutes=10)
    assert at(1, 11, 30) not in slots and at(1, 11) in slots  # 11:30-12:00 would run straight into lunch
    assert at(1, 13) not in slots and at(1, 13, 10) in slots


def test_a_busy_time_just_before_the_working_day_still_gets_its_buffer(settings):
    early = (at(1, 8), at(1, 9))  # outside working hours, but it ends where the day starts
    slots = offer_slots(NOW, NOW, 30, settings, calendar(early), count=1, preferred=[at(1, 9).date()])
    assert slots[0][0] == at(1, 9, 10)
    assert "10 minutes after your 8:00-9:00 AM event" in slots[0][1]


def test_every_offer_has_a_reason_and_offers_stay_on_different_days(settings):
    busy = calendar((at(1, 9), at(1, 10)), (at(2, 9, 30), at(2, 12)))
    slots = offer_slots(NOW, NOW, 30, settings, busy, count=3)
    days = [slot.date() for slot, _ in slots]
    assert len(slots) == 3 and len(set(days)) == 3
    for slot, why in slots:
        assert why.startswith("earliest free time")
        assert slot.hour >= settings.work_start_hour
    tuesday = next(why for slot, why in slots if slot.date() == at(1, 9).date())
    assert tuesday == "earliest free time on Tuesday; 10 minutes after your 9:00-10:00 AM event"


def test_the_exact_time_asked_for_is_booked_when_it_is_clear_of_the_buffer(settings):
    m, sig, cls = request(settings, at(1, 14))
    plan = plan_email(m, sig, cls, settings, NOW, calendar((at(1, 9), at(1, 10))))
    assert plan.rule == "booked"
    event = next(a for a in plan.actions if a.tool == "create_event")
    assert event.args["start"] == at(1, 14)
    assert plan.digest["times"][0]["why"] == ("the time they asked for; free, nothing else on your calendar "
                                             "within 10 minutes")


def test_the_time_asked_for_is_not_booked_back_to_back(settings):
    m, sig, cls = request(settings, at(1, 10))  # right after the 9:00 standup
    plan = plan_email(m, sig, cls, settings, NOW, calendar((at(1, 9), at(1, 10))))
    assert plan.rule == "offered"
    assert any("is free but less than 10 minutes from your 9:00-10:00 AM event" in r for r in plan.reasons)
    assert all(a.args["start"] != at(1, 10) for a in plan.actions if a.tool == "place_hold")


def test_with_no_buffer_the_time_asked_for_is_booked_back_to_back_as_before(settings):
    settings.meeting_buffer_minutes = 0
    m, sig, cls = request(settings, at(1, 10))
    plan = plan_email(m, sig, cls, settings, NOW, calendar((at(1, 9), at(1, 10))))
    assert plan.rule == "booked"


def test_reasons_go_to_the_owner_and_never_to_the_other_person(settings):
    m, sig, cls = request(settings, at(1, 9, 30))  # busy: three times are offered instead
    plan = plan_email(m, sig, cls, settings, NOW, calendar((at(1, 9), at(1, 10))))
    reasons = [t["why"] for t in plan.digest["times"]]
    assert len(reasons) == 3
    reply = next(a for a in plan.actions if a.tool == "send_reply")
    assert not any(why in reply.args["body"] for why in reasons)
    assert "earliest free time" not in reply.args["body"] and "minutes after your" not in reply.args["body"]
    item = {**plan.digest, "email_id": m.id, "ts": NOW.isoformat()}
    _, body = build_digest([item], settings, NOW)
    for slot in plan.digest["times"]:
        assert f"{slot['when']}: {slot['why']}" in body


def test_the_question_to_the_owner_says_whether_their_time_is_clear(settings):
    cls = Classification(category=Category.MEETING_REQUEST, summary="Wants to meet.",
                         proposed_times=[ProposedTime(start=at(1, 10, 5).isoformat(), minutes=30)])
    state = asked_time_state(cls, settings, NOW, calendar((at(1, 9), at(1, 10))), TZ)
    assert state["state"].startswith("too close to another event")
    assert "is free but less than 10 minutes from your 9:00-10:00 AM event" in state["why"]
    settings.allowlist = []
    plan = plan_email(mail(sender="Sam Lee <sam@outside.example.org>"), Signals(), cls, settings, NOW,
                      calendar((at(1, 9), at(1, 10))))
    question = next(a for a in plan.actions if a.tool == "ask_owner")
    assert "Your calendar: The time they asked for" in question.args["body"]


def test_a_counter_offer_inside_the_buffer_is_not_booked(settings):
    from steward.negotiate import plan_negotiation

    settings.allowlist = ["example.com"]
    offers = [at(2, 14), at(3, 14), at(4, 14)]
    v = {"id": "n-1", "state": "held", "sender": "priya@example.com", "participants": ["priya@example.com"],
         "approved": [], "title": "Sync", "minutes": 30, "round": 1, "offers": [o.isoformat() for o in offers],
         "holds": [], "requester_tz": ""}
    cls = Classification(category=Category.MEETING_REQUEST, summary="Counter.",
                         proposed_times=[ProposedTime(start=at(1, 10, 5).isoformat(), minutes=30)])
    plan = plan_negotiation(mail(subject="Re: Quick sync"), Signals(), cls, v, settings, NOW,
                            calendar((at(1, 9), at(1, 10))))
    assert not any(a.tool == "create_event" for a in plan.actions)
    assert any("less than 10 minutes" in r for r in plan.reasons)
    clear = cls.model_copy(update={"proposed_times": [ProposedTime(start=at(1, 14).isoformat(), minutes=30)]})
    booked = plan_negotiation(mail(subject="Re: Quick sync"), Signals(), clear, v, settings, NOW,
                              calendar((at(1, 9), at(1, 10))))
    assert any(a.tool == "create_event" for a in booked.actions)
    assert booked.digest["times"][0]["why"].startswith("the time they named; free")


def test_meeting_buffer_setting_is_read_and_bounded(monkeypatch, tmp_path):
    from steward.config import load_settings

    monkeypatch.setenv("MEETING_BUFFER_MINUTES", "15")
    assert load_settings(tmp_path / "none.env").meeting_buffer_minutes == 15
    monkeypatch.setenv("MEETING_BUFFER_MINUTES", "500")
    assert load_settings(tmp_path / "none.env").meeting_buffer_minutes == 60
    monkeypatch.delenv("MEETING_BUFFER_MINUTES")
    assert load_settings(tmp_path / "none.env").meeting_buffer_minutes == 10


def test_the_length_written_in_the_email_counts_for_the_cap_even_when_the_model_reads_it_short(settings):
    m, sig, cls = request(settings, at(1, 9))  # the model says 30 minutes
    long = mail(subject="Workshop", body="Can we block Tuesday from 9am to 1pm PT, four hours, for the workshop?")
    plan = plan_email(long, sig, cls, settings, NOW, calendar())
    assert plan.rule == "too_long" and not any(a.tool in ("create_event", "send_reply") for a in plan.actions)
    for body in ("I am free Tuesday 2-4pm, could we do a quick call at 9?",            # a window, not a length
                 "Could we meet Tuesday at 9?\n--\nJane\nOffice hours: Mon-Fri 8am-6pm",   # the signature's hours
                 "My flight is 3 hours, so could we meet Tuesday at 9 before it?"):        # a journey
        plan = plan_email(mail(subject="Sync", body=body), sig, cls, settings, NOW, calendar())
        event = next(a for a in plan.actions if a.tool == "create_event")
        assert (event.args["end"] - event.args["start"]).total_seconds() == 30 * 60, body  # the model's length
    ninety = mail(subject="Planning", body="Could we do 90 minutes Tuesday at 9? Please confirm within 24 hours.")
    event = next(a for a in plan_email(ninety, sig, cls, settings, NOW, calendar()).actions if a.tool == "create_event")
    assert (event.args["end"] - event.args["start"]).total_seconds() == 90 * 60  # stated in words: booked as asked


def test_written_lengths_skip_deadlines_windows_and_signatures_and_read_spans():
    from steward.timeparse import written_minutes
    assert written_minutes("Reply within 24 hours please; a 45-minute call works.") == 45
    assert written_minutes("block 9am to 1pm") == 240 and written_minutes("lunch 11 - 1pm") == 120
    assert written_minutes("Coffee at 10?") == 0
    assert written_minutes("Free Tuesday 2-4pm for a 30 minute call") == 30
    assert written_minutes("Meet Thu?\n--\nMon-Thu 8am-6pm") == 0 and written_minutes("Hours: Mon-Fri 9am-5pm") == 0
