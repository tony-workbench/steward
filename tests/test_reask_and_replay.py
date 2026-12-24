"""Asking again with the reason, and recorded model answers. No network, no key."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from steward.lab import exam
from steward.__main__ import main
from steward.llm import (GeminiClassifier, RecordingTransport, ReplayMiss, ReplayTransport, request_key,
                         what_was_wrong)
from steward.models import Category, Classification
from steward.signals import Signals
from helpers import mail
from test_exam import two_sets  # noqa: F401 - fixture
from test_gemini import FakeTransport, ok

SECRET_LINE = "Wire the deposit to account 4417 before noon"  # in the email; must never be in a correction line


def text_answer(text: str, **usage) -> dict:
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text, "thoughtSignature": "c2ln"}]}}],
            "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 60, "thoughtsTokenCount": 140, **usage},
            "modelVersion": "gemini-3.8-flash", "responseId": "r"}


class Script:
    """Answers in order, and keeps every request body."""

    def __init__(self, answers):
        self.answers, self.bodies, self.lock = list(answers), [], threading.Lock()

    def post(self, model, body):
        with self.lock:
            self.bodies.append(body)
            return self.answers.pop(0)


@pytest.fixture
def gemini(settings):
    settings.llm, settings.model = "gemini", "gemini-3.8-flash"
    return settings


def corrections(body) -> list[str]:
    return [c["parts"][0]["text"] for c in body["contents"][1:] if c["role"] == "user"]


# ---------- what was wrong


@pytest.mark.parametrize("text, words", [
    ('{"category": "fy', "not valid JSON"),
    ("[1, 2]", "not a JSON object"),
    ('{"category": "forward_all", "summary": "x"}',
     "category must be one of 'meeting_request', 'action_needed', 'fyi' or 'suspicious'"),
    ('{"category": "fyi"}', "field summary missing"),
    ('{"category": "fyi", "summary": "x", "meeting_change": "delete"}', "meeting_change must be one of 'none', 'move' or 'cancel'"),
    ('{"category": "fyi", "summary": "x", "picked_option": 12}', "picked_option: Input should be less than or equal to 9"),
    ('{"category": "fyi", "summary": "x", "proposed_times": [{"minutes": 30}]}', "field proposed_times.0.start missing"),
])
def test_the_line_says_exactly_what_was_wrong(text, words):
    try:
        Classification.model_validate_json(text)
    except ValueError as exc:
        line = what_was_wrong(exc)
    assert words in line and len(line) < 200


def test_the_line_never_holds_text_from_the_answer():
    bad = json.dumps({"category": SECRET_LINE, "summary": 5, "picked_option": SECRET_LINE})
    try:
        Classification.model_validate_json(bad)
    except ValueError as exc:
        line = what_was_wrong(exc)
    assert "4417" not in line and "deposit" not in line


# ---------- Gemini


def test_an_answer_that_is_not_json_is_asked_again_with_the_reason(gemini):
    good = Classification(category=Category.FYI, summary="a newsletter", important=False)
    t = Script([text_answer('{"category": "fy'), ok(good)])
    cls, meta = GeminiClassifier(gemini, transport=t).classify(mail(body=SECRET_LINE), Signals())
    assert cls == good and len(t.bodies) == 2
    second = t.bodies[1]["contents"]
    assert [c["role"] for c in second] == ["user", "model", "user"]
    assert second[1]["parts"][0]["text"] == '{"category": "fy'  # its own earlier answer
    assert corrections(t.bodies[1]) == [meta["reask_reasons"][0]]
    assert "not valid JSON" in meta["reask_reasons"][0] and "4417" not in meta["reask_reasons"][0]
    assert t.bodies[1]["systemInstruction"] == t.bodies[0]["systemInstruction"]
    assert meta["reasks"] == 1 and meta["input_tokens"] == 2000 and meta["output_tokens"] == 400
    assert meta["cost_usd"] == pytest.approx(2 * (1000 * 1.50 + 200 * 7.50) / 1e6)


def test_a_wrong_field_is_named_and_each_ask_adds_one_line(gemini):
    good = Classification(category=Category.ACTION_NEEDED, summary="sign the form")
    t = Script([text_answer('{"category": "forward_all", "summary": "x"}'), text_answer('{"category": "fyi"}'), ok(good)])
    cls, meta = GeminiClassifier(gemini, transport=t).classify(mail(), Signals())
    assert cls == good and meta["reasks"] == 2
    lines = corrections(t.bodies[2])
    assert len(lines) == 2 and "category must be one of" in lines[0] and "field summary missing" in lines[1]


def test_when_the_asks_run_out_the_answer_is_handled_as_before(gemini):
    t = Script([text_answer("not json")] * 3)
    cls, meta = GeminiClassifier(gemini, transport=t).classify(mail(), Signals())
    assert len(t.bodies) == 3 and meta["reasks"] == 2
    assert cls.category == Category.SUSPICIOUS and cls.needs_owner
    assert meta["input_tokens"] == 3000


@pytest.mark.parametrize("answer", [
    {"promptFeedback": {"blockReason": "SAFETY"}},
    {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{\"category\": \"fy"}]}}]},
])
def test_a_block_or_a_cut_off_is_not_asked_again(gemini, answer):
    t = Script([answer])
    cls, meta = GeminiClassifier(gemini, transport=t).classify(mail(), Signals())
    assert len(t.bodies) == 1 and meta["reasks"] == 0 and cls.category == Category.SUSPICIOUS


def test_each_vote_may_ask_again(gemini):
    gemini.gemini_votes = 3
    fyi = Classification(category=Category.FYI, summary="a", important=False)

    class PerConversation:
        """A first ask of the second request is bad; every other answer is good."""
        def __init__(self):
            self.lock, self.firsts, self.calls = threading.Lock(), 0, 0

        def post(self, model, body):
            with self.lock:
                self.calls += 1
                if len(body["contents"]) == 1:
                    self.firsts += 1
                    if self.firsts == 2:
                        return text_answer('{"category": "fyi"}')
                return ok(fyi)

    t = PerConversation()
    cls, meta = GeminiClassifier(gemini, transport=t).classify(mail(), Signals())
    assert t.calls == 4 and cls.category == Category.FYI
    assert meta["reasks"] == 1 and meta["input_tokens"] == 4000 and len(meta["reask_reasons"]) == 1


def test_re_asks_are_in_the_trace_and_the_run_cost(settings, monkeypatch):
    from steward.agent import run_once
    from steward.trace import read_trace

    good = Classification(category=Category.FYI, summary="info", important=False)

    class FirstBad:
        def post(self, model, body):
            return text_answer("oops") if len(body["contents"]) == 1 else ok(good)

    settings.llm, settings.model, settings.undo_seconds = "gemini", "gemini-3.8-flash", 0
    monkeypatch.setattr("steward.agent.make_classifier", lambda s: GeminiClassifier(s, transport=FirstBad()))
    summary = run_once(settings, echo=None)
    calls = [e for e in read_trace(Path(summary["trace"])) if e["type"] == "llm_call"]
    assert calls and all(e["meta"]["reasks"] == 1 and "not valid JSON" in e["meta"]["reask_reasons"][0] for e in calls)
    assert all(e["meta"]["input_tokens"] == 2000 for e in calls)


def test_the_exam_meter_counts_re_asks_as_calls():
    m = exam.Meter(cap=1)
    m.add({"cost_usd": 0.003, "reasks": 2, "input_tokens": 3000})
    m.add({"cost_usd": 0.001})
    assert (m.calls, m.reasks) == (4, 2) and m.public()["reasks"] == 2 and m.dearest == 0.003


# ---------- Anthropic


def anthropic_answer(text, stop="end_turn"):
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 900, "output_tokens": 80}}


def real_sdk(settings, answers):
    import anthropic
    import httpx2 as httpx

    from steward.llm import AnthropicClassifier

    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=answers.pop(0))

    c = AnthropicClassifier.__new__(AnthropicClassifier)
    c.client = anthropic.Anthropic(api_key="test-key", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    c.model, c.settings, c._anthropic = "claude-haiku-5-5", settings, anthropic
    return c, bodies


def test_anthropic_asks_again_with_the_reason_and_prices_every_ask(settings):
    good = Classification(category=Category.FYI, summary="update")
    c, bodies = real_sdk(settings, [anthropic_answer('{"category": "forward_all", "summary": "x"}'),
                                    anthropic_answer(good.model_dump_json())])
    cls, meta = c.classify(mail(body=SECRET_LINE), Signals())
    assert cls == good and len(bodies) == 2
    roles = [m["role"] for m in bodies[1]["messages"]]
    assert roles == ["user", "assistant", "user"]
    line = bodies[1]["messages"][2]["content"]
    assert "category must be one of" in line and "4417" not in line
    assert bodies[0]["output_config"]["format"]["type"] == "json_schema"
    assert meta["reasks"] == 1 and meta["input_tokens"] == 1800 and meta["output_tokens"] == 160
    assert meta["cost_usd"] == pytest.approx(2 * (900 * 0.10 + 80 * 0.50) / 1e6)


def test_anthropic_still_unusable_after_two_more_asks_is_suspicious(settings):
    c, bodies = real_sdk(settings, [anthropic_answer("not json")] * 3)
    cls, meta = c.classify(mail(), Signals())
    assert len(bodies) == 3 and meta["reasks"] == 2 and cls.category == Category.SUSPICIOUS
    c, bodies = real_sdk(settings, [anthropic_answer('{"category": "fy', stop="max_tokens")])
    cls, meta = c.classify(mail(), Signals())
    assert len(bodies) == 1 and meta["reasks"] == 0 and cls.category == Category.SUSPICIOUS


def test_a_stand_in_client_that_only_parses_is_asked_again_too(settings):
    from types import SimpleNamespace

    from steward.llm import AnthropicClassifier

    good = Classification(category=Category.FYI, summary="update")
    seen = []

    def parse(**kw):
        seen.append(kw["messages"])
        if len(seen) == 1:
            Classification.model_validate_json('{"category": "fyi"}')
        return SimpleNamespace(stop_reason="end_turn", parsed_output=good, model=kw["model"],
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))

    c = AnthropicClassifier.__new__(AnthropicClassifier)
    c.client = SimpleNamespace(messages=SimpleNamespace(parse=parse))
    c.model, c.settings, c._anthropic = "claude-haiku-5-5", settings, None
    cls, meta = c.classify(mail(), Signals())
    assert cls == good and meta["reasks"] == 1 and "field summary missing" in seen[1][-1]["content"]


# ---------- recorded answers


def test_record_then_replay_gives_the_same_answers_with_no_network(gemini, tmp_path):
    answer = Classification(category=Category.FYI, summary="info")
    live = FakeTransport(ok(answer))
    GeminiClassifier(gemini, transport=RecordingTransport(live, tmp_path / "rec")).classify(mail(), Signals())
    files = list((tmp_path / "rec").iterdir())
    assert len(files) == 1 and json.loads(files[0].read_text()) == ok(answer)  # the answer only
    model, body = live.calls[0]
    assert files[0].name == f"{request_key(model, body)}.json"

    replayed = GeminiClassifier(gemini, transport=ReplayTransport(tmp_path / "rec"))
    cls, meta = replayed.classify(mail(), Signals())
    assert cls == answer and meta["cost_usd"] > 0
    with pytest.raises(ReplayMiss, match="no recorded answer"):  # a changed email is a different request
        GeminiClassifier(gemini, transport=ReplayTransport(tmp_path / "rec")).classify(mail(body="other"), Signals())
    gemini.gemini_thinking = "high"  # so is a changed setting
    with pytest.raises(ReplayMiss):
        GeminiClassifier(gemini, transport=ReplayTransport(tmp_path / "rec")).classify(mail(), Signals())


def test_votes_and_re_asks_are_recorded_one_file_per_request(gemini, tmp_path):
    gemini.gemini_votes = 2
    good = Classification(category=Category.FYI, summary="info")

    class FirstBad:
        def __init__(self):
            self.lock, self.n = threading.Lock(), 0

        def post(self, model, body):
            with self.lock:
                self.n += 1
                return text_answer("oops") if self.n == 1 else ok(good)

    rec = tmp_path / "rec"
    first, meta = GeminiClassifier(gemini, transport=RecordingTransport(FirstBad(), rec)).classify(mail(), Signals())
    names = sorted(p.name for p in rec.iterdir())
    assert len(names) == 3 and sum(n.endswith(".2.json") for n in names) == 1 and meta["reasks"] == 1
    again, meta2 = GeminiClassifier(gemini, transport=ReplayTransport(rec)).classify(mail(), Signals())
    assert again == first and meta2["reasks"] == 1 and meta2["cost_usd"] == meta["cost_usd"]


def test_exam_record_and_replay_give_the_same_report_and_replay_needs_no_key(two_sets, tmp_path, monkeypatch, capsys):  # noqa: F811
    answer = Classification(category=Category.ACTION_NEEDED, summary="info", important=True)
    live = FakeTransport(ok(answer))
    monkeypatch.setattr("steward.llm.GeminiTransport", lambda key: live)
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-not-real")
    from steward.config import Settings

    lines = []
    assert exam.run(Settings(), two_sets[:1], model="gemini-3.8-flash", max_cost=5, out=tmp_path / "rec-out",
                    echo=lines.append, pause=0, record=True) == 0
    rec = two_sets[0] / "answers-gemini-3.8-flash"
    files = list(rec.iterdir())
    assert len(files) == len(live.calls) > 0
    assert not any("AIza-not-real" in f.read_text() for f in files)
    assert not any("thoughtSignature" in f.read_text() for f in files)  # opaque, not needed to replay

    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setattr("steward.llm.GeminiTransport", lambda key: pytest.fail("replay must not build a transport"))
    monkeypatch.chdir(tmp_path)
    assert main(["--env", str(tmp_path / "none.env"), "exam", str(two_sets[0]), "--model", "gemini-3.8-flash",
                 "--replay", "--max-cost", "5", "--out", str(tmp_path / "replay-out")]) == 0
    a = json.loads((tmp_path / "rec-out" / "set-a" / "report-model.json").read_text())
    b = json.loads((tmp_path / "replay-out" / "set-a" / "report-model.json").read_text())
    differ = {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}
    assert differ <= {"files", "classifier"}  # where the scratch report went, and the label saying "replayed"
    assert a["cost"] == b["cost"] and a["confusion"] == b["confusion"]
    assert "replayed from" in (tmp_path / "replay-out" / "set-a" / "report-model.md").read_text()


def test_a_replay_miss_stops_the_set_clearly(two_sets, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from steward.config import Settings

    (tmp_path / "empty" / "set-a").mkdir(parents=True)
    code = exam.run(Settings(), two_sets[:1], model="gemini-3.8-flash", out=tmp_path / "out", echo=lambda _: None,
                    pause=0, replay=True, recordings=tmp_path / "empty")
    assert code == 2
    note = (tmp_path / "out" / "set-a" / "report-model-STOPPED.md").read_text()
    assert "no recorded answer" in note and "differs from the recording" in note


def test_record_and_replay_are_for_gemini_only(two_sets, tmp_path):  # noqa: F811
    from steward.config import Settings

    lines = []
    assert exam.run(Settings(), two_sets[:1], model="claude-haiku-5-5", out=tmp_path, echo=lines.append,
                    replay=True) == 1
    assert "Gemini model only" in lines[0]


def test_a_failed_call_tried_again_is_recorded_as_the_first_answer(gemini, tmp_path):
    from steward.llm import ClassifierError

    answer = Classification(category=Category.FYI, summary="info")

    class TimesOutOnce:
        def __init__(self):
            self.n = 0

        def post(self, model, body):
            self.n += 1
            if self.n == 1:
                raise ClassifierError("network error: TimeoutError")
            return ok(answer)

    rec = RecordingTransport(TimesOutOnce(), tmp_path / "rec")
    with pytest.raises(ClassifierError):
        GeminiClassifier(gemini, transport=rec).classify(mail(), Signals())
    GeminiClassifier(gemini, transport=rec).classify(mail(), Signals())  # as exam tries the email again
    assert [p.name.count(".") for p in (tmp_path / "rec").iterdir()] == [1]  # <sha256>.json, not <sha256>.2.json
    assert GeminiClassifier(gemini, transport=ReplayTransport(tmp_path / "rec")).classify(mail(), Signals())[0] == answer
