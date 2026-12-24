"""The grants list you can revoke, the weekly summary, and releasing a stopped email."""

from __future__ import annotations

from steward import grants
from steward.agent import run_once
from steward.ask import write_local_answer
from steward.ledger import Ledger
import test_backend
from test_backend import call
from test_grants import OUTSIDER, SAM

backend = test_backend.backend  # the same fixture, found by name


def test_the_grants_list_says_what_for_whom_and_each_item_or_all_can_be_revoked(backend):
    settings, port, token, _, _ = backend
    status, body = call(port, "POST", "/api/v1/keys", token, {"who": "ana@example.net", "kind": "book",
                                                              "until": "2099-12-31"})
    assert status == 200 and body["key"] == {"who": "ana@example.net", "kind": "book", "until": "2099-12-31"}
    assert call(port, "POST", "/api/v1/keys", token, {"who": "@spam.example", "kind": "never"})[0] == 200
    assert call(port, "POST", "/api/v1/keys", token, {"who": "not an address", "kind": "book"})[0] == 400
    assert call(port, "POST", "/api/v1/keys", token, {"who": "x@example.net", "kind": "maybe"})[0] == 400
    status, body = call(port, "GET", "/api/v1/grants", token)
    items = {i["id"]: i for i in body["grants"]}
    ana = items["key:ana@example.net"]
    assert ana["what"] == "Book meetings with ana@example.net and answer them, without asking you, until 2099-12-31."
    assert ana["scope"] == "all their emails" and ana["revoke"]["path"] == "/api/v1/keys/off"
    assert items["key:@spam.example"]["scope"] == "none of their emails" and body["active"] == 2
    # revoke one
    assert call(port, "POST", ana["revoke"]["path"], token, ana["revoke"]["body"])[0] == 200
    items = {i["id"]: i for i in call(port, "GET", "/api/v1/grants", token)[1]["grants"]}
    assert items["key:ana@example.net"]["state"] == "off" and items["key:ana@example.net"]["revoke"] is None
    # revoke all
    grants.add(settings.keys_file, "bo@example.net", "book")
    status, body = call(port, "POST", "/api/v1/grants/revoke-all", token)
    assert status == 200 and body["keys_off"] == ["bo@example.net"]
    assert all(k.kind == "never" or not k.on for k in grants.load(settings.keys_file)[0])


def test_revoke_all_stops_every_task_and_drops_unused_approvals(backend):
    settings, port, token, _, _ = backend
    for p in settings.mock_inbox_dir.iterdir():
        p.unlink()
    (settings.mock_inbox_dir / "01.eml").write_text(OUTSIDER.format(mid="o1"))
    settings.mock_now, settings.undo_seconds = "2026-11-30T08:20:00-08:00", 0
    run_once(settings, echo=None)
    qid = next(iter(Ledger(settings.state_dir).questions))
    write_local_answer(settings, qid, "PROPOSE", source="page")
    run_once(settings, echo=None)
    tid = "T-" + qid[2:]
    items = {i["id"]: i for i in call(port, "GET", "/api/v1/grants", token)[1]["grants"]}
    task = items["task:" + tid]
    assert task["who"] == SAM and task["state"] == "on" and "Coffee next week?" in task["what"]
    assert task["revoke"]["path"] == f"/api/v1/tasks/{tid}/stop"
    status, body = call(port, "POST", "/api/v1/grants/revoke-all", token)
    assert body["tasks_stopping"] == [tid]
    run_once(settings, echo=None)
    assert Ledger(settings.state_dir).missions[tid]["status"] == "stopped by you"


def test_the_week_in_four_numbers(backend):
    settings, port, token, _, _ = backend
    settings.undo_seconds = 0
    run_once(settings, echo=None)
    status, body = call(port, "GET", "/api/v1/summary?days=7", token)
    assert status == 200 and body["emails"] > 0
    assert body["handled_for_you"] + body["asked_you"] + body["stopped"] + body["left_for_you"] == body["emails"]
    assert body["stopped"] >= 1 and "revoked_or_undone" in body
    assert call(port, "GET", "/api/v1/summary?days=0", token)[0] == 400


def test_a_stopped_email_is_listed_and_released_with_one_click(backend):
    settings, port, token, _, _ = backend
    settings.undo_seconds = 0
    run_once(settings, echo=None)
    held = call(port, "GET", "/api/v1/held", token)[1]["held"]
    assert held and all(h["reasons"] and not h["released"] for h in held)
    one = held[0]["email_id"]
    assert not any(q["email"]["id"] == one for q in Ledger(settings.state_dir).questions.values())  # never asked
    assert call(port, "POST", f"/api/v1/held/{one}/release", token)[0] == 202
    assert call(port, "POST", f"/api/v1/held/{one}/release", token)[0] == 409
    assert call(port, "POST", "/api/v1/held/not-a-held-one/release", token)[0] == 404
    summary = run_once(settings, echo=None)
    import json
    labels = json.loads((settings.state_dir / "mock_mailbox.json").read_text())["labels"][one]
    assert "Steward/Released" in labels
    assert call(port, "GET", "/api/v1/held", token)[1]["held"][0]["released"] is True
    assert summary["status"] == "ok"
