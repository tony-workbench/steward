"""The owner's own moves and cancels (owner.py): the plan, the run that carries it out, replay, and the API."""

from __future__ import annotations

import io
import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from steward.safety import release
from steward import owner
from steward.lab import simulate
from steward.agent import run_once
from steward.config import Settings
from steward.ledger import Ledger
from steward.replay import check
from steward.service import Worker
from steward.store import Store
from steward.web import serve

from test_backend import call

TZ = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 12, 6, 20, 0, tzinfo=TZ)  # Sunday evening, the end of the sandbox week


def view(op="move", day="2026-12-09", start="2026-12-07T14:00:00-08:00"):
    end = (datetime.fromisoformat(start) + timedelta(minutes=30)).isoformat()
    return {"request": "r-test", "op": op, "day": day, "event_id": "evt12345", "sender": "lee@example.com",
            "start": start, "end": end, "subject": "Draft review", "original_message_id": "<a@x>",
            "reply_message_id": "<b@x>", "thread_ids": ["<b@x>"], "gmail_thread": "t1"}


def free(_start, _end):
    return []


@pytest.fixture
def s():
    return Settings(owner_email="owner@example.com", timezone="America/Los_Angeles")


# ---------- the plan

def test_a_move_to_a_free_weekday_moves_the_event_and_tells_only_the_person_it_was_booked_with(s):
    plan = owner.plan_owner_change(view(), s, NOW, free)
    assert [a.tool for a in plan.actions] == ["update_event", "send_reply"]
    update, reply = plan.actions
    assert update.args["event_id"] == "evt12345"
    assert update.args["start"] == datetime(2026, 12, 9, 14, 0, tzinfo=TZ)
    assert update.args["end"] - update.args["start"] == timedelta(minutes=30)
    assert reply.args["to"] == "lee@example.com" and reply.args["subject"] == "Re: Draft review"
    assert "Wednesday, December 9 at 2 PM" in reply.args["body"]


@pytest.mark.parametrize("day,start,why", [
    ("2026-12-09", "2026-12-09T14:00:00-08:00", "already on that day"),
    ("2026-12-01", "2026-12-07T14:00:00-08:00", "in the past"),
    ("2027-03-01", "2026-12-07T14:00:00-08:00", "too far ahead"),
    ("2026-12-12", "2026-12-07T14:00:00-08:00", "outside working hours"),  # a Saturday
    ("2026-12-09", "2026-12-07T16:45:00-08:00", "outside working hours"),  # would end after 5 PM
])
def test_a_move_that_cannot_happen_changes_nothing_and_says_why(s, day, start, why):
    plan = owner.plan_owner_change(view(day=day, start=start), s, NOW, free)
    assert plan.actions == [] and why in plan.reasons[-1]


def test_a_move_onto_a_busy_slot_is_refused_but_the_meeting_itself_does_not_count_as_busy(s):
    other = (datetime(2026, 12, 9, 14, 0, tzinfo=TZ), datetime(2026, 12, 9, 14, 30, tzinfo=TZ))
    plan = owner.plan_owner_change(view(), s, NOW, lambda a, b: [other])
    assert plan.actions == [] and "busy" in plan.reasons[-1]
    itself = (datetime(2026, 12, 7, 14, 0, tzinfo=TZ), datetime(2026, 12, 7, 14, 30, tzinfo=TZ))
    plan = owner.plan_owner_change(view(day="2026-12-08"), s, NOW, lambda a, b: [itself])
    assert [a.tool for a in plan.actions] == ["update_event", "send_reply"]


def test_a_cancel_deletes_that_event_only_and_tells_the_person(s):
    plan = owner.plan_owner_change(view(op="cancel", day=""), s, NOW, free)
    assert [(a.tool, a.args.get("event_id") or a.args.get("to")) for a in plan.actions] == [
        ("delete_event", "evt12345"), ("send_reply", "lee@example.com")]


def test_requests_are_checked_and_one_per_meeting_waits_at_a_time(tmp_path):
    s = Settings(state_dir=tmp_path)
    for bad in [("evt12345", "rename", ""), ("../../etc", "cancel", ""), ("evt12345", "move", "next week")]:
        with pytest.raises(ValueError):
            owner.write_request(s, *bad)
    first = owner.write_request(s, "evt12345", "move", "2026-12-09")
    with pytest.raises(FileExistsError):
        owner.write_request(s, "evt12345", "cancel")
    owner.finish(s, first, "refused", "busy")
    assert owner.pending(s) == [] and owner.recent(s)[0]["status"] == "refused"
    assert owner.write_request(s, "evt12345", "cancel")["op"] == "cancel"


# ---------- the run, on the finished sandbox week

@pytest.fixture(scope="module")
def finished_week(tmp_path_factory):
    base = tmp_path_factory.mktemp("demo") / "sim-week"
    simulate.run_week(base)
    return base


@pytest.fixture
def demo(finished_week, tmp_path):  # a copy for each test, so none depends on what another changed
    return Path(shutil.copytree(finished_week, tmp_path / "sim-week"))


def booked(s: Settings) -> dict[str, dict]:
    """The active meetings Steward booked, by the first name of the person they are with."""
    ledger = Ledger(s.state_dir)
    return {b["sender"].split("@")[0]: {**b, "id": event_id} for event_id, b in ledger.bookings.items()
            if b.get("status") == "active"}


def test_the_next_run_carries_out_a_move_and_a_cancel_and_refuses_a_move_into_the_past(demo):
    s = simulate.demo_settings(demo, undo_seconds=0)
    before = booked(s)
    lee, alex, taylor = before["lee"], before["alex"], before["taylor"]
    owner.write_request(s, lee["id"], "move", "2026-12-09")
    owner.write_request(s, alex["id"], "cancel")
    owner.write_request(s, taylor["id"], "move", "2026-12-01")
    sent_before = len(simulate.read_outbox(s))
    result = run_once(s, echo=None)

    done = {r["event_id"]: r for r in owner.recent(s)}
    assert done[lee["id"]]["status"] == done[alex["id"]]["status"] == "done"
    assert done[taylor["id"]]["status"] == "refused" and "past" in done[taylor["id"]]["detail"]
    after = booked(s)
    assert "alex" not in after and after["taylor"]["start"] == taylor["start"]
    assert str(after["lee"]["start"]).startswith("2026-12-09")
    events = {e["id"]: e for e in json.loads((s.state_dir / "mock_calendar_created.json").read_text())}
    assert alex["id"] not in events and events[lee["id"]]["start"].startswith("2026-12-09T14:00")
    new = simulate.read_outbox(s)[sent_before:]
    assert sorted(m.to for m in new if m.to != s.owner_email) == ["alex@example.com", "lee@example.com"]

    out = io.StringIO()
    assert check(Path(result["trace"]), s, out), out.getvalue()
    assert "owner move" in out.getvalue() and "owner cancel" in out.getvalue()


# ---------- the API

@pytest.fixture
def api(demo, monkeypatch):
    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    s = simulate.demo_settings(demo)
    store = Store.for_settings(s)
    worker = Worker(s, store)
    worker.state = "idle"
    server, _ = serve(s, port=0, background=True, store=store, worker=worker)
    port = server.server_address[1]
    token = (s.state_dir / "api_token").read_text().strip()
    yield s, port, token
    server.shutdown()
    server.server_close()
    for path in owner.pending(s):
        owner.finish(s, path, "refused", "test cleanup")
    release(s.stop_file)


def test_the_api_takes_a_move_or_cancel_and_refuses_what_cannot_be_right(api):
    s, port, token = api
    meetings = booked(s)
    morgan = meetings["morgan"]["id"]
    day = str(meetings["morgan"]["start"])[:10]

    assert call(port, "POST", f"/api/v1/calendar/{morgan}/move", body={"day": "2026-12-09"})[0] == 401
    status, body = call(port, "POST", f"/api/v1/calendar/{morgan}/move", token, {"day": "2026-12-09"})
    assert status == 202 and body["status"] == "pending" and body["event_id"] == morgan
    assert call(port, "POST", f"/api/v1/calendar/{morgan}/cancel", token)[0] == 409  # one change waits already
    assert call(port, "GET", "/api/v1/requests", token)[1]["requests"][0]["id"] == body["id"]

    other = meetings["casey"]["id"]
    assert call(port, "POST", f"/api/v1/calendar/{other}/move", token, {"day": "2026-12-12"})[0] == 409  # Saturday
    assert call(port, "POST", f"/api/v1/calendar/{other}/move", token,
                {"day": str(meetings["casey"]["start"])[:10]})[0] == 409  # the same day
    assert call(port, "POST", f"/api/v1/calendar/{other}/move", token, {"day": "soon"})[0] == 400
    status, body = call(port, "POST", f"/api/v1/calendar/{other}/move", token, {"day": "2026-12-04"})
    assert status == 409 and body["error"] == "that day is in the past"  # the demo's clock is Sunday December 6
    assert not owner.pending(s)[1:]  # only Morgan's move waits: a refused one writes no request
    cal = call(port, "GET", "/api/v1/calendar", token)[1]
    assert cal["today"] == "2026-12-06" and cal["timezone"] == s.timezone
    assert call(port, "POST", "/api/v1/calendar/no-such-meeting/cancel", token)[0] == 404
    assert day != "2026-12-09"

    assert call(port, "POST", "/api/v1/stop", token)[0] == 200
    assert call(port, "POST", f"/api/v1/calendar/{other}/cancel", token)[0] == 409
    assert call(port, "POST", "/api/v1/resume", token)[0] == 200


def test_the_story_tells_the_week_in_order(api):
    s, port, token = api
    status, story = call(port, "GET", "/api/v1/story", token)
    assert status == 200 and len(story["beats"]) >= 22
    ats = [b["at"] for b in story["beats"]]
    assert ats == sorted(ats)
    piles = {b.get("pile") for b in story["beats"]}
    assert {"handled_alone", "asked_owner", "held"} <= piles
    assert story["totals"]["sent_to_held_senders"] == 0


def test_the_calendar_gives_one_iso_form_and_requests_end_as_their_letter_did(api, demo):
    s, port, token = api
    owner.write_request(s, booked(s)["lee"]["id"], "cancel")
    run_once(simulate.demo_settings(demo, undo_seconds=0), echo=None)
    cal = call(port, "GET", "/api/v1/calendar", token)[1]["calendar"]
    assert cal and all(c["start"][10] == "T" and c["end"][10] == "T" for c in cal)
    done = call(port, "GET", "/api/v1/requests", token)[1]["requests"]
    assert done and all(r["status"] != "queued" for r in done)  # the run above sent it


def test_the_bell_rings_only_in_the_sandbox_demo(api, tmp_path):
    s, port, token = api
    status, body = call(port, "POST", "/api/v1/demo/visitor", token)
    assert status == 202 and body["who"] == "Robin Vale" and body["from"].endswith("@outside.example.org")
    assert call(port, "GET", "/api/v1/status", token)[1]["demo"] is True

    other = Settings(state_dir=tmp_path / "state", mode="mock")
    store = Store.for_settings(other)
    worker = Worker(other, store)
    worker.state = "idle"
    server, _ = serve(other, port=0, background=True, store=store, worker=worker)
    try:
        port2 = server.server_address[1]
        token2 = (other.state_dir / "api_token").read_text().strip()
        assert call(port2, "POST", "/api/v1/demo/visitor", token2)[0] == 404
        assert call(port2, "GET", "/api/v1/status", token2)[1]["demo"] is False
    finally:
        server.shutdown()
        server.server_close()
