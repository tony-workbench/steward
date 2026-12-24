"""Ask the owner by email when a decision is the owner's to make, then act on the answer.

When Steward asks (`policy.plan_email` adds an `ask_owner` step):

| Situation | Options offered |
|---|---|
| A meeting request from someone not on the allowlist, with no hard warning signs | BOOK, PROPOSE, IGNORE |
| The same, but the display name claims a role (CEO, IT, HR...) the domain does not back up | PROPOSE, IGNORE |
| A calendar invite whose date, time or time zone disagrees with itself or the email, from someone not on the allowlist (an allowlisted sender is asked directly instead) | PROPOSE, IGNORE |

Mail with a hard warning sign (failed DMARC, a look-alike domain, injection...) is never put to
the owner as a question: it is held and reported in the digest, so a phishing email cannot be
turned into a "should I answer?" prompt.

The question goes only to the owner (guard rule `question_owner_only`), names the email and the
options, and asks for a one-word reply in the same thread. On every later run Steward reads that
thread. An answer counts only if it is in the question's own thread and was sent from the owner's
account (Gmail's SENT label, which a forged From header cannot add). Anything else in the thread
is ignored and written to the trace as a `guardrail_block` with rule `owner_answer_only`.

What each answer does, through the same guard and undo window as everything else:

- BOOK: plan the email again as if the sender were on the allowlist, for this one email only.
- PROPOSE: plan it again with no proposed time, so the sender is offered free times.
- IGNORE: label it `Steward/Ignored` and do nothing else.

An unanswered question expires after `QUESTION_EXPIRY_HOURS` (96) and counts as not approved.

The owner can also answer on the monitor page or through the backend's API
(`POST /api/v1/questions/<id>/answer`, see api.py). That answer never travels by email: the API
listens only on 127.0.0.1, needs the owner's API token, and writes `answers/<id>.json` in the state
folder, which the next run reads as an answer from the owner. It must be one of the options the
question offered, and only the first answer for a question is kept.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .clock import now_utc
from .config import Settings
from .models import Action, Classification, Email
from .redact import show_address
from .signals import Signals

if TYPE_CHECKING:
    from .ledger import Ledger
    from .policy import BusyLookup, Plan

OPTIONS_HELP = {
    "ONCE": "only this once: book the time they asked for if it is free; nothing else, and anything more "
            "in the thread comes back to you",
    "BOOK": "approve this one task: book the time they asked for (or offer free times and book the one they "
            "pick), with them only, in this thread, for up to a few rounds",
    "ALWAYS": "the same, and give them a standing key: from now on Steward books with them without asking you",
    "PROPOSE": "approve this one task, starting with three free times for them to pick from",
    "IGNORE": "leave it, labelled Steward/Ignored; nothing is sent",
    "NEVER": "leave it, and put them on your Never list: Steward never answers them or asks you about them again",
}
ANSWER = re.compile(r"^\s*(ONCE|BOOK|ALWAYS|PROPOSE|IGNORE|NEVER)\b", re.IGNORECASE)


QID_PATTERN = r"Q-[0-9a-f]{32}"


def _question_key(s: Settings) -> bytes:
    """A 256-bit secret made with `secrets` on first use and kept in the state folder (mode 0600)."""
    path = Path(s.state_dir) / "question_key"
    try:
        key = bytes.fromhex(path.read_text().strip())
        if len(key) == 32:
            return key
    except (OSError, ValueError):
        pass
    key = secrets.token_bytes(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(key.hex() + "\n")
    except FileExistsError:
        return bytes.fromhex(path.read_text().strip())
    except OSError:
        pass  # a read-only state folder: the id is still unguessable, only not stable across runs
    return key


def new_question_id(mail: Email, s: Settings) -> str:
    """128 bits of HMAC-SHA256 under a random secret only this install knows, over the mailbox's own id
    for the email (not the Message-ID, which the sender chooses). No sender can predict an id or make two
    of their emails share one, so an answer to one can never apply to another. The same email gets the
    same id again after a crash, so the question is not sent twice."""
    digest = hmac.new(_question_key(s), ("q1\0" + mail.id).encode(), hashlib.sha256).hexdigest()
    return "Q-" + digest[:32]


def question_id(action: Action) -> str:
    """The id of a question built by build_question."""
    return (action.args.get("record") or {}).get("qid", "")


def build_question(mail: Email, sig: Signals, cls: Classification, s: Settings, why: str, options: list[str],
                   clean: Callable[[str, int], str], calendar: dict | None = None) -> Action:
    qid = new_question_id(mail, s)
    who = clean(mail.from_name, 60)
    lines = [f"Steward needs a decision from you ({qid}).", "",
             f"From: {who + ' ' if who else ''}<{show_address(mail.from_addr)}>",
             f"Subject: {clean(mail.subject, 100)}",
             f"About: {clean(cls.summary, 160)}", "",
             f"Why I am asking: {why}", ""]
    if calendar and calendar.get("why"):  # the time they asked for, checked against your calendar by code
        lines += ["Your calendar: " + clean(calendar["why"], 200), ""]
    if sig.soft:
        lines += ["What I noticed: " + "; ".join(clean(x, 80) for x in sig.soft[:4]) + ".", ""]
    lines += ["Reply to this email with one word:"]
    lines += [f"  {o} - {OPTIONS_HELP[o]}" for o in options]
    lines += ["", "Only a reply from your own account in this thread counts. Until you answer, the email stays "
              "in your inbox, labelled Steward/NeedsYou, and nothing is sent to the sender.",
              "", "Steward (automated assistant)"]
    subject = f"Steward question {qid}: {clean(mail.subject, 60) or 'an email'}"
    record = {"qid": qid, "why": why, "options": options, "email": mail.public_view(), "signals": sig.to_dict(),
              "classification": cls.model_dump(mode="json"), "calendar": calendar or {}}
    return Action("ask_owner", {"to": s.owner_email, "subject": subject, "body": "\n".join(lines),
                                "record": record}, mail.id)


def remember_question(ledger: Ledger, action: Action, now_iso: str) -> bool:
    """Record a question that was sent. An id that is already in the ledger is never overwritten,
    answered or not: the new record is dropped and False is returned. A gathered email of waiting
    questions (question_budget.py) fills in the thread of each question it carried that is still open."""
    record = dict(action.args.get("record") or {})
    result = getattr(action, "result", None) or {}
    thread = {"message_id": result.get("message_id", ""), "thread_id": result.get("thread_id", ""),
              "gmail_id": result.get("gmail_id", "")}
    if record.get("batch"):
        batch = list(record["batch"])
        for position, qid in enumerate(batch, 1):
            question = ledger.questions.get(qid)
            if question is not None and question.get("status") == "open" and question.get("emailed") is not True:
                question.update(thread, emailed=True, emailed_at=now_iso, batch=batch, position=position)
                question.pop("bundle", None)
                if "wait" in question:
                    question["waited"] = question.pop("wait")  # kept: why and how long its email waited
        ledger.save()
        return True
    qid = record.pop("qid", "")
    if not qid or qid in ledger.questions:
        return False
    ledger.questions[qid] = {**record, "status": "open", "asked_at": now_iso, "about": action.args.get("subject", ""),
                             **thread, "seen": [], "emailed": True, "emailed_at": now_iso}
    ledger.save()
    return True


def first_word(mail: Email) -> str:
    """The answer: the first word of the reply above any quoted text."""
    for line in (mail.body_text or "").splitlines():
        if line.strip().startswith(">") or re.match(r"(?i)^on .+ wrote:$", line.strip()):
            break
        match = ANSWER.match(line)
        if match:
            return match.group(1).upper()
        if line.strip():
            return ""
    return ""


def answer_word(mail: Email, qid: str, question: dict) -> str:
    """The owner's answer to one question. A question emailed alone: the first word of the reply. One of several
    gathered in one email: the word on the line that starts with its number ("2 BOOK") or its id."""
    batch = question.get("batch") or []
    if len(batch) < 2:
        return first_word(mail)
    number = str(question.get("position") or (batch.index(qid) + 1 if qid in batch else ""))
    for line in (mail.body_text or "").splitlines():
        text = line.strip()
        if text.startswith(">") or re.match(r"(?i)^on .+ wrote:$", text):
            break
        match = re.match(r"(?i)^#?(\d{1,2}|" + QID_PATTERN + r")\s*[:.)-]?\s+(\w+)\b", text)
        if match and match.group(1) in (number, qid) and ANSWER.match(match.group(2)):
            return match.group(2).upper()
    return ""


def answer_actions(question: dict, answer: str, s: Settings, now: datetime, busy: BusyLookup,
                   plan_email: Callable[..., Plan]) -> tuple[Email, str, list[Action], dict]:
    """The plan an answer stands for. Built by the same policy code, with the sender allowed for
    this one email (ALWAYS plans like BOOK; its standing key is written by the agent)."""
    mail = Email.from_view(question["email"])
    if answer in ("IGNORE", "NEVER"):
        name = "Never" if answer == "NEVER" else "Ignored"
        actions = [Action("add_label", {"label": f"{s.label_prefix}/{name}"}, mail.id)]
        return mail, "fyi", actions, {"note": "You said ignore. Left alone, labelled Ignored." if answer == "IGNORE"
                                      else "You said never. Left alone, and they are on your Never list."}
    sig = Signals.from_dict(question["signals"])
    sig.invite_problems = []
    cls = Classification.model_validate(question["classification"])
    if answer == "PROPOSE":
        cls = cls.model_copy(update={"proposed_times": []})
    allowed = Settings(**{**s.__dict__})
    allowed.allowlist = list(s.allowlist) + [mail.from_addr]
    plan = plan_email(mail, sig, cls, allowed, now, busy)
    if answer == "ONCE" and not any(a.tool == "create_event" for a in plan.actions):
        # Only this once means the time they asked for: if it is not free, nothing is sent and it is yours.
        label = Action("add_label", {"label": f"{s.label_prefix}/NeedsYou"}, mail.id)
        return mail, "meeting_request", [label, Action("mark_processed", {}, mail.id)], {
            "note": "You said only this once, but the time they asked for is not free (or none was named). "
                    "Nothing was sent; it is yours."}
    return mail, plan.lane, plan.actions, plan.digest


def write_mock_answer(settings: Settings, qid: str, word: str) -> Path:
    """Mock mode stand-in for the owner replying from Gmail: an email in the owner's Sent folder."""
    from .ledger import Ledger

    question = Ledger(settings.state_dir).questions.get(qid)
    if not question:
        raise KeyError(f"no question {qid}")
    if not question.get("message_id"):  # its email waits (question_budget.py): there is nothing to reply to yet
        raise LookupError(f"the email for {qid} has not gone out yet (it asks at "
                          f"{(question.get('wait') or {}).get('asks_at', 'the next run')}); answer it on the approval page")
    msg = EmailMessage()
    msg["From"] = settings.owner_email
    msg["To"] = settings.owner_email
    msg["Subject"] = "Re: " + question.get("about", qid)
    msg["Message-ID"] = make_msgid(domain=settings.owner_email.split("@")[-1])
    msg["In-Reply-To"] = question.get("message_id", "")
    msg["References"] = question.get("message_id", "")
    batch = question.get("batch") or []
    line = f"{question.get('position') or batch.index(qid) + 1} {word}" if len(batch) > 1 else word
    msg.set_content(f"{line}\n\n> {question.get('about', '')}\n")
    folder = settings.state_dir / "owner_sent"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"answer-{qid}-{len(list(folder.glob('*.eml'))) + 1}.eml"
    path.write_bytes(bytes(msg))
    return path


def expired(question: dict, now: datetime, hours: int) -> bool:
    try:
        asked = datetime.fromisoformat(question.get("asked_at", ""))
    except ValueError:
        return False
    return now - asked > timedelta(hours=hours)


def _answer_file(settings: Settings, qid: str) -> Path:
    if not re.fullmatch(QID_PATTERN, qid):
        raise ValueError(f"not a question id: {qid!r}")
    return settings.state_dir / "answers" / f"{qid}.json"


def write_local_answer(settings: Settings, qid: str, word: str, source: str = "api", days: int | None = None) -> dict:
    """The owner's answer from the API or the monitor page. The first answer wins: a second one
    for the same question is refused (FileExistsError). An approval carries a one-time permit that
    expires after PERMIT_MINUTES (grants.py); `days` limits an ALWAYS key."""
    from . import grants

    path = _answer_file(settings, qid)
    path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {"qid": qid, "answer": word, "source": source, "at": now_utc().isoformat(timespec="seconds")}
    if word in grants.APPROVE:
        grants.issue_permit(record, qid, word, settings.state_dir / "permits", minutes=settings.permit_minutes)
    if word == "ALWAYS" and days:
        record["days"] = int(days)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # atomic "only if it is not there yet"
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(record) + "\n")
    return record


def drop_local_answer(settings: Settings, qid: str) -> None:
    """Forget an answer whose permit ran out, so the question can be answered again."""
    try:
        _answer_file(settings, qid).unlink()
    except FileNotFoundError:
        pass


def local_answer(settings: Settings, qid: str) -> tuple[Email, dict] | None:
    """The answer written by write_local_answer, as a trusted reply in the question's thread."""
    try:
        record = json.loads(_answer_file(settings, qid).read_text())
    except (OSError, ValueError):
        return None
    word = str(record.get("answer", "")).upper()
    mail = Email(id=f"local:{qid}", thread_id="", from_addr=settings.owner_email, from_name="", to=[], cc=[],
                 reply_to=[], subject="", date=None, message_id="", references="", body_text=word)
    return mail, record
