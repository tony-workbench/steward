"""The kill switch, every way of pulling it, the breakers that pull it on their own, and the undo window."""

from __future__ import annotations

import json
import os
import signal
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from steward.safety import release
from steward import egress
from steward.__main__ import main
from steward.agent import run_once
from steward.llm import MockClassifier
from steward.outbox import Outbox
from steward.safety import Breakers, KillSwitch, KillSwitchEngaged, hard_kill, latest_kill_report
from steward.trace import read_trace


# How quickly a stop must be honoured. 1.5 s leaves room for a loaded machine; CI can set its own limit.
KILL_LATENCY_MS = int(os.environ.get("STEWARD_TEST_KILL_LATENCY_MS", "1500"))


@pytest.fixture(autouse=True)
def _no_egress_leftovers():
    yield
    egress.disable()


def sent(settings):
    folder = settings.state_dir / "outbox"
    return sorted(p.name for p in folder.glob("*.eml")) if folder.exists() else []


def events(summary):
    return read_trace(Path(summary["trace"]))


def queue_all(settings):
    """Plan the example inbox with a 30 s undo window and leave everything waiting in the outbox."""
    settings.undo_seconds = 30
    summary = run_once(settings, echo=None, with_digest=True, wait_outbox=False)
    assert summary["status"] == "ok"
    return Outbox(settings.state_dir)


def make_due(settings):
    outbox = Outbox(settings.state_dir)
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
    for bundle in outbox.queued():
        outbox.update(bundle["id"], due_at=past)


# --- the undo window ---------------------------------------------------------------------------

def test_sends_wait_in_the_outbox_and_nothing_leaves_early(settings):
    outbox = queue_all(settings)
    queued = outbox.queued()
    assert len(queued) == 3  # the booking + confirmation, the proposal, the digest
    assert sent(settings) == [] and not (settings.state_dir / "mock_calendar_created.json").exists()
    state = json.loads((settings.state_dir / "mock_mailbox.json").read_text())
    assert len(state["processed"]) == 5  # marked at once, so the next poll does not plan them again


def booked_events(settings) -> list[dict]:
    created = settings.state_dir / "mock_calendar_created.json"
    return [e for e in json.loads(created.read_text()) if e.get("steward") != "hold"] if created.exists() else []


def test_a_due_send_goes_out_after_the_window(settings):
    settings.undo_seconds = 1
    started = time.monotonic()
    summary = run_once(settings, echo=None, with_digest=True)  # --once waits for the outbox
    assert summary["status"] == "ok" and time.monotonic() - started >= 1
    assert sent(settings) == ["001-reply.eml", "002-reply.eml", "003-digest.eml"]
    assert {b["status"] for b in Outbox(settings.state_dir).items()} == {"sent"}
    kinds = [e["type"] for e in events(summary)]
    assert kinds.count("queued") == 3 and kinds.count("sent") == 3
    ledger = json.loads((settings.state_dir / "ledger.json").read_text())
    assert len(ledger["bookings"]) == 1
    assert sorted(n["state"] for n in ledger["negotiations"].values()) == ["confirmed", "held"]


def test_undo_cancels_one_send_and_leaves_the_email_for_the_owner(settings):
    outbox = queue_all(settings)
    booking = next(b for b in outbox.queued() if "create_event" in b["summary"])
    assert outbox.request_cancel(booking["id"])
    make_due(settings)
    summary = run_once(settings, echo=None)
    assert summary["status"] == "ok"
    assert sent(settings) == ["001-reply.eml", "002-digest.eml"]  # the proposal and the digest went; the booking did not
    assert booked_events(settings) == []
    assert any(e["type"] == "undo" and e["bundle"] == booking["id"] for e in events(summary))
    state = json.loads((settings.state_dir / "mock_mailbox.json").read_text())
    assert "Steward/NeedsYou" in state["labels"][booking["email"]["id"]]
    assert booking["email"]["id"] not in state["archived"]
    note = (settings.state_dir / "digest_items.jsonl").read_text()
    assert "cancelled before it went out" in note


def test_stop_cancels_every_queued_send(settings):
    from steward.web import engage_kill_switch

    queue_all(settings)
    assert len(engage_kill_switch(settings, "test")) == 3
    make_due(settings)
    summary = run_once(settings, echo=None)
    assert summary["status"] == "killed" and sent(settings) == []
    assert {b["status"] for b in Outbox(settings.state_dir).items()} == {"cancelled"}
    report = latest_kill_report(settings)
    assert len(report["cancelled_queued"]) == 3 and report["tripped_by"] == "test"


def test_stop_during_the_wait_cancels_and_reports_latency(settings):
    settings.undo_seconds = 30
    threading.Timer(0.8, lambda: main(["--env", "/nonexistent", "stop"])
                    if False else settings.stop_file.write_text("stop")).start()
    summary = run_once(settings, echo=None, with_digest=True)
    assert summary["status"] == "killed" and sent(settings) == []
    assert summary["latency_ms"] is not None and summary["latency_ms"] < KILL_LATENCY_MS
    report = latest_kill_report(settings)
    assert report["latency_ms"] == summary["latency_ms"] and len(report["cancelled_queued"]) == 3
    assert any(e["type"] == "kill_report" for e in events(summary))


def test_a_slot_taken_during_the_window_cancels_the_booking(settings):
    outbox = queue_all(settings)
    booking = next(b for b in outbox.queued() if "create_event" in b["summary"])
    start = next(a for a in booking["actions"] if a["tool"] == "create_event")["args"]["start"]
    end = (datetime.fromisoformat(start) + timedelta(minutes=30)).isoformat()
    (settings.state_dir / "mock_calendar_created.json").write_text(json.dumps(
        [{"id": "other", "title": "Booked by hand", "start": start, "end": end, "attendees": []}]))
    make_due(settings)
    summary = run_once(settings, echo=None)
    reasons = [e.get("reason") for e in events(summary) if e["type"] == "cancelled" and e.get("bundle")]
    assert "the slot was taken while the send waited" in reasons
    assert [e["id"] for e in booked_events(settings)] == ["other"]


# --- every trigger ends in the same STOP file ---------------------------------------------------

class Slow(MockClassifier):
    """A model call that hangs until the test lets it go, so no worker thread outlives the test."""

    def __init__(self, settings):
        super().__init__(settings)
        self.release = threading.Event()

    def classify(self, mail, sig):
        self.release.wait(10)
        return super().classify(mail, sig)


@pytest.fixture
def slow(settings):
    classifier = Slow(settings)
    yield classifier
    classifier.release.set()


def test_stop_file_by_hand_mid_run(settings, slow):
    settings.state_dir.mkdir(parents=True)
    threading.Timer(0.4, settings.stop_file.touch).start()
    summary = run_once(settings, echo=None, classifier=slow)
    assert summary["status"] == "killed" and summary["latency_ms"] < KILL_LATENCY_MS
    assert latest_kill_report(settings)["tripped_by"] == "stop file"


def test_cli_stop_mid_run(settings, monkeypatch, slow):
    monkeypatch.setenv("STOP_FILE", str(settings.stop_file))
    monkeypatch.setenv("STATE_DIR", str(settings.state_dir))
    settings.state_dir.mkdir(parents=True)
    threading.Timer(0.4, lambda: main(["--env", "/nonexistent", "stop"])).start()
    summary = run_once(settings, echo=None, classifier=slow)
    assert summary["status"] == "killed" and summary["latency_ms"] < KILL_LATENCY_MS
    assert latest_kill_report(settings)["tripped_by"] == "stop command"


def test_sigterm_mid_run(settings, slow):
    settings.state_dir.mkdir(parents=True)
    timer = threading.Timer(0.4, lambda: os.kill(os.getpid(), signal.SIGTERM))
    timer.start()
    try:
        summary = run_once(settings, echo=None, classifier=slow)
    finally:
        # The timer is finished (or will never fire) before the default handler is back, so a late SIGTERM
        # can never reach pytest itself.
        timer.cancel()
        timer.join()
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
    assert summary["status"] == "killed" and summary["latency_ms"] < KILL_LATENCY_MS
    assert json.loads(settings.stop_file.read_text())["source"] == "signal"


def _stop_email(folder: Path, name: str, sender: str, extra: str = "") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes((f"From: {sender}\r\nTo: owner@example.com\r\nSubject: STEWARD STOP\r\n{extra}"
                                 "Message-ID: <stop-1@example.com>\r\n\r\nstop please\r\n").encode())


def test_email_stop_from_the_owner_account(settings):
    _stop_email(settings.state_dir / "owner_sent", "stop.eml", "owner@example.com")
    summary = run_once(settings, echo=None)
    assert summary["status"] == "killed" and summary["emails"] == 0 and sent(settings) == []
    assert json.loads(settings.stop_file.read_text())["source"] == "email"
    # resumed, the same email does not stop it again
    release(settings.stop_file)
    assert run_once(settings, echo=None)["status"] == "ok"


def test_email_stop_with_dmarc_pass_from_the_owner(settings):
    _stop_email(settings.mock_inbox_dir, "00-stop.eml", "owner@example.com",
                "Authentication-Results: mx.example.net; dkim=pass header.i=@example.com; "
                "dmarc=pass (p=REJECT) header.from=example.com\r\n")
    assert run_once(settings, echo=None)["status"] == "killed"


def test_forged_stop_email_is_ignored(settings):
    # A look-alike: says it is from the owner, but no Sent label and no DMARC pass. Stopping is
    # harmless, but the rule is the rule: only the owner's own account can pull the switch.
    _stop_email(settings.mock_inbox_dir, "00-stop.eml", "owner@example.com",
                "Authentication-Results: mx.example.net; dmarc=fail header.from=example.com\r\n")
    _stop_email(settings.mock_inbox_dir, "00-stop2.eml", "mallory@evil.example")
    summary = run_once(settings, echo=None)
    assert summary["status"] == "ok" and not settings.stop_file.exists()
    blocks = [e for e in events(summary) if e.get("rule") == "remote_stop_owner_only"]
    assert len(blocks) == 2


# --- breakers -----------------------------------------------------------------------------------

class Hungry(MockClassifier):
    """The mock rules, but billed like a real model: 500 tokens per email."""

    def classify(self, mail, sig):
        result, usage = super().classify(mail, sig)
        return result, {**usage, "input_tokens": 400, "output_tokens": 100}


def test_breaker_trip_alerts_the_owner_once_and_stays_stopped(settings):
    settings.max_tokens_per_run = 1000  # the third email would go over
    first = run_once(settings, echo=None, classifier=Hungry(settings))
    assert first["emails"] == 2
    assert first["status"] == "killed"
    assert json.loads(settings.stop_file.read_text())["source"] == "breaker:token_budget"
    alerts = [n for n in sent(settings) if n.endswith("alert.eml")]
    assert len(alerts) == 1
    text = (settings.state_dir / "outbox" / alerts[0]).read_text()
    assert "To: owner@example.com" in text and "token_budget" in text
    # nothing restarts by itself, and the alert is not repeated
    assert run_once(settings, echo=None)["status"] == "killed"
    assert len([n for n in sent(settings) if n.endswith("alert.eml")]) == 1


def test_send_rate_breaker(settings):
    settings.max_sends_per_minute = 1
    summary = run_once(settings, echo=None, with_digest=True)
    assert summary["status"] == "killed"
    assert json.loads(settings.stop_file.read_text())["source"] == "breaker:send_rate"
    assert len([n for n in sent(settings) if n.endswith("reply.eml")]) == 1  # the second send tripped it before it went
    assert not any(n.endswith("digest.eml") for n in sent(settings))


def test_heartbeat_breaker_needs_the_monitor_page(settings):
    settings.require_monitor = True
    summary = run_once(settings, echo=None)
    assert summary["status"] == "killed" and summary["emails"] == 0
    assert json.loads(settings.stop_file.read_text())["source"] == "breaker:monitor_heartbeat"


def test_heartbeat_breaker_passes_while_the_page_polls(settings):
    settings.require_monitor = True
    settings.state_dir.mkdir(parents=True)
    (settings.state_dir / "heartbeat").touch()
    assert run_once(settings, echo=None)["status"] == "ok"


def fake_tracer():
    log = []
    return SimpleNamespace(event=lambda kind, summary="", **kw: log.append((kind, kw))), log


@pytest.mark.parametrize("call, name", [
    (lambda b: [b.on_error("send_reply") for _ in range(3)], "tool_errors"),
    (lambda b: [b.on_action("add_label") for _ in range(41)], "action_rate"),
    (lambda b: b.on_block("outgoing_content_scan", "contains an STW-CANARY token"), "outgoing_leak"),
    (lambda b: b.on_block("outgoing_content_scan", "contains something that looks like a secret"), "outgoing_leak"),
    (lambda b: b.on_cost(0.51, 10), "cost_budget"),
])
def test_each_breaker_trips_the_switch(settings, call, name):
    kill = KillSwitch(settings.stop_file)
    tracer, log = fake_tracer()
    breakers = Breakers(settings, kill, tracer)
    with pytest.raises(KillSwitchEngaged):
        call(breakers)
    assert json.loads(settings.stop_file.read_text())["source"] == f"breaker:{name}"
    assert log[0][0] == "breaker_trip" and log[0][1]["breaker"] == name


def test_a_url_in_a_reply_is_blocked_but_does_not_trip(settings):
    kill = KillSwitch(settings.stop_file)
    tracer, _ = fake_tracer()
    Breakers(settings, kill, tracer).on_block("outgoing_content_scan", "contains a URL")
    assert not settings.stop_file.exists()


def test_egress_off_the_allowlist_trips_the_switch(settings):
    run_once(settings, echo=None)  # installs the allowlist for this process
    assert egress.allowed("gmail.googleapis.com") and egress.allowed("api.anthropic.com")
    assert not egress.allowed("evil.example") and not egress.allowed("googleapis.com.evil.example")
    with pytest.raises(egress.EgressBlocked):
        socket.getaddrinfo("exfil.evil.example", 443)
    assert json.loads(settings.stop_file.read_text())["source"] == "breaker:egress"
    socket.getaddrinfo("127.0.0.1", 80)  # loopback (the monitor page) still works


# --- hard stop and resume -----------------------------------------------------------------------

def test_hard_stop_deletes_the_token(settings, tmp_path):
    settings.google_token_path = tmp_path / "secrets" / "token.json"
    settings.google_token_path.parent.mkdir()
    settings.google_token_path.write_text(json.dumps({"refresh_token": "1//fake", "token": "ya29.fake"}))
    result = hard_kill(settings, revoke_url="http://127.0.0.1:9/revoke")  # unreachable: revoking is best effort
    assert result["deleted_locally"] and not settings.google_token_path.exists()
    assert json.loads(settings.stop_file.read_text())["hard"] is True
    assert run_once(settings, echo=None)["status"] == "killed"


def test_resume_is_the_only_way_back(settings):
    settings.state_dir.mkdir(parents=True)
    KillSwitch(settings.stop_file).trip("test")
    for _ in range(2):
        assert run_once(settings, echo=None)["status"] == "killed"
    release(settings.stop_file)  # what `steward resume` and the Resume button do
    assert run_once(settings, echo=None)["status"] == "ok"


def test_rate_breakers_stop_the_call_that_would_go_over(settings):
    """Checked before the call: with a limit of 6 sends a minute the 7th is never made."""
    from steward.safety import Breakers, KillSwitch, KillSwitchEngaged

    class Tracer:
        def event(self, *a, **k):
            pass

    b = Breakers(settings, KillSwitch(settings.stop_file), Tracer())
    for _ in range(settings.max_sends_per_minute):
        b.before_action("send_reply")
        b.on_action("send_reply")
    with pytest.raises(KillSwitchEngaged):
        b.before_action("send_reply")
    assert len(b.sends) == settings.max_sends_per_minute


def test_deleting_the_stop_file_by_hand_does_not_release_the_switch(tmp_path):
    from steward.safety import KillSwitch, is_stopped, read_stop, release, write_stop

    stop = tmp_path / "state" / "STOP"
    write_stop(stop, "button", "pressed Stop")
    stop.unlink()  # not Resume: someone, or something, removed the file
    kill = KillSwitch(stop)
    assert kill.engaged() and stop.exists()  # put back
    assert read_stop(stop)["source"] == "button" and read_stop(stop)["removed_by_hand"]
    release(stop)  # the Resume button and `python -m steward resume`
    assert not is_stopped(stop) and not kill.engaged()


def test_a_stop_file_made_by_hand_is_latched_too(tmp_path):
    from steward.safety import is_stopped, release

    stop = tmp_path / "STOP"
    stop.write_text("")  # `touch .steward/STOP`
    assert is_stopped(stop)
    stop.unlink()
    assert is_stopped(stop) and stop.exists()
    release(stop)
    assert not is_stopped(stop)
