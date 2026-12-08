"""The trace is hash-chained: any edit, removal, reorder or truncation is caught by replay --check."""

from __future__ import annotations

import io
import json
from pathlib import Path

from steward.agent import run_once
from steward.replay import check
from steward.trace import GENESIS, read_trace, record_hash, verify_chain


def a_run(settings):
    summary = run_once(settings, echo=None, with_digest=True)
    return Path(summary["trace"])


def checked(path, settings):
    out = io.StringIO()
    return check(path, settings, out), out.getvalue()


def rewrite(path, lines):
    path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))


def test_each_line_links_to_the_one_before(settings):
    path = a_run(settings)
    events = read_trace(path)
    assert events[0]["prev_hash"] == GENESIS
    assert all(b["prev_hash"] == a["hash"] for a, b in zip(events, events[1:]))
    assert all(record_hash(e) == e["hash"] for e in events)
    summary = json.loads(path.with_name(path.name.replace(".jsonl", ".summary.json")).read_text())
    assert summary["final_hash"] == events[-1]["hash"] and summary["events"] == len(events)
    ok, text = checked(path, settings)
    assert ok and "hash chain: intact" in text and "all decisions reproduced" in text


def test_an_edited_line_is_caught(settings):
    path = a_run(settings)
    events = read_trace(path)
    victim = next(e for e in events if e["type"] == "guardrail_block" or e["type"] == "decision")
    victim["summary"] = "nothing to see here"
    rewrite(path, events)
    ok, text = checked(path, settings)
    assert not ok and "BROKEN" in text and "contents changed" in text


def test_an_edit_that_recomputes_its_own_hash_still_breaks_the_next_link(settings):
    path = a_run(settings)
    events = read_trace(path)
    events[3]["summary"] = "forged"
    events[3]["hash"] = record_hash(events[3])
    rewrite(path, events)
    ok, problems = verify_chain(events)
    assert not ok and any("prev_hash does not match" in p for p in problems)


def test_a_removed_line_is_caught(settings):
    path = a_run(settings)
    events = read_trace(path)
    hidden = next(i for i, e in enumerate(events) if e["type"] == "tool_call")  # hide a tool call
    rewrite(path, events[:hidden] + events[hidden + 1:])
    ok, text = checked(path, settings)
    assert not ok and "out of order" in text


def test_a_cut_off_trace_is_caught_by_the_summary(settings):
    path = a_run(settings)
    events = read_trace(path)
    rewrite(path, events[:-3])
    ok, text = checked(path, settings)
    assert not ok and "cut off" in text


def test_older_traces_without_hashes_are_still_replayed(settings):
    path = a_run(settings)
    events = [{k: v for k, v in e.items() if k not in ("hash", "prev_hash")} for e in read_trace(path)]
    rewrite(path, events)
    ok, text = checked(path, settings)
    assert ok and "not present" in text


def test_each_run_records_which_decision_rules_made_it(settings):
    from steward.version import decision_code
    summary = run_once(settings, echo=None)
    start = next(e for e in read_trace(Path(summary["trace"])) if e["type"] == "run_start")
    assert start["config"]["decision_code"] == decision_code() and len(decision_code()) == 12
