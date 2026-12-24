"""Ask Steward: the owner asks what Steward did, and Steward answers from its own records.

The owner sends an email from their own account with a subject that starts with `STEWARD ASK`:

    STEWARD ASK what happened to the email from Sam?
    STEWARD ASK why was the PayPal email stopped?
    STEWARD ASK what did you send today?

At the start of the next run Steward answers in one email to the owner only (`send_to_owner`, through
the guard and the undo window like the digest). The answer is built by code, with no model, from the
records Steward already keeps: the traces (through the database, store.py, synced first so the answer
is fresh), the ledger, the outbox and the release markers. For each email whose sender or subject
matches the words in the question it says what Steward decided, why (the reasons it recorded), what
it sent and when, and how to undo or release it.

| Ask email | What Steward does |
|---|---|
| From the owner's own account (Gmail's SENT label, or From the owner with DMARC pass for the owner's domain), sent in the last 30 minutes | answers it, at most `MAX_PER_RUN` per run |
| From the owner's account, but older than 30 minutes | no answer; noted in the trace |
| From anyone else | no answer; noted in the trace as a `guardrail_block` with rule `owner_ask_owner_only` |

Read-only: a question can only be answered. Nothing in it is acted on, so it cannot release an
email, send anything else, or change a key; the only thing that leaves is the answer to the owner.
No email body text is quoted: only the sender, the subject and the reasons Steward's code recorded.
A reason the model wrote in its own words, and any reason that repeats four words in a row of the
email's body, is left out, so an attacker's text is not echoed back to the owner.

Which emails: those whose sender address, sender name or subject holds the question's other words
(the best matches, newest first, at most `MAX_MATCHES`). With no such words, "sent", "stopped" or
"booked" pick the emails Steward sent for, held or booked for. "today" and "yesterday" set the
window; otherwise it is the last `DEFAULT_DAYS` days.

`python -m steward ask "what happened to the email from Sam?"` prints the same answer at the
terminal, without sending anything.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from . import plainwords, release
from .config import Settings
from .guard import ASK_MAX_PER_RUN
from .ledger import Ledger
from .models import Email
from .outbox import Outbox
from .policy import clean
from .private import write_private_atomic
from .redact import show_address

if TYPE_CHECKING:
    from .store import Store

SUBJECT = "STEWARD ASK"
FRESH_MINUTES = 30
MAX_PER_RUN = ASK_MAX_PER_RUN
MAX_MATCHES = 5
DEFAULT_DAYS = 7
LANE = "ask_answer"
SEEN_DAYS = 1  # how long an answered (or refused) ask id is remembered; Gmail's search looks back one day

STOP_WORDS = set("""a about all an and any are as at be been by can could did do does email emails for from get got had
has have how i in is it its me mail mails message messages my of on or please s sent send steward that the their them
there this to today was were what when where which who why will with yesterday you your week happened happen
stopped stop held hold blocked block suspicious book booked meeting meetings reply replied replies ask asked
anything something else new news update updates""".split())
SENT_WORDS = {"send", "sent", "reply", "replied", "replies"}
HELD_WORDS = {"stop", "stopped", "held", "hold", "block", "blocked", "suspicious", "scam", "phish", "phishing"}
BOOKED_WORDS = {"book", "booked", "meeting", "meetings", "calendar"}
CALENDAR_TOOLS = {"create_event", "confirm_hold", "update_event", "delete_event"}
SHINGLE = 4  # a reason sharing this many words in a row with the email's body is not repeated

OUTCOMES = {
    "held": "stopped and held it (labelled Steward/Stopped); nothing was sent",
    "asked you": "asked you what to do",
    "waiting to send": "planned a send that is waiting in the outbox",
    "undone": "planned a send, which was undone before it went out",
    "left for you": "left it in your inbox for you (labelled Steward/NeedsYou)",
    "meeting booked": "booked a meeting",
    "meeting changed": "changed a meeting",
    "replied": "replied",
    "filed": "filed it (labels only; nothing was sent)",
}


def question_text(mail: Email) -> str:
    """The question: the subject after `STEWARD ASK`, or the first line of the owner's own text."""
    rest = mail.subject.strip()[len(SUBJECT):].strip(" :-\t")
    if not rest:
        for line in (mail.body_text or "").splitlines():
            if line.strip().startswith(">"):
                break
            if line.strip():
                rest = line.strip()
                break
    return re.sub(r"\s+", " ", rest)[:300]


def is_ask(subject: str) -> bool:
    return subject.strip().upper().startswith(SUBJECT)


def fresh(mail: Email, now: datetime) -> bool:
    """Sent in the last FRESH_MINUTES (a few minutes in the future is clock skew, allowed)."""
    if mail.date is None:
        return False
    sent = mail.date if mail.date.tzinfo else mail.date.replace(tzinfo=timezone.utc)
    return now - timedelta(minutes=FRESH_MINUTES) <= sent <= now + timedelta(minutes=5)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9.@+'_-]*", (text or "").lower())


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = _words(text)
    return {tuple(words[i:i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}


def _quotes(text: str, body: set[tuple[str, ...]]) -> bool:
    return bool(body) and bool(_shingles(text) & body)


def _model_words(detail: dict | None) -> set[str]:
    """The reasons the model wrote in its own words (policy.plan_email adds them cleaned to 120 characters). They
    may repeat the email, so they are not quoted; the reasons code wrote (signals, calendar checks) are."""
    out = set()
    for e in (detail or {}).get("events", []):
        for reason in ((e.get("detail") or {}).get("classification") or {}).get("suspicion_reasons") or []:
            out.add(clean(str(reason), 120))
    return out


def _when(value: str, tz: ZoneInfo) -> str:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return ""
    dt = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(tz)
    hour = dt.hour % 12 or 12
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')} at {hour}:{dt.minute:02d} {dt.strftime('%p')}"


def _window(words: set[str], now: datetime, tz: ZoneInfo) -> tuple[datetime, datetime | None, str]:
    midnight = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    if "today" in words:
        return midnight, None, "today"
    if "yesterday" in words:
        return midnight - timedelta(days=1), midnight, "yesterday"
    return now - timedelta(days=DEFAULT_DAYS), None, f"the last {DEFAULT_DAYS} days"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def find(rows: list[dict], question: str) -> tuple[list[dict], list[str]]:
    """The emails the question is about, newest first, and the words that were looked for."""
    words = _words(question)
    terms = list(dict.fromkeys(w.strip(".'") for w in words if w.strip(".'") not in STOP_WORDS and len(w) >= 2))
    unique, seen = [], set()
    for row in rows:  # an email read in more than one run: its newest row
        if row["email_id"] not in seen:
            seen.add(row["email_id"])
            unique.append(row)
    if terms:
        scored = []
        for row in unique:
            hay = _words(" ".join((row["sender"], row["from_name"], row["subject"])))
            score = sum(1 for t in terms if any(h == t or h.startswith(t) for h in hay))
            if score:
                scored.append((score, row))
        best = max((s for s, _ in scored), default=0)
        return [r for s, r in scored if s == best], terms
    asked = set(words)

    def done(row: dict) -> set[str]:
        return {a["tool"] for a in row["actions"] if a["status"] == "done"}

    if asked & HELD_WORDS:
        return [r for r in unique if r["outcome"] == "held"], terms
    if asked & BOOKED_WORDS:
        return [r for r in unique if done(r) & CALENDAR_TOOLS], terms
    if asked & SENT_WORDS:
        return [r for r in unique if done(r) & ({"send_reply"} | CALENDAR_TOOLS)
                or any(b["outcome"] == "queued" for b in r["bundles"])], terms
    return unique, terms


def _went_out(detail: dict | None, tz: ZoneInfo) -> list[str]:
    out = []
    for e in (detail or {}).get("events", []):
        action = (e.get("detail") or {}).get("action") or {}
        if e.get("type") != "tool_result" or action.get("status") != "done":
            continue
        tool, args, when = action.get("tool"), action.get("args") or {}, _when(e.get("ts", ""), tz)
        if tool == "send_reply":
            line = f"a reply to {show_address(str(args.get('to', ''))) if args.get('to') else '?'}"
        elif tool in ("create_event", "confirm_hold"):
            people = ", ".join(show_address(str(a)) for a in args.get("attendees") or [])
            line = f"a meeting at {_when(args.get('start', ''), tz)} with {people or '?'}"
        elif tool == "update_event":
            line = f"a meeting moved to {_when(args.get('start', ''), tz)}"
        elif tool == "delete_event":
            line = "a meeting cancelled"
        elif tool == "ask_owner":
            line = "a question to you"
        else:
            continue
        line = f"{line}, sent {when}" if when else line
        if line not in out:
            out.append(line)
    return out


def _undo(row: dict, settings: Settings, ledger: Ledger, queued: dict[str, dict], tz: ZoneInfo) -> str:
    waiting = [b for b in row["bundles"] if b["outcome"] == "queued" and b["id"] in queued]
    if waiting:
        b = waiting[0]
        return (f"It waits in the outbox ({b['id']}) until {_when(queued[b['id']].get('due_at', ''), tz)}: press Undo "
                "on the Live screen of the monitor page (or POST /api/v1/outbox/" + b["id"] + "/cancel) and nothing goes out.")
    if row["outcome"] == "held":
        if row["email_id"] in release.released(settings):
            return "You have already released it."
        return ("If it is real, press Release on the approval page (POST /api/v1/held/" + row["email_id"] + "/release): "
                "the Stopped label comes off and it is yours to answer. Steward still sends nothing for it.")
    if row["outcome"] == "asked you":
        for qid, q in ledger.questions.items():
            if (q.get("email") or {}).get("id") == row["email_id"]:
                if q.get("status") == "open":
                    return (f"Question {qid} waits for you: reply to it with one word ({', '.join(q.get('options', []))}),"
                            " or answer it on the approval page.")
                return f"You answered question {qid}: {q.get('answer') or q.get('status', '')}."
        return "Answer the question about it on the approval page."
    tools = {a["tool"] for a in row["actions"] if a["status"] == "done"}
    if tools & CALENDAR_TOOLS:
        events = [k for k, b in ledger.bookings.items() if b.get("email_id") == row["email_id"]
                  and b.get("status") == "active"]
        where = f" (POST /api/v1/calendar/{events[0]}/cancel)" if events else ""
        return ("A sent email cannot be unsent. To move or cancel the meeting, drag it on Your week on the monitor "
                f"page{where}; the other person gets one short note.")
    if "send_reply" in tools:
        return "A sent reply cannot be unsent. Answer in the thread yourself if it needs correcting."
    if row["outcome"] == "left for you":
        return "Nothing to undo: it is in your inbox for you."
    return "Nothing to undo: Steward only labelled it."


def build_answer(settings: Settings, question: str, now: datetime, store: Store | None = None) -> dict:
    """The answer, built by code from the records. Reads only; returns {subject, body, matched, terms, ok,
    inbound}. `ok` is False when the records could not be read: the caller then sends nothing and asks again
    at the next run. `inbound` holds the email text (senders, names, subjects) the answer repeats."""
    from .store import Store

    own = store is None  # a Store opened here is closed here
    try:
        if own:
            store = Store.for_settings(settings)
        return _answer(settings, question, now, store)
    except Exception as exc:  # noqa: BLE001 (a locked or broken database: say so, never guess)
        lines = [f"You asked: {clean(question, 300) or '(no question)'}", "",
                 f"I could not read my records just now ({type(exc).__name__}). Ask again in a few minutes."]
        return {"subject": f"Steward answer: {clean(question, 80) or 'your question'}", "body": "\n".join(lines),
                "matched": [], "terms": [], "ok": False, "inbound": []}
    finally:
        if own and store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001 (closing a broken database must not hide the answer)
                pass


def _answer(settings: Settings, question: str, now: datetime, store) -> dict:
    tz = ZoneInfo(settings.timezone)
    words = set(_words(question))
    since, before, span = _window(words, now, tz)
    # The owner's own words are cleaned like any email text: a link or a token in them cannot trip the scan.
    lines = [f"You asked: {clean(question, 300) or '(no question)'}", ""]
    matched: list[str] = []
    inbound: list[str] = []
    store.sync(settings)
    rows = store.emails(limit=5000, since=_iso(since), before=_iso(before) if before else "")
    found, terms = find(rows, question)
    ledger = Ledger(settings.state_dir)
    queued = {b["id"]: b for b in Outbox(settings.state_dir).queued()}
    about = f" matching {', '.join(repr(clean(t, 40)) for t in terms)}" if terms else ""  # the owner's words, cleaned
    if not found:
        lines += [f"I found no email{about} in my records for {span}."]
    else:
        more = len(found) - MAX_MATCHES
        lines += [f"I found {len(found)} email{'s' if len(found) != 1 else ''}{about} for {span}"
                  + (f"; here are the newest {MAX_MATCHES}." if more > 0 else ".")]
    for number, row in enumerate(found[:MAX_MATCHES], 1):
        detail = store.email(row["email_id"])
        message = (detail or {}).get("message") or {}
        body = _shingles(" ".join([message.get("body_text") or "", *(message.get("hidden_text") or [])]))
        name = clean(row["from_name"], 60)
        address = show_address(row["sender"])
        who = f"{name} <{address}>" if name else f"<{address}>"
        inbound += [str(row["sender"]), str(row["from_name"]), str(row["subject"])]
        model = _model_words(detail)
        reasons = [r for r in row["reasons"] if r]
        model |= {plainwords.plain(m) for m in model}  # the row's reasons are in plain words (plainwords.py)
        kept = [clean(r, 160) for r in reasons if r not in model and not _quotes(r, body)]
        why = "; ".join(kept) or "no reason in Steward's own words was recorded"
        if len(kept) < len(reasons):
            why += " (reasons in the model's or the email's own words are left out)"
        out = _went_out(detail, tz)
        lines += ["", f"{number}. {who}, subject \"{clean(row['subject'], 100) or '(none)'}\", read {_when(row['ts'], tz)}",
                  f"   What I did: {OUTCOMES.get(row['outcome'], row['outcome'])}"
                  + (f" (lane {row['lane']})." if row["lane"] else "."),
                  f"   Why: {why}.",
                  f"   What went out: {'; '.join(out) if out else 'nothing'}.",
                  f"   Undo or release: {_undo(row, settings, ledger, queued, tz)}"]
        matched.append(row["email_id"])
    lines += ["", "This answer was built from Steward's own records by code; no model wrote it, and no email text "
              "is quoted beyond the sender and the subject. Asking changes nothing: to act, use the approval page.",
              "", "Steward (automated assistant)"]
    subject = f"Steward answer: {clean(question, 80) or 'your question'}"
    return {"subject": subject, "body": "\n".join(lines), "matched": matched, "terms": terms, "ok": True,
            "inbound": inbound}


# --- the asks themselves ---------------------------------------------------------------------

def _seen_file(settings: Settings):
    return settings.state_dir / "owner_asks_seen.json"


def _seen_record(settings: Settings) -> dict[str, str]:
    """{ask email id: when it was dealt with}. An older file was a plain list of ids: they count as dealt
    with now, and are dropped a day later like the rest."""
    try:
        data = json.loads(_seen_file(settings).read_text())
    except (OSError, ValueError):
        return {}
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if isinstance(data, list):
        return {str(i): stamp for i in data}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def seen(settings: Settings) -> set[str]:
    return set(_seen_record(settings))


def mark_seen(settings: Settings, ids: set[str], now: datetime | None = None) -> None:
    """Remember the ids dealt with, written whole (never half a file), and forget those older than SEEN_DAYS:
    Gmail's search for asks looks back one day, so an older id can never come back."""
    now = now or datetime.now(timezone.utc)
    record = _seen_record(settings)
    stamp = now.isoformat(timespec="seconds")
    for i in ids:
        record.setdefault(i, stamp)
    cutoff = now - timedelta(days=SEEN_DAYS)

    def recent(value: str) -> bool:
        try:
            when = datetime.fromisoformat(value)
        except ValueError:
            return False
        return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)) >= cutoff

    record = {k: v for k, v in record.items() if recent(v)}
    write_private_atomic(_seen_file(settings), json.dumps(record, sort_keys=True))
