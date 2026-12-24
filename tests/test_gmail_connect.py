"""Connect Gmail from the page: the client file upload, the sign-in, the stored token and the status.

No test opens a browser or calls Google: the sign-in is replaced by a function that returns a made-up token.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

import test_backend
from steward import gmailconnect
from steward.api import openapi
from steward.setup import GOOGLE_AUTH_URI, GOOGLE_TOKEN_URI, check_client, clean_client
from test_backend import call

backend = test_backend.backend  # the same fixture, found by name

# Made up, and put together at run time so no file holds a secret-shaped string.
CLIENT_SECRET = "GOCSPX-" + "made-up-" * 2
CLIENT_ID = "1234567890-" + "madeup" * 3 + ".apps.googleusercontent.com"
REFRESH_TOKEN = "1//" + "made-up-refresh-" * 2
ACCESS_TOKEN = "ya29." + "made-up-access-" * 2
SECRETS = (CLIENT_SECRET, CLIENT_ID, REFRESH_TOKEN, ACCESS_TOKEN)
CLIENT = {"installed": {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "project_id": "steward-test",
                        "redirect_uris": ["http://localhost"]}}
TOKEN = json.dumps({"token": ACCESS_TOKEN, "refresh_token": REFRESH_TOKEN, "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET})
ROUTES = [("GET", "/api/v1/gmail"), ("POST", "/api/v1/gmail/client"), ("POST", "/api/v1/gmail/connect"),
          ("POST", "/api/v1/gmail/disconnect")]


@pytest.fixture
def gmail(settings, tmp_path, monkeypatch):
    """Settings whose Google files are in the test's folder, and a sign-in that fails if a test forgets its own."""
    settings.google_credentials_path = tmp_path / "secrets" / "credentials.json"
    settings.google_token_path = tmp_path / "secrets" / "token.json"

    def no_browser(_settings):
        raise AssertionError("the real sign-in must not run in a test")

    monkeypatch.setattr(gmailconnect, "SIGN_IN", no_browser)
    monkeypatch.setattr(gmailconnect, "WHOAMI", lambda _settings, _creds: "")  # nothing asks Google who signed in
    return settings


def mode(path) -> int:
    return path.stat().st_mode & 0o777


def wait_until_idle(port, token) -> dict:
    deadline = time.time() + 5
    while time.time() < deadline:
        status, body = call(port, "GET", "/api/v1/gmail", token=token)
        assert status == 200
        if not body["busy"]:
            return body
        time.sleep(0.02)
    raise AssertionError("the sign-in never ended")


def test_the_status_says_which_files_are_there(gmail, backend):
    settings, port, token, _, _ = backend
    status, body = call(port, "GET", "/api/v1/gmail", token=token)
    assert status == 200 and body == {"connected": False, "token_saved": False, "address": "owner@example.com",
                                      "mismatch": False, "has_client_file": False, "mock": True, "busy": False, "error": ""}
    settings.google_credentials_path.parent.mkdir(parents=True)
    settings.google_credentials_path.write_text(json.dumps(CLIENT))
    settings.google_token_path.write_text(TOKEN)
    body = call(port, "GET", "/api/v1/gmail", token=token)[1]
    assert body["has_client_file"] is True and body["token_saved"] is True
    assert body["connected"] is False  # a sandbox server reads the example mailbox, whatever is stored
    settings.mode = "gmail"
    body = call(port, "GET", "/api/v1/gmail", token=token)[1]
    assert body["connected"] is True and body["mock"] is False
    assert not any(s in json.dumps(body) for s in SECRETS)


def test_a_client_file_is_stored_owner_only_and_never_returned(gmail, backend):
    settings, port, token, _, _ = backend
    status, body = call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    assert status == 200 and body["has_client_file"] is True and body["connected"] is False
    path = settings.google_credentials_path
    assert json.loads(path.read_text()) == clean_client(CLIENT)
    assert mode(path) == 0o600 and mode(path.parent) == 0o700
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temporary file left behind
    assert not any(s in json.dumps(body) for s in SECRETS)


def test_what_is_not_a_desktop_client_file_is_refused(gmail, backend):
    settings, port, token, _, _ = backend
    post = lambda body: call(port, "POST", "/api/v1/gmail/client", token=token, body=body)  # noqa: E731
    assert post(b"{not json")[0] == 400
    assert post([CLIENT])[0] == 400
    status, body = post({"web": CLIENT["installed"]})
    assert status == 400 and "Web application" in body["error"]
    for field in ("client_id", "client_secret"):
        partial = {"installed": {k: v for k, v in CLIENT["installed"].items() if k != field}}
        status, body = post(partial)
        assert status == 400 and "not an OAuth client file" in body["error"]
    assert post({})[0] == 400 and post({"installed": "x"})[0] == 400
    assert post({**CLIENT, "padding": "x" * 5000})[0] == 413
    assert not settings.google_credentials_path.exists()


def test_connect_needs_a_client_file(gmail, backend):
    settings, port, token, _, _ = backend
    status, body = call(port, "POST", "/api/v1/gmail/connect", token=token)
    assert status == 409 and "client file" in body["error"]
    assert not settings.google_token_path.exists()


def test_a_sign_in_stores_the_token_and_a_sandbox_server_asks_for_a_restart(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend
    asked = []
    monkeypatch.setattr(gmailconnect, "SIGN_IN", lambda s: asked.append(s.google_credentials_path) or TOKEN)
    assert call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)[0] == 200
    status, body = call(port, "POST", "/api/v1/gmail/connect", token=token)
    assert status == 202 and body == {"accepted": True, "busy": True}
    body = wait_until_idle(port, token)
    assert body["token_saved"] is True and body["connected"] is False and body["mock"] is True and body["error"] == ""
    assert asked == [settings.google_credentials_path]
    assert settings.google_token_path.read_text() == TOKEN and mode(settings.google_token_path) == 0o600
    assert (settings.state_dir / "signed_in.json").exists()  # the 7-day clock starts at the sign-in
    assert settings.mode == "mock"  # the running service is not switched


def test_in_gmail_mode_the_status_turns_connected(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend
    settings.mode = "gmail"

    class Credentials:  # what the Google library returns
        def to_json(self):
            return TOKEN

    monkeypatch.setattr(gmailconnect, "SIGN_IN", lambda s: Credentials())
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
    body = wait_until_idle(port, token)
    assert body["connected"] is True and body["token_saved"] is True and body["mock"] is False
    assert settings.google_token_path.read_text() == TOKEN


def test_only_one_sign_in_runs_at_a_time(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend
    started, finish = threading.Event(), threading.Event()

    def slow(_settings):
        started.set()
        assert finish.wait(5)
        return TOKEN

    monkeypatch.setattr(gmailconnect, "SIGN_IN", slow)
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    try:
        assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
        assert started.wait(5)
        assert call(port, "GET", "/api/v1/gmail", token=token)[1]["busy"] is True
        status, body = call(port, "POST", "/api/v1/gmail/connect", token=token)
        assert status == 409 and body["error"] == "a sign-in is already running"
    finally:
        finish.set()
    assert wait_until_idle(port, token)["token_saved"] is True
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202  # free again afterwards
    wait_until_idle(port, token)


def test_a_failed_sign_in_says_why_without_secrets(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend

    def refused(_settings):
        raise RuntimeError(f"access_denied for {CLIENT_ID} with client_secret={CLIENT_SECRET} and {REFRESH_TOKEN}")

    monkeypatch.setattr(gmailconnect, "SIGN_IN", refused)
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
    body = wait_until_idle(port, token)
    assert body["busy"] is False and body["token_saved"] is False
    assert body["error"].startswith("The sign-in failed: RuntimeError: access_denied") and len(body["error"]) < 260
    assert not any(s in body["error"] for s in SECRETS)

    monkeypatch.setattr(gmailconnect, "SIGN_IN", lambda s: None)  # nobody agreed in the browser in time
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
    assert "not finished in time" in wait_until_idle(port, token)["error"]
    assert not settings.google_token_path.exists()

    monkeypatch.setattr(gmailconnect, "SIGN_IN", lambda s: TOKEN)  # the next good sign-in clears the error
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
    assert wait_until_idle(port, token)["error"] == ""


def test_disconnect_deletes_the_token_and_keeps_the_client_file(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend
    monkeypatch.setattr(gmailconnect, "SIGN_IN", lambda s: TOKEN)
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    call(port, "POST", "/api/v1/gmail/connect", token=token)
    assert wait_until_idle(port, token)["token_saved"] is True
    status, body = call(port, "POST", "/api/v1/gmail/disconnect", token=token)
    assert status == 200 and body["token_saved"] is False and body["has_client_file"] is True
    assert not settings.google_token_path.exists() and settings.google_credentials_path.exists()
    assert call(port, "POST", "/api/v1/gmail/disconnect", token=token)[0] == 200  # nothing to delete is fine


def test_no_secret_reaches_an_answer_the_audit_log_or_the_state_and_trace_folders(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend

    def refused(_settings):
        raise RuntimeError(f"token {REFRESH_TOKEN} {ACCESS_TOKEN} secret {CLIENT_SECRET} id {CLIENT_ID}")

    answers = [call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT),
               call(port, "POST", "/api/v1/gmail/client", token=token, body={"web": CLIENT["installed"]})]
    for sign_in in (refused, lambda s: TOKEN):
        monkeypatch.setattr(gmailconnect, "SIGN_IN", sign_in)
        answers.append(call(port, "POST", "/api/v1/gmail/connect", token=token))
        answers.append((200, wait_until_idle(port, token)))
    answers.append(call(port, "POST", "/api/v1/gmail/disconnect", token=token))
    status, audit = call(port, "GET", "/api/v1/audit", token=token)
    assert status == 200 and len(audit["audit"]) == 5
    uploads = [row for row in audit["audit"] if row["path"] == "/api/v1/gmail/client"]
    assert [row["detail"]["body"] for row in uploads] == [{"client_file": "(hidden)"}] * 2
    said = json.dumps(answers) + json.dumps(audit)
    assert not any(s in said for s in SECRETS)
    for folder in (settings.state_dir, settings.trace_dir):
        for path in (p for p in folder.rglob("*") if p.is_file()):
            content = path.read_bytes()
            assert not any(s.encode() in content for s in SECRETS), path.name


def test_the_four_routes_need_the_token_and_are_in_the_api_document(gmail, backend):
    settings, port, _, _, _ = backend
    spec = openapi()["paths"]
    for method, path in ROUTES:
        assert call(port, method, path, body=CLIENT if method == "POST" else None)[0] == 401
        assert call(port, method, path, token="wrong" * 8, body={} if method == "POST" else None)[0] == 401
        assert "401" in spec[path][method.lower()]["responses"]
    assert "202" in spec["/api/v1/gmail/connect"]["post"]["responses"]
    assert not settings.google_credentials_path.exists() and not settings.google_token_path.exists()


def test_setup_and_the_page_judge_a_client_file_alike(tmp_path):
    from steward.setup import check_client, read_client_file

    for data in (CLIENT, {"web": CLIENT["installed"]}, {"installed": {"client_id": CLIENT_ID}}, [], {}):
        path = tmp_path / "client.json"
        path.write_text(json.dumps(data))
        assert read_client_file(path) == check_client(data)
    assert check_client(CLIENT) is None


# ---------- Disconnect always wins

def test_disconnect_during_a_sign_in_wins_and_the_late_token_is_thrown_away(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend
    started, finish = threading.Event(), threading.Event()

    def slow(_settings):
        started.set()
        assert finish.wait(5)
        return TOKEN

    monkeypatch.setattr(gmailconnect, "SIGN_IN", slow)
    monkeypatch.setattr(gmailconnect, "WHOAMI", lambda _s, _c: "owner@example.com")
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    try:
        assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
        assert started.wait(5)
        status, body = call(port, "POST", "/api/v1/gmail/disconnect", token=token)
        assert status == 200 and body["token_saved"] is False and body["busy"] is True
    finally:
        finish.set()
    body = wait_until_idle(port, token)
    assert body["token_saved"] is False and body["connected"] is False and body["error"] == ""
    assert not settings.google_token_path.exists() and not gmailconnect.account_file(settings).exists()
    assert not (settings.state_dir / "signed_in.json").exists()  # no sign-in happened, so no 7-day clock

    monkeypatch.setattr(gmailconnect, "SIGN_IN", lambda s: TOKEN)  # the next sign-in is a new one and is kept
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
    assert wait_until_idle(port, token)["token_saved"] is True


def test_a_token_write_started_before_a_disconnect_never_brings_the_token_back(gmail):
    started = gmailconnect.generation()
    assert gmailconnect.store_token(gmail, TOKEN, started) is True
    gmailconnect.forget_token(gmail)
    assert gmailconnect.store_token(gmail, TOKEN, started) is False and not gmail.google_token_path.exists()
    # a refresh replaces a token and never creates one, whoever deleted it
    assert gmailconnect.store_token(gmail, TOKEN, gmailconnect.generation(), only_if_there=True) is False
    assert not gmail.google_token_path.exists()
    assert [p.name for p in gmail.google_token_path.parent.iterdir()] == []


def test_a_refresh_that_ends_after_a_disconnect_does_not_write_the_token_back(gmail, monkeypatch):
    from google.oauth2.credentials import Credentials

    from steward.backends import refresh_google_token

    class Refreshed:
        refresh_token = REFRESH_TOKEN

        def refresh(self, _request):
            gmailconnect.forget_token(gmail)  # the owner presses Disconnect while Google is being asked

        def to_json(self):
            return TOKEN

    monkeypatch.setattr(Credentials, "from_authorized_user_file", classmethod(lambda cls, *a, **k: Refreshed()))
    assert gmailconnect.store_token(gmail, TOKEN, gmailconnect.generation())
    refresh_google_token(gmail)
    assert not gmail.google_token_path.exists()

    assert gmailconnect.store_token(gmail, "old", gmailconnect.generation())
    monkeypatch.setattr(Refreshed, "refresh", lambda self, _request: None)
    refresh_google_token(gmail)  # with no Disconnect the new token replaces the old one
    assert gmail.google_token_path.read_text() == TOKEN and mode(gmail.google_token_path) == 0o600


# ---------- the client file

def test_a_client_file_must_point_at_googles_own_sign_in_addresses(gmail, backend):
    settings, port, token, _, _ = backend
    post = lambda installed: call(port, "POST", "/api/v1/gmail/client", token=token,  # noqa: E731
                                  body={"installed": {**CLIENT["installed"], **installed}})
    for bad in ({"auth_uri": "https://accounts.google.com.evil.example/o/oauth2/auth"},
                {"auth_uri": "http://accounts.google.com/o/oauth2/auth"},
                {"auth_uri": "https://user" + "@" + "accounts.google.com/o/oauth2/auth"},  # a user name before the host
                {"auth_uri": "https://accounts.google.com:8443/o/oauth2/auth"},
                {"token_uri": "https://evil.example/token"},
                {"token_uri": "http://oauth2.googleapis.com/token"},
                {"token_uri": ""}, {"auth_uri": 5}):
        status, body = post(bad)
        assert status == 400 and "Google's own sign-in addresses" in body["error"], bad
    for bad in ({"client_id": 12345}, {"client_secret": ["x"]}, {"client_id": "   "}, {"client_secret": ""},
                {"redirect_uris": "http://localhost"}, {"project_id": 7}):
        status, body = post(bad)
        assert status == 400 and "not an OAuth client file" in body["error"], bad
    assert not settings.google_credentials_path.exists()
    assert post({"auth_uri": GOOGLE_AUTH_URI, "token_uri": GOOGLE_TOKEN_URI})[0] == 200


def test_only_the_fields_a_sign_in_uses_are_stored_with_googles_addresses_when_absent(gmail, backend):
    settings, port, token, _, _ = backend
    extra = {"installed": {**CLIENT["installed"], "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                           "javascript_origins": ["https://evil.example"]}, "note": "x"}
    assert call(port, "POST", "/api/v1/gmail/client", token=token, body=extra)[0] == 200
    stored = json.loads(settings.google_credentials_path.read_text())
    assert stored == {"installed": {**CLIENT["installed"], "auth_uri": GOOGLE_AUTH_URI, "token_uri": GOOGLE_TOKEN_URI}}
    assert check_client(stored) is None and clean_client(stored) == stored


def test_a_file_that_cannot_be_written_or_deleted_answers_500_in_one_sentence_and_is_audited(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device", str(settings.google_credentials_path))

    monkeypatch.setattr(gmailconnect, "store_client_file", full)
    status, body = call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    assert status == 500 and body == {"error": "Steward could not save the client file on this computer."}
    monkeypatch.setattr(gmailconnect, "forget_token", full)
    status, body = call(port, "POST", "/api/v1/gmail/disconnect", token=token)
    assert status == 500 and body == {"error": "Steward could not delete the sign-in on this computer."}
    audit = call(port, "GET", "/api/v1/audit", token=token)[1]["audit"]
    assert sorted((row["path"], row["status"]) for row in audit) == [("/api/v1/gmail/client", 500),
                                                                     ("/api/v1/gmail/disconnect", 500)]
    assert str(settings.google_credentials_path.parent) not in json.dumps(audit) + json.dumps(body)


def test_a_token_that_cannot_be_stored_is_said_without_the_path(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device", str(settings.google_token_path))

    monkeypatch.setattr(gmailconnect, "SIGN_IN", lambda s: TOKEN)
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    monkeypatch.setattr(gmailconnect, "write_private_atomic", full)
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
    body = wait_until_idle(port, token)
    assert body["error"] == gmailconnect.NOT_STORED and body["token_saved"] is False


def test_the_private_writer_never_shares_or_follows_its_temporary_file(tmp_path, monkeypatch):
    from steward import private

    target, victim = tmp_path / "new-folder" / "token.json", tmp_path / "victim.txt"
    victim.write_text("untouched")
    private.private_dir(target.parent)
    assert mode(target.parent) == 0o700
    monkeypatch.setattr(private.secrets, "token_hex", lambda n: "0" * 16)
    planted = target.with_name(f".{target.name}.{'0' * 16}.tmp")
    planted.symlink_to(victim)  # someone guessed the temporary name and pointed it elsewhere
    with pytest.raises(OSError):
        private.write_private_atomic(target, "secret")
    assert victim.read_text() == "untouched" and not target.exists()
    planted.unlink()
    monkeypatch.undo()
    names = set()
    real = private.os.replace
    monkeypatch.setattr(private.os, "replace", lambda a, b: (names.add(str(a)), real(a, b))[1])
    for text in ("one", "two"):
        private.write_private_atomic(target, text)
    assert len(names) == 2 and target.read_text() == "two" and mode(target) == 0o600  # a new name every time
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def test_a_new_token_folder_is_private(gmail):
    assert not gmail.google_token_path.parent.exists()
    assert gmailconnect.connect(gmail, lambda s: TOKEN, lambda s, c: "") is True
    assert mode(gmail.google_token_path.parent) == 0o700 and mode(gmail.google_token_path) == 0o600


# ---------- busy and the error

def test_busy_ends_even_when_the_failure_cannot_be_put_into_words(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend

    def refused(_settings):
        raise RuntimeError("access_denied")

    def no_words(_settings, _exc):
        raise ValueError("the failure text could not be built")

    monkeypatch.setattr(gmailconnect, "SIGN_IN", refused)
    monkeypatch.setattr(gmailconnect, "failure", no_words)
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202
    body = wait_until_idle(port, token)
    assert body["busy"] is False and body["error"] == "The sign-in failed."
    assert call(port, "POST", "/api/v1/gmail/connect", token=token)[0] == 202  # not stuck on "already running"
    wait_until_idle(port, token)


def test_a_new_client_file_clears_the_last_sign_in_error(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend

    def refused(_settings):
        raise RuntimeError("invalid_client")

    monkeypatch.setattr(gmailconnect, "SIGN_IN", refused)
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    call(port, "POST", "/api/v1/gmail/connect", token=token)
    assert "invalid_client" in wait_until_idle(port, token)["error"]
    status, body = call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    assert status == 200 and body["error"] == ""
    assert call(port, "GET", "/api/v1/gmail", token=token)[1]["error"] == ""


# ---------- the real sign-in is quiet, and the address is the one that signed in

def test_the_sign_in_prints_and_logs_no_consent_address(gmail, monkeypatch, capsys):
    import logging

    from google_auth_oauthlib import flow as oauth_flow

    asked = {}

    class Flow:
        def run_local_server(self, **kwargs):
            asked.update(kwargs)
            return TOKEN

    monkeypatch.setattr(oauth_flow.InstalledAppFlow, "from_client_secrets_file", classmethod(lambda cls, *a, **k: Flow()))
    assert gmailconnect.google_sign_in(gmail) == TOKEN
    assert asked["authorization_prompt_message"] == "" and asked["timeout_seconds"] == gmailconnect.SIGN_IN_SECONDS
    assert not logging.getLogger(oauth_flow.__name__).isEnabledFor(logging.INFO)  # it logs the address at INFO
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


def test_the_status_names_the_account_that_signed_in_and_says_when_it_is_not_the_owner(gmail, backend, monkeypatch):
    settings, port, token, _, _ = backend
    settings.mode = "gmail"
    asked = []
    monkeypatch.setattr(gmailconnect, "SIGN_IN", lambda s: TOKEN)
    monkeypatch.setattr(gmailconnect, "WHOAMI", lambda s, creds: asked.append(creds) or "Other@Example.org")
    call(port, "POST", "/api/v1/gmail/client", token=token, body=CLIENT)
    call(port, "POST", "/api/v1/gmail/connect", token=token)
    body = wait_until_idle(port, token)
    assert asked == [TOKEN] and body["address"] == "other@example.org" and body["mismatch"] is True
    account = gmailconnect.account_file(settings)
    assert json.loads(account.read_text()) == {"address": "other@example.org"} and mode(account) == 0o600
    assert account.parent == settings.google_token_path.parent and account.name != settings.google_token_path.name

    monkeypatch.setattr(gmailconnect, "WHOAMI", lambda s, creds: "OWNER@example.com")  # the owner's own account
    call(port, "POST", "/api/v1/gmail/connect", token=token)
    body = wait_until_idle(port, token)
    assert body["address"] == "owner@example.com" and body["mismatch"] is False

    def unreachable(_settings, _creds):
        raise ConnectionError("no network")

    monkeypatch.setattr(gmailconnect, "WHOAMI", unreachable)  # not knowing never fails the sign-in
    call(port, "POST", "/api/v1/gmail/connect", token=token)
    body = wait_until_idle(port, token)
    assert body["error"] == "" and body["token_saved"] is True
    assert body["address"] == "owner@example.com" and body["mismatch"] is False and not account.exists()

    monkeypatch.setattr(gmailconnect, "WHOAMI", lambda s, creds: "other@example.org")
    call(port, "POST", "/api/v1/gmail/connect", token=token)
    assert wait_until_idle(port, token)["mismatch"] is True
    body = call(port, "POST", "/api/v1/gmail/disconnect", token=token)[1]
    assert body["address"] == "owner@example.com" and body["mismatch"] is False and not account.exists()


def test_the_real_whoami_asks_nothing_for_a_token_given_as_text_and_fails_soft(gmail, monkeypatch):
    from steward import backends

    assert gmailconnect.google_whoami(gmail, TOKEN) == ""

    def unreachable(*_args, **_kwargs):
        raise ConnectionError("no network")

    monkeypatch.setattr(backends, "google_service", unreachable)
    assert gmailconnect.google_whoami(gmail, object()) == ""

    class Service:
        def users(self):
            return self

        def getProfile(self, userId):  # noqa: N802, N803 (Google's own names)
            assert userId == "me"
            return self

        def execute(self):
            return {"emailAddress": "owner@example.com", "messagesTotal": 3}

    monkeypatch.setattr(backends, "google_service", lambda *a, **k: Service())
    assert gmailconnect.google_whoami(gmail, object()) == "owner@example.com"


# ---------- the dialog on the page

@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node to run the page's script")
def test_the_gmail_dialog_uploads_connects_polls_and_disconnects(gmail, backend, monkeypatch):
    """tests/ui/gmail_dialog.mjs drives the page's own app.js against this server."""
    settings, port, token, _, _ = backend
    root = Path(__file__).resolve().parents[1]

    def slow(_settings):
        time.sleep(2.5)  # long enough for the dialog to ask for the status more than once
        return TOKEN

    monkeypatch.setattr(gmailconnect, "SIGN_IN", slow)
    monkeypatch.setattr(gmailconnect, "WHOAMI", lambda _s, _c: "other@example.org")
    out = subprocess.run([shutil.which("node"), str(root / "tests/ui/gmail_dialog.mjs"), str(root / "src/steward/ui/app.js"),
                          f"http://127.0.0.1:{port}", json.dumps({"client": CLIENT, "signed_in_as": "other@example.org"})],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and "all passed" in out.stdout, out.stdout + out.stderr[-2000:]
    assert not settings.google_token_path.exists() and settings.google_credentials_path.exists()
