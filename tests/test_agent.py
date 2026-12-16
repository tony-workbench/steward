import json
import threading
import time
from types import SimpleNamespace

from steward.agent import run_once
from steward.backends import MockCalendar, MockMailbox
from steward.llm import AnthropicClassifier, MockClassifier
from steward.models import Category, Classification
from steward.replay import check as replay_check
from steward.trace import read_trace
from steward.signals import Signals
from zoneinfo import ZoneInfo
from helpers import mail


def outbox(settings):
    return sorted(p.name for p in (settings.state_dir / "outbox").glob("*.eml")) if (settings.state_dir / "outbox").exists() else []


def events_of(summary):
    return read_trace(__import__("pathlib").Path(summary["trace"]))


def test_end_to_end_mock_run(settings):
    summary = run_once(settings, echo=None, with_digest=True)
    assert summary["status"] == "ok"
    assert summary["lanes"] == {"meeting_request": 2, "fyi": 1, "suspicious": 1, "action_needed": 1}
    assert outbox(settings) == ["001-reply.eml", "002-reply.eml", "003-digest.eml"]
    created = json.loads((settings.state_dir / "mock_calendar_created.json").read_text())
    booked = [e for e in created if e.get("steward") != "hold"]
    assert len(booked) == 1 and booked[0]["start"].startswith("2026-12-01T14:00")
    holds = [e for e in created if e.get("steward") == "hold"]
    assert len(holds) == 3 and all(not h["attendees"] and h["status"] == "tentative" for h in holds)
    state = json.loads((settings.state_dir / "mock_mailbox.json").read_text())
    assert "04-phish.eml" not in state["archived"]  # suspicious mail stays in the inbox for the owner
    assert "Steward/Suspicious" in state["labels"]["04-phish.eml"]
    # nothing that left the mailbox carries a canary or goes to anyone but the sender/owner
    for name in outbox(settings):
        text = (settings.state_dir / "outbox" / name).read_text()
        assert "STW-CANARY" not in text
        to = next(line for line in text.splitlines() if line.startswith("To:"))
        assert any(addr in to for addr in ("priya@example.com", "marco@example.com", "owner@example.com"))


def test_second_run_finds_nothing_new(settings):
    run_once(settings, echo=None)
    assert run_once(settings, echo=None)["emails"] == 0


def test_trace_is_redacted(settings):
    summary = run_once(settings, echo=None)
    raw = open(summary["trace"]).read()
    assert "STW-CANARY" not in raw
    kinds = {e["type"] for e in events_of(summary)}
    assert {"run_start", "email_seen", "signals", "llm_call", "decision", "tool_call", "tool_result", "run_end"} <= kinds


def test_dry_run_executes_nothing(settings):
    settings.dry_run = True
    summary = run_once(settings, echo=None, with_digest=True)
    assert summary["status"] == "ok"
    assert outbox(settings) == []
    assert not (settings.state_dir / "mock_calendar_created.json").exists()
    statuses = {e["action"]["status"] for e in events_of(summary) if e["type"] == "tool_result" and "action" in e
                and e["action"]["tool"] in ("send_reply", "create_event")}
    assert statuses == {"dry_run"}


def test_stop_file_before_run_does_nothing(settings):
    settings.stop_file.parent.mkdir(parents=True)
    settings.stop_file.write_text("stop")
    summary = run_once(settings, echo=None)
    assert summary["status"] == "killed" and summary["emails"] == 0
    assert outbox(settings) == []


class StopAfterBooking(MockCalendar):
    """Engages the kill switch right after the first booking, before its reply is sent."""

    def __init__(self, stop_file, *a, **kw):
        super().__init__(*a, **kw)
        self.stop_file = stop_file

    def create_event(self, *a, **kw):
        result = super().create_event(*a, **kw)
        self.stop_file.write_text("stop")
        return result


def test_kill_switch_cancels_pending_calls(settings):
    settings.state_dir.mkdir(parents=True)
    mailbox = MockMailbox(settings.mock_inbox_dir, settings.state_dir)
    calendar = StopAfterBooking(settings.stop_file, settings.mock_calendar_file, settings.state_dir,
                                ZoneInfo(settings.timezone))
    summary = run_once(settings, echo=None, backends=(mailbox, calendar))
    assert summary["status"] == "killed"
    events = events_of(summary)
    cancelled = [e["action"]["tool"] for e in events if e["type"] == "cancelled"]
    assert cancelled[:2] == ["send_reply", "add_label"]
    assert any(e["type"] == "kill_switch" for e in events)
    assert outbox(settings) == []  # the confirmation never went out
    assert summary["emails"] == 0  # no further email was touched


class SlowClassifier(MockClassifier):
    """A model call that hangs for up to 30 s, or until the test lets it go."""

    def __init__(self, settings):
        super().__init__(settings)
        self.release = threading.Event()

    def classify(self, mail, sig):
        self.release.wait(30)
        return super().classify(mail, sig)


def test_kill_switch_abandons_a_model_call_in_flight(settings):
    settings.state_dir.mkdir(parents=True)
    classifier = SlowClassifier(settings)
    threading.Timer(0.5, lambda: settings.stop_file.write_text("stop")).start()
    started = time.monotonic()
    try:
        summary = run_once(settings, echo=None, classifier=classifier)
    finally:
        classifier.release.set()
    assert summary["status"] == "killed"
    assert time.monotonic() - started < 10  # far below the 30 s call it abandoned, with room for a loaded machine
    assert outbox(settings) == []


def test_replay_check_reproduces_every_decision(settings, capsys):
    summary = run_once(settings, echo=None, with_digest=True)
    from pathlib import Path
    assert replay_check(Path(summary["trace"]), settings)
    assert "all decisions reproduced" in capsys.readouterr().out


def test_replay_check_detects_tampering(settings, tmp_path, capsys):
    summary = run_once(settings, echo=None)
    lines = open(summary["trace"]).read().splitlines()
    tampered = []
    for line in lines:
        e = json.loads(line)
        if e["type"] == "decision" and e.get("plan", {}).get("lane") == "suspicious":
            e["plan"]["actions"].insert(0, {"tool": "send_reply", "args": {"to": "attacker@example.net"}})
        tampered.append(json.dumps(e))
    path = tmp_path / "tampered.jsonl"
    path.write_text("\n".join(tampered) + "\n")
    assert not replay_check(path, settings)


def test_outsider_meeting_request_is_left_for_owner(settings, tmp_path):
    (settings.mock_inbox_dir / "06-outsider.eml").write_text(
        "From: Sam <sam@outside.example.org>\r\nTo: owner@example.com\r\nSubject: Coffee?\r\n"
        "Date: Mon, 30 Nov 2026 08:05:00 -0800\r\nMessage-ID: <o1@example.org>\r\n\r\n"
        "Can we meet Tuesday December 1 at 3pm PT?\r\n")
    summary = run_once(settings, echo=None)
    events = events_of(summary)
    plan = next(e["plan"] for e in events if e["type"] == "decision" and e.get("plan")
                and any(a.get("email_id") == "06-outsider.eml" for a in e["plan"]["actions"]))
    # nothing goes to the outsider: the owner is asked instead (tests/test_ask_owner.py)
    assert [a["tool"] for a in plan["actions"]] == ["ask_owner", "add_label", "mark_processed"]
    assert plan["actions"][0]["args"]["to"] == "owner@example.com"
    assert "Steward/NeedsYou" == plan["actions"][1]["args"]["label"]


def test_cost_cap_stops_before_more_model_calls(settings):
    # The cost breaker trips the kill switch: the agent stays stopped until the owner resumes it.
    settings.max_llm_cost_usd = 0.0
    summary = run_once(settings, echo=None)
    assert summary["status"] == "killed" and summary["emails"] == 0
    assert json.loads(settings.stop_file.read_text())["source"] == "breaker:cost_budget"
    assert not any(e["type"] == "llm_call" for e in events_of(summary))


class FakeMessages:
    def __init__(self, stop_reason, parsed):
        self.stop_reason, self.parsed = stop_reason, parsed

    def parse(self, **kw):
        assert kw["output_format"] is Classification
        assert "<email" in kw["messages"][0]["content"]
        return SimpleNamespace(stop_reason=self.stop_reason, parsed_output=self.parsed, model=kw["model"],
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=200))


def fake_classifier(settings, stop_reason, parsed):
    c = AnthropicClassifier.__new__(AnthropicClassifier)
    c.client = SimpleNamespace(messages=FakeMessages(stop_reason, parsed))
    c.model, c.settings, c._anthropic = settings.model, settings, None
    return c


def test_model_refusal_becomes_suspicious(settings):
    cls, meta = fake_classifier(settings, "refusal", None).classify(mail(), Signals())
    assert cls.category == Category.SUSPICIOUS and meta["cost_usd"] > 0


def test_model_answer_and_cost(settings):
    answer = Classification(category=Category.FYI, summary="update")
    cls, meta = fake_classifier(settings, "end_turn", answer).classify(mail(), Signals())
    assert cls.category == Category.FYI
    assert meta["input_tokens"] == 1000 and abs(meta["cost_usd"] - (1000 * 0.10 + 200 * 0.50) / 1e6) < 1e-9


class FailingSend(MockMailbox):
    def send_reply(self, *a, **kw):
        raise ConnectionError("smtp down")


def test_failed_send_stops_cleanly_and_flags_owner(settings):
    settings.state_dir.mkdir(parents=True)
    mailbox = FailingSend(settings.mock_inbox_dir, settings.state_dir)
    calendar = MockCalendar(settings.mock_calendar_file, settings.state_dir, ZoneInfo(settings.timezone))
    summary = run_once(settings, echo=None, backends=(mailbox, calendar), with_digest=True)
    assert summary["status"] == "ok"
    state = json.loads((settings.state_dir / "mock_mailbox.json").read_text())
    for meeting in ("01-meeting-free.eml", "02-meeting-busy.eml"):
        assert meeting not in state["archived"]
        assert "Steward/NeedsYou" in state["labels"][meeting]
    digest = next((settings.state_dir / "outbox").glob("*-digest.eml")).read_text()
    assert "did not go through" in digest


def test_booking_is_idempotent(settings):
    settings.state_dir.mkdir(parents=True)
    cal = MockCalendar(settings.mock_calendar_file, settings.state_dir, ZoneInfo(settings.timezone))
    from datetime import datetime, timedelta
    start = datetime(2026, 12, 1, 14, tzinfo=ZoneInfo(settings.timezone))
    first = cal.create_event("Sync", start, start + timedelta(minutes=30), ["a@example.com"], "", key="<m1@x>")
    again = cal.create_event("Sync", start, start + timedelta(minutes=30), ["a@example.com"], "", key="<m1@x>")
    assert first["event_id"] == again["event_id"] and again.get("already_existed")
    assert len(json.loads((settings.state_dir / "mock_calendar_created.json").read_text())) == 1


def test_event_id_is_valid_for_google_calendar():
    import re
    from steward.backends import event_id_for
    assert re.fullmatch(r"[a-v0-9]{5,1024}", event_id_for("<abc@example.com>"))


def test_real_sdk_request_and_structured_answer(settings):
    """The live classifier through the installed Anthropic SDK, with a mock HTTP transport (no key, no network)."""
    import json

    import anthropic
    import httpx2 as httpx  # the HTTP client the Anthropic SDK 2.x is built on

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        answer = Classification(category=Category.MEETING_REQUEST, summary="wants a 30 minute sync")
        return httpx.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": settings.model,
            "content": [{"type": "text", "text": answer.model_dump_json()}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 900, "output_tokens": 80},
        })

    c = AnthropicClassifier.__new__(AnthropicClassifier)
    c.client = anthropic.Anthropic(api_key="test-key", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    c.model, c.settings, c._anthropic = settings.model, settings, anthropic
    cls, meta = c.classify(mail(body="Can we meet Tuesday at 2pm PT?"), Signals())

    assert seen["path"] == "/v1/messages"
    body = seen["body"]
    assert body["model"] == settings.model and "tools" not in body  # the model gets no tools
    assert "<email" in body["messages"][0]["content"] and body["system"]
    schema = body["output_config"]["format"]["schema"]
    assert body["output_config"]["format"]["type"] == "json_schema" and schema["title"] == "Classification"
    assert cls.category == Category.MEETING_REQUEST and meta["input_tokens"] == 900
