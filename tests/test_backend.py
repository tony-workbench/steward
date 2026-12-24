"""The backend: the database built from the traces, the REST API and the worker behind `serve`."""

from __future__ import annotations

import http.client
import json
import re
import shutil
import threading
import time
from pathlib import Path

import pytest

from steward.safety import release
from steward.agent import run_once
from steward.api import CHANGES_PER_MINUTE, ROUTES, metrics, openapi
from steward.ledger import Ledger
from steward.service import MAX_FAILURES, AgentLock, AlreadyRunning, Worker
from steward.store import Store
from steward.trace import read_trace
from steward.web import serve

from test_ask_owner import OUTSIDER


# ---------- helpers

def call(port, method, path, token=None, body=None, host=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest(method, path, skip_host=True)
    conn.putheader("Host", host or f"127.0.0.1:{port}")
    data = b""
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        conn.putheader("Content-Type", (headers or {}).pop("Content-Type", "application/json"))
    if token:
        conn.putheader("Authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        conn.putheader(key, value)
    conn.putheader("Content-Length", str(len(data)))
    conn.endheaders()
    if data:
        conn.send(data)
    resp = conn.getresponse()
    raw = resp.read().decode()
    conn.close()
    try:
        return resp.status, json.loads(raw)
    except ValueError:
        return resp.status, raw


@pytest.fixture
def backend(settings, monkeypatch):
    """The API on a free port, with a worker that is not looping (tests drive the runs)."""
    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    store = Store.for_settings(settings)
    worker = Worker(settings, store)
    worker.state = "idle"
    server, _ = serve(settings, port=0, background=True, store=store, worker=worker)
    port = server.server_address[1]
    token = (settings.state_dir / "api_token").read_text().strip()
    yield settings, port, token, store, worker
    server.shutdown()
    server.server_close()


@pytest.fixture
def outsider(settings):
    shutil.rmtree(settings.mock_inbox_dir)
    settings.mock_inbox_dir.mkdir()
    (settings.mock_inbox_dir / "01-outsider.eml").write_text(OUTSIDER)
    settings.mock_now = "2026-11-30T08:20:00-08:00"
    return settings


# ---------- the database

def test_the_database_is_built_from_the_traces_and_a_second_sync_adds_nothing(settings):
    first = run_once(settings, echo=None)
    second = run_once(settings, echo=None)
    store = Store.for_settings(settings)
    added = store.sync(settings)
    events = len(read_trace(Path(first["trace"]))) + len(read_trace(Path(second["trace"])))
    assert added["events_added"] == events
    assert store.sync(settings)["events_added"] == 0
    runs = store.runs()
    assert len(runs) == 2 and all(r["status"] == "ok" and r["chain_ok"] is True for r in runs)
    assert store.totals()["emails"] == first["emails"] + second["emails"] == 5
    # a step every email led to is listed as an action; reads (list_new, busy) are not
    tools = {a["tool"] for a in store.actions()}
    assert {"send_reply", "mark_processed"} <= tools and "list_new" not in tools and "" not in tools


def test_the_database_can_be_deleted_and_rebuilt_to_the_same_rows(settings):
    run_once(settings, echo=None)
    store = Store.for_settings(settings)
    store.sync(settings)
    before = (store.totals(), [dict(r, chain_problems=None) for r in store.runs()])
    store.close()
    for suffix in ("", "-wal", "-shm"):
        Path(str(store.path) + suffix).unlink(missing_ok=True)
    again = Store.for_settings(settings)
    again.sync(settings)
    after = (again.totals(), [dict(r, chain_problems=None) for r in again.runs()])
    assert {**before[0], "synced_at": ""} == {**after[0], "synced_at": ""} and before[1] == after[1]


def test_a_half_written_last_line_waits_for_the_next_sync(settings):
    summary = run_once(settings, echo=None)
    path = Path(summary["trace"])
    lines = path.read_text().splitlines(keepends=True)
    live = settings.trace_dir / "run-live-000001.jsonl"
    live.write_text("".join(lines[:3]) + lines[3][:20])  # the agent is in the middle of line 4
    store = Store.for_settings(settings)
    store.sync(settings)
    run_id = lines[0] and json.loads(lines[0])["run_id"]
    assert len(store.events(run_id)) == len(lines)  # the finished trace, read once (same run id)
    assert store.rows("SELECT lines FROM trace_files WHERE name=?", (live.name,))[0]["lines"] == 3
    live.write_text("".join(lines))
    store.sync(settings)
    assert store.rows("SELECT lines FROM trace_files WHERE name=?", (live.name,))[0]["lines"] == len(lines)


def test_a_tampered_trace_is_flagged_on_its_run(settings):
    summary = run_once(settings, echo=None)
    path = Path(summary["trace"])
    text = path.read_text().replace('"5 new emails"', '"0 new emails"')
    assert '"0 new emails"' in text
    path.write_text(text)
    store = Store.for_settings(settings)
    store.sync(settings)
    run = store.runs()[0]
    assert run["chain_ok"] is False and any("changed" in p for p in run["chain_problems"])
    assert store.totals()["chain_failed"] == 1


def test_a_newer_schema_is_refused(settings):
    store = Store.for_settings(settings)
    store.db().execute("PRAGMA user_version=99")
    store.close()
    with pytest.raises(RuntimeError, match="newer"):
        Store.for_settings(settings)


# ---------- the API: access

def test_health_and_the_spec_need_no_token_and_everything_else_does(backend):
    _, port, token, _, _ = backend
    assert call(port, "GET", "/api/v1/health") == (200, {"ok": True, "version": call(port, "GET", "/api/v1/health")[1]["version"]})
    status, spec = call(port, "GET", "/api/v1/openapi.json")
    assert status == 200 and spec["openapi"].startswith("3.1")
    for route in ROUTES:
        path = re.sub(r"\{\w+\}", "x-1234", route.path)
        status, _ = call(port, route.method, path, body={} if route.method == "POST" else None)
        assert status == (200 if not route.auth else 401), (route.method, route.path, status)
    assert call(port, "GET", "/api/v1/status", token="wrong" * 8)[0] == 401
    assert call(port, "GET", "/api/v1/status", token=token)[0] == 200


def test_the_page_token_works_and_other_hosts_are_refused(backend):
    settings, port, token, _, _ = backend
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/?k=page-key-for-the-tests", headers={"Host": f"127.0.0.1:{port}"})
    page_token = re.search(r'<meta name="steward-token" content="([^"]+)">', conn.getresponse().read().decode()).group(1)
    assert call(port, "GET", "/api/v1/status", headers={"X-Steward-Token": page_token})[0] == 200
    assert call(port, "GET", "/api/v1/status", token=token, host="evil.example")[0] == 403
    assert call(port, "GET", "/api/v1/status", token=token, host=f"attacker.example:{port}")[0] == 403


def test_the_spec_lists_every_route_the_server_answers():
    spec = openapi()
    listed = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}
    assert listed == {(r.method, r.path) for r in ROUTES}
    assert all(op["summary"] for ops in spec["paths"].values() for op in ops.values())


def test_bad_requests_are_refused_clearly(backend):
    _, port, token, _, _ = backend
    assert call(port, "GET", "/api/v1/nothing", token=token)[0] == 404
    assert call(port, "DELETE", "/api/v1/runs", token=token)[0] == 405
    assert call(port, "GET", "/api/v1/runs?limit=9999", token=token)[0] == 400
    assert call(port, "GET", "/api/v1/runs?status=bogus", token=token)[0] == 400
    assert call(port, "GET", "/api/v1/actions?tool=rm_rf", token=token)[0] == 400
    assert call(port, "GET", "/api/v1/runs/..%2f..%2fetc", token=token)[0] == 400
    assert call(port, "POST", "/api/v1/stop", token=token, body=b"x" * 5000)[0] == 413
    assert call(port, "POST", "/api/v1/stop", token=token, body=b"reason=hi",
                headers={"Content-Type": "application/x-www-form-urlencoded"})[0] == 415
    assert call(port, "POST", "/api/v1/stop", token=token, body=b"{not json")[0] == 400
    assert call(port, "POST", "/api/v1/stop", token=token, body=[1, 2])[0] == 400


def test_changes_are_rate_limited_and_every_one_is_audited(backend):
    settings, port, token, store, _ = backend
    for _ in range(CHANGES_PER_MINUTE):
        assert call(port, "POST", "/api/v1/resume", token=token)[0] == 200
    assert call(port, "POST", "/api/v1/resume", token=token)[0] == 429
    status, body = call(port, "GET", "/api/v1/audit?limit=500", token=token)
    assert status == 200 and len(body["audit"]) == CHANGES_PER_MINUTE + 1
    assert body["audit"][0]["status"] == 429 and body["audit"][-1]["path"] == "/api/v1/resume"


# ---------- the API: what it shows

def test_status_runs_actions_and_metrics_show_what_happened(backend):
    settings, port, token, _, _ = backend
    run_once(settings, echo=None)
    _, status = call(port, "GET", "/api/v1/status", token=token)
    assert status["worker"]["state"] == "idle" and status["kill_switch"] == {"engaged": False}
    assert status["totals"]["runs"] == 1 and status["totals"]["emails"] == 5
    _, runs = call(port, "GET", "/api/v1/runs", token=token)
    run_id = runs["runs"][0]["run_id"]
    _, run = call(port, "GET", f"/api/v1/runs/{run_id}?full=1&limit=3", token=token)
    assert [e["seq"] for e in run["events"]] == [1, 2, 3] and run["events"][0]["body"]["type"] == "run_start"
    _, rest = call(port, "GET", f"/api/v1/runs/{run_id}?after=3", token=token)
    assert rest["events"][0]["seq"] == 4 and "body" not in rest["events"][0]
    assert call(port, "GET", "/api/v1/runs/20991231T000000Z-ffffff", token=token)[0] == 404
    _, replies = call(port, "GET", "/api/v1/actions?tool=send_reply", token=token)
    assert replies["actions"] and all(a["tool"] == "send_reply" for a in replies["actions"])
    status, text = call(port, "GET", "/api/v1/metrics", token=token)
    assert status == 200 and 'steward_runs_total{status="ok"} 1' in text and "steward_emails_total 5" in text


def test_metrics_are_valid_prometheus_text():
    totals = {"runs_by_status": {"ok": 2, "killed": 1}, "emails": 4, "actions_by_tool": {"send_reply:done": 2},
              "blocks_by_rule": {'say "hi"\nnow': 1}, "cost_usd": 0.01, "tokens_in": 5, "tokens_out": 6,
              "chain_failed": 0, "queued": 1, "questions_open": 0, "negotiations_by_state": {}}
    text = metrics(totals, {"consecutive_failures": 0, "uptime_s": 3}, True)
    sample = re.compile(r'^[a-z_]+(\{([a-z_]+="([^"\\\n]|\\.)*",?)*\})? -?[0-9.e+-]+$')
    for line in text.splitlines():
        assert line.startswith("# HELP ") or line.startswith("# TYPE ") or sample.match(line), line
    assert 'rule="say \\"hi\\" now"' in text and "steward_kill_switch_engaged 1" in text


# ---------- the API: what it can change

def test_answering_a_question_through_the_api_books_it_on_the_next_run(backend, outsider):
    settings, port, token, _, worker = backend
    run_once(settings, echo=None)
    qid, question = next(iter(Ledger(settings.state_dir).questions.items()))
    _, listed = call(port, "GET", "/api/v1/questions?status=open", token=token)
    assert [q["qid"] for q in listed["questions"]] == [qid]
    assert call(port, "POST", f"/api/v1/questions/{qid}/answer", token=token, body={"answer": "MAYBE"})[0] == 400
    assert call(port, "POST", "/api/v1/questions/Q-00000000000000000000000000000000/answer", token=token, body={"answer": "BOOK"})[0] == 404
    status, body = call(port, "POST", f"/api/v1/questions/{qid}/answer", token=token, body={"answer": "book"})
    assert status == 202 and body["answer"] == "BOOK"
    assert call(port, "POST", f"/api/v1/questions/{qid}/answer", token=token, body={"answer": "IGNORE"})[0] == 409
    summary = run_once(settings, echo=None)
    created = json.loads((settings.state_dir / "mock_calendar_created.json").read_text())
    assert len(created) == 1 and created[0]["attendees"] == ["sam@outside.example.org"]
    answer = next(e for e in read_trace(Path(summary["trace"])) if e["type"] == "owner_answer")
    assert answer["answer"] == "BOOK" and answer["source"] == "api"
    assert Ledger(settings.state_dir).questions[qid]["status"] == "answered"
    assert call(port, "POST", f"/api/v1/questions/{qid}/answer", token=token, body={"answer": "BOOK"})[0] == 409
    run_once(settings, echo=None)  # and it is not acted on twice
    assert len(json.loads((settings.state_dir / "mock_calendar_created.json").read_text())) == 1


def test_an_answer_the_question_did_not_offer_is_refused(backend, outsider):
    settings, port, token, _, _ = backend
    (settings.mock_inbox_dir / "01-outsider.eml").write_text(OUTSIDER.replace("Sam Lee <", "\"Sam Lee, CEO\" <"))
    run_once(settings, echo=None)
    qid, question = next(iter(Ledger(settings.state_dir).questions.items()))
    assert question["options"] == ["PROPOSE", "IGNORE", "NEVER"]
    status, body = call(port, "POST", f"/api/v1/questions/{qid}/answer", token=token, body={"answer": "BOOK"})
    assert status == 400 and "PROPOSE, IGNORE, NEVER" in body["error"]


def test_stop_cancel_and_resume_through_the_api(backend):
    settings, port, token, _, worker = backend
    settings.undo_seconds = 300
    run_once(settings, echo=None, wait_outbox=False)  # sends are now waiting out the undo window
    _, box = call(port, "GET", "/api/v1/outbox", token=token)
    queued = [b for b in box["outbox"] if b["status"] == "queued"]
    assert len(queued) >= 2
    status, body = call(port, "POST", f"/api/v1/outbox/{queued[0]['id']}/cancel", token=token)
    assert status == 200 and body["cancelled"] is True
    assert call(port, "POST", "/api/v1/outbox/b-nothing00/cancel", token=token)[0] == 404
    status, body = call(port, "POST", "/api/v1/stop", token=token, body={"reason": "testing"})
    assert status == 200 and body["stopped"] is True and len(body["cancelled"]) == len(queued)
    assert json.loads(settings.stop_file.read_text())["source"] == "api: testing"
    status, body = call(port, "POST", "/api/v1/runs", token=token)
    assert status == 409 and "kill switch" in body["error"]
    summary = run_once(settings, echo=None)  # the next run cancels what was queued and sends nothing
    assert summary["status"] == "killed"
    assert not (settings.state_dir / "outbox").exists() or not list((settings.state_dir / "outbox").glob("*.eml"))
    assert call(port, "POST", "/api/v1/resume", token=token) == (200, {"stopped": False})
    assert not settings.stop_file.exists()
    assert call(port, "POST", "/api/v1/runs", token=token)[0] == 202


def test_a_read_only_server_has_no_worker_to_start(settings, monkeypatch):
    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    server, _ = serve(settings, port=0, background=True)
    port = server.server_address[1]
    token = (settings.state_dir / "api_token").read_text().strip()
    try:
        status, body = call(port, "POST", "/api/v1/runs", token=token)
        assert status == 409 and "no worker" in body["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_the_api_token_file_is_private_and_the_env_wins(settings, monkeypatch):
    from steward.api import api_token

    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    token = api_token(settings)
    path = settings.state_dir / "api_token"
    assert len(token) >= 32 and path.stat().st_mode & 0o077 == 0 and api_token(settings) == token
    monkeypatch.setenv("STEWARD_API_TOKEN", "x" * 40)
    assert api_token(settings) == "x" * 40


# ---------- the worker

def test_the_lock_lets_one_agent_work_a_state_folder(settings):
    with AgentLock(settings.state_dir).acquire("serve"):
        with pytest.raises(AlreadyRunning, match="serve"):
            AgentLock(settings.state_dir).acquire("run")
    AgentLock(settings.state_dir).acquire("run").release()  # free again once released


def test_the_worker_runs_on_schedule_pauses_on_stop_and_resumes(settings):
    calls = []

    def fake(s, **kw):
        calls.append(kw)
        return {"status": "ok", "emails": 0, "trace": ""}

    settings.poll_seconds = 0.05
    worker = Worker(settings, run_fn=fake)
    worker.loop(max_runs=3, tick=0.01)
    assert len(calls) == 3 and worker.status()["last_run"]["status"] == "ok"
    assert all(c["wait_outbox"] is False for c in calls)

    from steward.safety import write_stop

    write_stop(settings.stop_file, "api", "test")
    thread = threading.Thread(target=worker.loop, kwargs={"tick": 0.01}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while worker.status()["state"] != "paused" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert worker.status()["state"] == "paused" and len(calls) == 3  # nothing runs while stopped
    assert worker.request_run()[0] is False
    release(settings.stop_file)
    worker.poke()
    deadline = time.time() + 5
    while len(calls) < 4 and time.time() < deadline:
        time.sleep(0.02)
    worker.shutdown = True
    worker.poke()
    thread.join(timeout=5)
    assert len(calls) >= 4 and not thread.is_alive()


def test_five_failed_runs_engage_the_kill_switch(settings):
    def broken(s, **kw):
        raise ConnectionError("Gmail unreachable")

    settings.poll_seconds = 0.001
    worker = Worker(settings, run_fn=broken)
    thread = threading.Thread(target=worker.loop, kwargs={"tick": 0.001}, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not settings.stop_file.exists() and time.time() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    worker.shutdown = True
    worker.poke()
    thread.join(timeout=5)
    stop = json.loads(settings.stop_file.read_text())
    assert stop["source"] == "worker" and str(MAX_FAILURES) in stop["reason"]
    assert worker.status()["consecutive_failures"] == MAX_FAILURES
    assert "ConnectionError" in worker.status()["last_error"]


def test_a_signal_stop_ends_the_worker(settings):
    from steward.safety import write_stop

    worker = Worker(settings, run_fn=lambda s, **kw: {"status": "killed"})
    write_stop(settings.stop_file, "signal", "SIGTERM")  # Ctrl-C or SIGTERM to this process
    assert worker.loop(tick=0.01) == "signal" and worker.status()["state"] == "stopped"


def test_a_signal_stop_left_by_an_earlier_process_only_pauses_the_next_one(settings):
    import threading
    import time as clock

    from steward.safety import write_stop

    write_stop(settings.stop_file, "signal", "SIGTERM")  # the last `serve` or `demo` was stopped with Ctrl-C
    clock.sleep(0.01)
    runs = []
    worker = Worker(settings, run_fn=lambda s, **kw: runs.append(1) or {"status": "ok"})
    thread = threading.Thread(target=worker.loop, kwargs={"tick": 0.01}, daemon=True)
    thread.start()
    clock.sleep(0.3)
    assert thread.is_alive() and worker.status()["state"] == "paused" and runs == []  # paused, not gone
    worker.shutdown = True
    worker.poke()
    thread.join(timeout=5)
    assert not thread.is_alive()


def test_serve_runs_the_agent_and_fills_the_database(settings, monkeypatch):
    from steward.service import serve as run_service

    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    settings.poll_seconds = 1
    assert run_service(settings, port=0, echo=None, max_runs=1) == 0
    store = Store.for_settings(settings)
    assert store.totals()["runs"] == 1 and store.totals()["emails"] == 5
    AgentLock(settings.state_dir).acquire("after").release()  # serve let go of the lock


def test_the_db_command_prints_totals(settings, capsys, monkeypatch, tmp_path):
    from steward.__main__ import main

    run_once(settings, echo=None)
    folder = tmp_path / "copy"
    shutil.copytree(settings.state_dir, folder / "state")
    shutil.copytree(settings.trace_dir, folder / "traces")
    assert main(["--env", str(tmp_path / "none.env"), "db", "--state", str(folder)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["runs"] == 1 and out["sync"]["events_added"] > 0


def test_a_run_asked_for_during_a_run_starts_as_soon_as_that_one_ends(settings):
    import threading
    import time as clock

    settings.poll_seconds = 3600  # no scheduled run would come in time: only the wake can start the second
    started, release = [], threading.Event()

    def run(s, **kw):
        started.append(clock.monotonic())
        if len(started) == 1:
            release.wait(5)
        return {"status": "ok"}

    worker = Worker(settings, run_fn=run)
    thread = threading.Thread(target=worker.loop, kwargs={"tick": 0.01, "max_runs": 2}, daemon=True)
    thread.start()
    deadline = clock.monotonic() + 5
    while not started and clock.monotonic() < deadline:
        clock.sleep(0.01)
    accepted, why = worker.request_run()  # a drag or an answer on the page, mid-run
    assert not accepted and "next one starts" in why
    release.set()
    deadline = clock.monotonic() + 5
    while len(started) < 2 and clock.monotonic() < deadline:
        clock.sleep(0.01)
    worker.shutdown = True
    worker.poke()
    thread.join(timeout=5)
    assert len(started) == 2 and not thread.is_alive()


def test_a_mock_worker_sends_the_digest_once_a_day_whatever_its_emails_dates(settings, monkeypatch):
    """A mock run's own clock follows its newest email; the once-a-day digest must still count real days."""
    from steward.agent import digest_day

    settings.digest_hour = 0
    store = Store.for_settings(settings)
    worker = Worker(settings, store)
    assert worker._digest_due()
    run_once(settings, echo=None, with_digest=True)  # emails dated 30 November, the wall clock says otherwise
    assert (settings.state_dir / "last_digest").read_text() == digest_day(settings)
    assert not worker._digest_due()
