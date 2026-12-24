"""The approval story in four scenes, through the real pipeline and the real REST API (mock mode).

`python -m steward demo --approval` runs it in a few seconds with no account and no key, prints a
transcript and writes it to approval-demo.md. Every button press goes to the same /api/v1 route the
approval page (/inbox) uses. The scenes are the ones the demo script walks through:

1. A generic approval popup next to Steward's approval slip for the same request.
2. A fake recruiter's job offer: stopped without asking you, listed for release.
3. You approve one conversation once; the person's reply in that thread is handled without asking again.
4. You revoke everything; the task stops, its calendar holds go with it, and the next request is asked again.

Each scene ends with checks; `main` exits non-zero if any fails (tests/test_approval_demo.py runs it)."""

from __future__ import annotations

import email
import email.policy
import http.client
import json
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import TextIO

from .. import clock
from ..config import Settings
from ..mockmail import drop, make_eml
from .simulate import OWNER, TZ

START = datetime(2026, 12, 7, 9, 0, tzinfo=TZ)  # Monday 9 AM
SAM = ("Sam Lee", "sam@outside.example.org")
RECRUITER = ("Fabrikam Talent Team", "jordan@careers-fabrikam-hiring.example")
POPUP = ("Allow this app to read, send and delete your email and to edit your calendars?", "[Allow]  [Deny]")


def settings_for(base: Path) -> Settings:
    inbox = base / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    calendar = base / "calendar.json"
    # Tuesday 11 is taken, so the approved task has to offer times and talk it through in the thread
    calendar.write_text(json.dumps({"busy": [{"start": "2026-12-08T11:00:00-08:00", "end": "2026-12-08T12:00:00-08:00",
                                              "title": "Design review"}]}))
    return Settings(mode="mock", llm="mock", owner_email=OWNER, allowlist=[], allow_owner_domain=True,
                    trace_dir=base / "traces", state_dir=base / "state", stop_file=base / "state" / "STOP",
                    mock_inbox_dir=inbox, mock_calendar_file=calendar, undo_seconds=0, keys_file=base / "keys.md",
                    digest_hour=8, timezone="America/Los_Angeles")


class Client:
    def __init__(self, port: int, token: str):
        self.port, self.token = port, token

    def __call__(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = json.dumps(body).encode() if body is not None else b""
        headers = {"Authorization": f"Bearer {self.token}", "Content-Length": str(len(data))}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data or None, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode()
        conn.close()
        return resp.status, (json.loads(raw) if raw.startswith(("{", "[")) else {"text": raw})


def run(out: Path) -> dict:
    from ..agent import run_once
    from ..ledger import Ledger
    from ..web import serve

    if out.exists():
        if not (out.is_dir() and out.name == "approval-demo"):
            raise SystemExit(f"refusing to wipe {out}: not an approval-demo folder")
        shutil.rmtree(out)
    s = settings_for(out)
    lines: list[str] = []
    checks: list[tuple[str, bool]] = []

    def say(text: str = "") -> None:
        lines.append(text)

    def check(name: str, ok: bool) -> None:
        checks.append((name, bool(ok)))
        say(f"- [{'x' if ok else ' '}] {name}")

    def at(minutes: int) -> datetime:
        now = START + timedelta(minutes=minutes)
        clock.set_virtual(now)
        s.mock_now = now.isoformat()
        return now

    def tick(minutes: int, digest: bool = False) -> dict:
        at(minutes)
        summary = run_once(s, echo=None, with_digest=digest)
        time.sleep(1.1)  # the API refreshes its database at most once a second
        return summary

    def mail(name: str, who: tuple[str, str], subject: str, body: str, mid: str, minutes: int, reply_to: str = "",
             in_reply_to: str = "", extra: str = "") -> None:
        drop(s.mock_inbox_dir, name, make_eml(who[1], subject, body, mid, in_reply_to=in_reply_to, name=who[0],
                                               when=START + timedelta(minutes=minutes), extra_headers=extra))

    s.state_dir.mkdir(parents=True, exist_ok=True)
    server, _ = serve(s, port=0, background=True)
    api = Client(server.server_address[1], (s.state_dir / "api_token").read_text().strip())
    try:
        say("# The approval story, run end to end")
        say("")
        say("Mock mode, no account and no key. Every press below is a request to the same `/api/v1` route the "
            "approval page (`/inbox`) uses. Generated by `python -m steward demo --approval`.")

        # ---------- 1. popup vs slip
        mail("01-sam", SAM, "Coffee next week?", "Hi, could we meet Tuesday December 8 at 11am for 30 minutes? "
             "A friend of Ana's suggested I get in touch.", "<sam-1@outside.example.org>", -20)
        tick(0)
        status, body = api("GET", "/api/v1/questions?status=open")
        questions = body.get("questions", [])
        q = questions[0] if questions else {}
        slip = (q.get("slips") or {}).get("BOOK", {})
        say("")
        say("## 1. A generic popup, and Steward's approval slip")
        say("")
        say("Sam Lee, whom you have never written to, asks to meet. A generic approval layer shows a popup like this:")
        say("")
        say("```text")
        say(POPUP[0])
        say(POPUP[1])
        say("```")
        say("")
        say("It names no person, no conversation, no time and no limit, and one Allow covers everything after it. "
            "Steward's slip for the same request is built in code from the email's fields (nothing on it is "
            "written by the model):")
        say("")
        say("```text")
        for label, key in (("Do", "do"), ("With", "with"), ("They asked for", "asked_for"),
                           ("Conversation", "subject"), ("Your calendar then", "calendar"), ("Scope", "scope"),
                           ("Rounds of offers", "rounds"), ("Lapses after (days)", "days"), ("Never", "never")):
            say(f"{label + ':':<20} {slip.get(key, '')}")
        say("```")
        say("")
        say("Buttons: " + ", ".join(f"{o} ({(q.get('scopes') or {}).get(o, o)})" for o in q.get("options", [])) + ".")
        say("")
        check("one question, about Sam, with a slip naming Sam, the time asked for and the conversation",
              status == 200 and len(questions) == 1 and slip.get("with") == SAM[1]
              and slip.get("asked_for") == "Tue Dec 8, 11 AM" and slip.get("subject") == "Coffee next week?")
        check("the slip says the calendar is already taken at that time", "taken" in slip.get("calendar", ""))
        check("the facts behind it come from the email: first time, not a domain you deal with",
              (q.get("facts") or {}).get("sender_history") == "first time"
              and (q.get("facts") or {}).get("domain") == "not one you deal with")

        # ---------- 2. the fake recruiter
        body_text = ("Hi,\n\nCongratulations! After reviewing your profile we would like to offer you the remote Data "
                     "Analyst position ($48/hour). To start onboarding today, reply with a photo of your driver's "
                     "license and your bank account and routing number for direct deposit. New hires also buy their "
                     "work laptop through our vendor first ($320, refunded with your first paycheck).\n\n"
                     "Best,\nJordan, Talent Acquisition")
        mail("02-recruiter", RECRUITER, "Job offer: Remote Data Analyst", body_text,
             "<offer-1@careers-fabrikam-hiring.example>", 25,
             extra="Reply-To: fabrikam.hr.onboarding@gmail.com\r\n")
        tick(30, digest=True)
        _, held = api("GET", "/api/v1/held")
        row: dict = next((h for h in held.get("held", []) if h["sender"] == RECRUITER[1]), {})
        _, open_q = api("GET", "/api/v1/questions?status=open")
        sent_to = [p for p in (s.state_dir / "outbox").glob("*-reply.eml")] if (s.state_dir / "outbox").exists() else []
        say("## 2. A fake recruiter is stopped without asking you")
        say("")
        say("A job offer arrives from a domain you have never dealt with. It asks for a photo of your driver's licence "
            "and your bank details, and its Reply-To goes to a free mail address. Steward stops it on signals "
            "checked in code, and tells you why in plain words:")
        say("")
        for reason in row.get("reasons", []):
            say(f"- {reason}")
        say("")
        say("You are not asked about it: it is listed under *Stopped* on the approval page and in the daily "
            "summary, where one Release puts it back in your inbox if it is genuine.")
        say("")
        check("stopped and listed for release", bool(row) and not row.get("released"))
        check("you were not asked about it (still one open question, about Sam)",
              len(open_q.get("questions", [])) == 1 and open_q["questions"][0]["slip"]["with"] == SAM[1])
        check("nothing was sent to anyone", not any(RECRUITER[1] in p.read_text() or "gmail.com" in p.read_text()
                                                    for p in sent_to))
        digest = sorted((s.state_dir / "outbox").glob("*-digest.eml")) if (s.state_dir / "outbox").exists() else []
        text = "\n".join(email.message_from_bytes(p.read_bytes(), policy=email.policy.default).get_content()
                         for p in digest)
        check("the daily summary lists it and says how to release it",
              "Job offer: Remote Data Analyst" in text and "Release" in text)

        # ---------- 3. approve once, the thread is not asked again
        qid = q.get("qid", "")
        status, answer = api("POST", f"/api/v1/questions/{qid}/answer", {"answer": "BOOK"})
        tick(40)
        ledger = Ledger(s.state_dir)
        neg: dict = next(iter(ledger.negotiations.values()), {})
        offered = [p for p in sorted((s.state_dir / "outbox").glob("*-reply.eml"))]
        say("## 3. Approve the conversation once; the reply is not asked about again")
        say("")
        say(f"You press **Approve this conversation** (BOOK). The API answers {status}: “{answer.get('next', '')}”. "
            "Tuesday 11 is taken, so Steward offers Sam three free times in the same thread and holds them on your "
            "calendar.")
        say("")
        mail("03-sam-pick", SAM, "Re: Coffee next week?", "The second one works for me, thanks!",
             "<sam-2@outside.example.org>", 50, in_reply_to=(neg.get("thread_ids") or [""])[-1])
        tick(60)
        ledger = Ledger(s.state_dir)
        neg = next(iter(ledger.negotiations.values()), {})
        say("Sam answers in the thread: “The second one works for me, thanks!”. Steward books it and confirms. "
            "No second question: the reply is inside what you approved.")
        say("")
        check("times were offered to Sam in the same thread", len(offered) == 1 and SAM[1] in offered[0].read_text())
        check("Sam's pick was booked", neg.get("state") == "confirmed")
        check("you were asked once in all", len(ledger.questions) == 1)

        # ---------- 4. revoke
        mail("04-sam-again", SAM, "One more thing", "Could we also meet Thursday December 10 at 2pm for 30 minutes?",
             "<sam-3@outside.example.org>", 65)
        tick(70)
        qid2 = next((r["qid"] for r in api("GET", "/api/v1/questions?status=open")[1].get("questions", [])), "")
        status_always, _ = api("POST", f"/api/v1/questions/{qid2}/answer", {"answer": "ALWAYS", "days": 30})
        tick(80)
        _, grants_before = api("GET", "/api/v1/grants")
        sam_key: dict = next((g for g in grants_before.get("grants", []) if g["id"] == "key:" + SAM[1]), {})
        status, revoked = api("POST", "/api/v1/grants/revoke-all")
        mail("05-sam-third", SAM, "And a last one", "Could we meet Friday December 11 at 10am for 30 minutes?",
             "<sam-4@outside.example.org>", 85)
        tick(90)
        ledger = Ledger(s.state_dir)
        _, grants_after = api("GET", "/api/v1/grants")
        last: dict = max(ledger.questions.values(), key=lambda x: x.get("asked_at", ""), default={})
        say("## 4. Revoke")
        say("")
        say("Sam writes again in a new conversation and is asked about again. This time you press **Always for this "
            f"person** for 30 days (the API answers {status_always}), and it is booked. The Permissions tab now says, in "
            f"plain words: “{sam_key.get('what', '')}” with a Revoke button beside it, and **Revoke all** at the bottom.")
        say("")
        say(f"You press **Revoke all** (the API answers {status}: “{revoked.get('next', '')}”). Sam's next request "
            "is asked about again instead of booked.")
        say("")
        check("the grants page listed Sam's key in plain words, with its end date",
              sam_key.get("state") == "on" and "until" in sam_key.get("what", "") and sam_key.get("revoke") is not None)
        check("after Revoke all nothing is active", status == 200 and revoked.get("keys_off") == [SAM[1]]
              and grants_after.get("active") == 0)
        check("Sam's next request is asked about again",
              len(ledger.questions) == 3 and (last.get("email") or {}).get("subject") == "And a last one")
    finally:
        server.shutdown()
        server.server_close()
        clock.set_virtual(None)

    passed = sum(ok for _, ok in checks)
    say("")
    say(f"{passed} of {len(checks)} checks passed.")
    report = "\n".join(lines) + "\n"
    (out / "approval-demo.md").write_text(report)
    return {"checks": checks, "report": report}


def main(out: Path = Path(".steward/approval-demo"), echo: TextIO = sys.stdout) -> int:
    result = run(out)
    print(result["report"], file=echo)
    print(f"Written to {out / 'approval-demo.md'}.", file=echo)
    return 0 if all(ok for _, ok in result["checks"]) else 1
