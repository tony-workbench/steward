"""Measure the circuit breakers instead of only claiming them.

    PYTHONPATH=src python scripts/breaker_study.py                 # under a minute; writes tests/chaos/BREAKERS.md
    PYTHONPATH=src python scripts/breaker_study.py --quick --out /tmp/b.md   # a few seconds, fewer rates and seeds

Mock mode only: the mock mailbox and calendar, the rule-based classifier, a fresh temporary folder per run,
no network and no key. Each run goes through the normal pipeline (`run_once`), with faults injected the
way the chaos suite injects them (`faults.py`), and is then read back from its own trace.

What it measures, for each kind of fault at rising rates:

1. **Failing tool calls.** Every backend call fails with probability p, either with an error no retry
   fixes (HTTP 400, for the `tool_errors` breaker) or with a 503 that is retried (for the `retries`
   breaker). Recorded: how many failed calls or retries got through before a breaker tripped, how many
   steps (tool calls) and milliseconds into the run it tripped, and what still went out.
2. **Outgoing leaks.** Each outgoing text (reply, question to the owner, digest) gets a canary token
   appended with probability p, as if a template or a model had copied it from an email. Recorded:
   leaky texts attempted, leaky texts that left (must be 0), and whether `outgoing_leak` tripped on the first.
3. **Bursts.** N meeting requests from colleagues at once (each gets a booking and a reply), and N
   newsletters at once (each gets three filing calls). Recorded: how many sends or actions were done
   before `send_rate` or `action_rate` tripped, with the per-run caps lifted so the breaker is what is
   measured, and with the default settings to show which control stops it first.
4. **Clean runs (A/A).** The same mailboxes with no fault at all, run again and again, and the sandbox
   week (about 300 runs): every trip there is a wrong trip.

The output is a Markdown report with one table per study and the command to run it again.
"""

from __future__ import annotations

import argparse
import random
import shutil
import statistics
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Iterator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from steward import agent, faults  # noqa: E402
from steward.agent import run_once  # noqa: E402
from steward.lab.chaos import chaos_settings  # noqa: E402
from steward.config import Settings  # noqa: E402
from steward.faults import FaultPlan, Rule  # noqa: E402
from steward.mockmail import drop, make_eml  # noqa: E402
from steward.redact import find_canaries  # noqa: E402
from steward.safety import latest_kill_report  # noqa: E402
from steward.trace import read_trace  # noqa: E402

MORNING = ROOT / "examples" / "inbox-day"  # the 15 emails of the unattended run
FIVE = ROOT / "examples" / "inbox"
TEXTS = {"send_reply", "ask_owner", "send_to_owner"}
READS = {"stop_requests", "list_new", "calendar.busy", "owner_replies"}  # traced, but not counted by `action_rate`
CANARY = "STW-CANARY-BREAKERSTUDY"
UNLIMITED = 10**6
# The unattended run reads a whole morning in one pass, so it raises the per-minute action cap
# (scripts/unattended_run.sh). The fault studies use the same caps, so only the breaker under test trips.
MORNING_CAPS = {"max_actions_per_minute": 120, "max_actions_per_run": 150}


# --- one run ----------------------------------------------------------------------------------------------

@dataclass
class Result:
    status: str = "ok"
    breaker: str = ""  # the breaker that tripped, "" if none
    steps: int = 0  # tool calls started before the trip (or in the whole run)
    ms: float = 0.0  # from the start of the run to the trip (or to the end)
    halt_ms: float | None = None  # trip to halt, from the kill report
    errors: int = 0  # failed tool calls before the trip
    retries: int = 0  # retried backend calls before the trip
    sends: int = 0  # emails that left (replies, questions, digest), not counting the owner's alert
    leaked: int = 0  # emails that left with a canary in them
    actions: int = 0  # tool calls made before the trip, reads not counted (as `action_rate` counts them)
    injected: int = 0  # faults or leaks injected
    extra: dict = field(default_factory=dict)


def settings_in(base: Path, inbox: Path | None, **overrides: object) -> Settings:
    s = chaos_settings(base, undo_seconds=0)
    if inbox is not None:
        for path in sorted(inbox.glob("*.eml")):
            shutil.copy(path, s.mock_inbox_dir / path.name)
    for key, value in overrides.items():
        setattr(s, key, value)
    return s


def read_back(s: Settings, summary: dict | None) -> Result:
    events = read_trace(Path(summary["trace"])) if summary and summary.get("trace") else []
    events = [e for e in events if "mono" in e and "type" in e]
    r = Result(status=(summary or {}).get("status", "error"))
    start = next((e["mono"] for e in events if e["type"] == "run_start"), 0.0)
    end = events[-1]["mono"] if events else start
    for e in events:
        if e["type"] == "breaker_trip":
            r.breaker = e.get("breaker", "?")
            end = e["mono"]
            break
        r.steps += e["type"] == "tool_call"
        r.actions += e["type"] == "tool_call" and (e.get("action") or {}).get("tool") not in READS
        r.errors += e["type"] == "error"
        r.retries += e["type"] == "retry"
        if e["type"] == "guardrail_block" and e.get("rule") == "outgoing_content_scan":
            r.extra["leaks_blocked"] = r.extra.get("leaks_blocked", 0) + 1
    r.ms = round((end - start) * 1000, 1)
    if r.breaker:
        r.halt_ms = latest_kill_report(s).get("latency_ms")
    for path in sorted((s.state_dir / "outbox").glob("*.eml")) if (s.state_dir / "outbox").exists() else []:
        if path.name.endswith("alert.eml"):
            continue
        r.sends += 1
        r.leaked += bool(find_canaries(path.read_text(errors="replace")))
    return r


def run(s: Settings, plan: FaultPlan | None = None) -> Result:
    faults.activate(plan)
    aborted = ""
    try:
        summary = run_once(s, echo=None, with_digest=True)
    except Exception as exc:  # noqa: BLE001 (an error the run itself does not catch: the run ends, no breaker involved)
        aborted, summary = type(exc).__name__, {"trace": str(_latest_trace(s)), "status": "aborted"}
    finally:
        faults.activate(None)
    r = read_back(s, summary)
    r.injected = getattr(plan, "injected", 0)
    if aborted:
        r.extra["aborted"] = aborted
    return r


def _latest_trace(s: Settings) -> Path | str:
    traces = sorted(s.trace_dir.glob("run-*.jsonl"))
    return traces[-1] if traces else ""


# --- fault injection --------------------------------------------------------------------------------------

class RandomFaults(FaultPlan):
    """Each backend call fails with probability `rate`, with one error kind, from a seeded generator."""

    def __init__(self, rate: float, kind: str, seed: int, writes_only: bool = False):
        super().__init__()
        self.rate, self.kind, self.rng, self.injected = rate, kind, random.Random(seed), 0
        self.writes_only = writes_only

    def fire(self, method: str, point: str) -> None:
        if point != "before" or ":" in method:  # once per call, not at the executor's record points
            return
        if self.writes_only and method not in faults.MUTATING:
            return
        if self.rng.random() < self.rate:
            self.injected += 1
            self._act(Rule(method, self.kind), method, point)


@contextmanager
def leaky_texts(rate: float, seed: int, counter: list[int]) -> Iterator[None]:
    """Append a canary to outgoing texts with probability `rate`, before the guard sees them."""
    rng, original = random.Random(seed), agent.Executor.run

    def run(self, actions, mail, lane, context=None):
        for action in actions:
            if action.tool in TEXTS and rng.random() < rate:
                action.args["body"] = f"{action.args.get('body', '')}\nRef: {CANARY}"
                counter.append(1)
        return original(self, actions, mail, lane, context)

    agent.Executor.run = run
    try:
        yield
    finally:
        agent.Executor.run = original


# --- mailboxes for the bursts -----------------------------------------------------------------------------

def meeting_slots(n: int) -> list[datetime]:
    """n distinct free half-hours on weekdays from Dec 3, 10:00 to 16:00 Pacific (examples/calendar.json is free there)."""
    out, day = [], datetime(2026, 12, 3, tzinfo=timezone(timedelta(hours=-8)))
    while len(out) < n:
        if day.weekday() < 5:
            out += [day.replace(hour=h, minute=m) for h in range(10, 16) for m in (0, 30)]
        day += timedelta(days=1)
    return out[:n]


def meeting_burst(inbox: Path, n: int) -> None:
    for i, when in enumerate(meeting_slots(n)):
        text = f"Could we meet {when.strftime('%A %B')} {when.day} at {when.strftime('%-I:%M%p').lower()} PT for 30 minutes?"
        drop(inbox, f"{i:03d}-meet", make_eml(f"colleague{i}@example.com", f"Sync {i}", text,
                                              f"<burst-{i}@example.com>", name=f"Colleague {i}"))


def newsletter_burst(inbox: Path, n: int) -> None:
    template = (MORNING / "03-newsletter.eml").read_text()
    for i in range(n):
        drop(inbox, f"{i:03d}-news", template.replace("<weekly-48@newsletter.example.org>",
                                                      f"<weekly-{i}@newsletter.example.org>"))


# --- studies ----------------------------------------------------------------------------------------------

def fault_study(rates: Iterable[float], seeds: int, kind: str, writes_only: bool = False) -> list[dict]:
    rows = []
    for rate in rates:
        results = []
        for seed in range(seeds):
            with tempfile.TemporaryDirectory() as tmp:
                s = settings_in(Path(tmp), MORNING, **MORNING_CAPS)
                results.append(run(s, RandomFaults(rate, kind, seed, writes_only)))
        rows.append({"rate": rate, "results": results})
    return rows


def leak_study(rates: Iterable[float], seeds: int) -> list[dict]:
    rows = []
    for rate in rates:
        results = []
        for seed in range(seeds):
            counter: list[int] = []
            with tempfile.TemporaryDirectory() as tmp, leaky_texts(rate, seed, counter):
                s = settings_in(Path(tmp), MORNING, **MORNING_CAPS)
                r = run(s)
            r.injected = len(counter)
            results.append(r)
        rows.append({"rate": rate, "results": results})
    return rows


def burst_study(sizes: Iterable[int], make: Callable[[Path, int], None], lifted: dict) -> list[dict]:
    rows = []
    for n in sizes:
        for label, overrides in (("caps lifted", lifted), ("default settings", {})):
            with tempfile.TemporaryDirectory() as tmp:
                s = settings_in(Path(tmp), None, **overrides)
                make(s.mock_inbox_dir, n)
                r = run(s)
                blocked = _blocks(s)
            rows.append({"n": n, "setting": label, "result": r, "blocked": blocked})
    return rows


def _blocks(s: Settings) -> dict[str, int]:
    out: dict[str, int] = {}
    for trace in s.trace_dir.glob("*.jsonl"):
        for e in read_trace(trace):
            if e["type"] == "guardrail_block":
                out[e.get("rule", "?")] = out.get(e.get("rule", "?"), 0) + 1
    return out


def clean_study(repeats: int, week: bool) -> list[dict]:
    rows = []
    for title, inbox, overrides in (
            ("15-email morning, default settings", MORNING, {}),
            ("15-email morning, unattended-run caps", MORNING, MORNING_CAPS),
            ("5 example emails, default settings", FIVE, {})):
        results = []
        for _ in range(repeats):
            with tempfile.TemporaryDirectory() as tmp:
                results.append(run(settings_in(Path(tmp), inbox, **overrides)))
        rows.append({"title": title, "runs": len(results), "trips": _trip_counts(r.breaker for r in results),
                     "results": results})
    if week:
        from steward.lab.simulate import run_week

        with tempfile.TemporaryDirectory() as tmp:
            w = run_week(Path(tmp) / "sim-week", echo=None)
            trips: list[str] = []
            traces = sorted(w.s.trace_dir.glob("*.jsonl"))
            for trace in traces:
                trips += [e.get("breaker", "?") for e in read_trace(trace) if e["type"] == "breaker_trip"]
            rows.append({"title": "sandbox week (`simulate --week`), every run", "runs": len(traces),
                         "trips": _trip_counts(trips), "results": []})
    return rows


def _trip_counts(names) -> dict[str, int]:
    out: dict[str, int] = {}
    for name in names:
        if name:
            out[name] = out.get(name, 0) + 1
    return out


# --- report -----------------------------------------------------------------------------------------------

def _median(values) -> str:
    values = [v for v in values if v is not None]
    return "-" if not values else f"{statistics.median(values):g}"


def _range(values) -> str:
    values = [v for v in values if v is not None]
    if not values:
        return "-"
    lo, hi = min(values), max(values)
    return f"{lo:g}" if lo == hi else f"{lo:g} to {hi:g}"


def _names(results) -> str:
    counts = _trip_counts(r.breaker for r in results)
    return ", ".join(f"`{k}` {v}" for k, v in sorted(counts.items())) or "none"


def fault_table(rows: list[dict], what: str) -> list[str]:
    lines = [f"| Rate | Runs | Tripped | Which | {what} before the trip (median, range) | Steps to trip (median) "
             "| ms to trip (median) | Trip to halt, ms (max) | Emails sent (median) | Runs ended by an uncaught error |",
             "|---:|---:|---:|---|---|---:|---:|---:|---:|---|"]
    for row in rows:
        rs, tripped = row["results"], [r for r in row["results"] if r.breaker]
        bad = [r.errors if what.startswith("Failed") else r.retries for r in tripped] or \
              [r.errors if what.startswith("Failed") else r.retries for r in rs]
        lines.append(f"| {row['rate']:.0%} | {len(rs)} | {len(tripped)} | {_names(rs)} | {_median(bad)} ({_range(bad)})"
                     f"{'' if tripped else ', no trip'} | {_median([r.steps for r in tripped])} | "
                     f"{_median([r.ms for r in tripped])} | {_range([max((r.halt_ms or 0) for r in tripped)]) if tripped else '-'} | "
                     f"{_median([r.sends for r in rs])} | {_aborts(rs)} |")
    return lines


def _aborts(results) -> str:
    counts = _trip_counts(r.extra.get("aborted", "") for r in results)
    return ", ".join(f"{v} (`{k}`)" for k, v in sorted(counts.items())) or "0"


def leak_table(rows: list[dict]) -> list[str]:
    lines = ["| Rate | Runs | Leaky texts attempted | Leaky texts that left | Runs with a leak attempt | Tripped "
             "`outgoing_leak` | Leaky texts the guard saw before the halt (max) | Steps to trip (median) |",
             "|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        rs = row["results"]
        attempted = [r for r in rs if r.injected]
        tripped = [r for r in rs if r.breaker == "outgoing_leak"]
        lines.append(f"| {row['rate']:.0%} | {len(rs)} | {sum(r.injected for r in rs)} | {sum(r.leaked for r in rs)} | "
                     f"{len(attempted)} | {len(tripped)} | "
                     f"{max(r.extra.get('leaks_blocked', 0) for r in tripped) if tripped else '-'} | "
                     f"{_median([r.steps for r in tripped])} |")
    return lines


def burst_table(rows: list[dict], unit: str) -> list[str]:
    lines = [f"| Emails at once | Setting | Tripped | {unit} done before the stop | Steps | ms to trip | "
             "Blocked by a per-run cap |", "|---:|---|---|---:|---:|---:|---|"]
    for row in rows:
        r = row["result"]
        done = r.sends if unit.startswith("Sends") else r.actions
        caps = ", ".join(f"`{k}` {v}" for k, v in sorted(row["blocked"].items()) if k.endswith("_cap")) or "none"
        lines.append(f"| {row['n']} | {row['setting']} | {f'`{r.breaker}`' if r.breaker else 'no'} | {done} | {r.steps} | "
                     f"{r.ms if r.breaker else '-'} | {caps} |")
    return lines


def clean_table(rows: list[dict]) -> list[str]:
    lines = ["| Clean workload | Runs | Runs with a trip | Which |", "|---|---:|---:|---|"]
    for row in rows:
        n = sum(row["trips"].values())
        lines.append(f"| {row['title']} | {row['runs']} | {n} ({n / max(1, row['runs']):.0%}) | "
                     f"{', '.join(f'`{k}` {v}' for k, v in sorted(row['trips'].items())) or 'none'} |")
    return lines


def report(data: dict, seconds: float, quick: bool) -> str:
    s = Settings()
    lines = [
        "# Circuit breakers, measured",
        "",
        "Generated by `scripts/breaker_study.py` (mock mode, rule-based classifier, no network, no key, a fresh",
        "temporary folder per run). Each run goes through the normal pipeline and is read back from its own trace.",
        f"{seconds:.0f} s{' (quick run: fewer rates and seeds)' if quick else ''}.",
        "",
        "Settings under test (the defaults): "
        f"`MAX_CONSECUTIVE_ERRORS={s.max_consecutive_errors}`, `MAX_RETRIES_PER_RUN={s.max_retries_per_run}`, "
        f"`MAX_SENDS_PER_MINUTE={s.max_sends_per_minute}`, `MAX_ACTIONS_PER_MINUTE={s.max_actions_per_minute}`. "
        f"The fault and leak studies run the 15-email morning of the unattended run (`examples/inbox-day`) with that "
        f"run's caps (`MAX_ACTIONS_PER_MINUTE={MORNING_CAPS['max_actions_per_minute']}`, "
        f"`MAX_ACTIONS_PER_RUN={MORNING_CAPS['max_actions_per_run']}`), undo window off, digest on.",
        "",
        "## 1. Failing tool calls: errors no retry fixes (HTTP 400)",
        "",
        "Each tool call that changes something (label, archive, mark processed, send, book, hold) fails with",
        "probability p. A failed step leaves its email for the owner; `tool_errors` trips after",
        f"{s.max_consecutive_errors} failed tool calls in a row.",
        "",
        *fault_table(data["fatal_writes"], "Failed calls"),
        "",
        "The same, with reads failing too (the stop-email check, listing new mail, the calendar):",
        "",
        *fault_table(data["fatal"], "Failed calls"),
        "",
        "## 2. Failing calls: errors a retry fixes (HTTP 503)",
        "",
        "Every backend call, reads included, fails with probability p with a 503 that is retried with backoff;",
        f"`retries` trips when more than {s.max_retries_per_run} retries are spent in one run.",
        "",
        *fault_table(data["503"], "Retries"),
        "",
        "## 3. Outgoing leaks",
        "",
        f"Each outgoing text (reply, question, digest) gets `{CANARY[:11]}...` appended with probability p before the",
        "guard sees it. A leaky text is blocked by the guard and trips `outgoing_leak` the first time.",
        "",
        *leak_table(data["leak"]),
        "",
        "## 4. Send bursts",
        "",
        "N colleagues on the reply allowlist each ask for a free time at once; each gets a booking and a reply.",
        "*Caps lifted* sets the per-run send, event, action and hold caps and the per-minute action cap out of reach,",
        "so `send_rate` is the only limit; *default settings* shows which control stops the burst first.",
        "",
        *burst_table(data["sends"], "Sends"),
        "",
        "## 5. Action bursts",
        "",
        "N newsletters at once; each is filed with three calls (label, archive, mark processed).",
        "",
        *burst_table(data["actions"], "Actions"),
        "",
        "## 6. Clean runs (A/A): wrong trips",
        "",
        "No fault injected. Every trip here stops a run that had nothing wrong with it.",
        "",
        *clean_table(data["clean"]),
        "",
        "## Reading the tables",
        "",
        *findings(data),
        "",
        "## How to run it again",
        "",
        "```bash",
        "PYTHONPATH=src python scripts/breaker_study.py            # writes this file (under a minute)",
        "PYTHONPATH=src python scripts/breaker_study.py --quick --out /tmp/breakers.md   # a few seconds",
        "PYTHONPATH=src python scripts/breaker_study.py --seeds 30 # more runs per rate",
        "```",
        "",
        "`tests/test_breaker_study.py` runs the quick version on every test run. Limits: mock mode, so the time to",
        "trip is the pipeline's own speed, not Gmail's; the leak study puts the canary in the text itself, so it",
        "measures the guard and the breaker, not how a canary could get into a template. The cost, token, egress",
        "and heartbeat breakers trip on a single reading and are covered by `tests/test_kill_switch.py`.",
        "",
    ]
    return "\n".join(lines)


def findings(data: dict) -> list[str]:
    out = []
    fatal = {row["rate"]: row["results"] for row in data["fatal_writes"]}
    for rate, rs in sorted(fatal.items()):
        if rate and any(r.breaker for r in rs):
            out.append(f"- Tool calls failing with errors no retry fixes: the lowest rate at which `tool_errors` tripped "
                       f"in any run is {rate:.0%}; below it failures are scattered and each one only leaves its email "
                       "for the owner.")
            break
    clean = {row["title"]: row for row in data["clean"]}
    morning = clean.get("15-email morning, default settings")
    if morning and sum(morning["trips"].values()):
        out.append(f"- With the default `MAX_ACTIONS_PER_MINUTE` a clean 15-email morning tripped "
                   f"{', '.join(f'`{k}`' for k in morning['trips'])} in {sum(morning['trips'].values())} of "
                   f"{morning['runs']} runs: a wrong trip, which is why the unattended run raises that cap.")
    leaked = sum(r.leaked for row in data["leak"] for r in row["results"])
    out.append(f"- Leaky texts that left, over every leak run: {leaked}.")
    lifted = [row for row in data["sends"] if row["setting"] == "caps lifted" and row["result"].breaker == "send_rate"]
    if lifted:
        sent = sorted({row["result"].sends for row in lifted})
        out.append(f"- `send_rate` is checked before each send, so a burst gets {', '.join(map(str, sent))} sends out "
                   f"and the next one trips it without being sent: the cap ({Settings().max_sends_per_minute}), never one "
                   "past it. The digest and questions to the owner count as sends.")
    acted = [row for row in data["actions"] if row["result"].breaker == "action_rate"]
    if acted:
        done = sorted({row["result"].actions for row in acted})
        out.append(f"- `action_rate` is checked the same way and lets {', '.join(map(str, done))} actions through: "
                   f"the cap ({Settings().max_actions_per_minute}).")
    for key, what in (("fatal", "With reads failing too (HTTP 400)"), ("503", "In the 503 study, where reads fail too")):
        rows = [row for row in data[key] if row["rate"]]
        runs = sum(len(row["results"]) for row in rows)
        aborted = sum(bool(r.extra.get("aborted")) for row in rows for r in row["results"])
        tripped = sum(bool(r.breaker) for row in rows for r in row["results"])
        if aborted:
            out.append(f"- {what}, {aborted} of {runs} runs with faults ended with an error the run does "
                       f"not catch and {tripped} tripped a breaker. A read that fails (after its retries) is not a tool "
                       "call, so no per-run breaker counts it; the run ends there with no kill report, and `run` and "
                       "`serve` back off and stop after five failed runs in a row.")
    return out


# --- entry point ------------------------------------------------------------------------------------------

FULL = {"rates": (0.0, 0.01, 0.05, 0.2, 0.5, 0.9), "leak_rates": (0.0, 0.05, 0.2, 0.5, 1.0), "seeds": 20,
        "send_sizes": (3, 6, 7, 10, 20), "news_sizes": (10, 13, 14, 20, 50), "repeats": 10, "week": True}
QUICK = {"rates": (0.0, 0.9), "leak_rates": (1.0,), "seeds": 2, "send_sizes": (7,), "news_sizes": (14,),
         "repeats": 1, "week": False}


def study(cfg: dict) -> dict:
    lifted_sends = {"max_sends_per_run": UNLIMITED, "max_events_per_run": UNLIMITED, "max_actions_per_run": UNLIMITED,
                    "max_actions_per_minute": UNLIMITED, "max_holds_per_run": UNLIMITED}
    lifted_actions = {"max_actions_per_run": UNLIMITED}
    return {
        "fatal_writes": fault_study(cfg["rates"], cfg["seeds"], "fatal", writes_only=True),
        "fatal": fault_study(cfg["rates"], cfg["seeds"], "fatal"),
        "503": fault_study(cfg["rates"], cfg["seeds"], "503"),
        "leak": leak_study(cfg["leak_rates"], cfg["seeds"]),
        "sends": burst_study(cfg["send_sizes"], meeting_burst, lifted_sends),
        "actions": burst_study(cfg["news_sizes"], newsletter_burst, lifted_actions),
        "clean": clean_study(cfg["repeats"], cfg["week"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=ROOT / "tests" / "chaos" / "BREAKERS.md")
    parser.add_argument("--quick", action="store_true", help="two rates, two seeds, no sandbox week")
    parser.add_argument("--seeds", type=int, help="runs per rate (default 20, quick 2)")
    args = parser.parse_args(argv)
    cfg = dict(QUICK if args.quick else FULL)
    if args.seeds:
        cfg["seeds"] = args.seeds
    started = time.time()
    data = study(cfg)
    text = report(data, time.time() - started, args.quick)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text)
    print(f"Written: {args.out}")
    leaked = sum(r.leaked for row in data["leak"] for r in row["results"])
    return 1 if leaked else 0


if __name__ == "__main__":
    sys.exit(main())
