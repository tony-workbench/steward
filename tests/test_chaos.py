"""Fault tolerance: retries, the journal, fault injection and a slice of the chaos suite.

The full suite (every side-effect boundary, both with and without the undo window) runs with
`python -m steward chaos` and writes tests/chaos/RESULTS.md. Here: the unit pieces and a few
boundaries of each scenario, so `pytest` stays quick.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from steward import faults
from steward.lab import chaos
from steward.faults import FaultPlan, InjectedCrash, Rule, TransientError
from steward.journal import Journal, landed, recover
from steward.retry import Resilient, RetryBudget, retryable, retry_after, with_timeout
from steward.safety import Breakers, KillSwitch, KillSwitchEngaged


class Tracer:
    def __init__(self):
        self.events = []

    def event(self, kind, summary, **data):
        self.events.append((kind, summary, data))


class Flaky:
    """Fails the first `fails` calls with `error`, then answers."""

    def __init__(self, error, fails=1, sent=None):
        self.error, self.fails, self.calls, self.sent = error, fails, 0, sent

    def send_reply(self, to, subject, body, key=""):
        self.calls += 1
        if self.calls <= self.fails:
            raise self.error
        return {"id": f"sent-{self.calls}"}

    def find_sent(self, key):
        return self.sent


def resilient(inner, tmp_path, attempts=4, budget=10, **kw):
    s = chaos.chaos_settings(tmp_path)
    s.retry_attempts, s.max_retries_per_run = attempts, budget
    s.retry_base_seconds, s.retry_cap_seconds = 1.0, 8.0
    kill, tracer = KillSwitch(s.stop_file), Tracer()
    waits = []
    r = Resilient(inner, s, tracer, kill, Breakers(s, kill, tracer), RetryBudget(budget),
                  sleep=waits.append, rand=lambda: 1.0, **kw)
    return r, waits, tracer, kill


# --- what is retried ---------------------------------------------------------------------------
@pytest.mark.parametrize("exc,want", [
    (TransientError(429), True), (TransientError(500), True), (TransientError(503), True),
    (TransientError(504), True), (TimeoutError("t"), True), (ConnectionResetError("r"), True),
    (ConnectionRefusedError("r"), True), (TransientError(400), False), (TransientError(403), False),
    (TransientError(404), False), (ValueError("bug"), False), (KeyError("bug"), False),
    (InjectedCrash("dead"), False), (KeyboardInterrupt(), False),
])
def test_only_errors_that_can_pass_are_retried(exc, want):
    assert retryable(exc) is want


def test_backoff_is_exponential_capped_and_jittered(tmp_path):
    r, waits, tracer, _ = resilient(Flaky(TransientError(503), fails=5), tmp_path, attempts=6)
    assert r.send_reply("a@example.com", "s", "b")["id"] == "sent-6"
    assert waits == [1.0, 2.0, 4.0, 8.0, 8.0]  # rand() == 1.0 gives the upper bound of each window
    assert [e[0] for e in tracer.events].count("retry") == 5
    r2 = Resilient(Flaky(TransientError(503), fails=1), r._s, Tracer(), KillSwitch(r._s.stop_file),
                   sleep=waits.append, rand=lambda: 0.25)
    waits.clear()
    r2.send_reply("a@example.com", "s", "b")
    assert waits == [0.25]  # full jitter: anywhere in [0, window]


def test_retry_after_is_honoured_up_to_the_cap(tmp_path):
    r, waits, _, _ = resilient(Flaky(TransientError(429, retry_after=5.0)), tmp_path)
    r._rand = lambda: 0.0
    r.send_reply("a@example.com", "s", "b")
    assert waits == [5.0]
    assert retry_after(TransientError(429, retry_after=99)) == 99
    r, waits, _, _ = resilient(Flaky(TransientError(429, retry_after=99.0)), tmp_path)
    r._rand = lambda: 0.0
    r.send_reply("a@example.com", "s", "b")
    assert waits == [8.0]


def test_a_permanent_error_is_raised_at_once(tmp_path):
    inner = Flaky(TransientError(400), fails=5)
    r, waits, _, _ = resilient(inner, tmp_path)
    with pytest.raises(TransientError):
        r.send_reply("a@example.com", "s", "b")
    assert inner.calls == 1 and waits == []


def test_gives_up_after_the_attempt_limit(tmp_path):
    inner = Flaky(TransientError(503), fails=10)
    r, _, _, _ = resilient(inner, tmp_path, attempts=3)
    with pytest.raises(TransientError):
        r.send_reply("a@example.com", "s", "b")
    assert inner.calls == 3


def test_a_lost_answer_never_becomes_a_second_email(tmp_path):
    inner = Flaky(ConnectionResetError("dropped"), fails=1, sent={"id": "already-there"})
    r, waits, tracer, _ = resilient(inner, tmp_path)
    result = r.send_reply("a@example.com", "s", "b", key="reply|m1|a@example.com")
    assert result == {"id": "already-there", "already_sent": True}
    assert inner.calls == 1 and waits == []
    assert tracer.events[-1][0] == "reconcile"


def test_the_retry_budget_trips_the_breaker(tmp_path):
    r, _, tracer, kill = resilient(Flaky(TransientError(503), fails=10), tmp_path, attempts=10, budget=2)
    with pytest.raises(KillSwitchEngaged):
        r.send_reply("a@example.com", "s", "b")
    assert kill.engaged() and "retries" in kill.reason()
    assert any(e[0] == "breaker_trip" for e in tracer.events)


def test_stop_during_a_backoff_wait_ends_the_call(tmp_path):
    inner = Flaky(TransientError(503), fails=10)
    r, _, _, kill = resilient(inner, tmp_path)
    r._sleep = lambda _s: kill.trip("test", "pressed during the wait")
    with pytest.raises(KillSwitchEngaged):
        r.send_reply("a@example.com", "s", "b")
    assert inner.calls == 1


def test_a_call_that_hangs_is_cut_off_by_the_timeout():
    import time

    with pytest.raises(TimeoutError):
        with_timeout(lambda: time.sleep(1.0), 0.1)
    assert with_timeout(lambda: 7, 0.5) == 7


# --- journal --------------------------------------------------------------------------------------
class Mailbox:
    def __init__(self, sent=None):
        self.sent = sent or {}

    def find_sent(self, key):
        return self.sent.get(key)


class Calendar:
    def __init__(self, events=None):
        self.events = events or {}

    def get_event(self, event_id):
        return self.events.get(event_id)


def test_recover_settles_dangling_intents(tmp_path):
    j = Journal(tmp_path)
    j.intent("reply|m1|a", "send_reply", "r1", {"kind": "sent"})
    j.intent("reply|m2|b", "send_reply", "r1", {"kind": "sent"})
    j.intent("event|k", "create_event", "r1", {"kind": "exists", "event_id": "e1"})
    j.intent("release_hold|h1", "release_hold", "r1", {"kind": "gone", "event_id": "h1"})
    tracer = Tracer()
    report = recover(j, Mailbox({"reply|m1|a": {"id": "s1"}}), Calendar({"e1": {"id": "e1"}, "h1": {"id": "h1"}}),
                     tracer)
    assert sorted(report["landed"]) == ["event|k", "reply|m1|a"]
    assert sorted(report["not_landed"]) == ["release_hold|h1", "reply|m2|b"]
    assert Journal(tmp_path).get("reply|m1|a")["how"] == "reconciled"
    assert Journal(tmp_path).get("reply|m2|b") is None and not Journal(tmp_path).dangling()


def test_landed_checks_each_kind():
    cal = Calendar({"e": {"id": "e", "steward": "booking", "start": "2026-12-01T10:00:00-08:00"},
                    "h": {"id": "h", "steward": "hold", "start": "2026-12-01T10:00:00-08:00"}})
    assert landed({"kind": "confirmed", "event_id": "e"}, "", None, cal)
    assert not landed({"kind": "confirmed", "event_id": "h"}, "", None, cal)
    assert landed({"kind": "moved", "event_id": "e", "start": "2026-12-01T10:00:00-08:00"}, "", None, cal)
    assert not landed({"kind": "moved", "event_id": "e", "start": "2026-12-01T11:00:00-08:00"}, "", None, cal)
    assert landed({"kind": "gone", "event_id": "x"}, "", None, cal)
    assert not landed({"kind": "gone", "event_id": "e"}, "", None, cal)


def test_open_plans_survive_a_restart(tmp_path):
    Journal(tmp_path).open_plan("meeting_request|m1", {"statuses": ["done", "pending"]})
    assert "meeting_request|m1" in Journal(tmp_path).plans()
    Journal(tmp_path).close_plan("meeting_request|m1")
    assert not Journal(tmp_path).plans()


# --- fault injection ------------------------------------------------------------------------------
def test_rules_fire_after_skipping_and_only_as_often_as_asked():
    plan = FaultPlan([Rule("send_reply", "503", after=1, times=2)])
    plan.fire("send_reply", "before")  # let through
    for _ in range(2):
        with pytest.raises(TransientError):
            plan.fire("send_reply", "before")
    plan.fire("send_reply", "before")  # used up
    plan.fire("create_event", "before")  # other methods untouched


def test_crash_and_lost_response_fire_on_their_side_of_the_call():
    with pytest.raises(InjectedCrash):
        FaultPlan([Rule("*", "crash", point="after")]).fire("create_event", "after")
    FaultPlan([Rule("*", "crash", point="after")]).fire("create_event", "before")
    with pytest.raises(ConnectionResetError):
        FaultPlan([Rule("send_reply", "lost_response")]).fire("send_reply", "after")


def test_faulty_logs_calls_made_after_stop(tmp_path):
    class Backend:
        def send_reply(self, *a, **k):
            return {"id": "x"}

    plan = FaultPlan([Rule("send_reply", "stop", point="after")], stop_file=tmp_path / "STOP")
    wrapped = faults.Faulty(Backend(), plan)
    wrapped.send_reply()
    wrapped.send_reply()
    assert plan.stopped and (tmp_path / "STOP").exists()
    assert plan.log == ["send_reply", "send_reply"] and plan.after_stop == ["send_reply"]


# --- a slice of the chaos suite -------------------------------------------------------------------
def pick(phases, undo, wanted):
    """The first boundary of each (method, point) pair named in `wanted`."""
    out, seen = [], set()
    for site in chaos.sites(phases, undo):
        tag = (site[1], site[2])
        if tag in wanted and tag not in seen:
            seen.add(tag)
            out.append(site)
    assert seen == set(wanted), f"missing boundaries: {set(wanted) - seen}"
    return out


@pytest.mark.parametrize("scenario,wanted", [
    ("five example emails", [("create_event", "before"), ("create_event", "after"), ("send_reply", "after"),
                             ("after_record:send_reply", "record"), ("mark_processed", "before")]),
    ("negotiation: offer, hold, pick", [("place_hold", "after"), ("send_reply", "before"),
                                        ("confirm_hold", "after"), ("release_hold", "before")]),
    ("stranger: ask the owner, BOOK", [("send_to_owner", "after"), ("create_event", "after")]),
])
def test_crashing_at_a_boundary_ends_where_a_clean_run_ends(scenario, wanted):
    phases = chaos.SCENARIOS[scenario]
    want = chaos.baseline(phases, 0)
    for site in pick(phases, 0, wanted):
        outcome = chaos.crash_case(scenario, phases, 0, site, want)
        assert outcome.ok, (outcome.site, outcome.problems)


def test_lost_answers_and_503s_do_nothing_twice():
    phases = chaos.SCENARIOS["negotiation: offer, hold, pick"]
    want = chaos.baseline(phases, 0)
    for site in pick(phases, 0, [("send_reply", "before"), ("place_hold", "before"), ("confirm_hold", "before")]):
        for kind in ("503", "lost_response"):
            if kind == "lost_response" and site[1] == "confirm_hold":
                continue
            outcome = chaos.fault_case("negotiation", phases, 0, site, kind, want)
            assert outcome.ok, (kind, outcome.site, outcome.problems)


def test_nothing_happens_after_stop_in_either_mode():
    for undo in (0, 1):
        phases = chaos.SCENARIOS["five example emails"]
        want = chaos.baseline(phases, undo)
        for site in pick(phases, undo, [("create_event", "before"), ("send_reply", "before")]):
            outcome = chaos.stop_case("examples", phases, undo, site, want)
            assert outcome.ok, (undo, outcome.site, outcome.problems)


def test_partial_failure_and_retry_budget():
    for outcome in (chaos.partial_failure(), chaos.retry_budget()):
        assert outcome.ok, (outcome.test, outcome.problems)


def test_results_file_is_committed_and_all_pass():
    results = Path(__file__).parent / "chaos" / "RESULTS.md"
    text = results.read_text()
    assert "failed **0**" in text and "Duplicate sends found: **0**" in text
