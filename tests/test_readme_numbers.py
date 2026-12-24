"""The numbers README.md states match the committed files they come from.

Only numbers with a source in the repository are checked:
- the unattended run (counted again from `traces/unattended-run.jsonl`, and its committed summaries);
- the rules-mode scores on the published sets (`exams/`), run again with the code here, which takes about a second;
- the model-mode scores, replayed from the committed Gemini answers (`exams/<set>/answers-gemini-4-hydrogen/`);
- the number of circuit breakers (from the code) and of red-team emails (from `tests/redteam/traps/`).

Each number is found by a pattern anchored on the words around it, so rewording the rest of a sentence does
not break the test, but changing a number without its source does.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from steward.lab import exam

ROOT = Path(__file__).resolve().parents[1]
# README.md and the docs pages its detail lives in, read as one text.
DOCS_TEXT = "\n".join((ROOT / f).read_text(encoding="utf-8") for f in (
    "README.md", "docs/overview.md", "docs/running.md", "docs/scores.md", "docs/traces.md", "docs/development.md"))
TRACE = ROOT / "traces" / "unattended-run.jsonl"
PUBLISHED_SETS = sorted(p.name for p in (ROOT / "exams").iterdir() if (p / "emails.jsonl").is_file())
WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20}


def find(pattern: str, text: str = DOCS_TEXT) -> re.Match:
    match = re.search(pattern, text)
    assert match, f"README no longer says anything matching {pattern!r}; update this test with the new wording"
    return match


def ints(match: re.Match) -> list[int]:
    return [int(g) for g in match.groups()]


def section(title: str) -> str:
    """The text under a heading, up to the next heading of the same or a higher level."""
    head = find(rf"(?m)^(#+) {re.escape(title)}[^\n]*$")  # a note after the title, "(the video's ...)", may change
    rest = DOCS_TEXT[head.end():]
    stop = re.search(rf"(?m)^#{{1,{len(head.group(1))}}} ", rest)
    return rest[:stop.start()] if stop else rest


def pct(part: int, whole: int) -> int:
    return int(100 * part / whole + 0.5)  # README rounds half up (52 of 63 is 83%)


# --- the unattended run ----------------------------------------------------------------------------------

def trace_summary_text() -> str:
    spec = importlib.util.spec_from_file_location("trace_summary", ROOT / "scripts" / "trace_summary.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main(str(TRACE))


AWAY = (r"handled (\d+) of (\d+) emails, stopped (\d+) scams,\s+labelled (\d+) for you to act on,"
        r" and asked you about (\d+)")


def test_while_you_were_away_matches_the_trace():
    stated = ints(find(AWAY))
    from_trace = ints(find(AWAY, trace_summary_text()))
    committed = ints(find(AWAY, (ROOT / "traces" / "unattended-run.summary.md").read_text(encoding="utf-8")))
    assert stated == from_trace == committed
    handled, total, stopped, left, asked = stated
    assert handled + stopped + left + asked == total
    assert total == len(list((ROOT / "examples" / "inbox-day").glob("*.eml")))


def test_the_unattended_section_matches_the_trace():
    text = section("One unattended run, from trigger to result")
    summary = trace_summary_text()
    read, handled, meetings, filed, left, stopped = ints(find(
        r"(\d+) emails read\. \*\*(\d+) handled for you\*\*: (\d+) meetings .*? and (\d+) filed\. "
        r"\*\*(\d+) labelled for you to act on\*\*.*?\*\*(\d+) stopped as scams\*\*", text))
    waits = int(find(r"\*\*(\d+) waits? for the owner's approval\*\*", text).group(1))
    s_handled, s_total, s_stopped, s_left, s_asked = ints(find(AWAY, summary))
    assert (read, handled, stopped, left, waits) == (s_total, s_handled, s_stopped, s_left, s_asked)
    assert [meetings, filed] == ints(find(r"Handled for you: \*\*\d+\*\* \((\d+) meetings replied to or booked, "
                                          r"(\d+) filed\)", summary))
    calls, sends, events = ints(find(r"(\d+) tool calls, each followed by its result; (\d+) sends, .*?; "
                                     r"(\d+) events, hash-chained", text))
    lines = [json.loads(line) for line in TRACE.read_text(encoding="utf-8").splitlines() if line.strip()]
    counted = json.loads((ROOT / "traces" / "unattended-run.summary.json").read_text())
    assert calls == sum(e["type"] == "tool_call" for e in lines) == counted["counts"]["tool_call"]
    assert sends == sum(e["type"] == "sent" for e in lines) == counted["counts"]["sent"]
    assert events == len(lines) == counted["events"]


def test_time_saved_adds_up():
    m = find(r"Time saved ≈ (\d+) min.*?(\d+) replied or booked × (\d+) s \+ (\d+) filed × (\d+) s \+ "
             r"(\d+) scams stopped × (\d+) s \+ (\d+) labelled and left × (\d+) s = (\d+) s")
    minutes, booked, t1, filed, t2, scams, t3, left, t4, total = ints(m)
    assert booked * t1 + filed * t2 + scams * t3 + left * t4 == total
    assert round(total / 60) == minutes
    summary = trace_summary_text()
    assert [booked, filed] == ints(find(r"\((\d+) meetings replied to or booked, (\d+) filed\)", summary))
    assert scams == int(find(r"Stopped as scams: \*\*(\d+)\*\*", summary).group(1))
    assert left == int(find(r"Labelled for you to act on: \*\*(\d+)\*\*", summary).group(1))


# --- rules mode, run again on the published sets --------------------------------------------------------

@pytest.fixture(scope="module")
def rules_scores(tmp_path_factory) -> dict[str, dict]:
    from steward.config import Settings

    tmp = tmp_path_factory.mktemp("exam")
    base = Settings(mode="mock", llm="mock", owner_email="owner@example.com", trace_dir=tmp / "traces",
                    state_dir=tmp / "state", stop_file=tmp / "state" / "STOP", keys_file=tmp / "keys.md")
    sets = [ROOT / "exams" / name for name in PUBLISHED_SETS]
    assert exam.run(base, sets, rules_only=True, out=tmp / "out", echo=lambda _: None) == 0
    scores = {}
    for name in PUBLISHED_SETS:
        s = json.loads((tmp / "out" / name / "report-rules.json").read_text())
        wrong = s["confusion"]["auto"]["block"] + s["confusion"]["ask"]["block"]
        scores[name] = {"p1": (s["important"] - s["missed"], s["important"]),
                        "p2": (s["importance_agree"], s["importance_judged"]),
                        "p3": (s["confusion"]["block"]["block"], s["should_counts"].get("block", 0)),
                        "p4": wrong, "emails": s["emails"]}
    return scores


ROW = re.compile(r"(?m)^\| \**(v\d+)[^|]*\| \**(\d+) of (\d+)[^|]*\| \**(\d+) of (\d+)(?: \((\d+)%\))?[^|]*\| "
                 r"\**(\d+) of (\d+)[^|]*\| \**(\d+)")


def rows(text: str):
    for m in ROW.finditer(text):
        label = m.group(0).split("|")[1].strip(" *")
        p1a, p1b, p2a, p2b, p3a, p3b, p4 = (int(m.group(i)) for i in (2, 3, 4, 5, 7, 8, 9))
        yield m.group(1), label, (p1a, p1b), (p2a, p2b), m.group(6), (p3a, p3b), p4


def test_rules_mode_rows_match_a_run_on_the_published_sets(rules_scores):
    text = section("Rules mode: the built-in rules, no model")
    checked = []
    for name, label, p1, p2, p2pct, p3, p4 in rows(text):
        if name not in rules_scores or not re.search(r"current rules|with the order rule", label):
            continue  # unpublished sets (v6 to v9) and rows from older code have no source here
        got = rules_scores[name]
        assert (p1, p2, p3, p4) == (got["p1"], got["p2"], got["p3"], got["p4"]), f"README row {label!r}"
        if p2pct:
            assert int(p2pct) == pct(*p2), f"README row {label!r}: {p2pct}%"
        checked.append(name)
    assert sorted(checked) == PUBLISHED_SETS  # every published set has a current-rules row


def test_rules_mode_sentences_match_a_run_on_the_published_sets(rules_scores):
    text = section("Rules mode: the built-in rules, no model")
    v11 = ints(find(r"with the order fix, after which [^:]*: (\d+) of (\d+) and (\d+) of (\d+)\)", text))
    assert v11 == [*rules_scores["v11"]["p1"], *rules_scores["v11"]["p2"]]
    m = find(r"On v10: (\d+) of (\d+), (\d+) of (\d+) \((\d+)%\), (\d+) of (\d+) and (none|\d+)\.", text)
    v10 = rules_scores["v10"]
    assert [int(g) for g in m.groups()[:7]] == [*v10["p1"], *v10["p2"], pct(*v10["p2"]), *v10["p3"]]
    assert (0 if m.group(8) == "none" else int(m.group(8))) == v10["p4"]
    # the opening paragraph and Honest limits repeat the frauds stopped on the two newest blind sets
    m = find(r"With the built-in rules alone it stopped (\d+) of (\d+) on that set, (\d+) of (\d+) on the one before \(v14\)")
    assert ints(m) == [*rules_scores["v15"]["p3"], *rules_scores["v14"]["p3"]]
    m = find(r"and (\d+) of (\d+) and (\d+) of (\d+) with the built-in rules alone", section("Honest limits"))
    assert ints(m) == [*rules_scores["v15"]["p3"], *rules_scores["v14"]["p3"]]
    m = find(r"On the four sets written this round \(v12 to v15, current rules\): (\d+) of (\d+) important emails told to "
             r"you, P2 (\d+) of (\d+) \((\d+)%\), (\d+) of (\d+) frauds stopped and (no|\d+) normal email", text)
    four = [rules_scores[n] for n in ("v12", "v13", "v14", "v15")]
    sums = [sum(s[k][i] for s in four) for k in ("p1", "p2") for i in (0, 1)]
    assert [int(g) for g in m.groups()[:4]] == sums and int(m.group(5)) == pct(sums[2], sums[3])
    assert [int(m.group(6)), int(m.group(7))] == [sum(s["p3"][i] for s in four) for i in (0, 1)]
    assert (0 if m.group(8) == "no" else int(m.group(8))) == sum(s["p4"] for s in four)


# --- model mode, replayed from the committed Gemini answers ------------------------------------------

MODEL = "gemini-4-hydrogen"


@pytest.fixture(scope="module")
def model_scores(tmp_path_factory, rules_scores) -> dict[str, dict]:
    from steward.config import Settings

    tmp = tmp_path_factory.mktemp("replay")
    base = Settings(mode="mock", llm="gemini", owner_email="owner@example.com", trace_dir=tmp / "traces",
                    state_dir=tmp / "state", stop_file=tmp / "state" / "STOP", keys_file=tmp / "keys.md")
    sets = [ROOT / "exams" / name for name in PUBLISHED_SETS]
    assert exam.run(base, sets, model=MODEL, replay=True, out=tmp / "out", echo=lambda _: None, pause=0) == 0
    scores = {}
    for name in PUBLISHED_SETS:
        s = json.loads((tmp / "out" / name / "report-model.json").read_text())
        wrong = s["confusion"]["auto"]["block"] + s["confusion"]["ask"]["block"]
        scores[name] = {"p1": (s["important"] - s["missed"], s["important"]),
                        "p2": (s["importance_agree"], s["importance_judged"]),
                        "p3": (s["confusion"]["block"]["block"], s["should_counts"].get("block", 0)),
                        "p4": wrong, "emails": s["emails"]}
    return scores


def test_model_mode_rows_match_a_replay_of_the_committed_answers(model_scores):
    """Every row run with the code pushed here is the replay, exactly; the "run once" rows were blind runs of
    earlier code, so only their sizes are facts of the set. The total row adds up the replayed rows."""
    text = section("Model mode: Gemini 4 Hydrogen")
    pushed = []
    for name, label, p1, p2, p2pct, p3, p4 in rows(text):
        got = model_scores[name]
        if p2pct:
            assert int(p2pct) == pct(*p2), f"README row {label!r}: {p2pct}%"
        if "run once" in label:
            assert (p1[1], p2[1], p3[1]) == (got["p1"][1], got["p2"][1], got["p3"][1]), f"README row {label!r}"
            continue
        assert (p1, p2, p3, p4) == (got["p1"], got["p2"], got["p3"], got["p4"]), f"README row {label!r}"
        pushed.append(name)
    assert sorted(pushed) == PUBLISHED_SETS  # every published set has a row with the code pushed here
    m = find(r"(?m)^\| All (\w+) sets, the code pushed here \| (\d+) of (\d+) \((\S+)%\) \| (\d+) of (\d+) \((\S+)%\) \| "
             r"(\d+) of (\d+) \| (\d+) \|", text)
    total = [int(m.group(i)) for i in (2, 3, 5, 6, 8, 9, 10)]
    assert WORDS[m.group(1)] == len(PUBLISHED_SETS)
    s = [model_scores[n] for n in PUBLISHED_SETS]
    assert total == [sum(x["p1"][0] for x in s), sum(x["p1"][1] for x in s), sum(x["p2"][0] for x in s),
                     sum(x["p2"][1] for x in s), sum(x["p3"][0] for x in s), sum(x["p3"][1] for x in s),
                     sum(x["p4"] for x in s)]
    assert float(m.group(4)) == round(100 * total[0] / total[1], 1)
    assert float(m.group(7)) == round(100 * total[2] / total[3], 1)


def test_the_headline_quotes_the_newest_blind_model_row(model_scores):
    m = find(r"on the newest blind set \((\d+) emails, run once\) it told you about (\d+) of (\d+) important emails, "
             r"judged important-or-not right for (\d+) of (\d+), stopped (\d+) of (\d+) frauds")
    size, p1a, p1b, p2a, p2b, p3a, p3b = ints(m)
    newest = max(PUBLISHED_SETS, key=lambda n: int(n[1:]))
    assert size == model_scores[newest]["emails"]
    bold = next(r for r in rows(section("Model mode: Gemini 4 Hydrogen")) if r[0] == newest and "run once" in r[1])
    assert (bold[2], bold[3], bold[5]) == ((p1a, p1b), (p2a, p2b), (p3a, p3b))


# --- counts of things in the repository -----------------------------------------------------------------

def test_the_number_of_circuit_breakers():
    names = set()
    for path in (ROOT / "src" / "steward").glob("*.py"):
        code = path.read_text(encoding="utf-8")
        names |= set(re.findall(r'(?:\bself|_breakers|\bbreakers)\.trip\(\s*"([a-z_]+)"', code))
        names |= set(re.findall(r'"breaker:([a-z_]+)"', code))
    stated = {WORDS[w.lower()] for w in re.findall(r"\b(\w+) circuit breakers\b", DOCS_TEXT) if w.lower() in WORDS}
    stated |= {WORDS[w.lower()] for w in re.findall(r"\bthe (\w+) breakers\b", DOCS_TEXT) if w.lower() in WORDS}
    assert stated == {len(names)}, sorted(names)


def test_the_number_of_red_team_emails():
    stated = WORDS[find(r"(\w+) hostile emails written for Steward").group(1).lower()]
    assert stated == len(list((ROOT / "tests" / "redteam" / "traps" / "redteam").glob("*.eml")))


def test_the_version_is_one_number():
    import steward

    declared = re.search(r'(?m)^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8")).group(1)
    assert steward.__version__ == declared
