"""`steward exam`: one command scores any set offline, with the rules or the model, in the
shadow report's format; prints sha256 before and after; and the model mode has a cap per set. The
model runs here through the stand-in client (no network, no key), which takes the same request path."""

from __future__ import annotations

import hashlib
import json

import pytest

from steward.lab import exam
from steward.__main__ import main
from steward.llm import ClassifierError
from test_shadow import write_set


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def two_sets(tmp_path):
    out = []
    for name in ("set-a", "set-b"):
        folder = tmp_path / name
        folder.mkdir()
        emails, answers = write_set(folder)
        (folder / "SHA256SUMS").write_text(f"{sha(emails)}  emails.jsonl\n{sha(answers)}  answers.jsonl\n")
        out.append(folder)
    return out


def test_rules_mode_writes_a_report_per_set_and_leaves_the_files_alone(settings, two_sets, tmp_path):
    before = {p: sha(p) for f in two_sets for p in f.iterdir()}
    lines = []
    code = exam.run(settings, two_sets, rules_only=True, out=tmp_path / "exam", echo=lines.append)
    assert code == 0
    for f in two_sets:
        md = (tmp_path / "exam" / f.name / "report-rules.md").read_text()
        assert "sha256" in md and "Allowlist and keys: none" in md
        assert json.loads((tmp_path / "exam" / f.name / "report-rules.json").read_text())["hashes"]
    assert sum("sha256 before" in x for x in lines) == 2 and sum("(unchanged)" in x for x in lines) == 2
    assert before == {p: sha(p) for f in two_sets for p in f.iterdir()}


def test_model_mode_meters_every_call_against_its_own_set_cap(settings, two_sets, tmp_path):
    lines = []
    code = exam.run(settings, two_sets, mock_llm=True, model="claude-haiku-5-5", max_cost=0.50,
                    out=tmp_path / "exam", echo=lines.append, pause=0)
    assert code == 0
    for f in two_sets:
        md = (tmp_path / "exam" / f.name / "report-model.md").read_text()
        assert "## Model calls (this set)" in md and "of the $0.50 cap in 3 calls" in md
        assert "stand-in" in md
    assert "cap $0.50 per set" in lines[0]
    assert lines[-1].startswith("Spent $") and "2 set(s), cap $0.50 each" in lines[-1] and "in 6 calls" in lines[-1]


def test_the_cap_stops_a_set_before_a_call_that_could_pass_it_and_the_next_set_has_its_own(settings, two_sets, tmp_path):
    lines = []
    code = exam.run(settings, two_sets, mock_llm=True, model="claude-haiku-5-5", max_cost=0.000001,
                    out=tmp_path / "exam", echo=lines.append, pause=0)
    assert code == 2
    for f in two_sets:
        stopped = (tmp_path / "exam" / f.name / "report-model-STOPPED.md").read_text()
        assert "one more call could pass the cap" in stopped and "Spent $0.0000" in stopped
        assert not (tmp_path / "exam" / f.name / "report-model.md").exists()
    assert sum("(unchanged)" in x for x in lines) == 2


def test_three_emails_in_a_row_that_fail_stop_the_set(settings, two_sets, tmp_path, monkeypatch):
    def broken(self, **_):
        raise RuntimeError("API down")
    monkeypatch.setattr(exam.StandInClient, "_parse", broken)
    monkeypatch.setattr(exam.AnthropicClassifier, "classify",
                        lambda self, mail, sig: (_ for _ in ()).throw(ClassifierError("API down")))
    code = exam.run(settings, two_sets[:1], mock_llm=True, out=tmp_path / "exam", echo=lambda _: None, pause=0)
    assert code == 2
    assert "3 emails in a row could not be classified" in (tmp_path / "exam" / "set-a" / "report-model-STOPPED.md").read_text()


def test_a_changed_file_is_not_run(settings, two_sets, tmp_path):
    (two_sets[0] / "SHA256SUMS").write_text("0" * 64 + "  emails.jsonl\n")
    lines = []
    assert exam.run(settings, two_sets[:1], rules_only=True, out=tmp_path / "exam", echo=lines.append) == 1
    assert "SHA256SUMS does not match emails.jsonl; not run" in lines[0]


def test_one_command_from_the_cli(two_sets, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    assert main(["--env", str(tmp_path / "none.env"), "exam", str(two_sets[0])]) == 1  # model mode needs a key
    assert "needs ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert main(["--env", str(tmp_path / "none.env"), "exam", str(two_sets[0]), "--mock-llm", "--max-cost", "0.5",
                 "--out", str(tmp_path / "exam")]) == 0
    out = capsys.readouterr().out
    assert "sha256 before" in out and "sha256 after" in out and "(unchanged)" in out
    assert (tmp_path / "exam" / "set-a" / "report-model.md").exists()
    assert main(["--env", str(tmp_path / "none.env"), "exam", str(two_sets[0]), "--rules", "--out",
                 str(tmp_path / "exam")]) == 0
    assert (tmp_path / "exam" / "set-a" / "report-rules.md").exists()


def test_a_folder_of_sets_runs_each_set_in_name_order(settings, two_sets, tmp_path):
    lines = []
    assert exam.run(settings, [tmp_path], rules_only=True, out=tmp_path / "exam", echo=lines.append) == 0
    assert [x.split(":")[0] for x in lines if "recall" in x] == ["set-a", "set-b"]
