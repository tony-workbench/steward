"""Keys: the authority layer Steward puts on top of Gmail's one big OAuth key.

Google's OAuth hands an app one master key. With `gmail.send` and `calendar.events` Steward could
write to anyone and book anything until you revoke it: all or nothing. This module cuts that key
into small ones, and the guard (guard.py) asks for one before every step that reaches anyone:

| Layer | What it allows | Where it lives |
|---|---|---|
| Baseline | read mail and the calendar, classify, label and archive in your own mailbox, write to you, release a hold it placed, add working blocks you asked for to your own calendar | always on; none of it reaches anyone else |
| Standing key | book time with a person or an @domain without asking you, optionally until a date | `keys.md` (yours to edit, on this machine) and `REPLY_ALLOWLIST` |
| Your OK (permit) | one-time, a few minutes long, bound to one question, one person and one answer | the ledger's `permits` |
| Task | what your OK opens: schedule this one meeting, with this one person, in this one thread, for at most `MAX_ROUNDS` rounds of times, until it is booked or `TASK_DAYS` pass | the ledger's `missions`, with a log of every step taken under it |
| Never | people Steward never acts for and never asks you about | `keys.md` |

The approval slip you see at the bell is built by this code from structured fields (the sender's
address from the headers, the time as parsed and checked, the thread, the round cap); nothing the
model wrote decides what a key, a permit or a task covers. Every step that reaches someone records
the key it ran under, and a step outside every key is blocked and left for you.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .clock import now_utc

if TYPE_CHECKING:
    from .config import Settings
    from .ledger import Ledger
    from .models import Action, Email

# Steps that reach no one but the owner, or only touch the owner's own mailbox and Steward's own holds.
BASELINE = ("add_label", "archive", "mark_processed", "send_to_owner", "ask_owner", "release_hold", "add_work_block")
# Steps that reach someone (an email, an invitation, a change to a meeting) or put a hold on the calendar
# for them: each needs a key.
NEEDS_KEY = ("send_reply", "create_event", "place_hold", "confirm_hold", "update_event", "delete_event")
# What a task may do: schedule one meeting in its own thread.
TASK_TOOLS = ("send_reply", "create_event", "place_hold", "confirm_hold")

PERMIT_MINUTES = 10
APPROVE = ("ONCE", "BOOK", "PROPOSE", "ALWAYS")  # answers that approve a task
# How far each answer reaches, as the approval page names it: a noun phrase that reads on its own (a slip's
# Scope row, a row under Permissions) and never repeats a button's own words.
SCOPES = {"ONCE": "one reply", "BOOK": "this conversation", "ALWAYS": "all their emails",
          "NEVER": "none of their emails", "IGNORE": "this email only", "PROPOSE": "this conversation"}
REFUSE = ("IGNORE", "NEVER")

ENTRY = re.compile(r"^(?:[^@\s,;<>]+@)?@?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
LINE = re.compile(r"^-\s+(?:(off):\s*)?(\S+)(?:\s+until\s+(\d{4}-\d{2}-\d{2}))?\s*$", re.IGNORECASE)
BOOK_HEADING, NEVER_HEADING = "## Book without asking", "## Never"
TEMPLATE = f"""# Steward keys

What Steward may do for you, on top of the Gmail and Calendar access you gave it. Steward reads this
file at the start of every run. Edit it here, or on the Keys page; it stays on this machine (gitignored).

One line per key: an address (ana@example.com) or a domain (@example.com), optionally followed by
"until YYYY-MM-DD". Put "off:" in front to turn a key off without deleting it.

{BOOK_HEADING}
# Steward books time with these people and answers them without asking you first.

{NEVER_HEADING}
# Steward never answers these people and never asks you about them; their email is labelled Steward/Never.
"""


@dataclass
class Key:
    who: str
    kind: str  # "book" | "never"
    until: date | None = None
    on: bool = True

    def active(self, today: date) -> bool:
        return self.on and (self.until is None or today <= self.until)

    def view(self, today: date, source: str = "keys.md") -> dict:
        state = "on" if self.active(today) else ("off" if not self.on else "ended")
        return {"who": self.who, "kind": self.kind, "until": self.until.isoformat() if self.until else None,
                "state": state, "source": source}


def normalise(who: str) -> str | None:
    """An address or an @domain, lower case; None if it is neither."""
    who = who.strip().lower()
    if not who or not ENTRY.match(who):
        return None
    if "@" not in who:
        return "@" + who
    return who if who.count("@") == 1 else None


def parse(text: str) -> tuple[list[Key], list[str]]:
    """The keys in a keys.md text, and a note for each line it could not read."""
    keys, problems, section = [], [], ""
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith("## "):
            section = {BOOK_HEADING.lower(): "book", NEVER_HEADING.lower(): "never"}.get(line.lower(), "")
            continue
        if not line.startswith("- ") or not section:
            continue
        m = LINE.match(line)
        who = normalise(m.group(2)) if m else None
        if not m or who is None:
            problems.append(f"line {n}: not an address or @domain: {line[:80]}")
            continue
        try:
            until = date.fromisoformat(m.group(3)) if m.group(3) else None
        except ValueError:
            problems.append(f"line {n}: not a date: {m.group(3)}")
            continue
        keys.append(Key(who, section, until, on=not m.group(1)))
    return keys, problems


def load(path: Path) -> tuple[list[Key], list[str]]:
    try:
        return parse(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], []
    except (OSError, UnicodeDecodeError) as exc:
        return [], [f"could not read {path.name}: {type(exc).__name__}"]


def render(keys: list[Key], old: str = "") -> str:
    """keys.md with these keys, keeping the explanatory comments of the old text (or the template)."""
    lines = (old or TEMPLATE).splitlines()
    out, section, written = [], "", set()
    for line in lines:
        s = line.strip()
        if s.startswith("## "):
            section = {BOOK_HEADING.lower(): "book", NEVER_HEADING.lower(): "never"}.get(s.lower(), "")
        elif s.startswith("- ") and section:
            continue  # the key lines are written again, once, under the heading's comment
        out.append(line)
        if section and section not in written and (s.startswith("## ") and not _has_comment(lines, line)
                                                     or s.startswith("#") and not s.startswith("##")):
            out += [_line(k) for k in keys if k.kind == section]
            written.add(section)
    for kind, heading in (("book", BOOK_HEADING), ("never", NEVER_HEADING)):
        if kind not in written and heading not in "\n".join(out):
            out += ["", heading, *[_line(k) for k in keys if k.kind == kind]]
    return "\n".join(out).rstrip("\n") + "\n"


def _has_comment(lines: list[str], heading: str) -> bool:
    i = lines.index(heading)
    return i + 1 < len(lines) and lines[i + 1].strip().startswith("#") and not lines[i + 1].strip().startswith("##")


def _line(k: Key) -> str:
    return f"- {'off: ' if not k.on else ''}{k.who}{f' until {k.until.isoformat()}' if k.until else ''}"


def write(path: Path, keys: list[Key]) -> None:
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(render(keys, old), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def add(path: Path, who: str, kind: str, until: date | None = None) -> Key:
    """Turn a key on (adding it if new). A person moves between Book and Never; they are never on both."""
    norm = normalise(who)
    if norm is None or kind not in ("book", "never"):
        raise ValueError("a key is an address or an @domain, of kind book or never")
    keys, _ = load(path)
    keys = [k for k in keys if k.who != norm]
    key = Key(norm, kind, until, True)
    keys.append(key)
    write(path, keys)
    return key


def turn_off(path: Path, who: str) -> bool:
    """Turn a Book key off (kept, marked off:), or take a person off the Never list. False if not there."""
    norm = normalise(who)
    keys, _ = load(path)
    found = False
    for k in list(keys):
        if k.who != norm:
            continue
        found = True
        if k.kind == "never":
            keys.remove(k)
        else:
            k.on = False
    if found:
        write(path, keys)
    return found


def refresh(settings: Settings, today: date | None = None) -> list[str]:
    """Read keys.md into the settings for this run: active Book keys join REPLY_ALLOWLIST, Never keys
    become the Never list. Returns the lines it could not read. The run's snapshot then records the
    result, so `replay --check` judges each decision by the keys of its own run."""
    today = today or now_utc().date()
    if settings.env_allowlist is None:
        settings.env_allowlist = list(settings.allowlist)
    keys, problems = load(settings.keys_file)
    never = [k.who for k in keys if k.kind == "never" and k.active(today)]
    book = [k.who for k in keys if k.kind == "book" and k.active(today) and k.who not in never]
    settings.allowlist = list(dict.fromkeys([*[w for w in settings.env_allowlist if w not in never], *book]))
    settings.never = never
    return problems


def matches(address: str, entries: list[str]) -> str:
    """The entry (address or @domain) that covers this address, or ""."""
    address = address.lower().strip()
    domain = "@" + address.split("@", 1)[1] if "@" in address else ""
    for e in entries:
        e = e.lower()
        if e == address or (domain and (e == domain or e == domain[1:])):
            return e
    return ""


def is_never(address: str, settings: Settings) -> bool:
    return bool(matches(address, list(getattr(settings, "never", []) or [])))


def standing_key(address: str, settings: Settings) -> str:
    """Which standing key lets Steward deal with this address directly, or ""."""
    hit = matches(address, settings.allowlist)
    if hit:
        return hit if hit.startswith("@") or "@" in hit else "@" + hit
    domain = address.lower().split("@", 1)[1] if "@" in address else ""
    if domain and domain in settings.allowed_domains():
        return "@" + domain + " (your own domain)"
    return ""


# ---------- permits: your OK, once, for a few minutes

def issue_permit(record: dict, qid: str, answer: str, registry: Path, now: datetime | None = None,
                 minutes: int = PERMIT_MINUTES) -> dict:
    """Stamp an answer with a fresh permit. What the permit is for (question, answer, expiry) is written by
    Steward in `registry` (one file per permit, created once, owner-only); `redeem` trusts only that file,
    never the copy in the answer record."""
    now = now or now_utc()
    pid = "P-" + secrets.token_hex(6)
    issued = {"permit": pid, "qid": qid, "answer": answer, "issued_at": now.isoformat(timespec="seconds"),
              "expires_at": (now + timedelta(minutes=minutes)).isoformat(timespec="seconds")}
    registry.mkdir(parents=True, exist_ok=True)
    fd = os.open(registry / f"{pid}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(issued) + "\n")
    record.update(permit=pid, permit_issued_at=issued["issued_at"], permit_expires_at=issued["expires_at"])
    return record


def _issued(registry: Path, pid: str) -> dict | None:
    try:
        return json.loads((registry / f"{pid}.json").read_text())
    except (OSError, ValueError):
        return None


def redeem(ledger: Ledger, permit: dict, qid: str, to: str, answer: str, registry: Path, question: dict | None = None,
           now: datetime | None = None) -> tuple[bool, str]:
    """Use a permit once. Refused if it is missing, was issued for another question or answer, is used to
    reach anyone but the person the question was about, was refused, used or has expired. The question,
    the answer and the expiry are read from Steward's own record of the permit, not from `permit`."""
    now = now or now_utc()
    permits = ledger.data.setdefault("permits", {})
    pid = str(permit.get("permit", ""))
    issued = _issued(registry, pid) if re.fullmatch(r"P-[0-9a-f]{12}", pid) else None
    if not issued or issued.get("permit") != pid:
        return False, "no permit"
    if issued.get("qid") != qid:
        return False, f"permit {pid} was issued for {issued.get('qid')}, not {qid}"
    if issued.get("answer") != answer:
        return False, f"permit {pid} was issued for {issued.get('answer')}, not {answer}"
    asked_about = str(((question or {}).get("email") or {}).get("from_addr", "")).lower()
    if not asked_about or asked_about != to.lower():
        return False, f"permit {pid} is for the person {qid} asked about, not {to}"
    if permits.get(f"refused:{qid}"):
        return False, f"you already said {permits[f'refused:{qid}']['answer']} to {qid}"
    old = permits.get(pid)
    if old is not None:
        return False, f"permit {pid} was already {old.get('status')}"
    try:
        expires = datetime.fromisoformat(str(issued.get("expires_at")))
    except ValueError:
        return False, "permit has no valid expiry"
    entry = {"qid": qid, "to": to.lower(), "answer": answer, "issued_at": issued.get("issued_at"),
             "expires_at": issued.get("expires_at"), "at": now.isoformat(timespec="seconds")}
    if now > expires:
        permits[pid] = {**entry, "status": "expired"}
        return False, f"permit {pid} expired at {expires.isoformat(timespec='seconds')}"
    permits[pid] = {**entry, "status": "used"}
    return True, pid


def refuse(ledger: Ledger, qid: str, to: str, answer: str, now: datetime | None = None) -> None:
    """Your no, on file: no later approval of the same question can be redeemed."""
    now = now or now_utc()
    ledger.data.setdefault("permits", {})[f"refused:{qid}"] = {
        "qid": qid, "to": to.lower(), "answer": answer, "status": "refused", "at": now.isoformat(timespec="seconds")}


# ---------- tasks (missions): what your OK opens

def slip(question: dict, answer: str, s: Settings, tz: ZoneInfo) -> dict:
    """The approval slip, from structured fields only: who (the From address), what, when (the time
    as parsed and checked), where (this thread) and the limits. No model-written text is on it."""
    from . import timeparse
    from .models import Classification

    email = question.get("email") or {}
    who = str(email.get("from_addr", "")).lower()
    asked = ""
    try:
        cls = Classification.model_validate(question.get("classification") or {})
        start = timeparse.from_iso(cls.proposed_times[0].start, tz) if cls.proposed_times else None
        if start is not None and answer != "PROPOSE":
            asked = start.astimezone(tz).strftime("%a %b %-d, %-I:%M %p").replace(":00 ", " ")
    except Exception:  # noqa: BLE001 (an odd classification only leaves the time off the slip)
        asked = ""
    do = {"PROPOSE": "Offer free times and book the one they pick",
          "ONCE": "Book the time they asked for, if it is free, and nothing else"}.get(
        answer, "Book the time they asked for, or offer free times if it is taken, and book the one they pick")
    cal = question.get("calendar") or {}
    return {"do": do, "with": who, "asked_for": asked, "thread": str(email.get("thread_id") or email.get("id", "")),
            "subject": str(email.get("subject", ""))[:100], "scope": SCOPES.get(answer, answer),
            "calendar": str(cal.get("state") or "not checked"),
            "rounds": 0 if answer == "ONCE" else s.max_rounds, "days": s.task_days,
            "never": "write to anyone else, invite anyone else, or do anything but schedule this meeting"}


def goal(slip_: dict, name: str = "") -> str:
    who = f"{name} <{slip_['with']}>" if name else slip_["with"]
    when = f" (they asked for {slip_['asked_for']})" if slip_.get("asked_for") else ""
    return f"Schedule one meeting with {who}{when}"


def open_task(ledger: Ledger, qid: str, question: dict, answer: str, permit_id: str, s: Settings, tz: ZoneInfo,
              now: datetime | None = None) -> dict:
    now = now or now_utc()
    email = question.get("email") or {}
    the_slip = slip(question, answer, s, tz)
    name = re.sub(r"[^\w .'-]", "", str(email.get("from_name", "")))[:60].strip()
    mid = "T-" + qid.removeprefix("Q-")
    task = {"id": mid, "qid": qid, "goal": goal(the_slip, name), "slip": the_slip, "answer": answer,
            "counterpart": the_slip["with"], "name": name, "email_id": str(email.get("id", "")),
            "permit": permit_id, "status": "active", "opened_at": now.isoformat(timespec="seconds"),
            "expires_at": (now + timedelta(days=s.task_days)).isoformat(timespec="seconds"),
            "max_rounds": the_slip["rounds"], "log": []}
    ledger.data.setdefault("missions", {})[mid] = task
    return task


def task_for(missions: dict, email_id: str, sender: str) -> dict | None:
    sender = sender.lower()
    for task in missions.values():
        if task.get("email_id") == email_id and task.get("counterpart") == sender:
            return task
    return None


def outside_task(task: dict, action: Action, mail: Email | None, owner: str, max_rounds: int, now: datetime | None = None,
                 in_thread: bool = False) -> str:
    """Why this step is outside the task you approved, or "" if it is inside it.

    A task is bound to one Gmail conversation: the email you approved, a reply in its thread (same
    Gmail thread id, or an open negotiation the task started, which the ledger matched by the message
    ids Steward sent: `in_thread`), one counterpart, a single To and nothing else on the envelope."""
    now = now or now_utc()
    if task.get("status") != "active":
        return f"the task \"{task.get('goal')}\" is {task.get('status')}"
    try:
        if now > datetime.fromisoformat(task["expires_at"]):
            return f"the task \"{task.get('goal')}\" ended on {task['expires_at'][:10]}"
    except (KeyError, ValueError):
        return "the task has no end date"
    if action.tool not in TASK_TOOLS:
        return f"{action.tool} is not part of scheduling a meeting"
    a, who = action.args, task.get("counterpart", "")
    if task.get("answer") == "ONCE" and mail is not None and mail.id != task.get("email_id"):
        return "you said only this once, for the email you approved; anything more in the thread is yours"
    if task.get("answer") == "ONCE" and action.tool not in ("send_reply", "create_event"):
        return "you said only this once: book the time they asked for, nothing else"
    if mail is not None and not in_thread and mail.id != task.get("email_id"):
        thread = str((task.get("slip") or {}).get("thread", ""))
        if not thread or mail.thread_id != thread:
            return f"it is in another email conversation, and the task is the one where {who} asked"
    extra = [k for k in ("cc", "bcc", "attachments") if a.get(k)]
    if extra:
        return f"it would add {', '.join(extra)}, and the task is one reply to {who}"
    if action.tool == "send_reply" and re.search(r"[,;]", str(a.get("to", ""))):
        return f"it would write to more than one person, and the task is with {who} only"
    reaches = {str(a.get("to", "")).lower()} if action.tool == "send_reply" else set()
    reaches |= {str(x).lower() for x in a.get("attendees", []) or []}
    if mail is not None and action.tool == "place_hold":
        reaches.add(mail.from_addr.lower())
    others = sorted(reaches - {who, owner.lower(), ""})
    if others:
        return f"it would reach {', '.join(others)}, and the task is with {who} only"
    rounds = task.get("max_rounds", max_rounds)
    n = round_of(a)
    if isinstance(n, int) and n > rounds:
        return f"round {n} is past the task's {rounds} rounds"
    return ""


def round_of(args: dict) -> int | None:
    neg = args.get("negotiation")
    return args.get("round") or (neg.get("round") if isinstance(neg, dict) else None)


def log_step(task: dict, action: Action, at: str) -> None:
    a = action.args
    entry = {"at": at, "tool": action.tool, "status": action.status,
             "to": str(a.get("to", "")) or ", ".join(a.get("attendees", []) or []),
             "start": a["start"].isoformat() if isinstance(a.get("start"), datetime) else str(a.get("start", "") or ""),
             "round": round_of(a) or ""}
    if action.status == "blocked":
        entry["why"] = action.detail[:200]
    task.setdefault("log", []).append(entry)
    del task["log"][:-50]


def sync(ledger: Ledger, now: datetime | None = None) -> list[dict]:
    """Close tasks whose work is over: booked, handed back to you after the rounds, declined, expired."""
    now = now or now_utc()
    changed = []
    for task in ledger.data.get("missions", {}).values():
        if task.get("status") != "active":
            continue
        status = ""
        record = next((n for n in ledger.negotiations.values() if n.get("email_id") == task.get("email_id")
                       and n.get("sender") == task.get("counterpart")), None)
        nid = next((k for k, n in ledger.negotiations.items() if n is record), None)
        booked = next((b for b in ledger.bookings.values() if b.get("sender") == task.get("counterpart")
                       and nid is not None and b.get("negotiation") == nid), None)
        if booked is not None:
            status = "done: booked " + str(booked.get("start", ""))[:16].replace("T", " ")
        elif record is not None and record.get("state") == "closed":
            status = "handed back to you"
        elif record is not None and record.get("state") == "declined":
            status = "done: they declined"
        elif record is not None and record.get("state") == "expired":
            status = "ended: no answer"
        else:
            try:
                if now > datetime.fromisoformat(task["expires_at"]):
                    status = "ended: time ran out"
            except (KeyError, ValueError):
                status = "ended"
        if status:
            task.update(status=status, closed_at=now.isoformat(timespec="seconds"))
            changed.append(task)
    return changed


def ask_stop(state_dir: Path, mid: str) -> None:
    """The page's Stop on a task: a marker the next run turns into "stopped by you" (apply_stops)."""
    folder = state_dir / "task-stops"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / mid).write_text(now_utc().isoformat(timespec="seconds") + "\n")


def apply_stops(ledger: Ledger, state_dir: Path) -> list[str]:
    folder = state_dir / "task-stops"
    stopped = []
    for marker in sorted(folder.glob("T-*")) if folder.exists() else []:
        if stop_task(ledger, marker.name):
            stopped.append(marker.name)
        marker.unlink()
    return stopped


def stop_task(ledger: Ledger, mid: str, now: datetime | None = None) -> bool:
    task = ledger.data.get("missions", {}).get(mid)
    if not task or task.get("status") != "active":
        return False
    now = now or now_utc()
    task.update(status="stopped by you", closed_at=now.isoformat(timespec="seconds"))
    return True


def utc(value: str) -> datetime:
    when = datetime.fromisoformat(value)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
