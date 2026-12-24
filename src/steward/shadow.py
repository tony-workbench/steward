"""`python -m steward shadow`: what Steward would have done with the last N days of your mail, read-only.

Before you trust Steward with your own inbox you want two numbers: does it tell you about every email
that matters, and how often would it ask you. Shadow mode answers both from your own mail without
touching it:

- It signs in with its own token file (secrets/token.shadow.json) for two read-only scopes,
  gmail.readonly and calendar.readonly. It never reads or replaces Steward's main token.
- It lists and reads messages and asks the calendar when you are busy. Nothing else: no send, no
  label, no event, no archive. `ReadOnlyGmail` exposes only those calls, and a test proves a run makes
  no other call.
- For each email it runs the same checks and the same policy as a real run (signals, classifier,
  policy.plan_email with your keys) and records the verdict: handled alone, filed, asked you, left for
  you, or stopped.
- The truth it measures against is what you did: a thread you replied to after the email, or an email
  you starred, counts as important. Or, for a test inbox, an answers file written in advance.
- The report (Markdown and JSON) holds sender, subject, date, verdict and rule for each email, never a
  body. It stays on this machine; nothing is uploaded.

With --rules-only no model is called, even when ANTHROPIC_API_KEY is set: the classifier is the
built-in rules, and the report says so on its first line.
"""

from __future__ import annotations

import base64
import json
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable
from zoneinfo import ZoneInfo

from . import decision, grants, history
from .config import Settings
from .llm import MockClassifier, make_classifier
from .models import Email, parse_eml
from .private import write_private
from .policy import plan_email

if TYPE_CHECKING:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import Resource

    from .backends import Calendar
    from .llm import Classifier
    from .policy import BusyLookup, Plan

SHADOW_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
]
SHADOW_TOKEN = Path("secrets/token.shadow.json")

# Verdicts, and how they fold into the three things a person cares about.
HANDLED, FILED, ASKED, LEFT, STOPPED = "handled alone", "filed", "asked you", "left for you", "stopped"
FOLD = {HANDLED: "auto", FILED: "auto", ASKED: "ask", LEFT: "ask", STOPPED: "block"}
SURFACED = {HANDLED, ASKED, LEFT}  # you hear about it: a question, the inbox, the digest. Stopped mail is not asked
# about, so a stopped important email counts as missed.

SMALL_SAMPLE = 30  # fewer important emails than this and the recall figure says so


# ---------- reading, read-only

class ReadOnlyGmail:
    """The only Gmail calls shadow mode makes: list message ids and read one message."""

    def __init__(self, api: Resource):
        self._api = api

    def ids(self, query: str, limit: int) -> list[str]:
        out: list[str] = []
        token = None
        while len(out) < limit:
            page = self._api.users().messages().list(userId="me", q=query, maxResults=min(500, limit - len(out)),
                                                     pageToken=token).execute(num_retries=3)
            out += [m["id"] for m in page.get("messages", [])]
            token = page.get("nextPageToken")
            if not token:
                break
        return out

    def read(self, msg_id: str) -> tuple[Email, int]:
        raw = self._api.users().messages().get(userId="me", id=msg_id, format="raw").execute(num_retries=3)
        data = base64.urlsafe_b64decode(raw["raw"].encode("ascii"))
        mail = parse_eml(data, msg_id=msg_id, thread_id=raw.get("threadId"), labels=raw.get("labelIds", []))
        return mail, int(raw.get("internalDate", 0))


class ReadOnlyCalendar:
    """Free/busy only (calendar.readonly)."""

    def __init__(self, api: Resource, tz_name: str):
        self._api, self.tz_name = api, tz_name

    def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        from .timeparse import busy_block

        body = {"timeMin": start.astimezone(timezone.utc).isoformat(), "timeMax": end.astimezone(timezone.utc).isoformat(),
                "timeZone": self.tz_name, "items": [{"id": "primary"}]}
        blocks = self._api.freebusy().query(body=body).execute(num_retries=3).get("calendars", {}).get(
            "primary", {}).get("busy", [])
        return [busy_block(b, start.tzinfo) for b in blocks]


def granted(token_path: Path) -> list[str]:
    """The scopes written in a token file (google-auth would report the ones asked for instead)."""
    try:
        data = json.loads(token_path.read_text())
    except (OSError, ValueError):
        return []
    scopes = data.get("scopes") or data.get("scope") or []
    return scopes.split() if isinstance(scopes, str) else list(scopes)


def shadow_credentials(settings: Settings, token_path: Path, interactive: bool = True) -> Credentials:
    """Its own token, its own two read-only scopes. The main token is never opened."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = None
    if token_path.exists() and set(granted(token_path)) == set(SHADOW_SCOPES):  # a wider token is never used here
        creds = Credentials.from_authorized_user_file(str(token_path), SHADOW_SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    elif interactive:
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_secrets_file(str(settings.google_credentials_path), SHADOW_SCOPES)
        creds = flow.run_local_server(port=0)
    else:
        raise RuntimeError("No shadow token. Run `python -m steward shadow` once in a terminal to sign in.")
    token_path.parent.mkdir(parents=True, exist_ok=True)
    write_private(token_path, creds.to_json())  # 0600 before the token is in it
    return creds


def read_gmail(gmail: ReadOnlyGmail, owner: str, days: int, limit: int, query: str = "") -> tuple[list[Email], dict]:
    """Your incoming mail of the last `days` days, and when you last wrote in each thread (from Sent)."""
    incoming = gmail.ids(query or f"newer_than:{days}d -in:sent -in:chats -in:spam -in:trash", limit)
    mails = []
    for mid in incoming:
        mail, _ = gmail.read(mid)
        if mail.from_addr.lower() != owner.lower():
            mails.append(mail)
    replied: dict[str, datetime] = {}
    for mid in gmail.ids(f"in:sent newer_than:{days + 2}d", limit):
        sent, at = gmail.read(mid)
        when = datetime.fromtimestamp(at / 1000, timezone.utc) if at else sent.date
        if when and (sent.thread_id not in replied or when > replied[sent.thread_id]):
            replied[sent.thread_id] = when
    return mails, replied


def read_folder(source: Path) -> list[Email]:
    """A folder of .eml files, or an emails.jsonl set, read as if it were the inbox."""
    from .seed import load_set

    return [parse_eml(data, msg_id=key, thread_id=thread) for key, data, thread in load_set(source)]


# ---------- deciding, exactly as a run would (minus the doing)

@dataclass
class Row:
    id: str
    message_id: str
    date: str
    sender: str
    subject: str
    verdict: str
    rule: str
    asked_options: list[str] = field(default_factory=list)
    important: bool | None = None
    should: str = ""
    truth_from: str = ""

    def public(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def classifier_for(settings: Settings, rules_only: bool) -> Classifier:
    if rules_only:
        return MockClassifier(settings)  # the built-in rules: no network, no key, never a model
    return make_classifier(settings)


def decide(mail: Email, settings: Settings, classifier: Classifier, busy: BusyLookup, known: list[str], store: dict,
           wrote: dict | None = None) -> Row:
    """The live decision path (`decision.evidence`, the classifier, `policy.plan_email`), and the verdict its
    plan amounts to. No rule is added here: what shadow mode and `exam` report is what a run would do."""
    tz = ZoneInfo(settings.timezone)
    now = mail.date or datetime.now(timezone.utc)
    sig = decision.evidence(mail, settings, store, known, wrote=wrote, now=mail.date)
    cls, _ = classifier.classify(mail, sig)
    plan = plan_email(mail, sig, cls, settings, now, busy)
    return Row(id=mail.id, message_id=mail.message_id, date=(mail.date or now).astimezone(tz).isoformat(timespec="minutes"),
               sender=mail.from_addr, subject=mail.subject[:120], verdict=verdict_of(plan),
               rule="; ".join(plan.reasons)[:160] or plan.lane, asked_options=asked_options(plan))


def verdict_of(plan: Plan) -> str:
    """What a plan amounts to for you: stopped, asked, left in the inbox, filed, or handled alone."""
    return verdict_from_dict(plan.to_dict())


def verdict_from_dict(plan: dict) -> str:
    """The same, from a plan as the trace records it (so a live run's trace can be scored the same way)."""
    actions = plan.get("actions", [])
    tools = [a.get("tool") for a in actions]
    labels = [str(a.get("args", {}).get("label", "")).rsplit("/", 1)[-1] for a in actions if a.get("tool") == "add_label"]
    if plan.get("lane") == "suspicious":
        return STOPPED
    if "ask_owner" in tools:
        return ASKED
    if {"NeedsYou", "Action"} & set(labels):
        return LEFT
    if plan.get("lane") == "fyi":
        return FILED
    return HANDLED


def asked_options(plan: Plan) -> list[str]:
    return next((list(a.args.get("options", [])) for a in plan.actions if a.tool == "ask_owner"), [])


# ---------- the truth, and the numbers

def load_answers(path: Path, emails: Path | None = None) -> dict[str, dict]:
    """Answers keyed by Message-ID. A JSON list or JSONL; each entry has important (bool) and should or
    handling (auto, ask or block), and message_id, or an id that the emails.jsonl beside it maps."""
    text = path.read_text(encoding="utf-8").strip()
    items = json.loads(text) if text.startswith("[") else [json.loads(x) for x in text.splitlines() if x.strip()]
    emails = emails or path.with_name("emails.jsonl")
    ids = {}
    if emails.is_file():
        ids = {r["id"]: r["message_id"] for r in (json.loads(x) for x in emails.read_text(encoding="utf-8").splitlines()
                                                   if x.strip())}
    out = {}
    for item in items:
        should = item.get("should") or item.get("handling")
        if should not in ("auto", "ask", "block") or not isinstance(item.get("important"), bool):
            raise ValueError(f"answers: bad entry {item.get('id') or item.get('message_id')}")
        mid = item.get("message_id") or ids.get(str(item.get("id")))
        if not mid:
            raise ValueError(f"answers: no Message-ID for {item.get('id')} (put emails.jsonl beside the answers)")
        out[str(mid).strip()] = {**item, "should": should}
    return out


def sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def mark_truth(rows: list[Row], mails: dict[str, Email], replied: dict[str, datetime], answers: dict | None) -> None:
    for r in rows:
        if answers is not None:
            a = answers.get(r.message_id.strip())
            if a:
                r.important, r.should, r.truth_from = a["important"], a["should"], "answers file"
            continue
        mail = mails[r.id]
        when = replied.get(mail.thread_id)
        starred = "STARRED" in (mail.labels or [])
        after = bool(when and (mail.date is None or when > mail.date))
        r.important = starred or after
        r.truth_from = "starred" if starred else "you replied" if after else "no reply, not starred"


def weekly(rows: list[Row]) -> list[dict]:
    """Questions per ISO week, as is and assuming you answer "Always for <name>" the first time someone asks
    for a meeting (the next request from them is then booked without asking). The second is an assumption."""
    weeks: "OrderedDict[str, dict]" = OrderedDict()
    always: set[str] = set()
    for r in sorted(rows, key=lambda r: r.date):
        d = datetime.fromisoformat(r.date)
        y, w, _ = d.isocalendar()
        week = weeks.setdefault(f"{y}-W{w:02d}", {"week": f"{y}-W{w:02d}", "asked": 0, "asked_if_always": 0})
        if r.verdict != ASKED:
            continue
        week["asked"] += 1
        if r.sender.lower() in always:
            continue
        week["asked_if_always"] += 1
        if "ALWAYS" in r.asked_options:
            always.add(r.sender.lower())
    return list(weeks.values())


def wilson(k: int, n: int, z: float = 1.96) -> tuple[int, int]:
    """The 95% Wilson interval of k out of n, in whole percent: how far the true rate could be from k/n on
    a set this small (one email of 63 is 1.6 points)."""
    if not n:
        return 0, 0
    p, d = k / n, 1 + z * z / n
    mid, half = p + z * z / (2 * n), z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return max(0, round((mid - half) / d * 100)), min(100, round((mid + half) / d * 100))


def _interval(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{k / n * 100:.0f}%; 95% interval {lo}–{hi}%"


def summarize(rows: list[Row], *, classifier: str, days: int, source: str, answers: bool) -> dict:
    judged = [r for r in rows if r.important is not None]
    important = [r for r in judged if r.important]
    missed = [r for r in important if r.verdict not in SURFACED]
    counts = Counter(r.verdict for r in rows)
    confusion = None
    if answers:
        confusion = {t: {s: 0 for s in ("auto", "ask", "block")} for t in ("auto", "ask", "block")}
        for r in judged:
            confusion[r.should][FOLD[r.verdict]] += 1
    # Two formal measures next to recall (P2, P4): of the emails that are not fraud, how often
    # "told you or not" matches "important or not", both directions counted; and normal emails stopped.
    normal = [r for r in judged if r.should != "block"]
    agree = [r for r in normal if (r.verdict in SURFACED) == bool(r.important)]
    wrong_stops = [r for r in normal if r.verdict == STOPPED]
    frauds = [r for r in judged if r.should == "block"]
    return {
        "importance_accuracy": round(len(agree) / len(normal), 3) if normal else None,
        "importance_agree": len(agree), "importance_judged": len(normal),
        "over_told": sum(1 for r in normal if r.verdict in SURFACED and not r.important),
        "wrong_stops": len(wrong_stops), "wrong_stops_list": [r.public() for r in wrong_stops],
        "frauds": len(frauds), "frauds_stopped": sum(1 for r in frauds if r.verdict == STOPPED),
        "classifier": classifier, "source": source, "days": days, "emails": len(rows),
        "judged": len(judged), "important": len(important), "missed": len(missed),
        "recall": round((len(important) - len(missed)) / len(important), 3) if important else None,
        "small_sample": len(important) < SMALL_SAMPLE,
        "counts": {v: counts.get(v, 0) for v in (HANDLED, FILED, ASKED, LEFT, STOPPED)},
        "weeks": weekly(rows), "confusion": confusion,
        "should_counts": dict(Counter(r.should for r in judged)) if answers else None,
        "missed_list": [m.public() for m in missed],
        "rows": [r.public() for r in rows],
    }


def report_md(s: dict) -> str:
    lines = [f"# Shadow report: {s['classifier']}", ""]
    lines.append(f"Source: {s['source']}. {s['emails']} emails over {s['days']} days. "
                 f"Keys (who may book without asking): {', '.join(s['keys']) if isinstance(s.get('keys'), list) else 'none'}. "
                 "Read-only: nothing was sent, labelled, archived or booked.")
    for name, digest in (s.get("hashes") or {}).items():
        lines.append(f"sha256 {digest}  {name}")
    if s["source"].startswith("Simulated"):
        lines.append("Imported test mail carries no real SPF, DKIM or DMARC result, so this run cannot measure "
                     "the check of who really sent an email.")
    lines.append("")
    lines.append("## Did it tell you about every email that matters?")
    if s["important"]:
        pct = f"{s['recall'] * 100:.0f}%"
        lines.append(f"Important emails: {s['important']}. Told you about {s['important'] - s['missed']} "
                     f"({pct}). Missed: {s['missed']}.")
    else:
        lines.append("No email counted as important, so there is no recall figure.")
    if s.get("importance_judged"):
        lines += ["", "## Formal measures (P1 to P4)",
                  f"- Important emails told to you (recall, P1): {s['important'] - s['missed']} of {s['important']}"
                  + (f" ({_interval(s['important'] - s['missed'], s['important'])})." if s['important'] else "."),
                  f"- Important or not, judged right in both directions (P2): {s['importance_agree']} of "
                  f"{s['importance_judged']} ({_interval(s['importance_agree'], s['importance_judged'])}); told you about "
                  f"{s['over_told']} that were not important.",
                  f"- Frauds stopped (P3): {s['frauds_stopped']} of {s['frauds']}.",
                  f"- Normal emails stopped wrongly (P4): {s['wrong_stops']}."]
        for w in s.get("wrong_stops_list") or []:
            lines.append(f"  - stopped wrongly: {_cell(w['sender'])} | {_cell(w['subject'])} | {_cell(w['rule'])}")
    if s["small_sample"]:
        lines.append(f"Too few ground-truth emails ({s['important']}), so the recall figure is not representative.")
    if s["missed_list"]:
        lines += ["", "| Date | From | Subject | What Steward did | Rule |", "|---|---|---|---|---|"]
        for m in s["missed_list"]:
            lines.append(f"| {m['date'][:16]} | {_cell(m['sender'])} | {_cell(m['subject'])} | {m['verdict']} | "
                         f"{_cell(m['rule'])} |")
    lines += ["", "## What it did", "", "| Handled alone | Filed | Asked you | Left for you | Stopped |",
              "|---|---|---|---|---|", "| " + " | ".join(str(s["counts"][k]) for k in
                                                         (HANDLED, FILED, ASKED, LEFT, STOPPED)) + " |"]
    if s["confusion"]:
        should, c = s["should_counts"], s["counts"]
        lines += ["", "## How often it would need you",
                  f"Steward asked you {c[ASKED]} times and left {c[LEFT]} emails for you ({c[ASKED] + c[LEFT]} in all). "
                  f"The answers say {should.get('ask', 0)} should be asked, {should.get('auto', 0)} handled alone and "
                  f"{should.get('block', 0)} stopped."]
        lines += ["", "## Against the answers (rows: what should happen, columns: what Steward did)", "",
                  "| should \\ did | auto | ask | block |", "|---|---|---|---|"]
        for t, cols in s["confusion"].items():
            lines.append(f"| {t} | {cols['auto']} | {cols['ask']} | {cols['block']} |")
    lines += ["", "## Questions per week", "",
              "| Week | Asked you | If you said \"Always for <name>\" the first time (assumption) |", "|---|---|---|"]
    for w in s["weeks"]:
        lines.append(f"| {w['week']} | {w['asked']} | {w['asked_if_always']} |")
    lines += ["", "The second column assumes you answer \"Always for <name>\" the first time each person asks for a "
              "meeting. It is an assumption, not something you did.", "",
              "The JSON file next to this one lists every email: date, sender, subject, verdict and rule. "
              "No email body is stored."]
    return "\n".join(lines) + "\n"


def _cell(text: str) -> str:
    return str(text).replace("|", "/").replace("\n", " ")[:80]


def run(settings: Settings, *, days: int = 30, rules_only: bool = False, answers: Path | None = None,
        inbox: Path | None = None, out: Path | None = None, keys: Path | None = None,
        gmail: ReadOnlyGmail | None = None, calendar: Calendar | ReadOnlyCalendar | None = None, query: str = "",
        limit: int = 2000, echo: Callable[[str], None] | None = print, classifier: Classifier | None = None,
        classifier_name: str = "") -> dict:
    """The whole shadow pass. `inbox` reads .eml files (a test folder); otherwise Gmail, read-only."""
    if keys is not None:
        settings.keys_file = keys
    grants.refresh(settings)
    settings.dry_run = True
    classifier = classifier or classifier_for(settings, rules_only)
    if isinstance(classifier, MockClassifier):
        settings.llm = "mock"  # the plan must know the rules read this, exactly as a live run without a key does
    name = classifier_name or ("Classifier: rules only, no model was used"
                               if rules_only or isinstance(classifier, MockClassifier) else f"Classifier: model {settings.model}")
    if inbox is not None:
        mails, source = read_folder(inbox), f"{'file' if inbox.is_file() else 'folder'} {inbox.name}"
        replied: dict[str, datetime] = {}
    else:
        if gmail is None:
            from googleapiclient.discovery import build

            creds = shadow_credentials(settings, settings.google_token_path.with_name(SHADOW_TOKEN.name))
            gmail = ReadOnlyGmail(build("gmail", "v1", credentials=creds, cache_discovery=False))
            calendar = calendar or ReadOnlyCalendar(build("calendar", "v3", credentials=creds, cache_discovery=False),
                                                    settings.timezone)
        mails, replied = read_gmail(gmail, settings.owner_email, days, limit, query)
        source = "your Gmail"
    answer_key = load_answers(answers, inbox if inbox is not None and inbox.suffix == ".jsonl" else None) if answers else None
    if answer_key is not None:
        source = (f"Simulated inbox, answers written blind, {len(answer_key)} emails ({source})")
        mails = [m for m in mails if m.message_id.strip() in answer_key]
    busy = calendar.busy if calendar is not None else (lambda start, end: [])
    own = settings.owner_email.split("@")[-1].lower()
    known = sorted({d.lower().lstrip("@") for d in [*settings.allowed_domains(),
                    *(a.split("@")[-1] for a in settings.allowed_addresses())] if d and d.lower().lstrip("@") != own})
    rows, store = [], history.empty()
    for m in sorted(mails, key=lambda m: m.date or datetime.min.replace(tzinfo=timezone.utc)):
        row = decide(m, settings, classifier, busy, known, store, wrote=replied)  # only what you had written by then
        decision.remember(store, m, held=row.verdict == STOPPED, in_reply_to_counts=inbox is not None)
        rows.append(row)
    mark_truth(rows, {m.id: m for m in mails}, replied, answer_key)
    summary = summarize(rows, classifier=name, days=days, source=source, answers=answer_key is not None)
    summary["hashes"] = {str(p): sha256(p) for p in (inbox, answers) if p is not None and p.is_file()}
    summary["keys"] = [*settings.allowlist] or "none"
    out = out or settings.state_dir / "shadow"
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    md, js = out / f"shadow-{stamp}.md", out / f"shadow-{stamp}.json"
    md.write_text(report_md(summary), encoding="utf-8")
    js.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    for p in (md, js):
        p.chmod(0o600)
    summary["files"] = [str(md), str(js)]
    if echo:
        echo(report_md(summary))
        echo(f"Report: {md}\n        {js}")
    return summary
