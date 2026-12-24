"""Four simulated weeks of the learning loop, through the real pipeline in mock mode.

The same handful of people write every week asking to meet; one stranger a week does too. The scripted
owner approves the regulars (ONCE, BOOK or PROPOSE, never ALWAYS), declines the strangers, and says yes
to every "approve from now on?" offer Steward makes. Nothing else changes keys: no allowlist, no
ALWAYS. The result is how many emails a week Steward asked the owner about, written to
learning.json and learning.md (a text chart) in the output folder.

`python -m steward simulate --learning` runs it (about a minute); tests/test_learning.py checks the
curve falls every week and that offers come only after three approvals in a row and change nothing
without a yes."""

from __future__ import annotations

import json
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TextIO

from .. import clock, learn
from ..config import Settings
from ..mockmail import drop, make_eml
from .simulate import TZ, OWNER

START = datetime(2026, 12, 7, 0, 0, tzinfo=TZ)  # a Monday
WEEKS = 4
TICKS = (9, 15)  # two runs a day, every day


@dataclass
class Writer:
    key: str
    name: str
    addr: str
    days: tuple[int, ...]  # weekdays they write on (0 = Monday)
    answer: str  # what the owner answers when asked about them


REGULARS = [
    Writer("ana", "Ana Ruiz", "ana@fabrikam.example", (0, 2, 4), "BOOK"),
    Writer("ben", "Ben Okafor", "ben@lakeside.example", (1, 3), "ONCE"),
    Writer("cara", "Cara Lin", "cara@lakeside.example", (2,), "ONCE"),
    Writer("eli", "Eli Park", "eli@quillmere.example", (1, 3), "BOOK"),
    Writer("dana", "Dana Ito", "dana@quarry.example", (3,), "PROPOSE"),
]


def stranger(week: int) -> Writer:
    return Writer(f"new{week}", f"Visitor {week + 1}", f"hello@visitor{week + 1}.example", (4,), "IGNORE")


def settings_for(base: Path) -> Settings:
    inbox = base / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    calendar = base / "calendar.json"
    calendar.write_text(json.dumps({"busy": []}))
    return Settings(mode="mock", llm="mock", owner_email=OWNER, allowlist=[], allow_owner_domain=True,
                    trace_dir=base / "traces", state_dir=base / "state", stop_file=base / "state" / "STOP",
                    mock_inbox_dir=inbox, mock_calendar_file=calendar, undo_seconds=0, keys_file=base / "keys.md",
                    digest_hour=8, timezone="America/Los_Angeles")


def _ask(day: datetime, n: int) -> str:
    when = day + timedelta(days=7)
    hour = 10 + n % 6
    return (f"Hi, could we meet {when:%A %B} {when.day} at {hour % 12 or 12}{'am' if hour < 12 else 'pm'} "
            "for 30 minutes?")


def run(out: Path, echo: TextIO | None = None) -> dict:
    from ..agent import run_once
    from ..ask import write_mock_answer
    from ..ledger import Ledger

    if out.exists():
        if not (out.is_dir() and out.name == "sim-learning"):
            raise SystemExit(f"refusing to wipe {out}: not a sim-learning folder")
        shutil.rmtree(out)
    s = settings_for(out)
    by_addr: dict[str, Writer] = {w.addr: w for w in REGULARS}
    answered: set[str] = set()
    offers_seen: set[str] = set()
    counter = 0
    started = time.time()
    try:
        for week in range(WEEKS):
            new = stranger(week)
            by_addr[new.addr] = new
            for d in range(7):
                day = START + timedelta(days=7 * week + d)
                for hour in TICKS:
                    now = day.replace(hour=hour)
                    clock.set_virtual(now)
                    s.mock_now = now.isoformat()
                    if hour == TICKS[0]:  # the day's emails arrive before the morning run
                        for w in [*REGULARS, new]:
                            if d in w.days:
                                counter += 1
                                drop(s.mock_inbox_dir, f"{counter:03d}-{w.key}",
                                     make_eml(w.addr, f"Meeting {counter}", _ask(day, counter),
                                              f"<{w.key}-{counter}@{w.addr.split('@')[1]}>", name=w.name,
                                              when=now - timedelta(minutes=30)))
                    ledger = Ledger(s.state_dir)
                    for qid, q in ledger.questions.items():  # the owner answers what was asked last run
                        sender = str((q.get("email") or {}).get("from_addr", "")).lower()
                        if q.get("status") == "open" and qid not in answered and sender in by_addr:
                            write_mock_answer(s, qid, by_addr[sender].answer)
                            answered.add(qid)
                    for offer in learn.offers(ledger, "open"):  # and says yes to every offer
                        if offer["id"] not in offers_seen:
                            learn.write_answer(s.state_dir, offer["id"], True, source="sim")
                            offers_seen.add(offer["id"])
                    run_once(s, echo=None)
            if echo is not None:
                print(f"  week {week + 1} done", file=echo, flush=True)
    finally:
        clock.set_virtual(None)
    ledger = Ledger(s.state_dir)
    weeks = []
    for week in range(WEEKS):
        lo, hi = START + timedelta(days=7 * week), START + timedelta(days=7 * (week + 1))
        asked = [q for q in ledger.questions.values()
                 if lo <= datetime.fromisoformat(q["asked_at"]).astimezone(TZ) < hi]
        emails = sum(len(w.days) for w in REGULARS) + 1
        weeks.append({"week": week + 1, "emails": emails, "asked": len(asked),
                      "asked_about": sorted({str((q.get("email") or {}).get("from_addr", "")) for q in asked})})
    result = {"weeks": weeks, "offers": learn.offers(ledger), "keys": (s.keys_file.read_text() if s.keys_file.exists() else ""),
              "seconds": round(time.time() - started, 1)}
    (out / "learning.json").write_text(json.dumps(result, indent=2))
    (out / "learning.md").write_text(report(result))
    return result


def falling(result: dict) -> bool:
    asked = [w["asked"] for w in result["weeks"]]
    return all(b < a for a, b in zip(asked, asked[1:]))


def report(result: dict) -> str:
    lines = ["# Learning curve: emails Steward asked you about, per week", "",
             "Four simulated weeks through the real pipeline (mock mode). The same five people write every week "
             "(three of them at two organisations); one new stranger writes each week. The scripted owner approves "
             "the regulars, declines the strangers and says yes to each offer. No allowlist, no ALWAYS: only the "
             "offers add keys.", "", "```text"]
    for w in result["weeks"]:
        lines.append(f"week {w['week']}  {'#' * w['asked']:<12} {w['asked']:>2} of {w['emails']} emails")
    lines += ["```", "", f"Every week fewer than the one before: {'yes' if falling(result) else 'NO'}.", "",
              "| Offer | For | Kind | After approvals | Your answer |", "|---|---|---|---|---|"]
    for o in result["offers"]:
        lines.append(f"| {o['id']} | {o['who']} | {o['kind']} | {o['approvals']} | {o['status']} |")
    lines += ["", "Still asked about in week 4: " + (", ".join(result["weeks"][-1]["asked_about"]) or "nobody") + ".", ""]
    return "\n".join(lines)


def main(out: Path = Path(".steward/sim-learning"), echo: TextIO = sys.stdout) -> int:
    result = run(out, echo=echo)
    print(report(result), file=echo)
    print(f"Written to {out / 'learning.md'} and {out / 'learning.json'} ({result['seconds']} s).", file=echo)
    return 0 if falling(result) else 1
