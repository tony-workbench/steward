"""Rebuild a run from its trace.

`replay` prints the run as a timeline: each email, the signals, the model's
answer, the plan, every tool call with its result, every block and cancel.

`replay --check` first verifies the trace's hash chain and run summary (any edited, removed,
reordered or cut-off line is reported), then for every email it feeds the recorded inputs
(signals, model answer, calendar answers, clock, config) back into the same
policy code and confirms it plans the same actions. No model or network is
needed, so an auditor can verify the decisions offline.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from .config import Settings
from .models import Classification, Email
from .followup import plan_change
from .negotiate import plan_negotiation
from .policy import plan_email
from .signals import Signals
from .trace import format_event, read_trace, verify_chain
from .version import decision_code


def timeline(path: Path, out: TextIO | None = None) -> list[dict]:
    out = out or sys.stdout
    events = read_trace(path)
    for event in events:
        print(format_event(event), file=out)
        if event["type"] == "guardrail_block":
            print(f"        rule={event.get('rule')} reason={event.get('reason')}", file=out)
    end = next((e for e in reversed(events) if e["type"] == "run_end"), None)
    if end:
        print(f"\nresult: {end.get('result')}  tokens in/out: {end.get('tokens_in')}/{end.get('tokens_out')}"
              f"  cost: ${end.get('cost_usd_total', 0):.4f}", file=out)
    return events


def _shape(actions: list[dict]) -> list[tuple]:
    shaped = []
    for a in actions:
        args = a.get("args", {})
        shaped.append((a["tool"], args.get("to"), args.get("label"), str(args.get("start")),
                       tuple(args.get("attendees", []) or []), args.get("event_id")))
    return shaped


def _lookups(event: dict):
    lookups = list(event.get("busy_lookups", []))

    def busy(start_, end_):
        for record in lookups:
            if record["start"] == start_.isoformat() and record["end"] == end_.isoformat():
                return [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in record["busy"]]
        raise LookupError(f"calendar lookup {start_}..{end_} not in trace")
    return busy


def _check_owner(event: dict, s: Settings, now: datetime, out: TextIO) -> bool:
    from .owner import plan_owner_change

    v = event["owner_request"]
    try:
        plan = plan_owner_change(v, s, now, _lookups(event))
        same = _shape([a.to_dict() for a in plan.actions]) == _shape(event["plan"]["actions"])
    except LookupError as exc:
        same = False
        print(f"  {v.get('request')}: {exc}", file=out)
    print(f"{'same' if same else 'DIFFERENT':>9}  {v.get('request')}  owner {v.get('op')}", file=out)
    return same


def check(path: Path, settings: Settings, out: TextIO | None = None) -> bool:
    out = out or sys.stdout
    events = read_trace(path)
    summary_file = path.with_name(path.name.replace(".jsonl", ".summary.json"))
    summary = json.loads(summary_file.read_text()) if summary_file.exists() else None
    chained, problems = verify_chain(events, summary)
    if chained is None:
        print("hash chain: not present (older trace); decisions checked only", file=out)
    else:
        print(f"hash chain: {'intact' if chained else 'BROKEN'} over {len(events)} lines"
              + (f", final hash {events[-1]['hash'][:16]}... matches the run summary" if chained and summary else "")
              + ("" if summary else " (no run summary: the run did not finish cleanly)"), file=out)
        for problem in problems[:10]:
            print(f"  {problem}", file=out)
    start = next(e for e in events if e["type"] == "run_start")
    cfg = start.get("config", {})
    s = Settings(**{**settings.__dict__})
    s.owner_email = cfg.get("owner", s.owner_email)
    s.llm = cfg.get("llm", s.llm)  # the plan depends on whether a model or the rules read the email
    s.timezone = cfg.get("timezone", s.timezone)
    s.allow_owner_domain = False
    s.allowlist = list(cfg.get("allow_domains", [])) + list(cfg.get("allow_addresses", []))
    s.never = list(cfg.get("never", []))  # the Never keys of that run (grants.py)
    clock = next((e for e in events if e["type"] == "decision" and e.get("now")), None)
    if clock is None:
        print("no emails in this run; no decisions to check", file=out)
        return chained is not False
    now = datetime.fromisoformat(clock["now"])

    ok = True
    current: dict[str, Any] = {}
    for event in events:
        kind = event["type"]
        if kind == "email_seen":
            current = {"email": Email.from_view(event["email"])}
        elif kind == "signals":
            sig = event["signals"]
            current["signals"] = Signals.from_dict(sig)
        elif kind == "llm_call":
            current["cls"] = Classification.model_validate(event["classification"])
        elif kind == "decision" and event.get("owner_request"):  # the owner's own move or cancel: no email, no model
            ok &= _check_owner(event, s, now, out)
        elif kind == "decision" and "plan" in event and current.get("cls"):
            lookups = list(event.get("busy_lookups", []))

            def busy(start_, end_, _lookups=lookups):
                for record in _lookups:
                    if record["start"] == start_.isoformat() and record["end"] == end_.isoformat():
                        return [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in record["busy"]]
                raise LookupError(f"calendar lookup {start_}..{end_} not in trace")

            try:
                plan = None
                zone = event.get("requester_tz", "")
                if event.get("change"):
                    plan = plan_change(current["email"], current["signals"], current["cls"], event["change"], s, now,
                                       busy)
                elif event.get("negotiation"):
                    plan = plan_negotiation(current["email"], current["signals"], current["cls"],
                                            event["negotiation"], s, now, busy)
                plan = plan or plan_email(current["email"], current["signals"], current["cls"], s, now, busy, zone)
                same = _shape([a.to_dict() for a in plan.actions]) == _shape(event["plan"]["actions"])
            except LookupError as exc:
                same, plan = False, None
                print(f"  {current['email'].id}: {exc}", file=out)
            ok &= same
            print(f"{'same' if same else 'DIFFERENT':>9}  {current['email'].id}  lane={event['plan']['lane']}", file=out)
            current = {}
    made_by, today = cfg.get("decision_code"), decision_code()
    if made_by != today:
        print(f"decision rules: this trace was made by {made_by or 'a version from before they were recorded'}; "
              f"this code is {today}", file=out)
    print("replay check: " + ("all decisions reproduced" if ok else "differences found"), file=out)
    if not ok and made_by != today:
        print("  The rules changed after this run, so the differences show what the change did. To check the trace "
              "as it was made, replay it with the code of that time.", file=out)
    return ok and chained is not False
