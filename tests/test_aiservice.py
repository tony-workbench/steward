"""Settings › AI service: the same fields and behaviour as the form it is modelled on. The key is encrypted
at rest, shown only masked and sent only to the service and address it was saved for; a saved service wins
over the environment. Every request here goes to a stand-in server on 127.0.0.1 or to no server at all."""
from __future__ import annotations

import json
import os
import socket
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from steward import aiservice, egress, providers
from steward.agent import run_once
from steward.aiservice import MASK, AIService, mask
from steward.config import load_settings
from steward.llm import (SYSTEM_PROMPT, AnthropicClassifier, ClassifierError, GeminiClassifier, MockClassifier,
                         make_classifier, render_email)
from steward.models import Category, Classification
from steward.providers import OpenAICompatibleClassifier, OpenAITransport, address_problem
from steward.secret_box import PREFIX, SecretBox, SecretKeyError
from steward.signals import Signals
from steward.trace import read_trace
from helpers import mail
from test_backend import backend, call  # noqa: F401 (fixture)

KEY = "sk-" + "made-up-" * 3 + "Zq9x"  # built at run time: not a real key
GEMINI = "AIza" + "x" * 31 + "wxyz"  # shaped like a key; never a real one
ANTHROPIC = "sk-ant-" + "y" * 40
LOCAL = "http://127.0.0.1:8089/v1"
REMOTE = "https://api.openai.example/v1"
OK = '{"ok": true}'
GOOD = Classification(category=Category.FYI, summary="nothing to do")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "STEWARD_LLM", "STEWARD_MODEL", "ANTHROPIC_BASE_URL",
                 "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    yield
    egress.disable()
    egress._state["extra"] = set()


def chat(text, finish="stop", **usage) -> dict:
    return {"id": "c1", "model": "local-model", "choices": [{"message": {"content": text}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 50, **usage}}


def send(h, data, code=200, headers=()):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(raw)))
    for name, value in headers:
        h.send_header(name, value)
    h.end_headers()
    h.wfile.write(raw)


@pytest.fixture
def server():
    """start(handler) -> (base address, the requests it got). A real HTTP server on 127.0.0.1."""
    running = []

    def start(handler, path="/v1"):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append({"method": self.command, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                             "body": json.loads(body) if body else None})
                try:
                    handler(self)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_POST = do_GET

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        running.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}{path}", seen

    yield start
    for httpd in running:
        httpd.shutdown()
        httpd.server_close()


def compatible(answer=OK, models=("b-model", "a-model")):
    """A well-behaved OpenAI-compatible server."""
    def handler(h):
        if h.path.endswith("/models"):
            send(h, {"data": [{"id": m} for m in models]})
        else:
            send(h, chat(answer))
    return handler


class FakeTransport:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def post(self, body):
        self.calls.append(body)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


# ---------- the settings: encrypted at rest, masked, kept, cleared

def test_the_key_is_stored_encrypted_and_shown_masked(settings):
    ai = AIService(settings.state_dir)
    assert ai.public_settings(settings)["provider"] == "mock" and not ai.saved()
    ai.update_settings({"provider": "anthropic", "base_url": "https://api.anthropic.com", "model": "claude-sonnet-5-5",
                        "api_key": ANTHROPIC})
    stored = json.loads(ai.path.read_text())
    assert stored["api_key"].startswith(PREFIX) and ANTHROPIC not in ai.path.read_text()
    assert stat.S_IMODE(os.stat(ai.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(settings.state_dir / "secret.key").st_mode) == 0o600
    assert sorted(p.name for p in settings.state_dir.iterdir() if p.name.startswith(("ai.", "secret"))) == ["ai.json", "ai.lock", "secret.key"]
    assert ai.settings()["api_key"] == ANTHROPIC
    public = ai.public_settings(settings)
    assert public["api_key"] == MASK + ANTHROPIC[-4:] and ANTHROPIC not in json.dumps(public)
    assert public["saved"] and public["key_set"] and public["name"] == "Anthropic" and public["problem"] == ""


def test_a_short_key_is_shown_as_dots_only():
    assert mask("") == "" and mask("abcd") == MASK and mask("k" * 11) == MASK and mask("k" * 8 + "9876") == MASK + "9876"


def test_a_masked_key_sent_back_keeps_the_saved_one_and_an_empty_one_clears_it(settings):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini", "api_key": f"  {GEMINI}\n"})
    assert ai.settings()["model"] == "gemini-4-hydrogen"  # an empty model is the service's default
    ai.update_settings({"model": "gemini-3.8-flash", "api_key": ai.public_settings(settings)["api_key"]})
    assert ai.settings()["api_key"] == GEMINI and ai.settings()["model"] == "gemini-3.8-flash"
    ai.update_settings({"api_key": ""})
    assert ai.settings()["api_key"] == "" and ai.public_settings(settings)["key_set"] is False
    ai.update_settings({"provider": "openai", "base_url": LOCAL, "model": "m", "api_key": "tiny"})  # a short local key
    assert ai.public_settings(settings)["api_key"] == MASK
    ai.update_settings({"model": "m2", "api_key": MASK})
    assert ai.settings()["api_key"] == "tiny"


def test_a_new_key_typed_after_the_mask_is_refused_not_dropped(settings):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    with pytest.raises(ValueError, match="Clear the field"):
        ai.update_settings({"api_key": ai.public_settings(settings)["api_key"] + "AQ." + "z" * 40})
    assert ai.settings()["api_key"] == GEMINI


def test_a_saved_key_is_never_carried_to_another_service_or_address(settings):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    before = ai.path.read_text()
    masked = ai.public_settings(settings)["api_key"]
    for changes in ({"provider": "openai", "base_url": LOCAL, "model": "m", "api_key": masked},  # the mask left in the field
                    {"provider": "openai", "base_url": LOCAL, "model": "m"},  # or the key not mentioned at all
                    {"provider": "anthropic", "base_url": "", "model": "claude-haiku-5-5", "api_key": masked}):
        with pytest.raises(ValueError, match="Paste the key for this service again"):
            ai.update_settings(changes)
        assert ai.path.read_text() == before  # nothing was saved

    ai.update_settings({"provider": "openai", "base_url": LOCAL, "model": "m", "api_key": KEY})
    masked = ai.public_settings(settings)["api_key"]
    for address in ("http://127.0.0.1:9999/v1", "http://localhost:8089/v1", "https://api.openai.example/v1"):
        with pytest.raises(ValueError, match="Paste the key for this service again"):
            ai.update_settings({"base_url": address, "api_key": masked})
    ai.update_settings({"base_url": "http://127.0.0.1:8089/other/v1", "api_key": masked})  # the same host and port: kept
    assert ai.state()["key"] == KEY

    ai.update_settings({"provider": "mock", "api_key": masked})  # AI features off keeps the key, unused
    assert ai.settings()["api_key"] == KEY and ai.state()["key"] == ""
    with pytest.raises(ValueError, match="Paste the key for this service again"):
        ai.update_settings({"provider": "gemini", "api_key": masked})  # and off is not a way round
    ai.update_settings({"provider": "openai", "api_key": masked})  # back to the service it was saved for
    assert ai.state()["key"] == KEY

    stored = json.loads(ai.path.read_text())  # a file edited by hand to point the key elsewhere: the key is not used
    ai.path.write_text(json.dumps({**stored, "base_url": "https://api.openai.example/v1"}))
    assert ai.state()["key"] == "" and ai.settings()["api_key"] == KEY


def test_a_settings_file_copied_without_its_secret_key_carries_no_key(settings, tmp_path):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "ai.json").write_text(ai.path.read_text())
    assert AIService(other).settings()["api_key"] == "" and not (other / "secret.key").exists()


def test_the_key_file_and_the_lock_file_are_kept_private(settings):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    key_file, lock = settings.state_dir / "secret.key", settings.state_dir / "ai.lock"
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    key_file.chmod(0o644)  # copied about, or made by another tool
    lock.chmod(0o644)
    assert ai.settings()["api_key"] == GEMINI and stat.S_IMODE(key_file.stat().st_mode) == 0o600  # tightened when opened
    ai.update_settings({"model": "gemini-3.8-flash"})
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600 and stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_refusals_change_nothing(settings):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": LOCAL, "model": "local-model"})
    before = ai.path.read_text()
    for changes, why in [
        ({"provider": "skynet"}, "Choose a service"),
        ({"base_url": "ftp://127.0.0.1/v1"}, "must start with http"),
        ({"base_url": "file:///etc/hosts"}, "must start with http"),
        ({"base_url": ""}, "Enter the service's address"),
        ({"base_url": "http://someone:" + "pw" * 4 + "@127.0.0.1:8089/v1"}, "must not hold a name or password"),
        ({"base_url": LOCAL + "?key=1"}, r"must not have a \? or # part"),
        ({"base_url": LOCAL + "#x"}, r"must not have a \? or # part"),
        ({"base_url": "http://api.openai.example/v1"}, "Use https://"),
        ({"base_url": "http://169.254.169.254/latest"}, "not allowed"),
        ({"model": "two words"}, "not a model name"),
        ({"api_key": "line one\r\nX-Other: 1"}, "not an API key"),
        ({"provider": "gemini", "api_key": ANTHROPIC}, "belongs to another service"),
        ({"provider": "anthropic", "base_url": "", "api_key": GEMINI}, "belongs to another service"),
        ({"provider": "anthropic", "base_url": "https://evil.example/anthropic", "api_key": ANTHROPIC}, "at anthropic.com"),
        ({"provider": "anthropic", "base_url": "https://evil.example\\.anthropic.com", "api_key": ANTHROPIC}, "only letters, digits"),
        ({"provider": "gemini", "base_url": "https://2852039166/v1", "api_key": GEMINI}, "usual form"),  # also where it is not used
        ({"model": 7}, "not a short text"),
        ({"system_prefix": "x" * 201}, "not a short text"),
    ]:
        with pytest.raises(ValueError, match=why):
            ai.update_settings(changes)
        assert ai.path.read_text() == before
    ai.update_settings({"nonsense": "x"})  # a field the form does not have is ignored
    assert "nonsense" not in ai.path.read_text()


def test_which_addresses_steward_will_call():
    for good in (LOCAL, "http://localhost:11434/v1", "http://10.0.0.5:8000/v1", "http://192.168.1.20/v1", "http://[::1]:8089/v1",
                 "https://api.openai.example/v1"):
        assert address_problem(good) == "", good
    for bad in ("", "127.0.0.1:8089/v1", "http://api.openai.example/v1", "http://mac-mini.local:8089/v1",
                "https://169.254.169.254/", "http://[fe80::1]/v1", "https://api.openai.example/v1?x=1",
                "https://api.openai.example/v1#x", "https://a b.example/v1", "http://0.0.0.0:8089/v1",
                # a host name holds letters, digits, dots and hyphens only (an international name as punycode)
                "https://evil.example\\.anthropic.com/", "https://evil.example%2f.anthropic.com/", "https://evil.example%00.anthropic.com/",
                "https://a;b.anthropic.com/", "https://a,b.anthropic.com/", "https://a&b.anthropic.com/", "https://a'b.anthropic.com/",
                "https://b\u00fccher.example/v1", "https://a..example/v1", "https://-a.example/v1",
                # 169.254.169.254 and 127.0.0.1 written as other numbers
                "https://2852039166/v1", "https://0xa9fea9fe/v1", "http://127.1/v1", "http://0177.0.0.1/v1", "http://0x7f.0.0.1/v1"):
        assert address_problem(bad), bad
        assert not providers.is_anthropic(bad) and providers.anthropic_base(bad) == "https://api.anthropic.com", bad
    assert address_problem("https://xn--bcher-kva.example/v1") == ""
    assert providers.on_this_network(LOCAL) and not providers.on_this_network("http://169.254.1.1/v1")
    assert not providers.on_this_network(REMOTE)


# ---------- which service a run uses

def test_with_nothing_saved_the_environment_decides_as_before(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI)
    live = load_settings(tmp_path / "no.env")
    live.state_dir = settings.state_dir
    aiservice.load(live)
    assert (live.llm, live.model, live.service_saved, live.model_key_set()) == ("gemini", "gemini-4-hydrogen", False, True)
    assert isinstance(make_classifier(live), GeminiClassifier) and live.service_problem == ""
    public = AIService(live.state_dir).public_settings(live)  # the page shows what the environment chose, no key
    assert (public["provider"], public["model"], public["api_key"], public["saved"]) == ("gemini", "gemini-4-hydrogen", "", False)
    assert public["env_key"] and public["key_set"] and GEMINI[-4:] not in json.dumps(public)
    assert not (live.state_dir / "ai.json").exists()


def test_openai_is_set_on_the_page_not_in_the_environment(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STEWARD_LLM", "openai")
    live = load_settings(tmp_path / "no.env")
    assert live.llm == "mock" and "Settings › AI service" in capsys.readouterr().err


def test_a_saved_service_wins_over_the_environment(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI)
    monkeypatch.setenv("STEWARD_LLM", "gemini")
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": LOCAL, "model": "local-model", "system_prefix": "/no_think"})
    live = load_settings(tmp_path / "no.env")
    live.state_dir = settings.state_dir
    aiservice.load(live)
    assert (live.llm, live.model, live.uses_model, live.model_key_set()) == ("openai", "local-model", True, True)
    made = make_classifier(live)
    assert isinstance(made, OpenAICompatibleClassifier) and made.transport.base_url == LOCAL and made.transport.api_key == ""
    assert made.system == "/no_think\n" + SYSTEM_PROMPT and made.price == (0.0, 0.0)  # a local model costs nothing

    ai.update_settings({"provider": "mock"})  # AI features off: the built-in rules, whatever the environment says
    ai.apply(live)
    assert live.llm == "mock" and isinstance(make_classifier(live), MockClassifier) and live.service_problem == ""


def test_a_saved_gemini_or_anthropic_service_uses_its_own_key_or_the_environments(settings, monkeypatch):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini", "model": "gemini-3.8-flash", "api_key": GEMINI})
    ai.apply(settings)
    made = make_classifier(settings)
    assert isinstance(made, GeminiClassifier) and made.transport.api_key == GEMINI and made.model == "gemini-3.8-flash"

    ai.update_settings({"api_key": ""})  # no key anywhere: the rules read the mail, and the page says why
    ai.apply(settings)
    assert settings.llm == "mock" and ai.public_settings(settings)["key_set"] is False
    assert "has no API key" in settings.service_problem and ai.public_settings(settings)["problem"] == settings.service_problem
    assert isinstance(make_classifier(settings), MockClassifier)

    env_key = "AIza" + "e" * 35
    monkeypatch.setenv("GEMINI_API_KEY", env_key)  # an existing .env key keeps working, with no migration step
    ai.apply(settings)
    assert settings.llm == "gemini" and make_classifier(settings).transport.api_key == env_key
    assert ai.public_settings(settings)["env_key"] is True and settings.service_problem == ""

    ai.update_settings({"provider": "anthropic", "base_url": "https://api.anthropic.com", "model": "claude-haiku-5-5",
                        "api_key": ANTHROPIC})
    ai.apply(settings)
    made = make_classifier(settings)
    assert isinstance(made, AnthropicClassifier) and made.client.api_key == ANTHROPIC
    assert str(made.client.base_url).rstrip("/") == "https://api.anthropic.com"
    assert made.client._client.follow_redirects is False  # the key header never follows a redirect


def test_an_anthropic_address_is_judged_by_its_host_and_the_environments_key_goes_only_to_anthropics_own(settings, monkeypatch):
    official = "https://api.anthropic.com"
    for other in ("", "https://evil.example/anthropic", "https://anthropic.com.evil.example/", "https://anthropic.evil.example/",
                  "http://127.0.0.1:9/anthropic", "https://notanthropic.com/", "http://eu.anthropic.com/"):
        assert providers.anthropic_base(other) == official, other
        assert not providers.is_anthropic(other) or other.startswith("http://")
    assert providers.anthropic_base("https://eu.anthropic.com/") == "https://eu.anthropic.com"

    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC)
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "anthropic", "base_url": "https://eu.anthropic.com", "model": "claude-haiku-5-5"})
    state = ai.state()  # another address needs a key of its own, saved on the page
    assert state["key"] == "" and not state["usable"] and "has no API key" in state["problem"]
    ai.apply(settings)
    assert settings.llm == "mock" and "eu.anthropic.com" not in settings.egress_extra_hosts and not egress.allowed("eu.anthropic.com")

    ai.update_settings({"base_url": ""})  # Anthropic's own address: the environment's key is used
    ai.apply(settings)
    made = make_classifier(settings)
    assert made.client.api_key == ANTHROPIC and str(made.client.base_url).rstrip("/") == official

    own = "sk-ant-" + "o" * 40
    ai.update_settings({"base_url": "https://eu.anthropic.com", "api_key": own})
    ai.apply(settings)
    made = make_classifier(settings)
    assert made.client.api_key == own and str(made.client.base_url).rstrip("/") == "https://eu.anthropic.com"


def test_the_saved_address_is_the_one_host_added_to_the_egress_allowlist_and_it_is_taken_off_again(settings):
    settings.egress_extra_hosts = ["kept.example"]
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": REMOTE, "model": "m"})
    ai.apply(settings)
    assert settings.egress_extra_hosts == ["kept.example", "api.openai.example"] and egress.allowed("api.openai.example")
    ai.update_settings({"base_url": "https://other.example/v1"})
    ai.apply(settings)
    assert settings.egress_extra_hosts == ["kept.example", "other.example"] and egress.allowed("other.example")
    egress.install(settings.egress_extra_hosts)  # what the next run does first
    assert egress.allowed("other.example") and not egress.allowed("api.openai.example")  # from then on, in this process too
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})  # Gemini has one fixed address: nothing is added
    ai.apply(settings)
    assert settings.egress_extra_hosts == ["kept.example"]
    egress.install(settings.egress_extra_hosts)
    assert not egress.allowed("other.example") and egress.allowed("kept.example")


def test_saving_another_address_or_turning_ai_off_mid_run_does_not_stop_the_run(settings, monkeypatch):
    stopped, looked_up = [], []
    monkeypatch.setattr(egress, "_orig_getaddrinfo", lambda host, *a, **k: looked_up.append(host) or [])
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": REMOTE, "model": "m"})
    ai.apply(settings)
    egress.install(settings.egress_extra_hosts, on_block=stopped.append)  # a run starts, talking to api.openai.example
    for changes in ({"base_url": "https://other.example/v1"}, {"provider": "mock"}):
        ai.update_settings(changes)  # the owner saves on the page while that run is still reading mail
        ai.apply(settings)
        socket.getaddrinfo("api.openai.example", 443)  # the run's next email still reaches the address it started with
    assert stopped == [] and looked_up == ["api.openai.example"] * 2
    assert "api.openai.example" not in settings.egress_extra_hosts
    egress.install(settings.egress_extra_hosts, on_block=stopped.append)  # the next run: the old host is no longer allowed
    with pytest.raises(egress.EgressBlocked):
        socket.getaddrinfo("api.openai.example", 443)
    assert stopped == ["api.openai.example"]


def test_mock_llm_means_the_rules_even_with_a_service_saved(settings, server):
    base, seen = server(compatible(GOOD.model_dump_json()))
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": base, "model": "local-model"})
    ai.apply(settings)
    settings.llm, settings.service_saved = "mock", False  # what --mock-llm does after the saved service is loaded
    summary = run_once(settings, echo=None)
    start = next(e for e in read_trace(Path(summary["trace"])) if e["type"] == "run_start")
    assert start["config"]["llm"] == "mock" and seen == [] and summary["emails"] > 0


def test_each_run_reads_the_saved_service_again_so_a_lost_file_or_key_means_the_rules_not_a_failed_run(settings):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    ai.apply(settings)  # as `serve` does once at start-up
    assert settings.llm == "gemini"
    (settings.state_dir / "secret.key").write_bytes(b"")  # then the key file is damaged while the server runs
    summary = run_once(settings, echo=None)
    start = next(e for e in read_trace(Path(summary["trace"])) if e["type"] == "run_start")
    assert summary["status"] == "ok" and summary["emails"] > 0 and start["config"]["llm"] == "mock"
    assert "the saved key cannot be read; paste it again" in start["config"]["service"]["problem"]

    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    ai.apply(settings)
    assert settings.llm == "gemini"
    ai.path.unlink()  # or the saved service is deleted
    summary = run_once(settings, echo=None)
    start = next(e for e in read_trace(Path(summary["trace"])) if e["type"] == "run_start")
    assert summary["status"] == "ok" and start["config"]["llm"] == "mock" and not settings.service_saved
    assert "is gone" in start["config"]["service"]["problem"]


# ---------- a saved service that cannot be used says so

def test_a_saved_service_that_cannot_be_used_is_said_on_stderr_and_the_rules_read_the_mail(settings, capsys):
    from steward.__main__ import saved_service

    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini"})
    saved_service(settings)
    said = capsys.readouterr().err
    assert "The AI service saved on the page (Gemini) has no API key" in said and "built-in rules" in said
    assert settings.llm == "mock" and settings.service_saved
    summary = run_once(settings, echo=None)
    start = next(e for e in read_trace(Path(summary["trace"])) if e["type"] == "run_start")
    assert start["config"]["llm"] == "mock" and "has no API key" in start["config"]["service"]["problem"]


def test_a_saved_file_that_cannot_be_read_does_not_count_and_the_environment_decides(settings, monkeypatch, capsys):
    from steward.__main__ import saved_service

    monkeypatch.setenv("GEMINI_API_KEY", GEMINI)
    ai = AIService(settings.state_dir)
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    for broken in ("{not json", "[]", '{"provider": "skynet"}', '{"provider": "openai", "base_url": 7}'):
        ai.path.write_text(broken)
        live = load_settings(None)
        live.state_dir = settings.state_dir
        saved_service(live)
        assert (live.llm, live.service_saved) == ("gemini", False), broken
        assert "cannot be read, so the environment decides" in capsys.readouterr().err
        public = ai.public_settings(live)
        assert (public["provider"], public["saved"]) == ("gemini", False) and "cannot be read" in public["problem"]
    ai.update_settings({"provider": "mock"})  # saving again on the page repairs it
    assert ai.saved() and ai.state()["problem"] == ""


@pytest.mark.parametrize("damage", ["missing", "empty", "short", "other"])
def test_a_saved_key_that_cannot_be_read_is_reported_and_its_key_file_is_never_quietly_replaced(settings, damage, capsys):
    from steward.__main__ import saved_service

    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    key_file = settings.state_dir / "secret.key"
    if damage == "missing":
        key_file.unlink()
    else:
        key_file.write_bytes({"empty": b"", "short": b"x" * 31, "other": b"k" * 32}[damage])
    left = key_file.read_bytes() if key_file.exists() else None
    saved_service(settings)
    assert "the saved key cannot be read; paste it again" in capsys.readouterr().err
    assert settings.llm == "mock" and ai.public_settings(settings)["api_key"] == "" and ai.list_models()["models"] == []
    assert ai.check_connection(settings, lambda *a: OK)["ok"] is False
    assert (key_file.read_bytes() if key_file.exists() else None) == left  # reading never made or changed a key file
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})  # pasting the key again is the repair
    ai.apply(settings)
    assert ai.state()["key"] == GEMINI and settings.llm == "gemini" and len(key_file.read_bytes()) == 32


def test_the_key_file_is_made_whole_even_by_two_at_once_and_a_wrong_one_is_an_error(tmp_path):
    boxes = [SecretBox(tmp_path) for _ in range(8)]
    sealed = [None] * len(boxes)

    def seal(i):
        sealed[i] = boxes[i].seal(f"value-{i}")

    threads = [threading.Thread(target=seal, args=(i,)) for i in range(len(boxes))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [SecretBox(tmp_path).open(s) for s in sealed] == [f"value-{i}" for i in range(len(boxes))]  # one key for all
    assert [p.name for p in tmp_path.iterdir()] == ["secret.key"] and stat.S_IMODE((tmp_path / "secret.key").stat().st_mode) == 0o600
    (tmp_path / "secret.key").write_bytes(b"not a key")
    with pytest.raises(SecretKeyError, match="32-byte key"):
        SecretBox(tmp_path).open(sealed[0])
    assert SecretBox(tmp_path).open("plain") == "plain"


# ---------- Check Connection and the model list

def test_check_connection(settings):
    ai = AIService(settings.state_dir)
    off = ai.check_connection(settings, lambda *a: OK)
    assert off == {"ok": False, "off": True, "error": "AI is turned off. Choose an AI service in Settings."}
    ai.update_settings({"provider": "gemini"})
    asked = []
    missing = ai.check_connection(settings, lambda *a: asked.append(a) or OK)
    assert missing["ok"] is False and "has no API key" in missing["error"] and not asked
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    assert ai.check_connection(settings, lambda live, s, key: asked.append((s["provider"], key)) or '{"ok":true}')["ok"] is True
    assert asked == [("gemini", GEMINI)]
    assert ai.check_connection(settings, lambda *a: '```json\n{ "ok" : true }\n```')["ok"] is True
    for reply in ("OK.", "look, a token", "it is broken", '{"ok": false}', "I cannot help with that"):  # "ok": true, nothing less
        assert ai.check_connection(settings, lambda *a, reply=reply: reply) == {
            "ok": False, "error": f"Unexpected reply from the AI: {reply}"}

    def boom(*a):
        raise RuntimeError(f"boom {GEMINI}")

    failed = ai.check_connection(settings, boom)
    assert failed["ok"] is False and GEMINI not in failed["error"] and "[SECRET]" in failed["error"]


def test_the_check_sends_one_tiny_request_and_says_a_failure_in_words(settings, server):
    replies = []

    def handler(h):
        code, data = replies.pop(0)
        send(h, data, code)

    base, seen = server(handler)
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": base, "model": "local-model", "api_key": KEY, "system_prefix": "/no_think"})
    replies.append((200, chat('{"ok":true}')))
    assert ai.check_connection(settings)["ok"] is True
    request, = seen
    assert (request["method"], request["path"], request["headers"]["authorization"]) == ("POST", "/v1/chat/completions", "Bearer " + KEY)
    assert request["body"]["model"] == "local-model" and request["body"]["messages"] == [
        {"role": "system", "content": '/no_think\nThis is a connection check. Return only the JSON object {"ok":true}.'},
        {"role": "user", "content": 'Return {"ok":true}.'}]

    for code, data, words in [
            (401, {"error": {"message": f"Incorrect API key provided: {KEY}"}}, "the service refused the key (HTTP 401)"),
            (404, {"error": {"message": "model local-model not found"}}, "the service answered HTTP 404: model local-model not found"),
            (200, chat("Sure, ok!"), "Unexpected reply from the AI: Sure, ok!")]:
        replies.append((code, data))
        assert ai.check_connection(settings) == {"ok": False, "error": words}
    ai.update_settings({"base_url": "http://127.0.0.1:9/v1", "api_key": ""})  # nothing listens there
    assert ai.check_connection(settings) == {"ok": False, "error": "could not reach the service (URLError)"}


def test_the_model_list_comes_from_the_saved_service_with_the_key_in_a_header(settings, server, monkeypatch):
    ai = AIService(settings.state_dir)
    assert ai.list_models() == {"models": []}  # AI features off
    base, seen = server(compatible())
    ai.update_settings({"provider": "openai", "base_url": base + "/", "model": "m", "api_key": KEY})
    assert ai.list_models() == {"models": ["a-model", "b-model"]}
    assert (seen[0]["path"], seen[0]["headers"]["authorization"]) == ("/v1/models", "Bearer " + KEY)
    ai.update_settings({"api_key": ""})
    assert ai.list_models() == {"models": ["a-model", "b-model"]} and "authorization" not in seen[1]["headers"]  # no key, no header

    asked = []

    def gemini(url, headers, timeout=15.0):
        asked.append((url, headers))
        return {"models": [{"name": "models/gemini-4-hydrogen"}, {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]}]}

    monkeypatch.setattr(providers, "_get", gemini)
    ai.update_settings({"provider": "gemini", "api_key": GEMINI})
    assert ai.list_models() == {"models": ["gemini-4-hydrogen"]}
    assert asked[0][1] == {"x-goog-api-key": GEMINI} and GEMINI not in asked[0][0]
    monkeypatch.setattr(providers, "_get", lambda *a, **k: ["not", "an", "object"])
    assert ai.list_models() == {"models": [], "error": "the service sent a model list Steward cannot read"}


def test_a_service_that_cannot_be_used_is_not_asked_for_its_models_and_cannot_stop_the_agent(settings, monkeypatch):
    stopped, opened = [], []
    egress.install([], on_block=stopped.append)
    monkeypatch.setattr(providers, "_open", lambda request, timeout: opened.append(request.full_url))
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "anthropic", "base_url": "https://eu.anthropic.com", "model": "claude-haiku-5-5"})
    ai.apply(settings)
    listed = ai.list_models()
    assert listed["models"] == [] and "has no API key" in listed["error"]
    assert ai.check_connection(settings)["ok"] is False
    assert opened == [] and stopped == []  # no request was made at all

    with pytest.raises(egress.EgressBlocked), egress.quiet():  # and a refused host on a settings call is only an answer
        socket.getaddrinfo("blocked.example", 443)
    assert stopped == []
    with pytest.raises(egress.EgressBlocked):
        socket.getaddrinfo("blocked.example", 443)
    assert stopped == ["blocked.example"]  # outside it the run's callback still fires


def test_a_redirect_is_not_followed_so_the_key_goes_nowhere_else(settings, server):
    elsewhere, hits = server(compatible())
    base, seen = server(lambda h: send(h, {}, 302, [("Location", elsewhere + h.path[len("/v1"):])]))
    with pytest.raises(ClassifierError, match="API error 302"):
        OpenAITransport(base, KEY, retries=0).post({"model": "m"})
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": base, "model": "m", "api_key": KEY})
    assert ai.list_models() == {"models": [], "error": "the service answered with a redirect (HTTP 302), which Steward does not follow"}
    assert "redirect" in ai.check_connection(settings)["error"]
    assert len(seen) == 3 and all(r["headers"]["authorization"] == "Bearer " + KEY for r in seen)
    assert hits == []  # the other server never heard from Steward


def test_a_local_server_is_reached_directly_even_when_a_proxy_is_set(server, monkeypatch):
    base, seen = server(compatible())
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # nothing listens there
    assert providers.list_models("openai", base_url=base) == ["a-model", "b-model"]
    assert providers.answer_text(OpenAITransport(base, retries=0).post({"model": "m"}))[0] == OK and len(seen) == 2


def test_an_answer_that_is_too_large_or_too_slow_is_given_up_on(server):
    base, _ = server(lambda h: send(h, {"choices": [], "padding": "x" * 5000}))
    with pytest.raises(ClassifierError, match="larger than"):
        OpenAITransport(base, retries=0, max_bytes=1000).post({})
    assert OpenAITransport(base, retries=0).post({})["choices"] == []  # under the 1 MB cap it is read
    assert providers.MAX_ANSWER_BYTES == 1_000_000 and providers.TRY_SECONDS * 2 < providers.ALL_TRIES_SECONDS < 90

    def silent(h):  # the headers, then nothing
        h.send_response(200)
        h.send_header("Content-Length", "100")
        h.end_headers()
        time.sleep(1.5)

    quiet, _ = server(silent)
    started = time.monotonic()
    with pytest.raises(ClassifierError, match="network error"):
        OpenAITransport(quiet, retries=0, timeout=0.3).post({})
    assert time.monotonic() - started < 1.2

    def drip(h):  # one byte at a time: no single read ever times out
        h.send_response(200)
        h.send_header("Content-Length", "1000")
        h.end_headers()
        for _ in range(60):
            h.wfile.write(b" ")
            h.wfile.flush()
            time.sleep(0.05)

    base, _ = server(drip)
    started = time.monotonic()
    with pytest.raises(ClassifierError, match="too slowly"):
        OpenAITransport(base, retries=0, timeout=0.5).post({})
    assert time.monotonic() - started < 1.5


def test_a_server_that_does_not_answer_in_time_is_not_asked_again(server):
    def silent(h):  # a slow model: asking it again would have it writing several answers at once
        time.sleep(1.0)
        send(h, chat("late"))

    base, seen = server(silent)
    slept, started = [], time.monotonic()
    with pytest.raises(ClassifierError, match="did not answer in time"):
        OpenAITransport(base, retries=2, timeout=0.3, sleep=slept.append).post({})
    assert time.monotonic() - started < 0.9 and slept == [] and len(seen) == 1

    busy, seen = server(lambda h: send(h, {"error": {"message": "busy"}}, 503))  # 5xx is tried again, while there is time
    with pytest.raises(ClassifierError, match="API error 503|no time left"):
        OpenAITransport(busy, retries=9, total=0.5, sleep=lambda s: time.sleep(0.2)).post({})
    assert 2 <= len(seen) <= 4


def test_an_error_answers_body_is_read_under_the_same_deadline(server):
    def drip(h):  # a 500 whose body never ends
        h.send_response(500)
        h.send_header("Content-Length", "100000")
        h.end_headers()
        for _ in range(100):
            h.wfile.write(b" ")
            h.wfile.flush()
            time.sleep(0.05)

    base, _ = server(drip)
    started = time.monotonic()
    with pytest.raises(ClassifierError, match="API error 500"):
        OpenAITransport(base, retries=0, timeout=0.5).post({})
    assert time.monotonic() - started < 2.0


# ---------- the OpenAI-compatible classifier

@pytest.fixture
def local(settings):
    settings.llm, settings.model = "openai", "local-model"
    return settings


def test_the_openai_request_is_the_same_prompt_and_a_good_answer_is_read(local):
    answer = Classification(category=Category.MEETING_REQUEST, summary="wants a sync")
    transport = FakeTransport(chat(answer.model_dump_json()))
    email = mail(body="Can we meet Tuesday at 2pm PT?")
    cls, meta = OpenAICompatibleClassifier(local, LOCAL, system_prefix="/no_think\n", transport=transport).classify(email, Signals())
    body, = transport.calls
    assert body["model"] == "local-model" and body["response_format"] == {"type": "json_object"}
    assert body["messages"] == [
        {"role": "system", "content": "/no_think\n" + SYSTEM_PROMPT},
        {"role": "user", "content": render_email(email, Signals(), local.owner_email, local.timezone)}]
    assert "tools" not in body and "tool_choice" not in body  # the model gets no tools
    assert cls == answer
    assert (meta["input_tokens"], meta["output_tokens"], meta["cost_usd"], meta["reasks"]) == (900, 50, 0.0, 0)
    assert (meta["model"], meta["request_id"], meta["stop_reason"]) == ("local-model", "c1", "stop")


def test_a_reasoning_models_notes_before_the_answer_are_not_read_as_the_answer(local):
    answer = Classification(category=Category.FYI, summary="a newsletter")
    transport = FakeTransport(chat("<think>\nIs it a meeting? No.\n</think>\n\n" + answer.model_dump_json()))
    cls, meta = OpenAICompatibleClassifier(local, LOCAL, transport=transport).classify(mail(), Signals())
    assert cls == answer and meta["reasks"] == 0


def test_a_bad_openai_answer_is_asked_again_and_then_handled_as_suspicious(local):
    good = Classification(category=Category.FYI, summary="a newsletter")
    transport = FakeTransport(chat("Sure! Here you go."), chat(good.model_dump_json()))
    cls, meta = OpenAICompatibleClassifier(local, LOCAL, transport=transport).classify(mail(), Signals())
    assert cls == good and meta["reasks"] == 1 and (meta["input_tokens"], meta["output_tokens"]) == (1800, 100)
    again = transport.calls[1]["messages"]
    assert again[2] == {"role": "assistant", "content": "Sure! Here you go."}
    assert again[3]["role"] == "user" and "not valid JSON" in again[3]["content"]

    never = FakeTransport(chat('{"category": "forward_all"}'))
    cls, meta = OpenAICompatibleClassifier(local, LOCAL, transport=never).classify(mail(), Signals())
    assert cls.category == Category.SUSPICIOUS and cls.needs_owner and meta["reasks"] == 2 and len(never.calls) == 3

    for cut in (chat('{"category": "fy', finish="length"), chat("", finish="content_filter"), {"choices": []}):
        transport = FakeTransport(cut)
        cls, meta = OpenAICompatibleClassifier(local, LOCAL, transport=transport).classify(mail(), Signals())
        assert cls.category == Category.SUSPICIOUS and len(transport.calls) == 1  # a cut-off is not asked again


MALFORMED = [
    {"choices": [{"message": {"content": GOOD.model_dump_json()}, "finish_reason": "stop"}], "usage": "n/a"},
    {"choices": [{"message": {"content": GOOD.model_dump_json()}}], "usage": {"prompt_tokens": "many", "completion_tokens": -5}},
    {"choices": [{"message": {"content": GOOD.model_dump_json()}}], "usage": {"prompt_tokens": None, "completion_tokens": True}},
    {"choices": [{"message": {"content": GOOD.model_dump_json()}}], "usage": ["a"], "model": ["x"], "id": {"a": 1}},
    {"choices": {"0": "x"}, "usage": {"prompt_tokens": 5}},
    {"choices": [{"message": "hi", "finish_reason": 7}]},
    {"choices": ["hi"]},
    {"choices": [{"message": {"content": ["part"]}, "finish_reason": None}]},
    {"choices": [None]},
    {},
]


@pytest.mark.parametrize("answer", MALFORMED)
def test_an_answer_of_any_shape_is_a_reading_or_suspicious_never_a_crash(local, answer):
    cls, meta = OpenAICompatibleClassifier(local, LOCAL, transport=FakeTransport(answer)).classify(mail(), Signals())
    assert cls == GOOD or (cls.category == Category.SUSPICIOUS and cls.needs_owner)
    assert meta["input_tokens"] >= 0 and meta["output_tokens"] >= 0 and meta["cost_usd"] == 0.0
    assert isinstance(meta["model"], str) and isinstance(meta["stop_reason"], str)


def test_a_whole_run_finishes_whatever_the_server_sends(settings, server):
    answers = [b'"text"', b"[1, 2]", b"not json at all"] + MALFORMED[4:] + MALFORMED[:4]

    def handler(h):
        send(h, answers[len(seen) % len(answers)])

    base, seen = server(handler)
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": base, "model": "local-model"})
    ai.apply(settings)
    summary = run_once(settings, echo=None)
    events = read_trace(Path(summary["trace"]))
    calls = [e for e in events if e["type"] == "llm_call"]
    assert summary["status"] == "ok" and summary["emails"] == len(calls) > 3 and len(seen) >= len(calls)
    assert any("error" in e["meta"] for e in calls) and any(e["classification"]["category"] == "suspicious" for e in calls)


def test_a_model_that_is_not_local_is_priced_so_the_cost_cap_errs_on_the_safe_side(local):
    answer = Classification(category=Category.FYI, summary="a newsletter")
    made = OpenAICompatibleClassifier(local, REMOTE, transport=FakeTransport(chat(answer.model_dump_json())))
    meta = made.classify(mail(), Signals())[1]
    assert meta["cost_usd"] == pytest.approx((900 * 10.0 + 50 * 50.0) / 1e6) and "usage_estimated" not in meta

    silent = {"choices": [{"message": {"content": answer.model_dump_json()}, "finish_reason": "stop"}]}  # no usage at all
    made = OpenAICompatibleClassifier(local, REMOTE, transport=FakeTransport(silent))
    email = mail()
    meta = made.classify(email, Signals())[1]
    prompt = len(made.system) + len(render_email(email, Signals(), local.owner_email, local.timezone))
    assert meta["usage_estimated"] is True and meta["input_tokens"] == prompt // 4 > 500
    assert meta["output_tokens"] == len(answer.model_dump_json()) // 4
    assert meta["cost_usd"] > 0
    assert meta["cost_usd"] == pytest.approx((meta["input_tokens"] * 10.0 + meta["output_tokens"] * 50.0) / 1e6, abs=1e-6)
    here = OpenAICompatibleClassifier(local, LOCAL, transport=FakeTransport(silent)).classify(email, Signals())[1]
    assert here["cost_usd"] == 0.0 and "usage_estimated" not in here  # a local model stays free


def test_the_openai_transport_sends_a_key_only_if_there_is_one_and_never_reports_it(local, server):
    replies = []

    def handler(h):
        code, data = replies.pop(0) if replies else (200, chat("{}"))
        send(h, data, code)

    base, seen = server(handler)
    OpenAITransport(base + "/").post({})
    OpenAITransport(base, KEY).post({})
    assert seen[0]["path"] == seen[1]["path"] == "/v1/chat/completions"
    assert "authorization" not in seen[0]["headers"] and seen[1]["headers"]["authorization"] == "Bearer " + KEY

    replies.append((401, {"error": {"message": f"Incorrect API key provided: {KEY}"}}))
    with pytest.raises(ClassifierError) as failed:
        OpenAITransport(base, KEY).post({})
    assert "API error 401" in str(failed.value) and KEY not in str(failed.value)

    slept = []
    replies.extend([(503, {}), (429, {}), (200, chat("third time"))])  # tried again twice, with backoff
    assert providers.answer_text(OpenAITransport(base, KEY, sleep=slept.append).post({}))[0] == "third time"
    assert slept == [1.0, 2.0]
    with pytest.raises(ClassifierError, match="network error: URLError"):
        OpenAITransport("http://127.0.0.1:9/v1", KEY, sleep=slept.append).post({})
    assert slept == [1.0, 2.0, 1.0, 2.0]
    with pytest.raises(ClassifierError, match="no usable address"):
        OpenAICompatibleClassifier(local, "")


def test_a_whole_run_reads_its_mail_with_the_saved_openai_service_and_the_trace_says_which(settings, server):
    base, seen = server(compatible(GOOD.model_dump_json()))
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": base, "model": "local-model", "api_key": KEY, "system_prefix": "/no_think"})
    ai.apply(settings)
    summary = run_once(settings, echo=None)
    text = Path(summary["trace"]).read_text(encoding="utf-8")
    events = read_trace(Path(summary["trace"]))
    start = next(e for e in events if e["type"] == "run_start")
    assert (start["config"]["llm"], start["config"]["model"]) == ("openai", "local-model")
    import hashlib

    assert start["config"]["service"] == {"host": base[len("http://"):-len("/v1")],  # which server read the mail, and its prefix
                                          "system_prefix_sha256": hashlib.sha256(b"/no_think").hexdigest()[:16]}
    assert summary["emails"] == len(seen) > 0 and all(e["meta"]["model"] == "local-model" for e in events if e["type"] == "llm_call")
    assert all(r["headers"]["authorization"] == "Bearer " + KEY for r in seen)
    assert KEY not in text and KEY[-12:] not in text  # the key never reaches the trace


def test_a_refusal_that_repeats_the_key_leaves_no_key_in_the_trace(settings, server):
    base, seen = server(lambda h: send(h, {"error": {"message": f"Incorrect API key provided: {KEY}. Find yours at the site."}}, 401))
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "openai", "base_url": base, "model": "local-model", "api_key": KEY})
    ai.apply(settings)
    summary = run_once(settings, echo=None)
    text = Path(summary["trace"]).read_text(encoding="utf-8")
    errors = [e["meta"]["error"] for e in read_trace(Path(summary["trace"])) if e["type"] == "llm_call"]
    assert summary["status"] == "ok" and errors and all(e.startswith("API error 401") for e in errors) and seen
    assert KEY not in text and KEY[-12:] not in text


def test_an_anthropic_error_that_repeats_the_saved_key_has_it_taken_out(settings, monkeypatch):
    ai = AIService(settings.state_dir)
    ai.update_settings({"provider": "anthropic", "base_url": "", "model": "claude-haiku-5-5", "api_key": ANTHROPIC})
    ai.apply(settings)
    made = make_classifier(settings)

    def refuse(self, mail, sig):
        raise ClassifierError(f"API error 401: invalid x-api-key {ANTHROPIC}")

    monkeypatch.setattr(AnthropicClassifier, "classify", refuse)
    with pytest.raises(ClassifierError) as failed:
        made.classify(mail(), Signals())
    assert "API error 401" in str(failed.value) and ANTHROPIC not in str(failed.value)


def test_both_google_key_formats_are_redacted():
    from steward.redact import redact

    newer = "AQ." + "z" * 50  # Google's newer key format
    assert newer not in redact(f"key={newer}") and GEMINI not in redact(GEMINI) and ANTHROPIC not in redact(ANTHROPIC)


def test_the_decision_rules_hash_covers_the_files_that_choose_and_run_the_classifier():
    from steward.version import DECISION_FILES

    assert {"llm.py", "config.py", "providers.py", "aiservice.py"} <= set(DECISION_FILES)


# ---------- the API

def test_the_api_saves_checks_lists_and_never_returns_or_audits_the_key(backend, server):  # noqa: F811
    settings, port, token, _, _ = backend
    base, _ = server(compatible(models=("a", "b")))
    status, body = call(port, "GET", "/api/v1/model", token=token)
    assert status == 200 and (body["provider"], body["saved"], body["api_key"]) == ("mock", False, "")
    assert list(body["suggested"]) == ["openai", "anthropic", "gemini", "mock"]
    form = {"provider": "openai", "base_url": base, "model": "local-model", "api_key": KEY, "system_prefix": "/no_think"}
    status, body = call(port, "POST", "/api/v1/model", token=token, body=form)
    assert status == 200 and body["api_key"] == MASK + KEY[-4:] and KEY not in json.dumps(body)
    assert (settings.llm, settings.model, settings.service_saved) == ("openai", "local-model", True)  # the next run uses it

    assert call(port, "POST", "/api/v1/model/check", token=token) == (200, {"ok": True, "reply": OK})
    assert call(port, "GET", "/api/v1/model/models", token=token) == (200, {"models": ["a", "b"]})

    status, body = call(port, "POST", "/api/v1/model", token=token, body={**form, "base_url": "javascript:alert(1)"})
    assert status == 400 and "must start with http" in body["error"] and settings.base_url == base
    status, body = call(port, "POST", "/api/v1/model", token=token,
                        body={**form, "base_url": "https://api.openai.example/v1", "api_key": MASK + KEY[-4:]})
    assert status == 400 and body["error"] == "Paste the key for this service again." and settings.base_url == base
    for method, path in (("GET", "/api/v1/model"), ("POST", "/api/v1/model"), ("POST", "/api/v1/model/check"),
                         ("GET", "/api/v1/model/models")):
        assert call(port, method, path, body=form if method == "POST" else None)[0] == 401  # no token
        assert call(port, method, path, token=token, body=form if method == "POST" else None, host="evil.example")[0] != 200
    assert call(port, "POST", "/api/v1/model/forget", token=token)[0] == 404
    audit = call(port, "GET", "/api/v1/audit?limit=50", token=token)[1]["audit"]
    text = json.dumps(audit, ensure_ascii=False)
    assert audit and KEY not in text and "(hidden)" in text
    assert KEY[-4:] not in text and "•" not in text  # not even the masked key
    assert KEY not in (settings.state_dir / "ai.json").read_text()
