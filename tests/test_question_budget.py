"""Questions to the owner: one daily cap and quiet hours. A question that may not be emailed now is open on the
approval page at once, its email waits, and waiting questions go out together, soonest meeting first."""

from __future__ import annotations

import json
import shutil
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from steward.safety import release
from steward import clock
from steward.agent import run_once
from steward.ask import write_local_answer, write_mock_answer
from steward.config import quiet_hours
from steward.ledger import Ledger
from steward.mockmail import make_eml
from steward.question_budget import compose, in_quiet, next_day, quiet_ends, soonest, waiting
from steward.trace import read_trace
from helpers import TZ


def stranger(settings, key: str, name: str, ask: str) -> None:
    domain = f"{key}.example.org"
    (settings.mock_inbox_dir / f"{len(list(settings.mock_inbox_dir.glob('*.eml'))) + 1:02d}-{key}.eml").write_text(
        make_eml(f"{key}@{domain}", "Coffee?", f"Hi, could we meet {ask} for 30 minutes?", f"<{key}-1@{domain}>",
                 name=name))


@contextmanager
def at(settings, when: datetime):
    """Everything inside runs at this local time: the run's clock and Steward's own bookkeeping clock agree."""
    settings.mock_now = when.isoformat()
    clock.set_virtual(when)
    try:
        yield
    finally:
        clock.set_virtual(None)


def tick(settings, when: datetime, **kw):
    """Run once at this local time."""
    with at(settings, when):
        return run_once(settings, echo=None, **kw)


def questions_sent(settings) -> list[Path]:
    folder = settings.state_dir / "outbox"
    return sorted(folder.glob("*question.eml")) if folder.exists() else []


def by_sender(settings) -> dict:
    return {q["email"]["from_addr"]: (qid, q) for qid, q in Ledger(settings.state_dir).questions.items()}


@pytest.fixture
def quiet(settings):
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    settings.quiet_hours = "22-9"
    return settings


def test_quiet_hours_parse_and_wrap_past_midnight():
    assert quiet_hours(None) == "22-9" and quiet_hours("22-09") == "22-9" and quiet_hours("off") == ""
    assert quiet_hours("") == "" and quiet_hours("12-14") == "12-14"
    with pytest.raises(ValueError):
        quiet_hours("late")

    class S:
        quiet_hours = "22-9"

    assert in_quiet(datetime(2026, 11, 30, 23, 0, tzinfo=TZ), S) and in_quiet(datetime(2026, 12, 1, 8, 59, tzinfo=TZ), S)
    assert not in_quiet(datetime(2026, 12, 1, 9, 0, tzinfo=TZ), S)
    assert quiet_ends(datetime(2026, 11, 30, 23, 0, tzinfo=TZ), S) == datetime(2026, 12, 1, 9, 0, tzinfo=TZ)
    assert next_day(datetime(2026, 11, 30, 15, 0, tzinfo=TZ), S) == datetime(2026, 12, 1, 9, 0, tzinfo=TZ)


@pytest.mark.parametrize("day, offsets, hours", [
    # spring forward: 2 AM is 3 AM, the night is one hour shorter
    ((2027, 3, 14), ("-08:00", "-07:00"), 10),
    # fall back: 1 AM comes twice, the night is one hour longer
    ((2026, 11, 1), ("-07:00", "-08:00"), 12),
])
def test_quiet_hours_across_a_daylight_saving_change(day, offsets, hours):
    from datetime import date, timedelta as td, timezone

    class S:
        quiet_hours = "22-9"

    change = date(*day)
    eve = datetime.combine(change - td(days=1), datetime.min.time(), TZ).replace(hour=22)
    ends = quiet_ends(eve, S)
    assert ends.isoformat() == f"{change.isoformat()}T09:00:00{offsets[1]}" and eve.isoformat().endswith(offsets[0])
    assert ends.astimezone(timezone.utc) - eve.astimezone(timezone.utc) == td(hours=hours)
    assert in_quiet(eve, S) and in_quiet(eve.replace(hour=23, minute=59), S)
    for hour in range(0, 9):  # every hour of the night that exists that day, both 1 AMs on the fall-back day
        for fold in (0, 1):
            local = datetime.combine(change, datetime.min.time(), TZ).replace(hour=hour, minute=30, fold=fold)
            assert in_quiet(local, S) and quiet_ends(local, S) == ends, local
    morning = datetime.combine(change, datetime.min.time(), TZ).replace(hour=9)
    assert not in_quiet(morning, S) and not in_quiet(morning.replace(minute=1), S)
    assert in_quiet(morning.replace(hour=8, minute=59), S)
    # after the quiet hours end, the next end is the next morning's 09:00
    assert quiet_ends(morning.replace(minute=30), S).isoformat() == (
        f"{(change + td(days=1)).isoformat()}T09:00:00{offsets[1]}")
    # the daily cap's next day: from the afternoon before the change, it is that morning at 09:00
    assert next_day(eve.replace(hour=15), S) == ends and next_day(eve.replace(hour=15), S).isoformat() == ends.isoformat()
    assert next_day(morning.replace(hour=15), S).isoformat() == f"{(change + td(days=1)).isoformat()}T09:00:00{offsets[1]}"


def test_a_question_in_quiet_hours_is_open_at_once_and_its_email_waits(quiet):
    stranger(quiet, "sam", "Sam Lee", "Tuesday December 1 at 3pm")
    summary = tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    assert questions_sent(quiet) == []
    qid, q = by_sender(quiet)["sam@sam.example.org"]
    assert q["status"] == "open" and q["emailed"] == "waiting" and not q["message_id"]
    assert q["wait"]["asks_at"] == "09:00" and "quiet hours" in q["wait"]["why"]
    waited = [e for e in read_trace(Path(summary["trace"])) if e["type"] == "question_waiting"]
    assert waited and waited[0]["qid"] == qid and "quiet hours" in waited[0]["why"]
    # the monitor's status and the approval page show it as waiting, and say when it asks by email
    view = Ledger(quiet.state_dir).open_questions_view()
    assert view == [{**view[0], "id": qid, "email": "waiting", "asks_at": "09:00"}]
    digest = (quiet.state_dir / "digest_items.jsonl").read_text()
    assert "waits until 09:00" in digest
    # a run still inside quiet hours sends nothing; the first run after 9 AM sends it, as the same email
    tick(quiet, datetime(2026, 12, 1, 7, 0, tzinfo=TZ))
    assert questions_sent(quiet) == []
    tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ))
    sent = questions_sent(quiet)
    assert len(sent) == 1 and f"Steward question {qid}" in sent[0].read_text()
    q = Ledger(quiet.state_dir).questions[qid]
    assert q["emailed"] is True and q["message_id"] and "wait" not in q and q["waited"]["asks_at"] == "09:00"
    # and the one-word reply still works
    write_mock_answer(quiet, qid, "BOOK")
    tick(quiet, datetime(2026, 12, 1, 9, 30, tzinfo=TZ))
    created = json.loads((quiet.state_dir / "mock_calendar_created.json").read_text())
    assert [e["start"][:16] for e in created] == ["2026-12-01T15:00"]


def test_waiting_questions_go_out_in_one_email_soonest_meeting_first(quiet):
    stranger(quiet, "sam", "Sam Lee", "Thursday December 3 at 2pm")
    stranger(quiet, "dana", "Dana Fox", "Tuesday December 1 at 11am")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ))
    sent = questions_sent(quiet)
    assert len(sent) == 1
    text = sent[0].read_text()
    people = by_sender(quiet)
    dana, sam = people["dana@dana.example.org"][0], people["sam@sam.example.org"][0]
    assert "Subject: Steward: 2 questions for you" in text
    assert text.index(dana) < text.index(sam)  # Tuesday's meeting before Thursday's
    assert "--- 1 of 2 ---" in text and '"1 <word>"' in text
    ledger = Ledger(quiet.state_dir).questions
    assert ledger[dana]["position"] == 1 and ledger[sam]["position"] == 2
    assert ledger[dana]["message_id"] == ledger[sam]["message_id"]
    # one reply answers both, one line each; a bare word would not say which
    write_mock_answer(quiet, dana, "BOOK")
    reply = next((quiet.state_dir / "owner_sent").glob("*.eml"))
    reply.write_text(reply.read_text().replace("\n1 BOOK\n", "\n1 BOOK\n2 IGNORE\n"))
    tick(quiet, datetime(2026, 12, 1, 9, 30, tzinfo=TZ))
    ledger = Ledger(quiet.state_dir).questions
    assert ledger[dana]["answer"] == "BOOK" and ledger[sam]["answer"] == "IGNORE"


def test_a_bare_word_does_not_answer_a_gathered_email(quiet):
    stranger(quiet, "sam", "Sam Lee", "Thursday December 3 at 2pm")
    stranger(quiet, "dana", "Dana Fox", "Tuesday December 1 at 11am")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ))
    dana = by_sender(quiet)["dana@dana.example.org"][0]
    write_mock_answer(quiet, dana, "BOOK")
    reply = next((quiet.state_dir / "owner_sent").glob("*.eml"))
    reply.write_text(reply.read_text().replace("\n1 BOOK\n", "\nBOOK\n"))
    tick(quiet, datetime(2026, 12, 1, 9, 30, tzinfo=TZ))
    assert all(q["status"] == "open" for q in Ledger(quiet.state_dir).questions.values())
    assert not (quiet.state_dir / "mock_calendar_created.json").exists()


def test_a_question_answered_on_the_page_while_waiting_is_never_emailed(quiet):
    stranger(quiet, "sam", "Sam Lee", "Tuesday December 1 at 3pm")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    qid, _ = by_sender(quiet)["sam@sam.example.org"]
    write_local_answer(quiet, qid, "IGNORE", source="page")
    tick(quiet, datetime(2026, 11, 30, 23, 30, tzinfo=TZ))
    assert Ledger(quiet.state_dir).questions[qid]["status"] == "answered"
    tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ))
    assert questions_sent(quiet) == []


def test_the_daily_cap_holds_the_rest_until_the_next_day(quiet):
    quiet.questions_per_day = 1
    stranger(quiet, "sam", "Sam Lee", "Thursday December 3 at 2pm")
    stranger(quiet, "dana", "Dana Fox", "Friday December 4 at 11am")
    summary = tick(quiet, datetime(2026, 12, 1, 10, 0, tzinfo=TZ))
    assert len(questions_sent(quiet)) == 1
    people = by_sender(quiet)
    waiting = [q for _, q in people.values() if q.get("emailed") == "waiting"]
    assert len(waiting) == 1 and "daily cap of 1" in waiting[0]["wait"]["why"]
    assert waiting[0]["wait"]["until"].startswith("2026-12-02T09:00")
    assert any(e["type"] == "question_waiting" and "daily cap" in e["why"] for e in read_trace(Path(summary["trace"])))
    tick(quiet, datetime(2026, 12, 1, 15, 0, tzinfo=TZ))
    assert len(questions_sent(quiet)) == 1
    tick(quiet, datetime(2026, 12, 2, 9, 5, tzinfo=TZ))
    assert len(questions_sent(quiet)) == 2


def test_new_questions_join_the_waiting_ones_in_the_same_email(quiet):
    stranger(quiet, "sam", "Sam Lee", "Thursday December 3 at 2pm")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    stranger(quiet, "dana", "Dana Fox", "Tuesday December 1 at 11am")
    tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ))  # Dana's arrives in the same run the waiting one goes
    sent = questions_sent(quiet)
    assert len(sent) == 1 and "Steward: 2 questions for you" in sent[0].read_text()


def test_the_gathered_email_waits_in_the_undo_window_and_undo_keeps_it_off_email(quiet):
    stranger(quiet, "sam", "Sam Lee", "Tuesday December 1 at 3pm")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    quiet.undo_seconds = 30
    tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ), wait_outbox=False)
    from steward.outbox import Outbox
    from steward.agent import flush, RunState
    from steward.safety import Breakers, KillSwitch
    from steward.trace import Tracer

    queued = Outbox(quiet.state_dir).queued()
    assert len(queued) == 1 and queued[0]["actions"][0]["tool"] == "ask_owner"
    qid, q = by_sender(quiet)["sam@sam.example.org"]
    assert q["emailed"] == "queued"
    Outbox(quiet.state_dir).request_cancel(queued[0]["id"])
    with at(quiet, datetime(2026, 12, 1, 9, 6, tzinfo=TZ)):
        tracer, kill = Tracer(quiet.trace_dir, echo=None), KillSwitch(quiet.stop_file)
        flush(quiet, None, None, tracer, kill, Breakers(quiet, kill, tracer), RunState(), Ledger(quiet.state_dir))
        tracer.close()
    quiet.undo_seconds = 0
    tick(quiet, datetime(2026, 12, 1, 9, 30, tzinfo=TZ))
    assert questions_sent(quiet) == []
    view = Ledger(quiet.state_dir).open_questions_view()
    assert view[0]["id"] == qid and view[0]["email"] == "not sent: you undid it"


# ---------- the kill switch, the per-run cap and the body limit

def sent_qids(settings) -> list[str]:
    """Every question id in every question email that went out, once per email it went out in."""
    ids = list(Ledger(settings.state_dir).questions)
    return [qid for path in questions_sent(settings) for qid in ids if qid in path.read_text()]


def test_a_gathered_email_cancelled_by_the_kill_switch_waits_again_and_goes_out_once(quiet):
    from steward.outbox import Outbox
    from steward.web import engage_kill_switch

    stranger(quiet, "sam", "Sam Lee", "Tuesday December 1 at 3pm")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    quiet.undo_seconds = 30
    tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ), wait_outbox=False)
    qid, q = by_sender(quiet)["sam@sam.example.org"]
    assert q["emailed"] == "queued" and len(Outbox(quiet.state_dir).queued()) == 1
    # Stop: the next run (the worker makes one while stopped) cancels what waits in the outbox, as the kill switch
    assert len(engage_kill_switch(quiet, "test")) == 1
    assert tick(quiet, datetime(2026, 12, 1, 9, 6, tzinfo=TZ))["status"] == "killed"
    bundle = Outbox(quiet.state_dir).items()[-1]
    assert bundle["status"] == "cancelled" and bundle["cancel_reason"] == "kill switch"
    assert questions_sent(quiet) == []
    # Resume: unlike an owner's undo, the question waits again and goes out on the next run, exactly once
    release(quiet.stop_file)
    quiet.undo_seconds = 0
    tick(quiet, datetime(2026, 12, 1, 9, 30, tzinfo=TZ))
    q = Ledger(quiet.state_dir).questions[qid]
    assert q["emailed"] is True and q["status"] == "open"
    tick(quiet, datetime(2026, 12, 1, 10, 0, tzinfo=TZ))
    tick(quiet, datetime(2026, 12, 2, 10, 0, tzinfo=TZ))
    assert sent_qids(quiet) == [qid]


def test_a_stop_then_resume_before_any_run_still_emails_the_gathered_questions(quiet):
    from steward.web import engage_kill_switch

    stranger(quiet, "sam", "Sam Lee", "Tuesday December 1 at 3pm")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    quiet.undo_seconds = 30
    tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ), wait_outbox=False)
    qid, _ = by_sender(quiet)["sam@sam.example.org"]
    assert len(engage_kill_switch(quiet, "stop command")) == 1  # `python -m steward stop`
    release(quiet.stop_file)  # `python -m steward resume`, before any run
    quiet.undo_seconds = 0
    tick(quiet, datetime(2026, 12, 1, 9, 30, tzinfo=TZ))
    tick(quiet, datetime(2026, 12, 1, 10, 0, tzinfo=TZ))
    assert Ledger(quiet.state_dir).questions[qid]["emailed"] is True and sent_qids(quiet) == [qid]


def test_the_per_run_cap_sends_one_question_a_run_and_never_one_twice(quiet):
    quiet.max_questions_per_run = 1
    stranger(quiet, "sam", "Sam Lee", "Thursday December 3 at 2pm")
    stranger(quiet, "dana", "Dana Fox", "Tuesday December 1 at 11am")
    stranger(quiet, "lee", "Lee Park", "Wednesday December 2 at 4pm")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    assert questions_sent(quiet) == [] and len(by_sender(quiet)) == 3
    people = {who.split("@")[0]: qid for who, (qid, _) in by_sender(quiet).items()}
    order = []
    for minute in (5, 10, 15):
        summary = tick(quiet, datetime(2026, 12, 1, 9, minute, tzinfo=TZ))
        new = [qid for qid in sent_qids(quiet) if qid not in order]
        assert len(new) == 1, (minute, new)
        order += new
        still = [e for e in read_trace(Path(summary["trace"])) if e["type"] == "question_waiting"]
        assert len(still) == 3 - len(order)
        assert all("goes on the next run" in e["why"] for e in still)
        for qid, q in Ledger(quiet.state_dir).questions.items():
            if qid not in order:
                assert q["emailed"] == "waiting" and "goes on the next run" in q["wait"]["why"]
    assert order == [people["dana"], people["lee"], people["sam"]]  # soonest meeting first, one a run
    tick(quiet, datetime(2026, 12, 1, 9, 20, tzinfo=TZ))
    assert sorted(sent_qids(quiet)) == sorted(people.values())  # all sent, none twice
    assert all(q["emailed"] is True for q in Ledger(quiet.state_dir).questions.values())


def test_questions_that_do_not_fit_one_email_go_out_on_the_next_run(quiet):
    from steward.guard import MAX_BODY_CHARS

    stranger(quiet, "sam", "Sam Lee", "Thursday December 3 at 2pm")
    stranger(quiet, "dana", "Dana Fox", "Tuesday December 1 at 11am")
    stranger(quiet, "lee", "Lee Park", "Wednesday December 2 at 4pm")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    # Pad each question's own block so two fit under the guard's body limit (less a margin) and three do not.
    limit = MAX_BODY_CHARS - 200
    ledger = Ledger(quiet.state_dir)
    pending = sorted(waiting(ledger).items(), key=lambda kv: soonest(kv[1]))
    three = len(compose(pending, quiet)[1])
    pad = 0 if three > limit else (limit - three) // 3 + 20
    for q in ledger.questions.values():
        q["letter"]["body"] = ("Agenda notes. " * (pad // 14 + 1))[:pad] + "\n" * bool(pad) + q["letter"]["body"]
    ledger.save()
    pending = sorted(waiting(ledger).items(), key=lambda kv: soonest(kv[1]))
    assert len(compose(pending[:2], quiet)[1]) <= limit < len(compose(pending, quiet)[1])
    people = {who.split("@")[0]: qid for who, (qid, _) in by_sender(quiet).items()}
    summary = tick(quiet, datetime(2026, 12, 1, 9, 5, tzinfo=TZ))
    first = questions_sent(quiet)
    assert len(first) == 1
    text = first[0].read_text()
    assert "Steward: 2 questions for you" in text and people["dana"] in text and people["lee"] in text
    assert people["sam"] not in text
    waited = [e for e in read_trace(Path(summary["trace"])) if e["type"] == "question_waiting"]
    assert [e["qid"] for e in waited] == [people["sam"]] and "goes on the next run" in waited[0]["why"]
    tick(quiet, datetime(2026, 12, 1, 9, 10, tzinfo=TZ))
    assert len(questions_sent(quiet)) == 2
    assert sorted(sent_qids(quiet)) == sorted(people.values())  # all sent, none twice


# ---------- one run at night with everything at once

def test_a_night_run_answers_the_ask_holds_the_question_and_sends_one_digest(quiet):
    """At 23:00: an owner's STEWARD ASK is still answered (quiet hours hold only questions to the owner), a
    stranger's question waits for 09:00, and the first noticed look and a recovery alert share one digest."""
    from email.utils import format_datetime

    from steward import alerts
    from test_noticed import sent

    night = datetime(2026, 11, 30, 23, 0, tzinfo=TZ)
    stranger(quiet, "sam", "Sam Lee", "Tuesday December 1 at 3pm")
    owner_sent = quiet.state_dir / "owner_sent"
    sent(owner_sent, "gus@lakeside.example", 20, 4)
    (owner_sent / "ask-1.eml").write_bytes((
        "From: owner@example.com\r\nTo: owner@example.com\r\nSubject: STEWARD ASK what happened to Sam's email?\r\n"
        f"Date: {format_datetime(night.replace(minute=0) - timedelta(minutes=2))}\r\n"
        "Message-ID: <ask-1@example.com>\r\n\r\n(see subject)\r\n").encode())
    alerts.on_failure(quiet, ConnectionError("Gmail unreachable"), "fetch")
    recovered = alerts.on_success(quiet)
    summary = tick(quiet, night, with_digest=True)
    assert summary["status"] == "ok"
    out = sorted(p.name for p in (quiet.state_dir / "outbox").glob("*.eml"))
    # the Ask answer goes out in quiet hours
    assert len([n for n in out if n.endswith("-answer.eml")]) == 1
    # the question waits for the morning
    assert questions_sent(quiet) == []
    _, q = by_sender(quiet)["sam@sam.example.org"]
    assert q["emailed"] == "waiting" and q["wait"]["asks_at"] == "09:00"
    # one digest, carrying the noticed offer and the recovery alert
    digests = [n for n in out if "digest" in n]
    assert len(digests) == 1, out
    text = (quiet.state_dir / "outbox" / digests[0]).read_text()
    assert "What Steward noticed" in text and "gus@lakeside.example" in text
    assert recovered["message"][:40] in text
    assert alerts.digest_lines(quiet, night) == []  # the alert is marked as told
    events = read_trace(Path(summary["trace"]))
    assert len([e for e in events if e.get("rule") == "noticed_offer"]) == 1


def test_a_question_whose_email_waits_still_counts_as_asked_you(quiet):
    """The overview and Ask Steward say Steward asked you, even while the question's email waits for quiet hours."""
    from steward.store import Store

    stranger(quiet, "sam", "Sam Lee", "Tuesday December 1 at 3pm")
    tick(quiet, datetime(2026, 11, 30, 23, 0, tzinfo=TZ))
    store = Store.for_settings(quiet)
    store.sync(quiet)
    assert [r["sender"] for r in store.emails(limit=50) if r["outcome"] == "asked you"] == ["sam@sam.example.org"]
