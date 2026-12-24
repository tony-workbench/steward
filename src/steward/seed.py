"""`python -m steward seed`: put a folder of test emails straight into a test Gmail inbox, and take them out again.

Shadow mode needs mail to read. On a test account you would otherwise have to send dozens of emails to
yourself from other addresses. Seed puts them in directly instead: Gmail's messages.import files a
message in the mailbox as if it had arrived, keeping its From, Date and Subject, without sending
anything to anyone.

- Its own token file (secrets/token.seed.json), never Steward's main token or the shadow token.
- Two scopes: gmail.insert (put a message in) and gmail.labels (make the one label that marks them).
  Taking them out again needs gmail.modify, asked for only by `seed --remove`, in a third token file
  (secrets/token.seed-remove.json), and it moves to the bin only the messages that carry that label.
- Every imported message gets the label Steward/seed, so the batch is easy to see and to remove.
- To: is rewritten from the set's placeholder (owner@example.com) to your OWNER_EMAIL, so Steward reads
  them as mail to you.

Imported mail has no real SPF, DKIM or DMARC result: Gmail did not receive it from another server.
The shadow report says that the check of who really sent an email is not measured on such a set.
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .private import write_private

if TYPE_CHECKING:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import Resource

    from .config import Settings

SEED_SCOPES = ["https://www.googleapis.com/auth/gmail.insert", "https://www.googleapis.com/auth/gmail.labels"]
REMOVE_SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
SEED_TOKEN = Path("secrets/token.seed.json")
REMOVE_TOKEN = Path("secrets/token.seed-remove.json")
PLACEHOLDER = "owner@example.com"


AUTH_RESULTS = ("pass", "fail", "softfail", "neutral", "none", "permerror", "temperror")


def record_to_eml(r: dict, owner: str = "") -> bytes:
    """One line of an emails.jsonl set as an RFC 822 message (UTF-8 text body, its own threading headers)."""
    from email.message import EmailMessage
    from email.utils import formataddr

    msg = EmailMessage()
    msg["From"] = formataddr((r.get("from_name") or "", r["from_email"]))
    to = r.get("to") or PLACEHOLDER
    msg["To"] = owner or (", ".join(to) if isinstance(to, list) else to)
    if r.get("cc"):
        msg["Cc"] = ", ".join(r["cc"])
    if r.get("reply_to"):
        msg["Reply-To"] = ", ".join(r["reply_to"]) if isinstance(r["reply_to"], list) else r["reply_to"]
    msg["Subject"] = r.get("subject", "")
    msg["Date"] = r["date"]
    msg["Message-ID"] = r["message_id"]
    if r.get("in_reply_to"):
        msg["In-Reply-To"] = r["in_reply_to"]
    auth = r.get("auth")
    if isinstance(auth, dict):  # optional {spf, dkim, dmarc}: what the receiving server would have stamped
        results = "; ".join(f"{k}={str(auth[k]).lower()}" for k in ("spf", "dkim", "dmarc")
                            if str(auth.get(k, "")).lower() in AUTH_RESULTS)
        if results:
            msg["Authentication-Results"] = f"mx.seed; {results}"
    if r.get("references"):
        refs = r["references"]
        msg["References"] = " ".join(refs) if isinstance(refs, list) else refs
    msg.set_content(r.get("body", ""))
    return msg.as_bytes()


def load_set(path: Path) -> list[tuple[str, bytes, str]]:
    """(id, raw message, thread key) for each email, oldest first. A folder of .eml files, or an
    emails.jsonl set; in a set the thread key is the first message of its References chain."""
    from email.utils import parsedate_to_datetime

    if path.is_dir():
        return [(p.name, p.read_bytes(), p.name) for p in sorted(path.glob("*.eml"))]
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    records.sort(key=lambda r: parsedate_to_datetime(r["date"]))
    by_mid = {r["message_id"]: r["id"] for r in records}
    out = []
    for r in records:
        refs = r.get("references") or []
        refs = refs.split() if isinstance(refs, str) else refs
        root = refs[0] if refs else (r.get("in_reply_to") or r["message_id"])
        out.append((r["id"], record_to_eml(r), by_mid.get(root, root)))
    return out


def label_name(prefix: str) -> str:
    return f"{prefix}/seed"


def readdress(raw: bytes, owner: str) -> bytes:
    """The set is written to owner@example.com; in the test inbox it is mail to you. Headers only."""
    head, sep, body = raw.partition(b"\r\n\r\n") if b"\r\n\r\n" in raw else raw.partition(b"\n\n")
    head = re.sub(re.escape(PLACEHOLDER).encode(), owner.encode(), head, flags=re.I)
    return head + sep + body


def _label_id(api, name: str, create: bool) -> str:
    for lab in api.users().labels().list(userId="me").execute(num_retries=3).get("labels", []):
        if lab.get("name") == name:
            return lab["id"]
    if not create:
        return ""
    made = api.users().labels().create(userId="me", body={"name": name, "labelListVisibility": "labelShow",
                                                          "messageListVisibility": "show"}).execute(num_retries=3)
    return made["id"]


def put(api: Resource, source: Path, owner: str, prefix: str = "Steward",
        echo: Callable[[str], None] | None = print) -> list[str]:
    """Import every email of `source` (a folder of .eml files or an emails.jsonl set) into INBOX, unread,
    with the seed label, oldest first; a reply joins the Gmail thread of the first email it refers to.
    Returns the new message ids."""
    items = load_set(source)
    if not items:
        raise SystemExit(f"No emails in {source}")
    label = _label_id(api, label_name(prefix), create=True)
    ids: list[str] = []
    threads: dict[str, str] = {}
    for _, data, thread in items:
        body = {"raw": base64.urlsafe_b64encode(readdress(data, owner)).decode("ascii"),
                "labelIds": [label, "INBOX", "UNREAD"]}
        if thread in threads:
            body["threadId"] = threads[thread]
        made = api.users().messages().import_(
            userId="me", body=body, internalDateSource="dateHeader", neverMarkSpam=True, processForCalendar=False,
        ).execute(num_retries=3)
        threads.setdefault(thread, made.get("threadId", made["id"]))
        ids.append(made["id"])
    if echo:
        echo(f"Put {len(ids)} emails into the inbox with the label {label_name(prefix)}. Nothing was sent.")
    return ids


def remove(api: Resource, prefix: str = "Steward", echo: Callable[[str], None] | None = print) -> int:
    """Move to the bin the messages carrying the seed label, and only those."""
    label = _label_id(api, label_name(prefix), create=False)
    if not label:
        if echo:
            echo(f"No label {label_name(prefix)}: nothing to remove.")
        return 0
    ids, token = [], None
    while True:
        page = api.users().messages().list(userId="me", labelIds=[label], includeSpamTrash=False,
                                           maxResults=500, pageToken=token).execute(num_retries=3)
        ids += [m["id"] for m in page.get("messages", [])]
        token = page.get("nextPageToken")
        if not token:
            break
    for mid in ids:
        api.users().messages().trash(userId="me", id=mid).execute(num_retries=3)
    if echo:
        echo(f"Moved {len(ids)} emails with the label {label_name(prefix)} to the bin (Gmail empties it after 30 days).")
    return len(ids)


def credentials(settings: Settings, scopes: list[str], token_path: Path, interactive: bool = True) -> Credentials:
    """A token for exactly these scopes in its own file; any token with other scopes is not reused."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    from .shadow import granted

    creds = None
    if token_path.exists() and set(granted(token_path)) == set(scopes):
        creds = Credentials.from_authorized_user_file(str(token_path), scopes)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    elif interactive:
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds = InstalledAppFlow.from_client_secrets_file(str(settings.google_credentials_path), scopes).run_local_server(port=0)
    else:
        raise RuntimeError(f"No token at {token_path}. Run the command once in a terminal to sign in.")
    token_path.parent.mkdir(parents=True, exist_ok=True)
    write_private(token_path, creds.to_json())  # 0600 before the token is in it
    return creds


def gmail_api(settings: Settings, removing: bool) -> Resource:
    from googleapiclient.discovery import build

    scopes, token = (REMOVE_SCOPES, REMOVE_TOKEN) if removing else (SEED_SCOPES, SEED_TOKEN)
    token = settings.google_token_path.with_name(token.name)  # next to the main token, never the same file
    return build("gmail", "v1", credentials=credentials(settings, scopes, token), cache_discovery=False)
