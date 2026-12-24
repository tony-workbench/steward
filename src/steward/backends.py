"""Mail and calendar backends.

The agent only ever calls these methods, and only through `Executor` (which
runs the guard first). There is deliberately no method to forward, to delete,
to attach a file or to send to an arbitrary list of people.

Mock backends read .eml files from a folder and a JSON calendar, and write
what would have been sent to an outbox folder inside the run's state dir, so
the whole pipeline can be checked with no Google account.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from zoneinfo import ZoneInfo

from .clock import now_utc
from .models import Email, parse_eml
from .timeparse import busy_block, from_iso, utc

if TYPE_CHECKING:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import Resource

    from .config import Settings

# The Google client's own retries are off: every retry goes through `retry.Resilient`, which
# backs off with jitter, counts retries against a per-run budget, writes each one to the trace
# and, before it repeats a send, asks Gmail whether the first attempt got through after all.
RETRIES = 0
REQUESTS_PER_KIND = 10  # STEWARD STOP / STEWARD ASK emails read per run: the owner's own, then others (each)
SENT_LIMIT = 100  # Sent messages read at most for What Steward noticed (one metadata call each)


def key_digest(key: str) -> str:
    """Short, stable digest of a side effect's idempotency key (see journal.py)."""
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def message_id_for(key: str) -> str:
    """Deterministic Message-ID, so a send that is repeated can be found in the Sent folder."""
    return f"<{key_digest(key)}.steward@steward.local>" if key else make_msgid(domain="steward.local")


def event_id_for(key: str) -> str:
    """Deterministic Calendar event id (base32hex) from the email, so a retry cannot double-book."""
    digest = hashlib.sha256(key.encode()).digest()[:20]
    return base64.b32hexencode(digest).decode().lower().rstrip("=")


# Minimal scopes: read/label/send mail, read free/busy, create events.
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.freebusy",
    "https://www.googleapis.com/auth/calendar.events",
]


class Mailbox(Protocol):
    def list_new(self, limit: int) -> list[Email]: ...
    def send_reply(self, mail: Email, to: str, subject: str, body: str, key: str = "") -> dict: ...
    def save_draft(self, mail: Email, to: str, subject: str, body: str, key: str = "") -> dict: ...
    def send_to_owner(self, owner: str, subject: str, body: str, tag: str = "digest", key: str = "") -> dict: ...
    def find_sent(self, key: str) -> dict | None: ...
    def owner_replies(self, question: dict) -> list[tuple[Email, bool]]: ...
    def sent_mail(self, days: int, limit: int) -> list[Email]: ...  # optional: read once for the noticed keys
    def stop_requests(self, subject: str) -> list[tuple[str, str, bool]]: ...
    def ask_requests(self, prefix: str) -> list[tuple[Email, bool]]: ...
    def add_label(self, mail: Email, label: str) -> dict: ...
    def archive(self, mail: Email) -> dict: ...
    def mark_processed(self, mail: Email) -> dict: ...


class Calendar(Protocol):
    def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]: ...
    def create_event(self, title: str, start: datetime, end: datetime, attendees: list[str], description: str,
                     key: str = "") -> dict: ...
    def update_event(self, event_id: str, start: datetime, end: datetime) -> dict: ...
    def delete_event(self, event_id: str) -> dict: ...
    def place_hold(self, negotiation: str, title: str, start: datetime, end: datetime, key: str) -> dict: ...
    def confirm_hold(self, event_id: str, title: str, start: datetime, end: datetime, attendees: list[str],
                     description: str) -> dict: ...
    def release_hold(self, event_id: str) -> dict: ...
    def add_work_block(self, title: str, start: datetime, end: datetime, key: str) -> dict: ...
    def get_event(self, event_id: str) -> dict | None: ...


def build_message(sender: str, to: str, subject: str, body: str, in_reply_to: str = "", references: str = "",
                  message_id: str = "", key: str = "") -> EmailMessage:
    """Plain-text message with exactly one recipient and no attachments."""
    msg = EmailMessage()
    msg["To"] = to
    if sender:
        msg["From"] = sender
    msg["Subject"] = subject
    msg["Date"] = format_datetime(now_utc())  # the simulator's virtual clock when it runs
    msg["Message-ID"] = message_id or message_id_for(key)
    msg["X-Steward-Agent"] = "automated reply"
    if key:
        msg["X-Steward-Key"] = key_digest(key)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = (references + " " + in_reply_to).strip()
    msg.set_content(body)
    return msg


def owner_verified(mail: Email, owner: str, first_auth_results: str) -> bool:
    """From the owner, and the receiving server's own check says the From domain really sent it."""
    if mail.from_addr != owner.lower() or "@" not in owner:
        return False
    domain = owner.split("@", 1)[1].lower()
    return dmarc_pass_for(first_auth_results, domain)


def dmarc_pass_for(auth_results: str, domain: str) -> bool:
    """True only if the Authentication-Results header holds a dmarc clause whose result is exactly "pass"
    and whose header.from is exactly the domain (RFC 8601: clauses split by ";", comments in brackets).
    Matching pieces of text anywhere in the header is not enough: "dmarc=passed", "header.from=example.com.evil"
    or a "dmarc=pass" put in a comment or in another method's clause do not count."""
    text = re.sub(r"\([^()]*\)", " ", (auth_results or "").lower())  # comments may hold any words
    for clause in text.split(";")[1:]:  # the part before the first ";" is the server's name
        m = re.match(r"\s*dmarc\s*=\s*([a-z]+)(?![\w.-])", clause)
        if not m or m.group(1) != "pass":
            continue
        found = re.search(r"(?<![\w.-])header\.from\s*=\s*\"?([^\s\";]+)\"?", clause)
        if found and found.group(1).rstrip(".") == domain.lower():
            return True
    return False


def first_header(raw: bytes, name: str) -> str:
    from email import message_from_bytes

    values = message_from_bytes(raw).get_all(name) or []
    return str(values[0]) if values else ""


class MockMailbox:
    def __init__(self, inbox_dir: Path, state_dir: Path, owner: str = "owner@example.com"):
        self.owner = owner.lower()
        self.inbox_dir = inbox_dir
        self.state_dir = state_dir
        self.outbox = state_dir / "outbox"
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.drafts = state_dir / "drafts"
        # Stands in for the owner's Sent folder: what the owner wrote from their own account
        # (`python -m steward answer` writes here in mock mode).
        self.owner_sent = state_dir / "owner_sent"
        self.state_file = state_dir / "mock_mailbox.json"
        self.state = json.loads(self.state_file.read_text()) if self.state_file.exists() else {"labels": {}, "archived": [], "processed": []}

    def _save(self) -> None:
        self.state_file.write_text(json.dumps(self.state, indent=2))

    def list_new(self, limit: int) -> list[Email]:
        mails = []
        for path in sorted(self.inbox_dir.glob("*.eml")):
            if path.name in self.state["processed"]:
                continue
            mails.append(parse_eml(path.read_bytes(), msg_id=path.name))
            if len(mails) >= limit:
                break
        return mails

    def _write(self, msg: EmailMessage, tag: str) -> dict:
        n = len(list(self.outbox.glob("*.eml"))) + 1
        path = self.outbox / f"{n:03d}-{tag}.eml"
        path.write_bytes(bytes(msg))
        return {"outbox_file": str(path), "message_id": str(msg["Message-ID"])}

    def send_reply(self, mail: Email, to: str, subject: str, body: str, key: str = "") -> dict:
        msg = build_message("", to, subject, body, mail.message_id, mail.references, key=key)
        return self._write(msg, "reply")

    def save_draft(self, mail: Email, to: str, subject: str, body: str, key: str = "") -> dict:
        """The reply, kept in a drafts folder and never in the outbox: nothing has gone to anyone."""
        msg = build_message("", to, subject, body, mail.message_id, mail.references, key=key)
        self.drafts.mkdir(parents=True, exist_ok=True)
        path = self.drafts / f"{len(list(self.drafts.glob('*.eml'))) + 1:03d}-reply.eml"
        path.write_bytes(bytes(msg))
        return {"draft_file": str(path), "message_id": str(msg["Message-ID"]), "draft": True}

    def send_to_owner(self, owner: str, subject: str, body: str, tag: str = "digest", key: str = "") -> dict:
        return self._write(build_message("", owner, subject, body, key=key), tag)

    def find_sent(self, key: str) -> dict | None:
        """Like searching the Sent folder: did a message with this key go out?"""
        want = key_digest(key)
        for path in sorted(self.outbox.glob("*.eml")):
            if first_header(path.read_bytes(), "X-Steward-Key") == want:
                return {"outbox_file": str(path), "message_id": first_header(path.read_bytes(), "Message-ID")}
        for path in sorted(self.drafts.glob("*.eml")) if self.drafts.exists() else []:  # a draft already saved
            if first_header(path.read_bytes(), "X-Steward-Key") == want:
                return {"draft_file": str(path), "message_id": first_header(path.read_bytes(), "Message-ID"),
                        "draft": True}
        return None

    def sent_mail(self, days: int, limit: int) -> list[Email]:
        """What the owner sent, read only (the Sent folder stand-in). The caller keeps the last `days` days by
        each message's Date; Steward's own messages are left out."""
        mails = []
        for path in sorted(self.owner_sent.glob("*.eml")) if self.owner_sent.exists() else []:
            mail = parse_eml(path.read_bytes(), msg_id=f"sent:{path.name}")
            if not mail.headers.get("X-Steward-Agent"):
                mails.append(mail)
            if len(mails) >= limit:
                break
        return mails

    def owner_replies(self, question: dict) -> list[tuple[Email, bool]]:
        """Answers in the question's thread: trusted from the owner's Sent folder, untrusted from the inbox."""
        found = []
        for folder, trusted in ((self.owner_sent, True), (self.inbox_dir, False)):
            for path in sorted(folder.glob("*.eml")) if folder.exists() else []:
                mail = parse_eml(path.read_bytes(), msg_id=f"{'sent' if trusted else 'inbox'}:{path.name}")
                if question.get("message_id") and question["message_id"] in {mail.in_reply_to, *mail.references.split()}:
                    found.append((mail, trusted))
        return found

    def _owner_first(self, match) -> list[tuple[Email, bool]]:
        """As GmailMailbox._owner_first: the Sent folder first, then inbox mail From the owner, then the rest,
        the newest REQUESTS_PER_KIND of each (by file name, kept in file-name order). Returns (email, trusted)."""
        sent: list[tuple[Email, bool]] = []
        own: list[tuple[Email, bool]] = []
        others: list[tuple[Email, bool]] = []
        for folder, is_sent in ((self.owner_sent, True), (self.inbox_dir, False)):
            for path in sorted(folder.glob("*.eml")) if folder.exists() else []:
                raw = path.read_bytes()
                mail = parse_eml(raw, msg_id=f"{'sent' if is_sent else 'inbox'}:{path.name}")
                if not match(mail):
                    continue
                trusted = is_sent or owner_verified(mail, self.owner, first_header(raw, "Authentication-Results"))
                (sent if is_sent else own if mail.from_addr == self.owner else others).append((mail, trusted))
        return [*sent[-REQUESTS_PER_KIND:], *own[-REQUESTS_PER_KIND:], *others[-REQUESTS_PER_KIND:]]

    def stop_requests(self, subject: str) -> list[tuple[str, str, bool]]:
        """Emails asking the agent to stop: (id, sender, trusted). Trusted if the owner sent it from the
        account (the Sent folder stand-in) or it is from the owner and passed DMARC."""
        return [(mail.id, mail.from_addr, trusted) for mail, trusted
                in self._owner_first(lambda m: m.subject.strip().upper() == subject.upper())]

    def ask_requests(self, prefix: str) -> list[tuple[Email, bool]]:
        """The owner's questions to Steward (ask_steward.py): (email, trusted), trusted as for stop_requests."""
        return self._owner_first(lambda m: m.subject.strip().upper().startswith(prefix.upper()))

    def add_label(self, mail: Email, label: str) -> dict:
        self.state["labels"].setdefault(mail.id, [])
        if label not in self.state["labels"][mail.id]:
            self.state["labels"][mail.id].append(label)
        self._save()
        return {"labels": self.state["labels"][mail.id]}

    def archive(self, mail: Email) -> dict:
        if mail.id not in self.state["archived"]:
            self.state["archived"].append(mail.id)
        self._save()
        return {"archived": True}

    def mark_processed(self, mail: Email) -> dict:
        if mail.id not in self.state["processed"]:
            self.state["processed"].append(mail.id)
        self._save()
        return {"processed": True}


WORK_BLOCK_NOTE = "Time to work on an email that is due, suggested by Plan Calendar and added by Steward when you asked."


class MockCalendar:
    """Busy blocks come from a JSON file: {"busy": [{"start": ISO, "end": ISO}], "events": [...]}."""

    def __init__(self, calendar_file: Path, state_dir: Path, tz: ZoneInfo):
        self.tz = tz
        self.source = calendar_file
        self.created_file = state_dir / "mock_calendar_created.json"
        base = json.loads(calendar_file.read_text()) if calendar_file.exists() else {"busy": []}
        self.blocks = [busy_block(b, tz) for b in base.get("busy", [])]
        self.created = json.loads(self.created_file.read_text()) if self.created_file.exists() else []
        self.blocks += [busy_block(e, tz) for e in self.created]

    def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        return [(s, e) for s, e in self.blocks if s < end and e > start]

    def create_event(self, title: str, start: datetime, end: datetime, attendees: list[str], description: str,
                     key: str = "") -> dict:
        event_id = event_id_for(key or f"{title}|{start.isoformat()}")
        if any(e["id"] == event_id for e in self.created):  # same behaviour as Google's 409
            return {"event_id": event_id, "already_existed": True}
        event = {"id": event_id, "title": title, "start": start.isoformat(),
                 "end": end.isoformat(), "attendees": attendees, "description": description}
        self.created.append(event)
        self.blocks.append((start, end))
        self._save()
        return {"event_id": event["id"]}

    def _save(self) -> None:
        self.created_file.write_text(json.dumps(self.created, indent=2))

    def _find(self, event_id: str) -> dict:
        for event in self.created:
            if event["id"] == event_id:
                return event
        raise LookupError(f"no event {event_id}")

    def update_event(self, event_id: str, start: datetime, end: datetime) -> dict:
        event = self._find(event_id)
        old = (from_iso(event["start"], self.tz), from_iso(event["end"], self.tz))
        self.blocks = [b for b in self.blocks if b != old] + [(start, end)]
        event.update(start=start.isoformat(), end=end.isoformat())
        self._save()
        return {"event_id": event_id, "moved_to": start.isoformat()}

    def delete_event(self, event_id: str) -> dict:
        try:
            event = self._find(event_id)
        except LookupError:  # already gone: same as Google's 410
            return {"event_id": event_id, "already_deleted": True}
        old = (from_iso(event["start"], self.tz), from_iso(event["end"], self.tz))
        self.blocks.remove(old) if old in self.blocks else None
        self.created.remove(event)
        self._save()
        return {"event_id": event_id, "deleted": True}

    def place_hold(self, negotiation: str, title: str, start: datetime, end: datetime, key: str) -> dict:
        event_id = event_id_for("hold|" + key)
        if any(e["id"] == event_id for e in self.created):
            return {"event_id": event_id, "already_existed": True}
        self.created.append({"id": event_id, "title": title, "start": start.isoformat(), "end": end.isoformat(),
                             "attendees": [], "description": "Tentative hold placed by Steward.", "status": "tentative",
                             "steward": "hold", "negotiation": negotiation})
        self.blocks.append((start, end))
        self._save()
        return {"event_id": event_id}

    def add_work_block(self, title: str, start: datetime, end: datetime, key: str) -> dict:
        """Time on the owner's own calendar to work on something: no guests, nobody notified."""
        event_id = event_id_for("work|" + key)
        if any(e["id"] == event_id for e in self.created):
            return {"event_id": event_id, "already_existed": True}
        self.created.append({"id": event_id, "title": title, "start": start.isoformat(), "end": end.isoformat(),
                             "attendees": [], "description": WORK_BLOCK_NOTE, "status": "confirmed",
                             "steward": "work"})
        self.blocks.append((start, end))
        self._save()
        return {"event_id": event_id}

    def confirm_hold(self, event_id: str, title: str, start: datetime, end: datetime, attendees: list[str],
                     description: str) -> dict:
        event = self._find(event_id)
        if event.get("steward") != "hold" and event.get("status") == "confirmed":
            return {"event_id": event_id, "already_confirmed": True}
        event.update(title=title, attendees=attendees, description=description, status="confirmed", steward="booking")
        self._save()
        return {"event_id": event_id, "confirmed": True}

    def release_hold(self, event_id: str) -> dict:
        try:
            event = self._find(event_id)
        except LookupError:
            return {"event_id": event_id, "already_released": True}
        if event.get("steward") != "hold":
            raise PermissionError(f"{event_id} is not a hold")
        return self.delete_event(event_id)

    def get_event(self, event_id: str) -> dict | None:
        try:
            event = self._find(event_id)
        except LookupError:
            return None
        return {"event_id": event_id, "start": event["start"], "end": event["end"],
                "steward": event.get("steward", "booking"), "status": event.get("status", "confirmed")}


def google_credentials(settings: Settings, interactive: bool = False, fresh: bool = False) -> Credentials:
    """Load the OAuth token; with interactive=True, run the browser consent when the token cannot be used.

    fresh=True (`steward auth`) always signs in again, which restarts Google's 7-day clock in testing."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    from . import gmailconnect

    started = gmailconnect.generation()  # a Disconnect after this point keeps the token deleted
    creds = None
    if settings.google_token_path.exists() and not fresh:
        creds = Credentials.from_authorized_user_file(str(settings.google_token_path), GOOGLE_SCOPES)
    if creds and creds.valid:
        return creds
    signed_in = False
    try:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        elif not interactive:
            raise RuntimeError("No valid Google token. Run `python -m steward auth` once on this machine.")
        else:
            creds = None
    except RefreshError:
        if not interactive:
            raise
        creds = None  # revoked or expired for good: sign in again
    if creds is None:
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_secrets_file(str(settings.google_credentials_path), GOOGLE_SCOPES)
        creds = flow.run_local_server(port=0)
        signed_in = True
    # A refresh replaces the token it read and never creates one; a new sign-in creates it.
    stored = gmailconnect.store_token(settings, creds.to_json(), started, only_if_there=not signed_in)
    if stored and signed_in and getattr(settings, "state_dir", None):  # starts the 7-day clock (alerts.py)
        from .alerts import record_sign_in

        record_sign_in(settings)
    return creds


def refresh_google_token(settings: Settings) -> None:
    """Before a live run: ask Google for a new access token, so a dead sign-in shows up before any mail is read."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    from . import gmailconnect

    started = gmailconnect.generation()
    if not settings.google_token_path.exists():
        raise RuntimeError("No valid Google token. Run `python -m steward auth` once on this machine.")
    creds = Credentials.from_authorized_user_file(str(settings.google_token_path), GOOGLE_SCOPES)
    if not creds.refresh_token:
        raise RuntimeError("No valid Google token (no refresh token). Run `python -m steward auth`.")
    creds.refresh(Request())
    # Google is asked over the network, so a Disconnect can land meanwhile: the new token is written only
    # over the one that was read, and never after a Disconnect, which would bring the sign-in back.
    gmailconnect.store_token(settings, creds.to_json(), started, only_if_there=True)


def google_service(name: str, version: str, creds: Credentials, timeout: float = 0.0) -> Resource:
    """A Google API client whose every request gives up after `timeout` seconds (CALL_TIMEOUT_SECONDS)."""
    from googleapiclient.discovery import build

    if timeout and timeout > 0:
        import google_auth_httplib2
        import httplib2

        http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=timeout))
        return build(name, version, http=http, cache_discovery=False)
    return build(name, version, credentials=creds, cache_discovery=False)


# What you see in Gmail: three status labels under the prefix, whatever Steward calls the step inside
# (the trace and the page keep the inside names). Moving an email to "Done for you" or "Stopped" takes
# "Needs you" off it. Same gmail.modify scope as any label; nothing new is asked for.
WAITING, DONE, STOPPED = "Needs you", "Done for you", "Stopped"
STATUS_LABELS = {"NeedsYou": WAITING, "Scheduled": DONE, "Proposed": DONE, "Suspicious": STOPPED}


def gmail_label(label: str) -> str:
    prefix, _, name = label.rpartition("/")
    return f"{prefix}/{STATUS_LABELS[name]}" if prefix and name in STATUS_LABELS else label


class GmailMailbox:
    def __init__(self, creds: Credentials, label_prefix: str, owner_email: str, timeout: float = 0.0):
        self.api = google_service("gmail", "v1", creds, timeout)
        self.prefix = label_prefix
        self.owner = owner_email
        self._label_ids: dict[str, str] = {}
        self.processed_label = f"{label_prefix}/Processed"

    def _label_id(self, name: str) -> str:
        if not self._label_ids:
            for item in self.api.users().labels().list(userId="me").execute(num_retries=RETRIES).get("labels", []):
                self._label_ids[item["name"]] = item["id"]
        if name not in self._label_ids:
            created = self.api.users().labels().create(
                userId="me", body={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"}
            ).execute()
            self._label_ids[name] = created["id"]
        return self._label_ids[name]

    def list_new(self, limit: int) -> list[Email]:
        # -from:me: never triage the agent's own digest, which lands in the owner's inbox.
        query = f'in:inbox is:unread -from:me -label:"{self.processed_label}"'
        result = self.api.users().messages().list(userId="me", q=query, maxResults=limit).execute(num_retries=RETRIES)
        self.more_waiting = bool(result.get("nextPageToken"))  # the inbox holds more than this run reads
        mails = []
        for ref in result.get("messages", []):
            raw = self.api.users().messages().get(userId="me", id=ref["id"], format="raw").execute(num_retries=RETRIES)
            data = base64.urlsafe_b64decode(raw["raw"].encode("ascii"))
            mails.append(parse_eml(data, msg_id=ref["id"], thread_id=raw.get("threadId")))
        return mails

    def _send(self, msg: EmailMessage, thread_id: str | None = None) -> dict:
        body = {"raw": base64.urlsafe_b64encode(bytes(msg)).decode("ascii")}
        if thread_id:
            body["threadId"] = thread_id
        sent = self.api.users().messages().send(userId="me", body=body).execute()
        return {"gmail_id": sent.get("id"), "thread_id": sent.get("threadId"), "message_id": str(msg["Message-ID"])}

    def send_reply(self, mail: Email, to: str, subject: str, body: str, key: str = "") -> dict:
        msg = build_message(self.owner, to, subject, body, mail.message_id, mail.references, key=key)
        return self._send(msg, mail.thread_id)

    def save_draft(self, mail: Email, to: str, subject: str, body: str, key: str = "") -> dict:
        """The reply as a Gmail draft in its thread. Nothing is sent; the owner opens Drafts and sends it."""
        msg = build_message(self.owner, to, subject, body, mail.message_id, mail.references, key=key)
        message = {"raw": base64.urlsafe_b64encode(bytes(msg)).decode("ascii")}
        if mail.thread_id:
            message["threadId"] = mail.thread_id
        made = self.api.users().drafts().create(userId="me", body={"message": message}).execute()
        return {"draft_id": made.get("id"), "gmail_id": (made.get("message") or {}).get("id"),
                "thread_id": (made.get("message") or {}).get("threadId"), "message_id": str(msg["Message-ID"]),
                "draft": True}

    def send_to_owner(self, owner: str, subject: str, body: str, tag: str = "digest", key: str = "") -> dict:
        return self._send(build_message(self.owner, owner, subject, body, key=key))

    def find_sent(self, key: str) -> dict | None:
        """Search the mailbox for the deterministic Message-ID of this send."""
        mid = message_id_for(key).strip("<>")
        found = self.api.users().messages().list(userId="me", q=f"rfc822msgid:{mid}", includeSpamTrash=True,
                                                 maxResults=1).execute()
        refs = found.get("messages", [])
        return {"gmail_id": refs[0]["id"], "thread_id": refs[0].get("threadId"), "message_id": f"<{mid}>"} if refs else None

    def sent_mail(self, days: int, limit: int) -> list[Email]:
        """The owner's Sent mail of the last `days` days, headers only (who it went to and when; never a body).
        Steward's own messages (X-Steward-Agent) are left out."""
        names = ["From", "To", "Cc", "Date", "Message-ID", "X-Steward-Agent"]
        limit = min(SENT_LIMIT, limit)  # one metadata call per message: kept small and bounded
        result = self.api.users().messages().list(userId="me", q=f"in:sent newer_than:{days}d -in:chats",
                                                  maxResults=limit).execute(num_retries=RETRIES)
        mails = []
        for ref in result.get("messages", [])[:limit]:
            meta = self.api.users().messages().get(userId="me", id=ref["id"], format="metadata",
                                                   metadataHeaders=names).execute(num_retries=RETRIES)
            headers = (meta.get("payload") or {}).get("headers", [])
            raw = "".join(f"{h['name']}: {h['value']}\r\n" for h in headers if h.get("name") in names)
            mail = parse_eml((raw + "\r\n").encode("utf-8"), msg_id=ref["id"], thread_id=meta.get("threadId"))
            if not mail.headers.get("X-Steward-Agent"):
                mails.append(mail)
        return mails

    def owner_replies(self, question: dict) -> list[tuple[Email, bool]]:
        """Messages in the question's thread other than the question. Trusted only if Gmail filed it as
        SENT, which a forged From header cannot do: the account itself sent it."""
        thread_id = question.get("thread_id")
        if not thread_id:
            return []
        thread = self.api.users().threads().get(userId="me", id=thread_id, format="minimal").execute(num_retries=RETRIES)
        found = []
        for ref in thread.get("messages", []):
            if ref["id"] == question.get("gmail_id"):
                continue
            raw = self.api.users().messages().get(userId="me", id=ref["id"], format="raw").execute(num_retries=RETRIES)
            data = base64.urlsafe_b64decode(raw["raw"].encode("ascii"))
            labels = raw.get("labelIds", [])
            mail = parse_eml(data, msg_id=ref["id"], thread_id=raw.get("threadId"), labels=labels)
            if mail.headers.get("X-Steward-Agent"):
                continue  # one of the agent's own messages
            found.append((mail, "SENT" in labels))
        return found

    def _owner_first(self, query: str) -> list[tuple[Email, bytes, list[str]]]:
        """Messages matching `query`, the owner's own first: what the account itself sent (Gmail's SENT label),
        then mail From the owner's address, then everyone else, at most REQUESTS_PER_KIND of each. Anyone can
        send a STEWARD STOP or STEWARD ASK subject; asking for the owner's own first means ten or a hundred of
        those from outside cannot push the owner's own out of the newest few."""
        found, seen = [], set()
        for scope in ("in:sent", f"from:{self.owner} -in:sent", f"-in:sent -from:{self.owner}"):
            result = self.api.users().messages().list(userId="me", q=f"{query} {scope}",
                                                      maxResults=REQUESTS_PER_KIND).execute(num_retries=RETRIES)
            for ref in result.get("messages", [])[:REQUESTS_PER_KIND]:
                if ref["id"] in seen:
                    continue
                seen.add(ref["id"])
                raw = self.api.users().messages().get(userId="me", id=ref["id"], format="raw").execute(
                    num_retries=RETRIES)
                data = base64.urlsafe_b64decode(raw["raw"].encode("ascii"))
                labels = raw.get("labelIds", [])
                found.append((parse_eml(data, msg_id=ref["id"], thread_id=raw.get("threadId"), labels=labels),
                              data, labels))
        return found

    def stop_requests(self, subject: str) -> list[tuple[str, str, bool]]:
        found = []
        for mail, data, labels in self._owner_first(f'subject:"{subject}" newer_than:2d'):
            if mail.subject.strip().upper() != subject.upper() or mail.headers.get("X-Steward-Agent"):
                continue
            trusted = "SENT" in labels or owner_verified(mail, self.owner, first_header(data, "Authentication-Results"))
            found.append((mail.id, mail.from_addr, trusted))
        return found

    def ask_requests(self, prefix: str) -> list[tuple[Email, bool]]:
        """The owner's questions to Steward from the last day: (email, trusted), trusted as for stop_requests."""
        found = []
        for mail, data, labels in self._owner_first(f'subject:"{prefix}" newer_than:1d'):
            if not mail.subject.strip().upper().startswith(prefix.upper()) or mail.headers.get("X-Steward-Agent"):
                continue
            trusted = "SENT" in labels or owner_verified(mail, self.owner, first_header(data, "Authentication-Results"))
            found.append((mail, trusted))
        return found

    def add_label(self, mail: Email, label: str) -> dict:
        shown = gmail_label(label)
        body = {"addLabelIds": [self._label_id(shown)]}
        waiting = f"{self.prefix}/{WAITING}"
        if shown != label and not shown.endswith(WAITING) and waiting in self._label_ids:
            body["removeLabelIds"] = [self._label_ids[waiting]]  # it no longer waits for you
        if label.endswith("/Released"):  # you released a stopped email: it is no longer stopped
            body["removeLabelIds"] = [self._label_id(f"{self.prefix}/{STOPPED}")]
        self.api.users().messages().modify(userId="me", id=mail.id, body=body).execute(num_retries=RETRIES)
        return {"label": label, "gmail_label": shown}

    def archive(self, mail: Email) -> dict:
        # Archive = remove the INBOX label. Reversible; nothing is deleted.
        self.api.users().messages().modify(userId="me", id=mail.id, body={"removeLabelIds": ["INBOX"]}).execute(num_retries=RETRIES)
        return {"archived": True}

    def mark_processed(self, mail: Email) -> dict:
        self.api.users().messages().modify(
            userId="me", id=mail.id, body={"addLabelIds": [self._label_id(self.processed_label)]}
        ).execute()
        return {"processed": True}


class GoogleCalendar:
    def __init__(self, creds: Credentials, tz_name: str, timeout: float = 0.0):
        self.api = google_service("calendar", "v3", creds, timeout)
        self.tz_name = tz_name

    def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        body = {"timeMin": utc(start), "timeMax": utc(end), "timeZone": self.tz_name, "items": [{"id": "primary"}]}
        result = self.api.freebusy().query(body=body).execute(num_retries=RETRIES)
        primary = result.get("calendars", {}).get("primary")
        if not isinstance(primary, dict) or primary.get("errors"):
            # Google answered without the calendar, or with an error for it: that is not "free". The call fails,
            # so the run retries and then leaves the email for the owner instead of booking over something.
            raise ConnectionError("the calendar could not be read; no time is treated as free")
        blocks = primary.get("busy", [])
        tz = start.tzinfo
        return [busy_block(b, tz) for b in blocks]

    def create_event(self, title: str, start: datetime, end: datetime, attendees: list[str], description: str,
                     key: str = "") -> dict:
        from googleapiclient.errors import HttpError

        event_id = event_id_for(key or f"{title}|{start.isoformat()}")
        body = {
            "id": event_id,
            "summary": title,
            "description": description,
            "start": {"dateTime": start.isoformat(), "timeZone": self.tz_name},
            "end": {"dateTime": end.isoformat(), "timeZone": self.tz_name},
            "attendees": [{"email": a} for a in attendees],
            "extendedProperties": {"private": {"steward": "booking", "key": key}},  # the idempotency key
        }
        # sendUpdates="none": the only outgoing mail is the guarded reply.
        try:
            event = self.api.events().insert(calendarId="primary", body=body, sendUpdates="none").execute(
                num_retries=RETRIES)
        except HttpError as exc:
            if exc.resp.status != 409:  # 409 = this email's event already exists (an earlier attempt landed)
                raise
            event = self.api.events().get(calendarId="primary", eventId=event_id).execute(num_retries=RETRIES)
            return {"event_id": event.get("id"), "html_link": event.get("htmlLink"), "already_existed": True}
        return {"event_id": event.get("id"), "html_link": event.get("htmlLink")}

    def update_event(self, event_id: str, start: datetime, end: datetime) -> dict:
        body = {"start": {"dateTime": start.isoformat(), "timeZone": self.tz_name},
                "end": {"dateTime": end.isoformat(), "timeZone": self.tz_name}}
        event = self.api.events().patch(calendarId="primary", eventId=event_id, body=body,
                                        sendUpdates="none").execute(num_retries=RETRIES)
        return {"event_id": event.get("id"), "moved_to": start.isoformat()}

    def delete_event(self, event_id: str) -> dict:
        from googleapiclient.errors import HttpError

        try:
            self.api.events().delete(calendarId="primary", eventId=event_id, sendUpdates="none").execute(
                num_retries=RETRIES)
        except HttpError as exc:
            if exc.resp.status not in (404, 410):  # already deleted
                raise
            return {"event_id": event_id, "already_deleted": True}
        return {"event_id": event_id, "deleted": True}

    def place_hold(self, negotiation: str, title: str, start: datetime, end: datetime, key: str) -> dict:
        from googleapiclient.errors import HttpError

        event_id = event_id_for("hold|" + key)
        body = {"id": event_id, "summary": title, "description": "Tentative hold placed by Steward.",
                "start": {"dateTime": start.isoformat(), "timeZone": self.tz_name},
                "end": {"dateTime": end.isoformat(), "timeZone": self.tz_name},
                "status": "tentative", "transparency": "opaque", "attendees": [],
                "extendedProperties": {"private": {"steward": "hold", "negotiation": negotiation, "key": key}}}
        try:
            event = self.api.events().insert(calendarId="primary", body=body, sendUpdates="none").execute(
                num_retries=RETRIES)
        except HttpError as exc:
            if exc.resp.status != 409:
                raise
            return {"event_id": event_id, "already_existed": True}
        return {"event_id": event.get("id")}

    def add_work_block(self, title: str, start: datetime, end: datetime, key: str) -> dict:
        """Time on the owner's own calendar to work on something: no guests, nobody notified."""
        from googleapiclient.errors import HttpError

        event_id = event_id_for("work|" + key)
        body = {"id": event_id, "summary": title, "description": WORK_BLOCK_NOTE,
                "start": {"dateTime": start.isoformat(), "timeZone": self.tz_name},
                "end": {"dateTime": end.isoformat(), "timeZone": self.tz_name},
                "transparency": "opaque", "attendees": [],
                "extendedProperties": {"private": {"steward": "work", "key": key}}}
        try:
            event = self.api.events().insert(calendarId="primary", body=body, sendUpdates="none").execute(
                num_retries=RETRIES)
        except HttpError as exc:
            if exc.resp.status != 409:
                raise
            return {"event_id": event_id, "already_existed": True}
        return {"event_id": event.get("id"), "html_link": event.get("htmlLink")}

    def _steward_kind(self, event_id: str) -> str:
        event = self.api.events().get(calendarId="primary", eventId=event_id).execute(num_retries=RETRIES)
        return event.get("extendedProperties", {}).get("private", {}).get("steward", "")

    def confirm_hold(self, event_id: str, title: str, start: datetime, end: datetime, attendees: list[str],
                     description: str) -> dict:
        kind = self._steward_kind(event_id)
        if kind == "booking":
            return {"event_id": event_id, "already_confirmed": True}
        if kind != "hold":
            raise PermissionError(f"{event_id} is not a Steward hold")
        body = {"summary": title, "description": description, "status": "confirmed",
                "attendees": [{"email": a} for a in attendees],
                "extendedProperties": {"private": {"steward": "booking"}}}
        event = self.api.events().patch(calendarId="primary", eventId=event_id, body=body,
                                        sendUpdates="none").execute(num_retries=RETRIES)
        return {"event_id": event.get("id"), "html_link": event.get("htmlLink"), "confirmed": True}

    def release_hold(self, event_id: str) -> dict:
        from googleapiclient.errors import HttpError

        try:
            kind = self._steward_kind(event_id)
        except HttpError as exc:
            if exc.resp.status in (404, 410):
                return {"event_id": event_id, "already_released": True}
            raise
        if kind != "hold":
            raise PermissionError(f"{event_id} is not a Steward hold")
        return self.delete_event(event_id)

    def get_event(self, event_id: str) -> dict | None:
        from googleapiclient.errors import HttpError

        try:
            event = self.api.events().get(calendarId="primary", eventId=event_id).execute()
        except HttpError as exc:
            if exc.resp.status in (404, 410):
                return None
            raise
        if event.get("status") == "cancelled":
            return None
        private = event.get("extendedProperties", {}).get("private", {})
        return {"event_id": event_id, "start": event.get("start", {}).get("dateTime", ""),
                "end": event.get("end", {}).get("dateTime", ""), "steward": private.get("steward", ""),
                "status": event.get("status", "")}


def free_slots(busy: list[tuple[datetime, datetime]], day_start: datetime, day_end: datetime,
               minutes: int, step_minutes: int = 30, buffer_minutes: int = 0) -> list[datetime]:
    """Start times in [day_start, day_end] where `minutes` fit with `buffer_minutes` clear of every busy
    block on both sides, earliest first. The candidates are the half-hour steps from day_start and, with a
    buffer, the first time after each busy block that keeps it (the first fit), rounded up to 5 minutes.
    With no buffer this is the plain half-hour search."""
    length, gap = timedelta(minutes=minutes), timedelta(minutes=buffer_minutes)
    candidates, cursor = set(), day_start
    while cursor + length <= day_end:
        candidates.add(cursor)
        cursor += timedelta(minutes=step_minutes)
    for _, end in busy if buffer_minutes > 0 else []:
        after = end + gap
        if after.second or after.microsecond:  # round up, never down: 10:05:30 is 10:10, not 10:05
            after = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        after += timedelta(minutes=-after.minute % 5)
        if day_start < after and after + length <= day_end:
            candidates.add(after)
    return [c for c in sorted(candidates)
            if all(not (s - gap < c + length and e + gap > c) for s, e in busy)]
