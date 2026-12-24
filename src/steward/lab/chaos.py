"""Chaos suite: crash, fail and stop the agent at every side-effect boundary, then check the damage.

For each scenario, a clean run gives the expected end state (what was sent, what is on the
calendar, what the ledger says). Then, for every place a side effect happens:

- **crash**: the process dies before the call, after the call (landed, result not recorded) or
  after the result was recorded; Steward is started again until it settles. The end state must
  equal the clean one: no email sent twice or lost, no event booked twice or lost, no dangling
  journal entry, no plan left open.
- **transient faults**: a 503, a dropped answer after the call went through, a 429, a refused
  connection, a timeout and a hang longer than the per-call timeout. Retries must make the end
  state equal to the clean one in the same run, and a lost answer must not become a second email.
- **stop**: Stop is pressed right after the call. No send and no calendar change may happen after
  it (on a soft stop, cancelled emails still get the NeedsYou label), a run while Stop is engaged
  must touch nothing, and after Resume nothing is ever duplicated.

Mock mode only. `python -m steward chaos` runs it and writes tests/chaos/RESULTS.md.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, TextIO

from .. import faults
from ..safety import release
from ..config import Settings
from ..faults import FaultPlan, InjectedCrash, Rule
from ..mockmail import drop, make_eml

ROOT = Path(__file__).resolve().parents[3]
NOW = "2026-11-30T08:20:00-08:00"
OUTWARD_CALLS = {"send_reply", "send_to_owner", "create_event", "update_event", "delete_event", "place_hold",
                 "confirm_hold", "release_hold", "add_work_block"}


# Every case is compared with a clean run in another folder, as if both were the same install, so they
# share one question key (ask.py): otherwise the question ids, and with them the subjects, would differ.
CHAOS_QUESTION_KEY = "c4a05" * 12 + "c4a0"


def chaos_settings(base: Path, undo_seconds: int = 0) -> Settings:
    inbox = base / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (base / "state").mkdir(parents=True, exist_ok=True)
    key = base / "state" / "question_key"
    if not key.exists():
        key.write_text(CHAOS_QUESTION_KEY + "\n")
    return Settings(mode="mock", llm="mock", owner_email="owner@example.com", allowlist=[], allow_owner_domain=True,
                    trace_dir=base / "traces", state_dir=base / "state", stop_file=base / "state" / "STOP",
                    mock_inbox_dir=inbox, mock_calendar_file=ROOT / "examples" / "calendar.json", mock_now=NOW,
                    undo_seconds=undo_seconds, retry_base_seconds=0.0, retry_cap_seconds=0.05,
                    call_timeout_seconds=0.5, egress_enforce=False,
                    quiet_hours="")  # the clock is 8:20 AM, inside the default quiet hours; this suite tests crashes


# --- scenarios --------------------------------------------------------------------------------
def _examples(s: Settings) -> None:
    for path in sorted((ROOT / "examples" / "inbox").glob("*.eml")):
        shutil.copy(path, s.mock_inbox_dir / path.name)


def _ask_saturday(s: Settings) -> None:
    drop(s.mock_inbox_dir, "10-request", make_eml("alex@example.com", "Sync", "Could we meet Saturday December 5 at 3pm?",
                                                 "<n1@example.com>", name="Alex Kim"))


def _pick_second(s: Settings) -> None:
    from ..ledger import Ledger

    records = list(Ledger(s.state_dir).negotiations.values())
    if not records:  # phase 1 was stopped before it offered times: nothing to answer
        return
    record = records[0]
    drop(s.mock_inbox_dir, "11-pick", make_eml("alex@example.com", "Re: Sync", "The second one works for me.",
                                              "<n2@example.com>", record["thread_ids"][-1], name="Alex Kim"))


def _stranger(s: Settings) -> None:
    drop(s.mock_inbox_dir, "20-stranger", make_eml("sam@outside.example.org", "Coffee",
                                                  "Could we meet Thursday December 3 at 2pm for 30 minutes?",
                                                  "<s1@outside.example.org>", name="Sam Lee"))


def _owner_books(s: Settings) -> None:
    from ..ask import write_mock_answer
    from ..ledger import Ledger

    questions = list(Ledger(s.state_dir).questions)
    if questions:  # none if phase 1 was stopped before the question went out
        write_mock_answer(s, questions[0], "BOOK")


SCENARIOS: dict[str, list[Callable[[Settings], None]]] = {
    "five example emails": [_examples],
    "negotiation: offer, hold, pick": [_ask_saturday, _pick_second],
    "stranger: ask the owner, BOOK": [_stranger, _owner_books],
}


# --- state ------------------------------------------------------------------------------------
def snapshot(s: Settings) -> dict:
    from email import message_from_bytes

    from ..journal import Journal
    from ..ledger import Ledger

    sends = []
    for path in sorted((s.state_dir / "outbox").glob("*.eml")):
        msg = message_from_bytes(path.read_bytes())
        sends.append((str(msg["To"]), str(msg["Subject"]), str(msg.get("X-Steward-Key", ""))))
    created = s.state_dir / "mock_calendar_created.json"
    events = []
    for e in json.loads(created.read_text()) if created.exists() else []:
        events.append((e["id"], e["start"], e["end"], e.get("steward", "booking"), e.get("status", "confirmed"),
                       tuple(e.get("attendees", []))))
    ledger = Ledger(s.state_dir)
    mbox = s.state_dir / "mock_mailbox.json"
    mailbox = json.loads(mbox.read_text()) if mbox.exists() else {"labels": {}, "processed": []}
    journal = Journal(s.state_dir)
    return {
        "sends": sorted(sends), "events": sorted(events),
        "negotiations": sorted(r["state"] for r in ledger.negotiations.values()),
        "bookings": sorted(r.get("status", "") for r in ledger.bookings.values()),
        "questions": sorted(str(q.get("status", q.get("answer", ""))) for q in ledger.questions.values()),
        "processed": sorted(mailbox.get("processed", [])),
        "labels": {k: sorted(v) for k, v in sorted(mailbox.get("labels", {}).items())},
        "dangling": len(journal.dangling()), "open_plans": len(journal.plans()),
    }


def duplicates(snap: dict) -> list[str]:
    keys = [k for _, _, k in snap["sends"] if k]
    dup = sorted({k for k in keys if keys.count(k) > 1})
    ids = [e[0] for e in snap["events"]]
    return [f"send {k} x{keys.count(k)}" for k in dup] + [f"event {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]


def diff(want: dict, got: dict,
         fields: Iterable[str] = ("sends", "events", "negotiations", "bookings", "questions", "processed", "labels")) -> list[str]:
    out = []
    for name in fields:
        if want[name] != got[name]:
            out.append(f"{name}: expected {want[name]!r}, got {got[name]!r}")
    if got["dangling"]:
        out.append(f"{got['dangling']} journal intents left dangling")
    if got["open_plans"]:
        out.append(f"{got['open_plans']} plans left open")
    return out


# --- running ----------------------------------------------------------------------------------
def _run(s: Settings, plan: FaultPlan | None = None) -> tuple[dict | None, str]:
    from ..agent import run_once

    faults.activate(plan)
    try:
        return run_once(s, echo=None), ""
    except InjectedCrash as exc:
        return None, str(exc)
    finally:
        faults.activate(None)


Phases = list[Callable[[Settings], None]]
Site = tuple[int, str, str, int]  # phase, method, point, occurrence


def sites(phases: Phases, undo_seconds: int) -> list[Site]:
    """Every side-effect boundary of a clean run: (phase, method, point, occurrence)."""
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        s = chaos_settings(Path(tmp), undo_seconds)
        for index, phase in enumerate(phases):
            phase(s)
            recorder = Recorder()
            _run(s, recorder)
            seen: dict[tuple[str, str], int] = {}
            for method, point in recorder.calls:
                n = seen.get((method, point), 0)
                seen[(method, point)] = n + 1
                out.append((index, method, point, n))
    return out


class Recorder(FaultPlan):
    """A plan with no faults that writes down every boundary it passes."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, str]] = []

    def fire(self, method: str, point: str) -> None:
        if method in faults.MUTATING:
            self.calls.append((method, point))
        elif method.startswith("after_record:"):
            self.calls.append((method, "record"))


@dataclass
class Outcome:
    scenario: str
    test: str
    site: str
    ok: bool
    problems: list[str] = field(default_factory=list)
    restarts: int = 0
    retries: int = 0
    reconciled: int = 0


def _count_events(s: Settings, kind: str) -> int:
    n = 0
    for trace in s.trace_dir.glob("*.jsonl"):
        for line in trace.read_text().splitlines():
            if f'"type": "{kind}"' in line or f'"type":"{kind}"' in line:
                n += 1
    return n


def crash_case(name: str, phases: Phases, undo: int, site: Site, want: list[dict]) -> Outcome:
    phase_no, method, point, n = site
    label = f"phase {phase_no + 1}: crash {'after ' + method.split(':', 1)[1] + ' was recorded' if point == 'record' else point + ' ' + method} (#{n + 1})"
    with tempfile.TemporaryDirectory() as tmp:
        s = chaos_settings(Path(tmp), undo)
        restarts = 0
        problems = []
        for index, phase in enumerate(phases):
            phase(s)
            if index != phase_no:
                _run(s)
                continue
            rule = (Rule(method, "crash", after=n, times=1, point="before") if point == "record"
                    else Rule(method, "crash", after=n, times=1, point=point))
            plan = FaultPlan([rule], stop_file=s.stop_file)
            _, crashed = _run(s, plan)
            if not crashed:
                problems.append("the crash point was never reached")
            for _ in range(3):  # start again until nothing is left to do
                restarts += 1
                _run(s)
                snap = snapshot(s)
                if not snap["dangling"] and not snap["open_plans"]:
                    break
        got = snapshot(s)
        problems += duplicates(got) + diff(want[len(phases) - 1], got)
        return Outcome(name, "crash", label, not problems, problems, restarts, _count_events(s, "retry"),
                       _count_events(s, "reconcile") + _count_events(s, "resume"))


def fault_case(name: str, phases: Phases, undo: int, site: Site, kind: str, want: list[dict]) -> Outcome:
    phase_no, method, point, n = site
    label = f"phase {phase_no + 1}: {kind} on {method} (#{n + 1})"
    with tempfile.TemporaryDirectory() as tmp:
        s = chaos_settings(Path(tmp), undo)
        for index, phase in enumerate(phases):
            phase(s)
            plan = FaultPlan([Rule(method, kind, after=n, times=1, seconds=1.5)], stop_file=s.stop_file) \
                if index == phase_no else None
            _run(s, plan)
        got = snapshot(s)
        retries, reconciled = _count_events(s, "retry"), _count_events(s, "reconcile")
        problems = duplicates(got) + diff(want[len(phases) - 1], got)
        if kind == "lost_response" and not (retries or reconciled):
            problems.append("the lost answer was neither retried nor found to have landed")
        elif kind != "lost_response" and not retries:
            problems.append("no retry was recorded")
        return Outcome(name, kind, label, not problems, problems, 0, retries, reconciled)


def stop_case(name: str, phases: Phases, undo: int, site: Site, want: list[dict]) -> Outcome:
    phase_no, method, point, n = site
    label = f"phase {phase_no + 1}: Stop pressed after {method} (#{n + 1})"
    with tempfile.TemporaryDirectory() as tmp:
        s = chaos_settings(Path(tmp), undo)
        problems = []
        for index, phase in enumerate(phases):
            phase(s)
            if index != phase_no:
                _run(s)
                continue
            plan = FaultPlan([Rule(method, "stop", after=n, times=1, point="after")], stop_file=s.stop_file)
            _run(s, plan)
            late = [m for m in plan.after_stop if m in OUTWARD_CALLS]
            if late:
                problems.append(f"after Stop: {', '.join(late)}")
            idle = Recorder()
            _run(s, idle)  # while Stop is engaged
            if idle.calls:
                problems.append(f"a run while stopped made {len(idle.calls)} calls")
            release(s.stop_file)  # Resume
            break
        for phase in phases[phase_no + 1:]:
            phase(s)
            _run(s)
        _run(s)
        got = snapshot(s)
        problems += duplicates(got)
        sent_ok = set(want[len(phases) - 1]["sends"])
        extra = [x for x in got["sends"] if x not in sent_ok and x[2]]
        if extra:
            problems.append(f"sent something the clean run never sent: {extra}")
        if got["dangling"]:
            problems.append(f"{got['dangling']} journal intents left dangling")
        return Outcome(name, "stop", label, not problems, problems)


def baseline(phases: Phases, undo: int) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        s = chaos_settings(Path(tmp), undo)
        snaps = []
        for phase in phases:
            phase(s)
            _run(s)
            snaps.append(snapshot(s))
        return snaps


def partial_failure() -> Outcome:
    """The event is created and the confirmation reply keeps failing (500 on every attempt)."""
    with tempfile.TemporaryDirectory() as tmp:
        s = chaos_settings(Path(tmp))
        _examples(s)
        plan = FaultPlan([Rule("send_reply", "500", times=0)], stop_file=s.stop_file)
        _run(s, plan)
        first = snapshot(s)
        _run(s)  # the next start
        got = snapshot(s)
        problems = duplicates(got)
        booking = [e for e in got["events"] if e[3] == "booking"]
        if len(booking) != 1:
            problems.append(f"expected the one booking, got {len(booking)}")
        if got["sends"] or first["sends"]:
            problems.append("a reply went out although every attempt failed")
        needs = [m for m, labels in got["labels"].items() if any(x.endswith("NeedsYou") for x in labels)]
        if "01-meeting-free.eml" not in needs:
            problems.append("the booking email was not labelled NeedsYou")
        if [e for e in got["events"] if e[3] == "hold"]:
            problems.append("the holds of the offer that never went out were not released on the next start")
        if got["sends"]:
            problems.append("the next start sent something")
        return Outcome("five example emails", "partial failure",
                       "every reply attempt returned 500 (the booking and three holds were already made)",
                       not problems, problems, 1, _count_events(s, "retry"))


def retry_budget() -> Outcome:
    with tempfile.TemporaryDirectory() as tmp:
        s = chaos_settings(Path(tmp))
        s.max_retries_per_run = 2
        _examples(s)
        plan = FaultPlan([Rule("*", "503", times=0)], stop_file=s.stop_file)
        summary, _ = _run(s, plan)
        got = snapshot(s)
        problems = []
        if not summary or summary.get("status") != "killed":
            problems.append(f"expected the retries breaker to stop the run, status {summary and summary.get('status')}")
        info = json.loads(s.stop_file.read_text()) if s.stop_file.exists() else {}
        if info.get("source") != "breaker:retries":
            problems.append(f"stopped by {info.get('source')!r}, not the retries breaker")
        if got["sends"] or got["events"]:
            problems.append("something went out")
        return Outcome("five example emails", "retry budget", "503 on every call, budget 2 retries",
                       not problems, problems, 0, _count_events(s, "retry"))


def run_suite(undo_modes: Iterable[int] = (0,), kinds: Iterable[str] = ("503", "lost_response"),
              echo: TextIO | None = None, quick: bool = False) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for undo in undo_modes:
        for name, phases in SCENARIOS.items():
            title = name + (f" (undo window {undo}s)" if undo else "")
            want = baseline(phases, undo)
            if duplicates(want[-1]):
                raise AssertionError(f"{title}: the clean run itself has duplicates")
            all_sites = sites(phases, undo)
            if quick:
                all_sites = all_sites[::3]
            for site in all_sites:
                outcomes.append(crash_case(title, phases, undo, site, want))
                _say(echo, outcomes[-1])
            calls = [x for x in all_sites if x[2] == "before"]
            for site in calls:
                outcomes.append(stop_case(title, phases, undo, site, want))
                _say(echo, outcomes[-1])
                for kind in kinds:
                    if kind == "lost_response" and site[1] not in ("send_reply", "send_to_owner", "create_event",
                                                                   "place_hold"):
                        continue
                    outcomes.append(fault_case(title, phases, undo, site, kind, want))
                    _say(echo, outcomes[-1])
            if not undo and name == "five example emails":
                send = next(x for x in calls if x[1] == "send_reply")
                for kind in ("429", "network", "timeout", "hang"):
                    outcomes.append(fault_case(title, phases, undo, send, kind, want))
                    _say(echo, outcomes[-1])
    outcomes.append(partial_failure())
    _say(echo, outcomes[-1])
    outcomes.append(retry_budget())
    _say(echo, outcomes[-1])
    return outcomes


def _say(echo, outcome: Outcome) -> None:
    if echo is not None:
        mark = "ok  " if outcome.ok else "FAIL"
        print(f"{mark} {outcome.scenario} | {outcome.test} | {outcome.site}"
              + ("" if outcome.ok else f" -> {'; '.join(outcome.problems)}"), file=echo, flush=True)


def results_markdown(outcomes: list[Outcome], seconds: float) -> str:
    by: dict[tuple[str, str], list[Outcome]] = {}
    for o in outcomes:
        by.setdefault((o.scenario, o.test), []).append(o)
    failed = [o for o in outcomes if not o.ok]
    lines = [
        "# Chaos suite results",
        "",
        "Generated by `python -m steward chaos` (mock mode, no keys). Every row crashes, fails or stops",
        "Steward at each side-effect boundary of a scenario, starts it again, and compares the end",
        "state with a clean run: what was sent (by idempotency key), the calendar, the ledger, the",
        "processed and labelled emails, and the journal. See `src/steward/lab/chaos.py` for the checks.",
        "",
        f"- Cases: **{len(outcomes)}**, passed **{len(outcomes) - len(failed)}**, failed **{len(failed)}**",
        f"- Duplicate sends found: **{sum('send ' in p for o in outcomes for p in o.problems)}**; "
        f"duplicate events: **{sum(p.startswith('event ') for o in outcomes for p in o.problems)}**; "
        f"actions after Stop: **{sum(p.startswith('after Stop') for o in outcomes for p in o.problems)}**",
        f"- {seconds:.0f} s",
        "",
        "| Scenario | Test | Cases | Passed | Restarts | Retries | Reconciled or resumed |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for (scenario, test), group in by.items():
        lines.append(f"| {scenario} | {test} | {len(group)} | {sum(o.ok for o in group)} | "
                     f"{sum(o.restarts for o in group)} | {sum(o.retries for o in group)} | "
                     f"{sum(o.reconciled for o in group)} |")
    lines += ["", "## Every case", "", "| Scenario | Test | Where | Result |", "|---|---|---|---|"]
    for o in outcomes:
        lines.append(f"| {o.scenario} | {o.test} | {o.site} | {'pass' if o.ok else 'FAIL: ' + '; '.join(o.problems)} |")
    lines += ["", "## What the tests mean", "",
              "- **crash**: `InjectedCrash` (a BaseException) is raised before the call, after the call landed but",
              "  before its result was recorded, or after the record. Steward is then started again (up to three",
              "  times) and must end exactly where a clean run ends.",
              "- **503**, **429**, **network**, **timeout**: the call fails once with that error; the retry",
              "  (backoff with full jitter) must finish the job in the same run.",
              "- **hang**: the call blocks for 1.5 s; the 0.5 s per-call timeout cuts it off and the retry finishes.",
              "  The abandoned call may still land later, which the idempotency key covers.",
              "- **lost_response**: the call goes through and the connection drops before the answer. Before",
              "  retrying a send, Steward looks for its Message-ID in the Sent folder; calendar calls are",
              "  idempotent by event id. Either way nothing is done twice.",
              "- **stop**: Stop is pressed right after the call. No send or calendar change may follow (cancelled",
              "  emails still get the NeedsYou label on a soft stop), a run while stopped makes no call at all,",
              "  and after Resume nothing is sent that a clean run would not send, and nothing twice.",
              "- **partial failure**: the event is created and every attempt to send the confirmation fails.",
              "  Steward stops that plan, labels the email NeedsYou for the owner and does not try again on",
              "  its own. The holds placed for an offer that never went out are released on the next start.",
              "- **retry budget**: with every call failing, the `retries` breaker engages the kill switch.",
              "",
              "Limits: the faults are injected in mock mode. With real Gmail, finding a send after a lost answer",
              "relies on Gmail keeping the Message-ID Steward sets and on its `rfc822msgid:` search.", ""]
    return "\n".join(lines)


def main(out: Path | None, quick: bool = False, echo: TextIO | None = None) -> int:
    started = time.time()
    outcomes = run_suite(undo_modes=(0,) if quick else (0, 1), echo=echo, quick=quick)
    text = results_markdown(outcomes, time.time() - started)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
    return 0 if all(o.ok for o in outcomes) else 1
