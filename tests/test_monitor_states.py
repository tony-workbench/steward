"""The monitor's alert banner and its Settings > AI service dialog, drawn by the real app.js under Node
(tests/ui/monitor_states.mjs) against a live server set up in each state."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from steward import alerts, providers
from steward.aiservice import MASK, AIService
from steward.safety import write_stop

import test_backend

backend = test_backend.backend  # the same fixture, found by name

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs Node to run the page's script")


def page(port: int, mode: str, want: dict) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, str(ROOT / "tests/ui/monitor_states.mjs"), str(ROOT / "src/steward/ui/app.js"),
                           f"http://127.0.0.1:{port}", mode, json.dumps(want)], capture_output=True, text=True,
                          timeout=120)


def passed(out: subprocess.CompletedProcess, mode: str) -> bool:
    return out.returncode == 0 and f"all passed ({mode})" in out.stdout


def test_no_alert_and_no_stop_hides_the_banner(backend):
    _, port, _, _, _ = backend
    out = page(port, "banner", {"shown": False})
    assert passed(out, "banner"), out.stdout + out.stderr


def test_a_failed_run_puts_the_alert_on_the_banner(backend):
    settings, port, _, _, _ = backend
    alerts.on_failure(settings, ConnectionError("Gmail unreachable"), "fetch")
    out = page(port, "banner", {"shown": True, "once": [alerts.failure_message("transient")]})
    assert passed(out, "banner"), out.stdout + out.stderr


def test_a_refused_sign_in_is_said_once_when_the_stop_reason_says_it(backend):
    settings, port, _, _, _ = backend
    alerts.on_failure(settings, RuntimeError("invalid_grant: Token has been expired or revoked."), "fetch")
    write_stop(settings.stop_file, "worker", f"Google refused the sign-in; run `{alerts.AUTH}`, then Resume")
    out = page(port, "banner", {"shown": True, "has": ["Kill switch engaged", "Google refused the sign-in"],
                                "once": [alerts.AUTH]})
    assert passed(out, "banner"), out.stdout + out.stderr


def test_five_failed_runs_say_the_reason_once(backend):
    settings, port, _, _, _ = backend
    reason = "5 failed runs in a row; check the newest trace"
    alerts.on_failure(settings, ConnectionError("Gmail unreachable"), "fetch")
    write_stop(settings.stop_file, "worker", reason)
    alerts.on_stopped(settings, reason)
    out = page(port, "banner", {"shown": True, "has": ["Kill switch engaged"], "once": [reason]})
    assert passed(out, "banner"), out.stdout + out.stderr


KEY = "sk-" + "made-up-" * 3 + "wxyz"  # built at run time: not a real key
LOCAL = "http://127.0.0.1:8089/v1"
FORM = {"provider": "openai", "base_url": LOCAL, "model": "local-model", "api_key": KEY, "system_prefix": "/no_think"}


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for name in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_the_ai_service_dialog_fills_from_the_server_and_forgets_the_key_on_close(backend):
    settings, port, _, _, _ = backend
    AIService(settings.state_dir).update_settings(FORM)
    out = page(port, "settings", {**FORM, "api_key": MASK + "wxyz"})
    assert passed(out, "settings"), out.stdout + out.stderr


def test_check_connection_and_save_saves_then_checks_then_offers_the_models(backend, monkeypatch):
    settings, port, _, _, _ = backend
    monkeypatch.setattr(providers.OpenAITransport, "post", lambda self, body: {"choices": [{"message": {"content": '{"ok":true}'}}]})
    monkeypatch.setattr(providers, "list_models", lambda provider, base_url, api_key: ["local-model", "other-model"])
    out = page(port, "check", {"form": FORM, "result": "Connected and saved · 2 models available", "models": 2,
                               "label": "AI service · local-model",
                               "pick": {"provider": "openai", "base_url": LOCAL, "model": "default_model"}})
    assert passed(out, "check"), out.stdout + out.stderr
    saved = AIService(settings.state_dir).settings()
    assert saved == FORM and KEY not in (settings.state_dir / "ai.json").read_text()
    assert (settings.llm, settings.model) == ("openai", "local-model")


def test_a_failed_check_says_why_and_ai_features_off_is_saved_without_a_check_of_a_service(backend, monkeypatch):
    settings, port, _, _, _ = backend

    def down(self, body):
        raise providers.ClassifierError("network error: URLError")

    monkeypatch.setattr(providers.OpenAITransport, "post", down)
    out = page(port, "check", {"form": FORM, "result": "Connection failed: could not reach the service (URLError)",
                               "label": "AI service · local-model"})
    assert passed(out, "check"), out.stdout + out.stderr
    off = {"provider": "mock", "base_url": "", "model": "", "api_key": "", "system_prefix": ""}
    out = page(port, "check", {"form": off, "result": "Saved: AI features off, the built-in rules sort your mail",
                               "label": "AI service · built-in rules"})
    assert passed(out, "check"), out.stdout + out.stderr
    assert settings.llm == "mock"
