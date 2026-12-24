"""The monitor's eight screens: the files the server sends, and the API routes only they use."""

from __future__ import annotations

import re
from importlib import resources

from steward.agent import run_once

import test_backend
from test_backend import call

backend = test_backend.backend  # the same fixture, found by name

UI = resources.files("steward").joinpath("ui")
HTML = UI.joinpath("index.html").read_text(encoding="utf-8")
# The page's script is several plain files, loaded in this order by index.html; JS is all of them, in that order.
SCRIPTS = re.findall(r'<script src="/ui/([\w.-]+\.js)"></script>', HTML)
JS = "\n".join(UI.joinpath(name).read_text(encoding="utf-8") for name in SCRIPTS)
TOKENS = UI.joinpath("tokens.css").read_text(encoding="utf-8")  # the palette and type scale, linked first
CSS = UI.joinpath("app.css").read_text(encoding="utf-8")


def raw(port, path):
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
    resp = conn.getresponse()
    body = resp.read().decode()
    conn.close()
    return resp, body


# ---------- the files

def test_the_page_and_its_two_files_are_served_with_a_strict_policy(backend):
    _, port, _, _, _ = backend
    resp, page = raw(port, "/?k=page-key-for-the-tests")
    policy = resp.getheader("Content-Security-Policy")
    assert resp.status == 200 and "script-src 'self'" in policy and "style-src 'self'" in policy
    assert "unsafe-inline" not in policy and "frame-ancestors 'none'" in policy
    token = re.search(r'<meta name="steward-token" content="([^"]+)">', page).group(1)
    assert token != "__TOKEN__" and len(token) >= 24
    files = [("/ui/tokens.css", "text/css", TOKENS), ("/ui/app.css", "text/css", CSS)]
    files += [(f"/ui/{name}", "text/javascript", UI.joinpath(name).read_text(encoding="utf-8")) for name in SCRIPTS]
    for path, kind, text in files:
        resp, body = raw(port, path)
        assert resp.status == 200 and resp.getheader("Content-Type").startswith(kind) and body == text
    assert raw(port, "/ui/other.js")[0].status == 404
    assert raw(port, "/ui/../web.py")[0].status == 404


def test_the_page_has_no_inline_code_and_loads_nothing_from_elsewhere():
    assert SCRIPTS == ["helpers.js", "words.js", "screens.js", "week.js", "settings.js", "app.js"]
    assert re.findall(r"<script\b[^>]*>", HTML) == [f'<script src="/ui/{name}">' for name in SCRIPTS]
    assert all(len(UI.joinpath(name).read_text(encoding="utf-8").splitlines()) <= 1000 for name in SCRIPTS)
    assert re.findall(r'<link rel="stylesheet" href="([^"]+)">', HTML) == ["/ui/tokens.css", "/ui/app.css"]
    assert "<style" not in HTML and " style=" not in HTML
    assert not re.search(r"\son[a-z]+\s*=", HTML)  # no onclick= and the like
    assert not re.search(r"""(src|href)=["']?(https?:)?//""", HTML)
    for css in (CSS, TOKENS):
        assert "http://" not in css and "https://" not in css and "@import" not in css
    assert not re.search(r"""fetch\(\s*["'`]https?:""", JS)


def test_every_value_goes_on_the_page_as_text_never_as_html():
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert sink not in JS, sink
    assert ".textContent" in JS


def test_every_element_the_script_uses_is_on_the_page():
    ids = set(re.findall(r'\$\("([\w-]+)"\)', JS))
    ids |= {f"{base}{suffix}" for base in re.findall(r'\["\w+", "(q-[\w-]+)"\]', JS) for suffix in ("", "-n")}
    ids |= {f"screen-{t}" for t in re.search(r"const TABS = \[([^\]]+)\]", JS).group(1).replace('"', "").split(", ")}
    missing = sorted(i for i in ids if f'id="{i}"' not in HTML)
    assert ids and not missing, missing


def test_the_week_opens_first_and_a_drag_only_asks_for_a_move_or_a_cancel():
    assert re.search(r'const TABS = \["week"', JS) and 'tab: "week"' in JS
    assert '<section class="screen" id="screen-week">' in HTML or 'id="screen-week"' in HTML
    week = JS[JS.index("function startDrag"):JS.index("async function renderWeek")]
    posts = re.findall(r'api\("POST", ("[^"]+")', week)
    assert sorted(set(posts)) == ['"/api/v1/calendar/"']  # .../{id}/move and .../{id}/cancel, nothing else
    assert '"/move"' in week and '"/cancel"' in week
    paths = {r.path for r in test_backend.ROUTES}
    assert {"/api/v1/calendar/{event_id}/move", "/api/v1/calendar/{event_id}/cancel", "/api/v1/requests",
            "/api/v1/story"} <= paths


def test_the_template_is_credited():
    assert "Loki Mode" in HTML and "Loki Mode" in CSS
    from pathlib import Path

    notices = (Path(__file__).resolve().parents[1] / "THIRD_PARTY_NOTICES.md").read_text()
    assert "Loki Mode" in notices and "MIT License" in notices and "Permission is hereby granted" in notices


# ---------- the routes behind the screens

def test_the_mail_screen_lists_each_email_with_what_steward_did(backend):
    settings, port, token, _, _ = backend
    run_once(settings, echo=None)
    status, body = call(port, "GET", "/api/v1/emails", token=token)
    assert status == 200
    rows = {e["email_id"]: e for e in body["emails"]}
    assert set(rows) == {"01-meeting-free.eml", "02-meeting-busy.eml", "03-newsletter.eml", "04-phish.eml",
                         "05-action.eml"}
    assert rows["01-meeting-free.eml"]["outcome"] == "meeting booked"
    assert rows["04-phish.eml"]["outcome"] == "held" and rows["04-phish.eml"]["hard"]
    assert rows["05-action.eml"]["outcome"] == "left for you"
    assert all(e["note"] and e["run_id"] for e in rows.values())
    assert body["counts"]["emails"] == 5 and body["counts"]["held"] == 1 and body["counts"]["meetings_booked"] == 1
    _, only = call(port, "GET", "/api/v1/emails?lane=suspicious", token=token)
    assert [e["email_id"] for e in only["emails"]] == ["04-phish.eml"]
    _, found = call(port, "GET", "/api/v1/emails?q=PRIYA", token=token)
    assert [e["email_id"] for e in found["emails"]] == ["01-meeting-free.eml"]
    assert call(port, "GET", "/api/v1/emails?since=2999-01-01", token=token)[1]["emails"] == []
    assert call(port, "GET", "/api/v1/emails?lane=<b>", token=token)[0] == 400
    assert call(port, "GET", "/api/v1/emails?limit=0", token=token)[0] == 400


def test_one_email_shows_the_message_and_every_step_taken_on_it(backend):
    settings, port, token, _, _ = backend
    run_once(settings, echo=None)
    status, body = call(port, "GET", "/api/v1/emails/01-meeting-free.eml", token=token)
    assert status == 200 and body["message"]["from_addr"] == "priya@example.com" and body["message"]["body_text"]
    types = [e["type"] for e in body["events"]]
    assert types[0] == "email_seen" and {"signals", "llm_call", "decision"} <= set(types)
    tools = {e["tool"] for e in body["events"] if e["type"] == "tool_result"}
    assert {"create_event", "send_reply"} <= tools
    assert "04-phish.eml" not in str([e for e in body["events"] if e["type"] != "email_seen"])
    assert call(port, "GET", "/api/v1/emails/nothing-here.eml", token=token)[0] == 404
    assert call(port, "GET", "/api/v1/emails/%3Cscript%3E", token=token)[0] == 400
    assert call(port, "GET", "/api/v1/emails/01-meeting-free.eml")[0] == 401


def test_the_meetings_screen_shows_bookings_and_holds(backend):
    settings, port, token, _, _ = backend
    run_once(settings, echo=None)
    status, body = call(port, "GET", "/api/v1/calendar", token=token)
    assert status == 200 and body["timezone"]
    kinds = [(c["kind"], c["with"]) for c in body["calendar"]]
    assert ("meeting", "priya@example.com") in kinds and kinds.count(("hold", "marco@example.com")) == 3
    assert [c["start"] for c in body["calendar"]] == sorted(c["start"] for c in body["calendar"])
    _, one_day = call(port, "GET", "/api/v1/calendar?from=2026-12-03&to=2026-12-03", token=token)
    assert [c["kind"] for c in one_day["calendar"]] == ["hold"]
    assert call(port, "GET", "/api/v1/calendar?from=tomorrow", token=token)[0] == 400


def test_the_safety_screen_shows_the_switch_breakers_and_what_was_held(backend):
    settings, port, token, _, _ = backend
    run_once(settings, echo=None)
    _, body = call(port, "GET", "/api/v1/safety", token=token)
    assert body["kill_switch"] == {"engaged": False} and body["kill_reports"] == []
    assert len(body["breakers"]) == 9 and not any(b["tripped"] for b in body["breakers"])
    assert [e["email_id"] for e in body["held"]] == ["04-phish.eml"]
    call(port, "POST", "/api/v1/stop", token=token, body={"reason": "test"})
    _, stopped = call(port, "GET", "/api/v1/safety", token=token)
    assert stopped["kill_switch"]["engaged"] is True and "test" in stopped["kill_switch"]["source"]


def test_after_a_stop_under_run_web_the_page_stays_up_until_ctrl_c(tmp_path):
    import os
    import shutil
    import signal
    import subprocess
    import sys
    import urllib.request
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / "examples", tmp_path / "examples")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "STOP").write_text("stop")  # the kill switch is on before the run starts
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(root / "src"), "STATE_DIR": "state",
           "TRACE_DIR": "traces", "STOP_FILE": "state/STOP"}
    proc = subprocess.Popen([sys.executable, "-m", "steward", "--env", str(tmp_path / "none.env"), "run", "--once",
                             "--mock", "--mock-llm", "--quiet", "--web", "--port", "0"],
                            cwd=tmp_path, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        url, seen = None, []
        for line in proc.stderr:
            seen.append(line)
            if "stays up at" in line:
                url = line.split("stays up at ")[1].split(" ")[0]
                break
        assert url and url.startswith("http://127.0.0.1:"), seen
        with urllib.request.urlopen(url, timeout=10) as page:
            assert page.status == 200 and b"steward-token" in page.read()
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


# ---------- English only

def test_the_monitor_draws_every_screen_in_english_with_no_null_on_the_page(backend):
    """Every screen of "/" drawn by its own app.js (tests/ui/monitor_page.mjs): no "null" or
    "undefined", every empty state explained, and no Chinese anywhere on the page."""
    import shutil
    import subprocess
    import time
    from pathlib import Path

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("needs Node to run the page's script")
    settings, port, token, _, _ = backend
    root = Path(__file__).resolve().parents[1]

    def page(mode):
        return subprocess.run([node, str(root / "tests/ui/monitor_page.mjs"), str(root / "src/steward/ui/app.js"),
                               f"http://127.0.0.1:{port}", mode], capture_output=True, text=True, timeout=120)

    out = page("empty")
    assert out.returncode == 0 and "all passed (empty)" in out.stdout, out.stdout + out.stderr
    run_once(settings, echo=None)
    # The API reads a new run into its database at most once a second: poll /status until the finished run shows.
    deadline = time.monotonic() + 15
    while True:
        totals = call(port, "GET", "/api/v1/status", token)[1]["totals"]
        if totals["runs"] >= 1 and "running" not in totals["runs_by_status"]:
            break
        assert time.monotonic() < deadline, totals
        time.sleep(0.1)
    out = page("full")
    assert out.returncode == 0 and "all passed (full)" in out.stdout, out.stdout + out.stderr


def test_the_pages_are_english_only_with_no_language_switch_and_an_icon():
    assert 'id="lang"' not in HTML and "data-i18n=" in HTML and 'rel="icon"' in HTML
    assert "steward-lang" not in JS and "navigator.language" not in JS
    cjk = re.compile("[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")
    for f in UI.iterdir():
        if f.name.endswith((".html", ".js", ".css")):
            assert not cjk.search(f.read_text(encoding="utf-8")), f.name


def test_the_sandbox_week_draws_with_nothing_broken(tmp_path, monkeypatch):
    """The finished sandbox week (what `python -m steward demo` shows) drawn on "/": no null, no error."""
    import shutil
    import subprocess
    from pathlib import Path

    import pytest

    from steward.lab import simulate
    from steward.store import Store
    from steward.web import serve

    node = shutil.which("node")
    if node is None:
        pytest.skip("needs Node to run the page's script")
    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    base = tmp_path / "sim-week"
    simulate.run_week(base)
    s = simulate.demo_settings(base)
    server, _ = serve(s, port=0, background=True, store=Store.for_settings(s))
    try:
        root = Path(__file__).resolve().parents[1]
        out = subprocess.run([node, str(root / "tests/ui/monitor_page.mjs"), str(root / "src/steward/ui/app.js"),
                              f"http://127.0.0.1:{server.server_address[1]}", "demo"], capture_output=True, text=True,
                             timeout=120)
        assert out.returncode == 0 and "all passed (demo)" in out.stdout, out.stdout + out.stderr
    finally:
        server.shutdown()
        server.server_close()
