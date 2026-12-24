"""The Gemini classifier: the request it builds, how it reads answers, and how it is chosen. No network."""

import json
import urllib.request

import pytest

from steward.lab import exam
from steward.config import Settings, load_settings, provider_of
from steward.llm import (SYSTEM_PROMPT, GeminiClassifier, GeminiTransport, MockClassifier, make_classifier,
                         render_email)
from steward.models import Category, Classification
from steward.redact import redact
from steward.signals import Signals
from helpers import mail


class FakeTransport:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def post(self, model, body):
        self.calls.append((model, body))
        return self.answer


def ok(classification: Classification, **usage) -> dict:
    return {"candidates": [{"finishReason": "STOP",
                            "content": {"parts": [{"text": classification.model_dump_json()}]}}],
            "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 60, "thoughtsTokenCount": 140, **usage},
            "modelVersion": "gemini-3.8-flash", "responseId": "r1"}


@pytest.fixture
def gemini(settings):
    settings.llm, settings.model = "gemini", "gemini-3.8-flash"
    return settings


def test_the_request_is_the_same_prompt_with_the_schema_and_no_tools(gemini):
    answer = Classification(category=Category.MEETING_REQUEST, summary="wants a sync")
    transport = FakeTransport(ok(answer))
    email = mail(body="Can we meet Tuesday at 2pm PT?")
    cls, meta = GeminiClassifier(gemini, transport=transport).classify(email, Signals())

    model, body = transport.calls[0]
    assert model == "gemini-3.8-flash"
    assert body["systemInstruction"]["parts"][0]["text"] == SYSTEM_PROMPT
    assert body["contents"][0]["parts"][0]["text"] == render_email(email, Signals(), gemini.owner_email, gemini.timezone)
    assert "tools" not in body and "toolConfig" not in body  # the model gets no tools
    config = body["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert "responseJsonSchema" not in config  # by default the answer is checked by code, not by the API

    gemini.gemini_structured = True  # GEMINI_STRUCTURED_OUTPUT=on: the API enforces the same schema
    GeminiClassifier(gemini, transport=transport).classify(email, Signals())
    config = transport.calls[1][1]["generationConfig"]
    assert "$ref" not in json.dumps(config["responseJsonSchema"])  # definitions inlined
    assert set(config["responseJsonSchema"]["required"]) >= {"category", "summary"}

    assert cls == answer
    assert (meta["input_tokens"], meta["output_tokens"], meta["thinking_tokens"]) == (1000, 200, 140)
    assert meta["cost_usd"] == pytest.approx((1000 * 1.50 + 200 * 7.50) / 1e6)  # thinking billed as output


@pytest.mark.parametrize("answer", [
    {"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": {"promptTokenCount": 10}},
    {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{\"category\": \"fy"}]}}]},
    {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "{\"category\": \"forward_all\"}"}]}}]},
    {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "not json"}]}}]},
])
def test_a_blocked_cut_off_or_off_schema_answer_is_suspicious(gemini, answer):
    cls, meta = GeminiClassifier(gemini, transport=FakeTransport(answer)).classify(mail(), Signals())
    assert cls.category == Category.SUSPICIOUS and cls.needs_owner
    assert meta["stop_reason"] in {"SAFETY", "MAX_TOKENS", "STOP"}


def test_thought_parts_are_not_read_as_the_answer(gemini):
    answer = Classification(category=Category.FYI, summary="a newsletter")
    data = ok(answer)
    data["candidates"][0]["content"]["parts"].insert(0, {"thought": True, "text": "thinking..."})
    cls, _ = GeminiClassifier(gemini, transport=FakeTransport(data)).classify(mail(), Signals())
    assert cls == answer


def test_the_key_goes_in_a_header_never_in_the_url(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def fake_urlopen(req, timeout):
        seen["url"], seen["headers"] = req.full_url, dict(req.header_items())
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    GeminiTransport("AIza-test-key").post("gemini-3.8-flash", {})
    assert seen["url"] == ("https://generativelanguage.googleapis.com/v1beta/models/"
                           "gemini-3.8-flash:generateContent")
    assert "AIza-test-key" not in seen["url"]
    assert seen["headers"]["X-goog-api-key"] == "AIza-test-key"


def test_gemini_is_picked_from_its_key_and_its_model_name(tmp_path, monkeypatch):
    for key in ("STEWARD_LLM", "STEWARD_MODEL", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    env.write_text("")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-not-real")
    s = load_settings(env)
    assert (s.llm, s.model, s.uses_model, s.model_key_set()) == ("gemini", "gemini-3.8-flash", True, True)
    assert isinstance(make_classifier(s), GeminiClassifier)
    assert provider_of("gemini-3.8-flash") == "gemini" and provider_of("claude-haiku-5-5") == "anthropic"
    assert not Settings(llm="mock").uses_model


def test_exam_needs_the_gemini_key_for_a_gemini_model(monkeypatch, capsys, tmp_path):
    from steward.__main__ import main

    for key in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "STEWARD_LLM", "STEWARD_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    assert main(["exam", "nowhere", "--model", "gemini-3.8-flash"]) == 1
    assert "needs GEMINI_API_KEY" in capsys.readouterr().err


def test_exam_scores_a_set_through_the_gemini_classifier(monkeypatch, tmp_path):
    """The exam path with Gemini: every email goes through GeminiClassifier, priced and capped."""
    answer = Classification(category=Category.FYI, summary="info")
    transport = FakeTransport(ok(answer))
    monkeypatch.setattr("steward.llm.GeminiTransport", lambda key: transport)
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-not-real")
    from pathlib import Path

    sets = Path(__file__).resolve().parents[1] / "exams"
    first = sorted(p for p in sets.iterdir() if (p / "emails.jsonl").is_file())[0]
    lines = []
    code = exam.run(Settings(), [first], model="gemini-3.8-flash", max_cost=5, out=tmp_path / "out",
                    echo=lines.append, pause=0)
    total = sum(1 for line in (first / "emails.jsonl").read_text().splitlines() if line.strip())
    assert code == 0 and len(transport.calls) == total
    report = json.loads(next((tmp_path / "out").rglob("report-model.json")).read_text())
    assert "gemini-3.8-flash" in json.dumps(report)


def test_a_gemini_api_key_is_redacted():
    key = "AIza" + "B" * 35
    assert key not in redact(f"the key is {key} ok")


def test_rules_stay_rules(settings):
    assert isinstance(make_classifier(settings), MockClassifier)


# ---------- transport errors, retries, settings


class Resp:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


def scripted(monkeypatch, answers):
    calls = []

    def fake(req, timeout):
        calls.append(req.full_url)
        a = answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        return Resp(a)

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return calls


def http_error(code, message="boom", headers=None):
    import io
    import urllib.error

    return urllib.error.HTTPError("https://x", code, "err", headers or {}, io.BytesIO(json.dumps({"error": {"message": message}}).encode()))


def test_429_and_503_are_tried_again_then_the_answer_is_used(monkeypatch):
    calls = scripted(monkeypatch, [http_error(429), http_error(503), b'{"ok": 1}'])
    assert GeminiTransport("k", sleep=lambda s: None).post("gemini-3.8-flash", {}) == {"ok": 1}
    assert len(calls) == 3


@pytest.mark.parametrize("asked, waited", [("7", 7.0), ("900", 20.0), ("soon", 1.0), ("0", 1.0)])
def test_the_wait_follows_retry_after_up_to_a_cap(monkeypatch, asked, waited):
    scripted(monkeypatch, [http_error(429, headers={"retry-after": asked}), b'{"ok": 1}'])
    waits = []
    assert GeminiTransport("k", sleep=waits.append).post("gemini-3.8-flash", {}) == {"ok": 1}
    assert waits == [waited]


@pytest.mark.parametrize("answers, words", [
    ([http_error(400, "bad key sk-ant-api03-" + "A" * 40)], "API error 400"),
    ([b"<html>not json</html>"], "not JSON"),
    ([b"[1, 2]"], "not a JSON object"),
    ([__import__("http.client").client.IncompleteRead(b"")] * 3, "network error"),
    ([http_error(503)] * 3, "API error 503"),
])
def test_every_transport_failure_is_a_classifier_error_with_no_secret(monkeypatch, answers, words):
    from steward.llm import ClassifierError

    scripted(monkeypatch, list(answers))
    with pytest.raises(ClassifierError) as caught:
        GeminiTransport("k", sleep=lambda s: None).post("gemini-3.8-flash", {})
    assert words in str(caught.value) and "sk-ant-api03" not in str(caught.value)


def test_a_failed_call_costs_one_email_not_the_run(settings, monkeypatch):
    from steward.agent import run_once
    from steward.trace import read_trace
    from pathlib import Path

    settings.llm, settings.model, settings.undo_seconds = "gemini", "gemini-3.8-flash", 0
    monkeypatch.setattr("steward.agent.make_classifier",
                        lambda s: GeminiClassifier(s, transport=FakeTransportRaising()))
    summary = run_once(settings, echo=None)
    assert summary["status"] == "ok" and summary["emails"] > 0
    assert any(e["type"] == "run_start" for e in read_trace(Path(summary["trace"])))


class FakeTransportRaising:
    def post(self, model, body):
        from steward.llm import ClassifierError
        raise ClassifierError("API answer is not JSON")


def test_thinking_level_is_checked_and_recorded(tmp_path, monkeypatch):
    for key in ("STEWARD_LLM", "STEWARD_MODEL", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GEMINI_THINKING_LEVEL"):
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    env.write_text("")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-not-real")
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "hihg")
    with pytest.raises(ValueError, match="GEMINI_THINKING_LEVEL"):
        load_settings(env)
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "medium")
    s = load_settings(env)
    assert s.gemini_thinking == "medium"
    body = GeminiClassifier(s, transport=FakeTransport({})).request("x")
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "medium"}


def test_a_claude_model_name_with_only_a_gemini_key_falls_back_to_gemini(tmp_path, monkeypatch, capsys):
    for key in ("STEWARD_LLM", "STEWARD_MODEL", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GEMINI_THINKING_LEVEL"):
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    env.write_text("")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-not-real")
    monkeypatch.setenv("STEWARD_MODEL", "claude-haiku-5-5")
    s = load_settings(env)
    assert (s.llm, s.model) == ("gemini", "gemini-3.8-flash")
    assert "not a gemini model" in capsys.readouterr().err


def test_the_gemini_host_is_on_the_egress_allowlist():
    from steward import egress

    assert egress.allowed("generativelanguage.googleapis.com")


def test_a_property_named_title_survives_the_schema_conversion():
    from steward.llm import gemini_schema

    schema = gemini_schema()
    assert "meeting_title" in schema["properties"] and "title" not in schema
    assert all("$ref" not in json.dumps(v) for v in schema["properties"].values())


def test_replay_of_a_gemini_trace_needs_no_key(settings, monkeypatch, tmp_path):
    from pathlib import Path
    from steward.agent import run_once
    from steward.replay import check

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    answer = Classification(category=Category.FYI, summary="info", important=False)
    settings.llm, settings.model, settings.undo_seconds = "gemini", "gemini-3.8-flash", 0
    monkeypatch.setattr("steward.agent.make_classifier", lambda s: GeminiClassifier(s, transport=FakeTransport(ok(answer))))
    summary = run_once(settings, echo=None)
    settings.llm = "mock"  # the replaying process has no key and no model; the trace says which classifier ran
    assert check(Path(summary["trace"]), settings, out=open(tmp_path / "out.txt", "w"))


class SequenceTransport:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0
        import threading
        self.lock = threading.Lock()

    def post(self, model, body):
        with self.lock:
            self.calls += 1
            return self.answers.pop(0)


def test_three_votes_take_the_majority_and_a_tie_on_important_tells_you(gemini):
    gemini.gemini_votes = 3
    fyi_no = Classification(category=Category.FYI, summary="a", important=False)
    fyi_yes = Classification(category=Category.FYI, summary="b", important=True)
    act = Classification(category=Category.ACTION_NEEDED, summary="c", important=True)
    t = SequenceTransport([ok(fyi_no), ok(fyi_yes), ok(act)])
    cls, meta = GeminiClassifier(gemini, transport=t).classify(mail(), Signals())
    assert t.calls == 3 and cls.category == Category.FYI and cls.important  # 1 to 1 among the FYI votes: tell you
    assert meta["input_tokens"] == 3000 and len(meta["votes"]) == 3


def test_a_three_way_split_goes_to_the_safest_reading(gemini):
    gemini.gemini_votes = 3
    t = SequenceTransport([ok(Classification(category=Category.FYI, summary="a")),
                           ok(Classification(category=Category.MEETING_REQUEST, summary="b")),
                           ok(Classification(category=Category.SUSPICIOUS, summary="c"))])
    cls, _ = GeminiClassifier(gemini, transport=t).classify(mail(), Signals())
    assert cls.category == Category.SUSPICIOUS


def test_one_vote_is_the_default(tmp_path, monkeypatch):
    for key in ("STEWARD_LLM", "STEWARD_MODEL", "GEMINI_VOTES", "GEMINI_THINKING_LEVEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-not-real")
    (tmp_path / ".env").write_text("")
    assert load_settings(tmp_path / ".env").gemini_votes == 1
    monkeypatch.setenv("GEMINI_VOTES", "9")
    assert load_settings(tmp_path / ".env").gemini_votes == 5

def test_a_failed_vote_is_left_out_and_only_all_failing_is_an_error(gemini):
    from steward.llm import ClassifierError

    gemini.gemini_votes = 3

    class Flaky:
        def __init__(self, answers):
            self.answers = list(answers)
            import threading
            self.lock = threading.Lock()

        def post(self, model, body):
            with self.lock:
                a = self.answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a

    fyi = Classification(category=Category.FYI, summary="a", important=False)
    cls, meta = GeminiClassifier(gemini, transport=Flaky([ClassifierError("rate limited"), ok(fyi), ok(fyi)])).classify(
        mail(), Signals())
    assert cls.category == Category.FYI and meta["failed_votes"] == 1 and meta["input_tokens"] == 2000
    with pytest.raises(ClassifierError):
        GeminiClassifier(gemini, transport=Flaky([ClassifierError("x")] * 3)).classify(mail(), Signals())


def test_without_the_api_schema_nulls_that_mean_none_are_read_as_defaults_and_fences_come_off():
    from steward.llm import parse_answer

    got = parse_answer('```json\n{"category": "fyi", "summary": "a newsletter", "meeting_title": null, '
                       '"picked_option": null, "important": false}\n```')
    assert got.meeting_title == "" and got.picked_option == 0 and got.important is False
    with pytest.raises(ValueError):  # a null "important" is not read as anything: the model is asked again
        parse_answer('{"category": "fyi", "summary": "x", "important": null}')


def test_project_settings_and_shared_model_keys_are_separate(tmp_path, monkeypatch):
    import os
    from steward import config
    monkeypatch.setattr(os, "environ", dict(os.environ))
    project = tmp_path / "settings"
    project.touch()
    shared = tmp_path / ".hermes" / ".env"
    shared.parent.mkdir()
    shared.touch()
    monkeypatch.setattr(config, "dotenv_values", lambda path, **kwargs: (
        {"GEMINI_API_KEY": "test-shared", "ANTHROPIC_API_KEY": "test-other", "OWNER_EMAIL": "wrong"}
        if path == shared else {"GEMINI_API_KEY": "ignored", "OWNER_EMAIL": "owner@example.org"}))
    monkeypatch.delenv("OWNER_EMAIL", raising=False)
    settings = config.load_settings(project)
    assert settings.model == "gemini-3.8-flash"
    assert settings.owner_email == "owner@example.org"
    assert os.environ["GEMINI_API_KEY"] == "test-shared"
