"""Failure alerts, recovery notices and the Google sign-in clock (alerts.py, the worker, the API)."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone

import httplib2
import pytest
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

from steward import alerts, backends
from steward.agent import run_once
from steward.service import Worker

from test_backend import backend, call  # noqa: F401 (fixture)


def http_error(status: int) -> HttpError:
    return HttpError(httplib2.Response({"status": status}), b'{"error": "x"}', uri="https://gmail.googleapis.com/")


def dead_token(*_, **__):
    raise RefreshError("invalid_grant: Token has been expired or revoked.", {"error": "invalid_grant"})


def stored(settings) -> dict:
    return json.loads((settings.state_dir / alerts.ALERTS_FILE).read_text())


def signed_in(settings, days_ago: float) -> None:
    settings.mode = "gmail"
    settings.google_token_path = settings.state_dir.parent / "secrets" / "token.json"
    settings.google_token_path.parent.mkdir(parents=True, exist_ok=True)
    settings.google_token_path.write_text("{}")
    alerts.record_sign_in(settings, datetime.now(timezone.utc) - timedelta(days=days_ago))


# ---------- what kind of failure

@pytest.mark.parametrize("exc", [
    RefreshError("invalid_grant: Token has been expired or revoked."),
    http_error(401),
    RuntimeError("No valid Google token. Run `python -m steward auth` once on this machine."),
])
def test_a_refused_google_sign_in_is_a_credential_failure(exc):
    assert alerts.classify_error(exc) == "credential"


@pytest.mark.parametrize("exc", [ConnectionError("Gmail unreachable"), TimeoutError("no answer"), http_error(503),
                                 http_error(403), ValueError("bad date")])
def test_everything_else_is_transient(exc):
    assert alerts.classify_error(exc) == "transient"


def test_a_credential_error_wrapped_in_another_is_still_found():
    try:
        try:
            dead_token()
        except RefreshError as inner:
            raise RuntimeError("list_new failed") from inner
    except RuntimeError as outer:
        assert alerts.classify_error(outer) == "credential"


# ---------- the worker

def test_a_credential_failure_stops_at_once_with_one_alert_saying_to_run_auth(settings):
    settings.poll_seconds = 0.001
    calls = []

    def run(s, **kw):
        calls.append(1)
        dead_token()

    worker = Worker(settings, run_fn=run)
    worker._run()
    assert worker.request_run()[0] is False, "a credential failure is not retried: the switch is on"
    assert len(calls) == 1
    stop = json.loads(settings.stop_file.read_text())
    assert stop["source"] == "worker" and "python -m steward auth" in stop["reason"]
    found = alerts.listing(settings)
    assert [a["kind"] for a in found] == ["credential"]
    assert "python -m steward auth" in found[0]["message"] and "invalid_grant" in found[0]["error"]
    assert stat.S_IMODE(os.stat(settings.state_dir / alerts.ALERTS_FILE).st_mode) == 0o600


def test_a_failure_streak_alerts_once_and_the_first_good_run_records_one_recovery(settings):
    settings.poll_seconds = 0.001
    results = iter([ConnectionError("Gmail unreachable")] * 3 + [None, None])

    def run(s, **kw):
        error = next(results)
        if error:
            raise error
        return {"status": "ok"}

    worker = Worker(settings, run_fn=run)
    worker.loop(max_runs=5, tick=0.001)
    kinds = [a["kind"] for a in reversed(alerts.listing(settings))]
    assert kinds == ["transient", "recovered"]
    recovered = alerts.listing(settings)[0]
    assert "3 failed runs" in recovered["message"] and recovered["in_digest"] is False
    assert not settings.stop_file.exists() and stored(settings)["streak"] is None


def test_five_transient_failures_still_stop_and_say_so(settings):
    settings.poll_seconds = 0.001

    def run(s, **kw):
        raise ConnectionError("Gmail unreachable")

    worker = Worker(settings, run_fn=run)
    for _ in range(5):
        worker._run()
    assert json.loads(settings.stop_file.read_text())["source"] == "worker"
    assert [a["kind"] for a in reversed(alerts.listing(settings))] == ["transient", "stopped"]


def test_a_credential_failure_during_a_transient_streak_is_alerted(settings):
    worker = Worker(settings, run_fn=lambda s, **kw: (_ for _ in ()).throw(ConnectionError("down")))
    worker._run()
    worker._run_fn = lambda s, **kw: (_ for _ in ()).throw(http_error(401))
    worker._run()
    assert [a["kind"] for a in reversed(alerts.listing(settings))] == ["transient", "credential"]
    assert settings.stop_file.exists()


def test_with_gmail_the_token_is_refreshed_before_the_run_and_a_dead_one_stops_it(settings, monkeypatch):
    signed_in(settings, days_ago=1)
    monkeypatch.setattr(backends, "refresh_google_token", dead_token)
    runs = []
    worker = Worker(settings, run_fn=lambda s, **kw: runs.append(1) or {"status": "ok"})
    worker._run()
    assert runs == [], "no mail is read with a dead sign-in"
    alert = alerts.listing(settings)[0]
    assert alert["kind"] == "credential" and alert["step"] == "sign-in check"
    assert "python -m steward auth" in json.loads(settings.stop_file.read_text())["reason"]


def test_mock_mode_never_touches_google_and_records_no_alert(settings, monkeypatch):
    monkeypatch.setattr(backends, "refresh_google_token", lambda s: pytest.fail("refreshed in mock mode"))
    worker = Worker(settings)
    worker._run()
    assert worker.status()["consecutive_failures"] == 0
    assert alerts.listing(settings) == [] and alerts.current(settings) is None
    assert not (settings.state_dir / alerts.ALERTS_FILE).exists()


def test_the_step_that_failed_is_recorded(settings, monkeypatch):
    import steward.agent as agent

    def broken(*a, **kw):
        raise ConnectionError("Gmail unreachable")

    monkeypatch.setattr(agent, "check_remote_stop", broken)
    Worker(settings)._run()
    alert = alerts.listing(settings)[0]
    assert alert["kind"] == "transient" and alert["step"] not in ("", "run")


# ---------- the digest

def test_the_recovery_goes_in_the_next_digest_once(settings):
    alerts.on_failure(settings, ConnectionError("down"))
    alerts.on_success(settings)
    run_once(settings, echo=None, with_digest=True)
    digest = next((settings.state_dir / "outbox").glob("*-digest.eml")).read_text()
    assert "Runs work again after 1 failed run" in digest
    assert alerts.digest_lines(settings) == []


def test_a_recovery_alone_still_sends_a_digest(settings):
    for path in settings.mock_inbox_dir.iterdir():
        path.unlink()
    alerts.on_failure(settings, ConnectionError("down"))
    alerts.on_success(settings)
    run_once(settings, echo=None, with_digest=True)
    assert "Runs work again" in next((settings.state_dir / "outbox").glob("*-digest.eml")).read_text()


# ---------- the sign-in clock

def test_no_warning_before_day_five(settings):
    signed_in(settings, days_ago=4.5)
    assert alerts.sign_in_days_left(settings) == 3
    assert alerts.check_sign_in(settings) is None and alerts.digest_lines(settings) == []
    assert alerts.current(settings) is None


def test_from_day_five_the_digest_the_alerts_and_the_banner_warn_once_per_sign_in(settings):
    signed_in(settings, days_ago=5.1)
    first = alerts.check_sign_in(settings)
    assert first and first["kind"] == "sign_in"
    assert first["message"] == "Google sign-in expires in 2 days: run `python -m steward auth`."
    assert alerts.check_sign_in(settings) is None, "one alert per sign-in"
    assert alerts.digest_lines(settings) == [first["message"]]
    assert alerts.current(settings)["kind"] == "sign_in"
    alerts.record_sign_in(settings)  # `auth` again: the clock starts over
    assert alerts.digest_lines(settings) == [] and alerts.current(settings) is None


def test_an_expired_sign_in_says_so(settings):
    signed_in(settings, days_ago=8)
    assert alerts.sign_in_message(alerts.sign_in_days_left(settings)) == \
        "Google sign-in has expired: run `python -m steward auth`."


def test_without_a_record_the_token_file_time_is_used_and_kept(settings):
    signed_in(settings, days_ago=0)
    (settings.state_dir / alerts.SIGNED_IN_FILE).unlink()
    six_days = (datetime.now(timezone.utc) - timedelta(days=6)).timestamp()
    os.utime(settings.google_token_path, (six_days, six_days))
    assert alerts.sign_in_days_left(settings) == 1
    settings.google_token_path.write_text("{}")  # a refresh rewrites the file; the clock does not move
    assert alerts.sign_in_days_left(settings) == 1
    assert stat.S_IMODE(os.stat(settings.state_dir / alerts.SIGNED_IN_FILE).st_mode) == 0o600


def test_mock_mode_has_no_sign_in_clock(settings):
    signed_in(settings, days_ago=6)
    settings.mode = "mock"
    assert alerts.sign_in_days_left(settings) is None and alerts.digest_lines(settings) == []


def test_auth_always_signs_in_afresh_and_records_when(settings, monkeypatch):
    import google_auth_oauthlib.flow as flow_module

    signed_in(settings, days_ago=6)
    settings.google_token_path.write_text(json.dumps({"token": "t", "refresh_token": "r", "client_id": "c",
                                                       "client_secret": "s", "expiry": "2999-01-01T00:00:00Z"}))

    class Creds:
        def to_json(self):
            return "{}"

    class Flow:
        def run_local_server(self, port):
            return Creds()

    monkeypatch.setattr(flow_module.InstalledAppFlow, "from_client_secrets_file", classmethod(lambda cls, *a, **k: Flow()))
    backends.google_credentials(settings, interactive=True, fresh=True)
    assert alerts.sign_in_days_left(settings) == 7
    assert stat.S_IMODE(os.stat(settings.google_token_path).st_mode) == 0o600


def test_a_hard_stop_forgets_the_sign_in(settings):
    from steward.safety import hard_kill

    signed_in(settings, days_ago=1)
    hard_kill(settings, revoke_url="http://127.0.0.1:9/revoke")
    assert not (settings.state_dir / alerts.SIGNED_IN_FILE).exists() and alerts.signed_in_at(settings) is None


# ---------- the API

def test_alerts_are_served_and_the_status_carries_the_banner_text(backend):  # noqa: F811
    settings, port, token, _, _ = backend
    assert call(port, "GET", "/api/v1/alerts")[0] == 401
    status, body = call(port, "GET", "/api/v1/alerts", token=token)
    assert status == 200 and body == {"current": None, "signed_in_at": None, "alerts": []}
    alerts.on_failure(settings, RefreshError("invalid_grant"))
    status, body = call(port, "GET", "/api/v1/alerts?limit=5", token=token)
    assert body["alerts"][0]["kind"] == "credential" and body["current"]["kind"] == "credential"
    assert call(port, "GET", "/api/v1/status", token=token)[1]["alert"]["kind"] == "credential"
    assert call(port, "GET", "/api/v1/alerts?limit=0", token=token)[0] == 400
