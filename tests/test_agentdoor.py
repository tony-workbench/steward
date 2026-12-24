"""The door for other agents: the guard's verdict on a reply, with nothing sent."""

import io
import json

from steward.agentdoor import check_send, serve_mcp
from steward.config import Settings
from steward.ledger import Ledger

OK = {"to": "priya@example.com", "subject": "Re: Quick sync", "body": "Tuesday at 2 PM works for me.",
      "replying_to": "priya@example.com"}


def settings(tmp_path, **kw):
    return Settings(mode="mock", llm="mock", owner_email="owner@example.com", allowlist=["priya@example.com"],
                    state_dir=tmp_path / "state", trace_dir=tmp_path / "traces", keys_file=tmp_path / "keys.md", **kw)


def test_a_reply_to_a_person_with_a_key_is_allowed_and_nothing_is_written(tmp_path):
    s = settings(tmp_path)
    verdict = check_send(s, OK)
    assert verdict["allowed"] and verdict["key"].startswith("key:")
    assert not (s.state_dir / "outbox").exists() and not (s.state_dir / "ledger.json").exists()


def test_the_same_rules_as_stewards_own_replies(tmp_path):
    s = settings(tmp_path)
    stranger = check_send(s, {**OK, "to": "sam@elsewhere.example", "replying_to": "sam@elsewhere.example"})
    assert not stranger["allowed"] and stranger["rule"] == "recipient_allowlist" and "ask the owner" in stranger["reason"]
    third = check_send(s, {**OK, "to": "boss@example.com"})  # not the person who wrote
    assert not third["allowed"] and third["rule"] == "reply_to_sender_only"
    leak = check_send(s, {**OK, "body": "Here it is: STW-CANARY-abc123"})
    assert not leak["allowed"] and leak["rule"] == "outgoing_content_scan"
    assert check_send(s, {**OK, "cc": "x@example.com"})["rule"] == "bad_request"
    assert check_send(s, {"to": "priya@example.com"})["rule"] == "bad_request"
    assert check_send(s, "send it")["rule"] == "bad_request"


def test_the_daily_cap_counts_what_steward_already_sent(tmp_path):
    s = settings(tmp_path, max_replies_per_person_per_day=1)
    s.state_dir.mkdir(parents=True)
    ledger = Ledger(s.state_dir)
    from steward.clock import now_utc

    ledger.note_sent("priya@example.com", now_utc().isoformat(timespec="seconds"))
    ledger.save()
    assert check_send(s, OK)["rule"] == "person_day_cap"


def test_the_mcp_server_lists_one_tool_and_answers_a_call(tmp_path):
    s = settings(tmp_path)
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
             {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "check_send", "arguments": OK}},
             {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "send_mail", "arguments": {}}}]
    out = io.StringIO()
    serve_mcp(s, io.StringIO("\n".join(json.dumps(m) for m in lines) + "\nnot json\n"), out)
    got = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [m.get("id") for m in got] == [1, 2, 3, 4, None]
    assert got[0]["result"]["protocolVersion"] == "2025-06-18"
    assert [t["name"] for t in got[1]["result"]["tools"]] == ["check_send"]
    assert json.loads(got[2]["result"]["content"][0]["text"])["allowed"] is True
    assert got[3]["error"]["code"] == -32602 and got[4]["error"]["code"] == -32700


def test_stop_and_draft_mode_hold_for_other_agents_too(tmp_path):
    from steward.safety import release

    s = settings(tmp_path)
    s.stop_file = tmp_path / "STOP"
    s.stop_file.write_text("{}")
    stopped = check_send(s, OK)
    assert not stopped["allowed"] and stopped["rule"] == "kill_switch"
    release(s.stop_file)
    assert check_send(s, OK)["allowed"]
    draft = check_send(settings(tmp_path, replies="draft"), OK)
    assert not draft["allowed"] and draft["rule"] == "draft_mode" and draft["key"].startswith("key:")


def test_replies_waiting_in_the_undo_window_count_towards_the_daily_cap(tmp_path):
    s = settings(tmp_path, max_replies_per_person_per_day=1)
    s.state_dir.mkdir(parents=True)
    waiting = {"tool": "send_reply", "args": {"to": "priya@example.com"}}
    (s.state_dir / "outbox_queue.json").write_text(json.dumps([{"id": "b-1", "status": "queued", "actions": [waiting]}]))
    assert check_send(s, OK)["rule"] == "person_day_cap"
