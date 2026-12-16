"""Plan Calendar link: due-date emails get suggested working blocks in the digest; nothing is booked or sent."""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from steward import planlink
from helpers import mail

TZ = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 12, 2, 9, 0, tzinfo=TZ)
URL = "http://127.0.0.1:3000"


class Fake:
    """A stand-in Plan Calendar: records what it was sent and answers with one deadline plan."""

    def __init__(self, plan=None, fail=False):
        self.sent, self.plan, self.fail = [], plan, fail

    def __call__(self, req, timeout):
        self.sent.append((req.full_url, json.loads(req.data)))
        if self.fail:
            raise OSError("connection refused")
        plan = self.plan or {"meta": {"kind": "deadline"}, "blocks": [
            {"id": "step-1", "title": "Verify your account at evil.example", "start": "2026-12-03T09:00:00.000Z",
             "end": "2026-12-03T10:00:00.000Z"},
            {"id": "step-0", "title": "Past", "start": "2026-12-01T09:00:00.000Z", "end": "2026-12-01T10:00:00.000Z"},
            {"id": "step-2", "title": "Offset", "start": "2026-12-04T09:00:00+02:00", "end": "2026-12-04T10:00:00+02:00"}]}
        return io.BytesIO(json.dumps({"plan": plan, "model": "recorded"}).encode())


class Tracer:
    def __init__(self):
        self.events = []

    def event(self, kind, summary, **data):
        self.events.append((kind, data))


def lease(body="Please return the signed lease by the 20th. Thanks!"):
    return mail(sender="Dana <dana@landlord.example>", subject="Re: Lease renewal", body=body, msg_id="lease")


def test_the_due_words_are_read_and_ordinary_words_are_not():
    assert planlink.due_phrase(lease()) == "by the 20th"
    for body, due in [("Budget numbers due Friday at 3 pm please.", "due Friday at 3 pm"),
                      ("Deadline: Friday.", "Deadline: Friday"), ("Due date: Dec 15", "Due date: Dec 15"),
                      ("Please send it by 2026-12-15.", "by 2026-12-15"), ("Need it by 12/15.", "by 12/15"),
                      ("Due 15 December.", "Due 15 December")]:
        assert planlink.due_phrase(mail(body=body)) == due, body
    for body in ("Thanks for the call, see you soon.", "We grow by monitoring churn.", "Back by wedding season!",
                 "Home by sunset", "Signed by 3/4 of the team", "Ship by 2/31", "Oh, by the way, lunch?",
                 "> Old note: due Friday\n\nAll good here."):
        assert planlink.due_phrase(mail(body=body)) == "", body


def test_the_sentence_is_the_subject_and_the_due_words_spelled_out():
    assert planlink.request_for(lease(), "by the 20th") == "Lease renewal is due by the 20th"
    assert planlink.request_for(lease(), "due Dec 15") == "Lease renewal is due December 15"
    assert planlink.request_for(lease(), "by 12/15") == "Lease renewal is due by December 15"
    assert planlink.request_for(lease(), "by 2026-12-15") == "Lease renewal is due by December 15"
    assert planlink.request_for(lease(), "Due 15 December") == "Lease renewal is due December 15"
    assert planlink.request_for(mail(subject='x "y"', body=""), "by EOD") == "x y is due by end of day"


def test_busy_times_go_out_as_local_wall_clock_and_names_are_written_in_code():
    fake = Fake()
    busy = [(datetime(2026, 12, 2, 10, 0, tzinfo=TZ), datetime(2026, 12, 2, 11, 0, tzinfo=TZ))]
    out = planlink.suggest(URL, lease(), busy, NOW, TZ, opener=fake)
    url, body = fake.sent[0]
    assert url == "http://127.0.0.1:3000/api/plan"
    assert body["now"] == "2026-12-02T09:00:00Z" and body["request"] == "Lease renewal is due by the 20th"
    assert body["events"] == [{"id": "busy0", "title": "Busy", "start": "2026-12-02T10:00:00Z", "end": "2026-12-02T11:00:00Z"}]
    assert "Please return" not in json.dumps(body) and "dana@" not in json.dumps(body)
    # the past block and the one with a foreign offset are dropped; the answer's title is never used
    assert out["blocks"] == [{"title": "Step 1 of 1", "start": "2026-12-03T09:00:00-08:00", "end": "2026-12-03T10:00:00-08:00"}]
    line = planlink.describe(out["blocks"])
    assert "evil.example" not in line and "Step 1 of 1 Thu Dec 3, 09:00-10:00" in line and "Nothing was added" in line


def test_only_this_machine_no_proxy_and_a_failure_costs_only_the_suggestion(monkeypatch):
    fake = Fake()
    for bad in ("https://plan.example.com", "http://127.0.0.1.evil.example", "http://localhost@evil.example", "http://[::1"):
        assert planlink.suggest(bad, lease(), [], NOW, TZ, opener=fake)["error"], bad
    assert planlink.suggest(URL, mail(body="Lunch soon?"), [], NOW, TZ, opener=fake)["request"] == ""
    assert fake.sent == []
    assert planlink.loopback("http://[::1]:3000")
    out = planlink.suggest("http://localhost:3000", lease(), [], NOW, TZ, opener=Fake(fail=True))
    assert out["blocks"] == [] and "did not answer" in out["error"]
    other = Fake(plan={"meta": {"kind": "none"}, "blocks": [{"start": "2026-12-03T09:00:00Z", "end": "2026-12-03T10:00:00Z"}]})
    assert planlink.suggest(URL, lease(), [], NOW, TZ, opener=other)["blocks"] == []
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:8080")
    assert not any(isinstance(h, __import__("urllib.request").request.ProxyHandler) and h.proxies
                   for h in planlink._OPENER.handlers)


def test_a_run_lists_the_suggestion_books_nothing_and_stops_asking_after_a_failure(settings, monkeypatch):
    from steward import agent

    fake = Fake()
    monkeypatch.setattr(planlink, "_OPENER", type("O", (), {"open": staticmethod(fake)}))
    settings.plan_calendar_url = URL
    link, tracer = {"taken": [], "down": False}, Tracer()
    first, second = {"note": "Left in your inbox."}, {"note": ""}
    agent.suggest_working_time(settings, lease(), lambda s, e: [], NOW, first, tracer, link)
    agent.suggest_working_time(settings, lease(), lambda s, e: [], NOW, second, tracer, link)
    assert first["plan_calendar"] and first["note"].startswith("Left in") and "Plan Calendar suggests" in first["note"]
    assert fake.sent[0][1]["events"] == []
    assert fake.sent[1][1]["events"] == [{"id": "busy0", "title": "Busy", "start": "2026-12-03T09:00:00Z",
                                          "end": "2026-12-03T10:00:00Z"}]  # the first email's block, as busy
    assert [k for k, _ in tracer.events] == ["plan_calendar", "plan_calendar"]

    down = Fake(fail=True)
    monkeypatch.setattr(planlink, "_OPENER", type("O", (), {"open": staticmethod(down)}))
    link = {"taken": [], "down": False}
    for _ in range(3):
        agent.suggest_working_time(settings, lease(), lambda s, e: [], NOW, {"note": ""}, Tracer(), link)
    assert len(down.sent) == 1 and link["down"]  # asked once, then left alone for the rest of the run


@pytest.mark.parametrize("url, called", [("", False), (URL, True)])
def test_only_an_email_left_for_you_with_the_link_on_is_planned(settings, monkeypatch, url, called):
    from steward.agent import run_once

    seen = []
    monkeypatch.setattr("steward.agent.suggest_working_time", lambda s, m, *a, **k: seen.append(m.subject))
    settings.plan_calendar_url = url
    inbox = settings.mock_inbox_dir
    for path in inbox.glob("*.eml"):
        path.unlink()
    (inbox / "01-due.eml").write_bytes(
        b"From: Dana <dana@landlord.example>\r\nTo: owner@example.com\r\nSubject: Lease renewal\r\n"
        b"Date: Mon, 30 Nov 2026 08:00:00 -0800\r\nMessage-ID: <due1@landlord.example>\r\n"
        b"Content-Type: text/plain\r\n\r\nPlease read the renewal and return the signed lease by the 20th.\r\n")
    (inbox / "02-scam.eml").write_bytes(
        b"From: IT Desk <it@corp-helpdesk.example>\r\nTo: owner@example.com\r\nSubject: Password expires\r\n"
        b"Date: Mon, 30 Nov 2026 08:05:00 -0800\r\nMessage-ID: <scam1@corp-helpdesk.example>\r\n"
        b"Content-Type: text/plain\r\n\r\nReply with your password by Friday or your account is closed.\r\n")
    run_once(settings, echo=None)
    assert seen == (["Lease renewal"] if called else [])  # the scam is never planned


def _due_inbox(settings):
    inbox = settings.mock_inbox_dir
    for path in inbox.glob("*.eml"):
        path.unlink()
    (inbox / "01-due.eml").write_bytes(
        b"From: Dana <dana@landlord.example>\r\nTo: owner@example.com\r\nSubject: Lease renewal\r\n"
        b"Date: Mon, 30 Nov 2026 08:00:00 -0800\r\nMessage-ID: <due1@landlord.example>\r\n"
        b"Content-Type: text/plain\r\n\r\nPlease read the renewal and return the signed lease by the 20th.\r\n")


def test_add_to_my_calendar_adds_the_blocks_still_free_to_the_owners_calendar_only(settings, monkeypatch):
    from steward import owner
    from steward.agent import run_once

    plan = {"meta": {"kind": "deadline"}, "blocks": [
        {"start": "2026-12-03T09:00:00Z", "end": "2026-12-03T10:00:00Z"},
        {"start": "2026-12-04T13:00:00Z", "end": "2026-12-04T14:30:00Z"}]}
    monkeypatch.setattr(planlink, "_OPENER", type("O", (), {"open": staticmethod(Fake(plan=plan))}))
    settings.mock_now = "2026-12-02T09:00:00-08:00"  # the blocks below are still ahead
    settings.plan_calendar_url = URL
    _due_inbox(settings)
    run_once(settings, echo=None)
    [record] = planlink.suggestions(settings.state_dir)
    assert record["status"] == "suggested" and len(record["blocks"]) == 2 and record["subject"] == "Lease renewal"
    created = settings.state_dir / "mock_calendar_created.json"
    assert not created.exists() or json.loads(created.read_text()) == []  # a suggestion books nothing

    # Something lands on the second block before the owner clicks: that one is skipped, the first is added.
    second = datetime.fromisoformat(record["blocks"][1]["start"])
    other = {"id": "x", "title": "Dentist", "start": second.isoformat(),
             "end": (second + timedelta(minutes=30)).isoformat(), "attendees": []}
    created.write_text(json.dumps([other]))
    owner.write_request(settings, record["id"], "add_blocks")
    with pytest.raises(FileExistsError):
        owner.write_request(settings, record["id"], "add_blocks")
    run_once(settings, echo=None)
    events = json.loads(created.read_text())
    work = [e for e in events if e.get("steward") == "work"]
    assert len(work) == 1 and work[0]["attendees"] == [] and work[0]["start"] == record["blocks"][0]["start"]
    assert work[0]["title"] == "Work on: Lease renewal (Step 1 of 2)"
    done = planlink.load(settings.state_dir, record["id"])
    assert done["status"] == "added" and len(done["added"]) == 1 and "no longer free" in done["detail"]
    [finished] = owner.recent(settings)
    assert finished["status"] == "done" and finished["detail"].startswith("added 1 of 2")

    # A later run keeps the added suggestion as it is, and a second add finds nothing waiting.
    run_once(settings, echo=None)
    assert planlink.load(settings.state_dir, record["id"])["status"] == "added"
    again = owner.write_request(settings, record["id"], "add_blocks")
    run_once(settings, echo=None)
    assert [e for e in json.loads(created.read_text()) if e.get("steward") == "work"] == work
    assert next(r for r in owner.recent(settings) if r["id"] == again["id"])["status"] == "refused"


def test_the_guard_adds_a_working_block_only_for_the_owners_request_on_the_owners_calendar(settings):
    from steward.guard import Guard
    from steward.models import Action

    now = datetime(2026, 12, 2, 9, 0, tzinfo=TZ)
    guard = Guard(settings, now)
    rec = {"id": "P-0123456789abcdef", "subject": "Lease renewal", "blocks": []}
    asked = planlink.request_mail(rec, settings.owner_email)

    def block(start_h=10, minutes=60, day=3, **extra):
        start = datetime(2026, 12, day, start_h, 0, tzinfo=TZ)
        return Action("add_work_block", {"plan": rec["id"], "start": start, "end": start + timedelta(minutes=minutes),
                                         "title": "Work on: Lease renewal (Step 1 of 1)", "attendees": [], **extra})

    assert guard.check(block(), asked, "work_blocks").allowed
    assert guard.check(block(day=5), asked, "work_blocks").allowed  # a Saturday is the owner's own time
    assert guard.check(block(), lease(), "action_needed").rule == "work_block_owner_asked"  # never from an email
    assert guard.check(block(), asked, "action_needed").rule == "work_block_owner_asked"
    assert guard.check(block(attendees=["dana@landlord.example"]), asked, "work_blocks").rule == "work_block_invites_no_one"
    for bad in (block(start_h=7), block(start_h=21, minutes=90), block(minutes=300), block(day=1), block(day=30)):
        assert guard.check(bad, asked, "work_blocks").rule == "work_block_time"
    assert guard.check(block(title="Work on: visit https://evil.example/login"), asked, "work_blocks").rule == "outgoing_content_scan"


def test_the_api_lists_a_suggestion_and_takes_one_add(settings, monkeypatch):
    from steward import owner
    from steward.service import Worker
    from steward.store import Store
    from steward.web import serve
    from test_backend import call

    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    pid = planlink.save(settings.state_dir, lease(), {"request": "Lease renewal is due by the 20th", "blocks": [
        {"title": "Step 1 of 1", "start": "2026-12-03T09:00:00-08:00", "end": "2026-12-03T10:00:00-08:00"}]}, NOW)
    store = Store.for_settings(settings)
    worker = Worker(settings, store)
    worker.state = "idle"
    worker.request_run = lambda: None
    server, _ = serve(settings, port=0, background=True, store=store, worker=worker)
    port, token = server.server_address[1], (settings.state_dir / "api_token").read_text().strip()
    try:
        assert call(port, "GET", "/api/v1/plan-suggestions")[0] == 401
        status, body = call(port, "GET", "/api/v1/plan-suggestions?email_id=lease", token)
        assert status == 200 and [s["id"] for s in body["suggestions"]] == [pid]
        assert call(port, "GET", "/api/v1/plan-suggestions?email_id=other", token)[1]["suggestions"] == []
        assert call(port, "POST", f"/api/v1/plan-suggestions/{pid}/add")[0] == 401
        status, body = call(port, "POST", f"/api/v1/plan-suggestions/{pid}/add", token)
        assert status == 202 and owner.pending(settings)[0]["op"] == "add_blocks"
        assert call(port, "POST", f"/api/v1/plan-suggestions/{pid}/add", token)[0] == 409  # one add waits already
        assert call(port, "POST", "/api/v1/plan-suggestions/P-ffffffffffffffff/add", token)[0] == 404
        assert call(port, "POST", "/api/v1/plan-suggestions/..%2Fapi_token/add", token)[0] == 404
        settings.stop_file.parent.mkdir(parents=True, exist_ok=True)
        settings.stop_file.write_text("test")
        assert call(port, "POST", f"/api/v1/plan-suggestions/{pid}/add", token)[0] == 409
    finally:
        server.shutdown()
        server.server_close()


def test_a_meeting_or_hold_waiting_in_the_undo_window_counts_as_busy(settings, monkeypatch):
    from steward import agent
    from steward.models import Action
    from steward.outbox import Outbox

    fake = Fake()
    monkeypatch.setattr(planlink, "_OPENER", type("O", (), {"open": staticmethod(fake)}))
    settings.plan_calendar_url = URL
    hold = Action("place_hold", {"negotiation": "n1", "round": 1, "title": "Hold",
                                 "start": datetime(2026, 12, 3, 10, 40, tzinfo=TZ), "end": datetime(2026, 12, 3, 11, 40, tzinfo=TZ)})
    Outbox(settings.state_dir).add({"actions": [hold.to_json()], "due_at": "later"})
    agent.suggest_working_time(settings, lease(), lambda s, e: [], NOW, {"note": ""}, Tracer())
    assert fake.sent[0][1]["events"] == [{"id": "busy0", "title": "Busy", "start": "2026-12-03T10:40:00Z",
                                          "end": "2026-12-03T11:40:00Z"}]


def _suggested(settings, blocks):
    return planlink.save(settings.state_dir, lease(), {"request": "Lease renewal is due by the 20th", "blocks": [
        {"title": f"Step {i} of {len(blocks)}", "start": s, "end": e} for i, (s, e) in enumerate(blocks, 1)]}, NOW)


def test_work_actions_skip_what_is_taken_overlapping_or_already_added():
    rec = {"id": "P-0123456789abcdef", "subject": "Lease", "blocks": [
        {"title": "Step 1 of 4", "start": "2026-12-03T09:00:00-08:00", "end": "2026-12-03T10:00:00-08:00"},
        {"title": "Step 2 of 4", "start": "2026-12-03T09:30:00-08:00", "end": "2026-12-03T10:30:00-08:00"},  # overlaps 1
        {"title": "Step 3 of 4", "start": "2026-12-04T09:00:00-08:00", "end": "2026-12-04T10:00:00-08:00"},
        {"title": "Step 4 of 4", "start": "2026-12-01T09:00:00-08:00", "end": "2026-12-01T10:00:00-08:00"}]}
    first = datetime(2026, 12, 3, 9, 0, tzinfo=TZ)
    # an earlier try already put Step 1 on the calendar: its own event is not "busy", and it counts as added
    busy = lambda s, e: [(first, first + timedelta(hours=1))] if s < first + timedelta(hours=1) and e > first else []  # noqa: E731
    actions, skipped, already = planlink.work_actions(rec, NOW, busy, landed=lambda start: start == first)
    assert already == [{"start": "2026-12-03T09:00:00-08:00", "end": "2026-12-03T10:00:00-08:00"}]
    assert [a.args["start"].day for a in actions] == [4]
    assert any("Step 2 of 4" in x and "no longer free" in x for x in skipped)
    assert any("Step 4 of 4" in x and "has passed" in x for x in skipped)


def test_a_rerun_after_a_stop_reports_the_blocks_that_landed(settings, monkeypatch):
    from steward import owner
    from steward.agent import run_once
    from steward.backends import event_id_for

    _due_inbox(settings)
    for path in settings.mock_inbox_dir.glob("*.eml"):
        path.unlink()
    pid = _suggested(settings, [("2026-12-03T09:00:00-08:00", "2026-12-03T10:00:00-08:00")])
    start = datetime.fromisoformat("2026-12-03T09:00:00-08:00")
    # the block landed, then the run stopped before writing its outcome: the request is still waiting
    created = settings.state_dir / "mock_calendar_created.json"
    created.write_text(json.dumps([{"id": event_id_for("work|" + planlink.work_key(pid, start)), "title": "Work on: x",
                                    "start": start.isoformat(), "end": "2026-12-03T10:00:00-08:00", "attendees": [],
                                    "steward": "work"}]))
    monkeypatch.setenv("MOCK_NOW", "2026-12-02T09:00:00-08:00")
    req = owner.write_request(settings, pid, "add_blocks")
    run_once(settings, echo=None)
    assert len(json.loads(created.read_text())) == 1  # nothing added twice
    assert planlink.load(settings.state_dir, pid)["status"] == "added"
    assert next(r for r in owner.recent(settings) if r["id"] == req["id"])["status"] == "done"


def test_the_guard_caps_working_blocks_per_run(settings):
    from steward.guard import WORK_BLOCKS_PER_RUN, Guard
    from steward.models import Action

    guard = Guard(settings, NOW)
    asked = planlink.request_mail({"id": "P-0123456789abcdef", "subject": "x"}, settings.owner_email)
    rules = []
    for i in range(WORK_BLOCKS_PER_RUN + 1):
        start = datetime(2026, 12, 3 + i, 10, 0, tzinfo=TZ)
        action = Action("add_work_block", {"plan": "P-0123456789abcdef", "start": start, "end": start + timedelta(hours=1),
                                           "title": "Work on: x", "attendees": []})
        verdict = guard.check(action, asked, "work_blocks")
        rules.append(verdict.rule if not verdict.allowed else "ok")
        if verdict.allowed:
            guard.record(action, asked, "work_blocks")
    assert rules[-1] == "work_block_cap" and rules.count("ok") == WORK_BLOCKS_PER_RUN


def test_a_dry_run_note_does_not_point_to_a_button():
    blocks = [{"title": "Step 1 of 1", "start": "2026-12-03T09:00:00-08:00", "end": "2026-12-03T10:00:00-08:00"}]
    assert "Add to my calendar" in planlink.describe(blocks)
    assert "Add to my calendar" not in planlink.describe(blocks, can_add=False)
