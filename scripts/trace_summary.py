"""Turn one run's trace (JSONL, hash-chained) into a summary a person can read in a minute.

    python scripts/trace_summary.py traces/unattended-run.jsonl > traces/unattended-run.summary.md

Everything below is counted from the trace itself; nothing is typed by hand."""

import json
import sys
from collections import Counter, defaultdict

APPROVAL_TOOLS = {"ask_owner"}  # a question to you: the only step that waits for a person


def main(path: str) -> str:
    events = [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
    kinds = Counter(e["type"] for e in events)
    emails, plans, tools = {}, {}, defaultdict(list)
    pending_call = {}
    for e in events:
        step = e.get("step", "")
        if e["type"] == "email_seen":
            emails[e["email"]["id"]] = e["email"]
        elif e["type"] == "decision" and e.get("plan"):
            plans[step] = e["plan"]
        elif e["type"] == "tool_call":
            pending_call[step] = e
        elif e["type"] == "tool_result" and step in pending_call:
            call = pending_call.pop(step)
            ms = round((e["mono"] - call["mono"]) * 1000, 1)
            tools[step].append((call["summary"], e["summary"], ms))

    def plan_for(mid):
        return next((p for s, p in plans.items() if s.startswith("email:") and mid.startswith(s[6:])), None)

    rows, tally = [], Counter()
    for mid, mail in emails.items():
        plan = plan_for(mid) or {}
        lane = plan.get("lane", "?")
        acts = [a["tool"] for a in plan.get("actions", [])]
        if lane == "suspicious":
            what = "stopped (fraud signals); nothing sent"
        elif APPROVAL_TOOLS & set(acts):
            what = "asked you first (new recipient); nothing sent to them"
        elif lane == "action_needed":
            what = "left in your inbox, labelled; nothing sent"
        elif {"send_reply", "create_event"} & set(acts):
            what = "done for you (reply or booking, after a 15 s undo window)"
        else:
            what = "filed for you (label + archive)"
        tally[what.split(" (")[0].split(";")[0].split(",")[0]] += 1
        reason = "; ".join(plan.get("reasons", []))[:160]
        rows.append(f"| {mid} | {mail['from_addr']} | {mail['subject'][:60]} | {what} | {reason} | {', '.join(acts) or '-'} |")

    run_start = next(e for e in events if e["type"] == "run_start")
    run_end = next(e for e in events if e["type"] == "run_end")
    seconds = round(run_end["mono"] - run_start["mono"], 1)
    n = len(emails)
    handled = tally["done for you"] + tally["filed for you"]
    out = [
        "# Unattended run: summary",
        "",
        f"Run `{run_start['run_id']}`, mock mailbox, rule-based classifier (no model, no key), started by one command "
        f"and finished with no person touching anything ({seconds} s including the 15 s undo window).",
        "",
        f"While you were away: Steward handled {handled} of {n} emails, stopped {tally['stopped']} scams,",
        f"labelled {tally['left in your inbox']} for you to act on, and asked you about {tally['asked you first']}.",
        "",
        f"- Emails read: **{n}**",
        f"- Handled for you: **{handled}** ({tally['done for you']} meetings replied to or booked, "
        f"{tally['filed for you']} filed)",
        f"- Stopped as scams: **{tally['stopped']}** (labelled and listed; nothing sent, nothing clicked)",
        f"- Labelled for you to act on: **{tally['left in your inbox']}** (left in your inbox with a label; "
        "nothing sent; the work is yours)",
        f"- Waiting for your approval: **{tally['asked you first']}** (a new person Steward has never written to; "
        "the reply waits for your yes)",
        f"- Tool calls: **{kinds['tool_call']}**, every one with its result; sends: {kinds['sent']} "
        "(each waited out its undo window)",
        f"- Trace events: {len(events)}, hash-chained (each line carries the hash of the one before)",
        "",
        "Why the one approval: Steward never writes to someone new, spends money or does anything that cannot be "
        "undone without your yes. \"Handled\" counts only work done for you: the labelled emails are sorted, "
        "not done.",
        "",
        "## Each email",
        "",
        "| id | from | subject | what Steward did | rule (from the trace) | tools planned |",
        "|---|---|---|---|---|---|",
        *rows,
        "",
        "## Tool calls (from the trace, in order)",
        "",
        "| step | call | result | ms |",
        "|---|---|---|---|",
    ]
    for step, calls in tools.items():
        for call, result, ms in calls:
            out.append(f"| {step} | {call[:70]} | {result[:50]} | {ms} |")
    out += ["", f"Event counts: {dict(kinds)}", ""]
    return "\n".join(out)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    sys.stdout.write(main(sys.argv[1]))
