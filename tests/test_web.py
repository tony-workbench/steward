"""The live monitor page: it shows the run, and its Stop button engages the kill switch."""

from __future__ import annotations

import http.client
import json
import re

import pytest

from steward.agent import run_once
from steward.safety import is_stopped
from steward.web import serve


@pytest.fixture
def page(settings):
    server, url = serve(settings, port=0, background=True)
    port = server.server_address[1]
    yield settings, port
    server.shutdown()
    server.server_close()


def request(port, method, path, headers=None, host=None, key=True):
    if key and path in ("/", "/inbox"):
        path += "?k=page-key-for-the-tests"  # the page key (conftest.py)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest(method, path, skip_host=True)
    conn.putheader("Host", host or f"127.0.0.1:{port}")
    for key, value in (headers or {}).items():
        conn.putheader(key, value)
    conn.putheader("Content-Length", "0")
    conn.endheaders()
    resp = conn.getresponse()
    body = resp.read().decode()
    conn.close()
    return resp.status, body, resp


def page_token(port):
    """The header the monitor page sends when it polls /api/state."""
    return {"X-Steward-Token": token_of(port)}


def token_of(port):
    _, html, _ = request(port, "GET", "/")
    return re.search(r'<meta name="steward-token" content="([^"]+)">', html).group(1)


def test_page_shows_the_run_as_it_happened(page):
    settings, port = page
    run_once(settings, echo=None)
    status, html, resp = request(port, "GET", "/")
    assert status == 200 and "STOP" in html and "frame-ancestors 'none'" in resp.getheader("Content-Security-Policy")
    status, body, _ = request(port, "GET", "/api/state", headers=page_token(port))
    state = json.loads(body)
    assert status == 200 and state["running"] is False and state["stopped"] is False
    types = [e["type"] for e in state["events"]]
    assert types[0] == "run_start" and types[-1] == "run_end" and "llm_call" in types
    assert state["totals"]["emails"] == 5 and state["totals"]["tool_calls"] > 5
    # incremental: only events after the given sequence number of the same run
    later = json.loads(request(port, "GET", f"/api/state?after={state['events'][-2]['seq']}&run={state['run_id']}", headers=page_token(port))[1])
    assert [e["type"] for e in later["events"]] == ["run_end"]


def test_stop_button_engages_the_kill_switch_and_resume_releases_it(page):
    settings, port = page
    status, body, _ = request(port, "POST", "/api/stop", {"X-Steward-Token": token_of(port)})
    assert status == 200 and json.loads(body)["stopped"] is True
    assert settings.stop_file.exists()
    summary = run_once(settings, echo=None)
    assert summary["status"] == "killed" and summary["emails"] == 0
    assert json.loads(request(port, "GET", "/api/state", headers=page_token(port))[1])["stopped"] is True
    request(port, "POST", "/api/resume", {"X-Steward-Token": token_of(port)})
    assert not settings.stop_file.exists() and not is_stopped(settings.stop_file)


def test_buttons_need_the_page_token(page):
    settings, port = page
    status, _, _ = request(port, "POST", "/api/stop")
    assert status == 403 and not settings.stop_file.exists()
    status, _, _ = request(port, "POST", "/api/stop", {"X-Steward-Token": "guess"})
    assert status == 403 and not settings.stop_file.exists()


def test_other_hosts_are_refused(page):
    # DNS rebinding: a page on evil.example resolving to 127.0.0.1 sends its own Host header.
    settings, port = page
    assert request(port, "GET", "/api/state", host=f"evil.example:{port}")[0] == 403
    assert request(port, "POST", "/api/stop", {"X-Steward-Token": "x"}, host="evil.example")[0] == 403
    assert not settings.stop_file.exists()


def test_listens_on_loopback_only(page):
    settings, port = page
    server, _ = serve(settings, port=0, background=True)
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.shutdown()
        server.server_close()


def test_page_shows_the_kill_report_breakers_and_undo(page):
    settings, port = page
    settings.undo_seconds = 30
    run_once(settings, echo=None, with_digest=True, wait_outbox=False)
    state = json.loads(request(port, "GET", "/api/state", headers=page_token(port))[1])
    assert {b["name"] for b in state["breakers"]} >= {"cost_budget", "send_rate", "outgoing_leak", "egress"}
    assert not any(b["tripped"] for b in state["breakers"])
    assert (settings.state_dir / "heartbeat").exists()  # each poll is the page's heartbeat
    request(port, "POST", "/api/stop", {"X-Steward-Token": token_of(port)})
    run_once(settings, echo=None)
    state = json.loads(request(port, "GET", "/api/state", headers=page_token(port))[1])
    assert state["stop"]["source"] == "stop button"
    assert state["kill_report"]["cancelled"] == 3 and state["kill_report"]["latency_ms"] is not None


def test_the_tab_icon_is_served_so_the_browser_logs_no_404(page):
    _, port = page
    for path in ("/favicon.ico", "/favicon.svg"):
        status, body, resp = request(port, "GET", path)
        assert status == 200 and resp.getheader("Content-Type") == "image/svg+xml" and body.startswith("<svg")
    for path in ("/", "/inbox"):
        assert '<link rel="icon" href="/favicon.ico" type="image/svg+xml">' in request(port, "GET", path)[1]
    assert request(port, "GET", "/favicon.png")[0] == 404  # nothing else is served by that name


def test_a_port_in_use_gives_a_plain_message_not_a_traceback(settings):
    server, url = serve(settings, port=0, background=True)
    try:
        port = server.server_address[1]
        with pytest.raises(SystemExit) as stopped:
            serve(settings, port=port, background=True)
        assert f"Port {port}" in str(stopped.value) and "--port" in str(stopped.value)
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("method, path", [("GET", "/"), ("GET", "/api/v1/status"), ("POST", "/api/stop"), ("DELETE", "/api/v1/status")])
def test_a_request_under_another_host_name_is_refused(page, method, path):  # a web page whose name resolves to 127.0.0.1
    settings, port = page
    status, body, _ = request(port, method, path, headers=page_token(port), host=f"evil.example:{port}")
    assert status == 403 and "wrong host" in body
    assert not settings.stop_file.exists()


def test_every_answer_carries_the_security_headers(page):
    _, port = page
    for path in ("/", "/inbox", "/ui/app.js", "/nowhere"):
        headers = request(port, "GET", path)[2].headers
        assert headers["X-Content-Type-Options"] == "nosniff" and headers["X-Frame-Options"] == "DENY", path
        assert headers["Referrer-Policy"] == "no-referrer" and "default-src 'none'" in headers["Content-Security-Policy"], path


def test_the_page_opens_only_with_its_key_and_a_browser_keeps_it(page):
    _, port = page
    for path in ("/", "/inbox"):
        status, body, _ = request(port, "GET", path, key=False)
        assert status == 403 and "steward-token" not in body and "prints in your terminal" in body
        assert request(port, "GET", path + "?k=a-guess", key=False)[0] == 403
        status, body, resp = request(port, "GET", path)
        cookie = resp.getheader("Set-Cookie")
        assert status == 200 and "steward-token" in body and "HttpOnly" in cookie and "SameSite=Strict" in cookie
        kept = request(port, "GET", path, headers={"Cookie": cookie.split(";")[0]}, key=False)
        assert kept[0] == 200 and "steward-token" in kept[1] and kept[2].getheader("Set-Cookie") is None


def test_the_page_key_is_a_file_only_this_account_can_read(settings, monkeypatch):
    from steward.web import page_key

    monkeypatch.delenv("STEWARD_PAGE_KEY")
    key = page_key(settings)
    path = settings.state_dir / "page_key"
    assert len(key) >= 16 and page_key(settings) == key and path.stat().st_mode & 0o777 == 0o600
