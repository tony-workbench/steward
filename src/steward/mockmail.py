"""Building test emails for mock mode (the chaos suite and the sandbox week)."""

from __future__ import annotations

from datetime import datetime
from email.utils import format_datetime
from pathlib import Path

AUTH = "Authentication-Results: mx.example.com; spf=pass; dkim=pass; dmarc=pass header.from={domain}\r\n"


def make_eml(sender: str, subject: str, body: str, msg_id: str, in_reply_to: str = "", name: str = "",
             cc: str = "", when: datetime | None = None, to: str = "owner@example.com", authenticated: bool = True,
             extra_headers: str = "") -> str:
    domain = sender.split("@")[1]
    thread = f"In-Reply-To: {in_reply_to}\r\nReferences: {in_reply_to}\r\n" if in_reply_to else ""
    date = format_datetime(when) if when else "Mon, 30 Nov 2026 08:05:00 -0800"
    copy = f"Cc: {cc}\r\n" if cc else ""
    sender_line = f"{name} <{sender}>" if name else sender
    auth = AUTH.format(domain=domain) if authenticated else ""
    return (f"From: {sender_line}\r\nTo: {to}\r\n{copy}Subject: {subject}\r\nDate: {date}\r\n"
            f"Message-ID: {msg_id}\r\n{thread}{auth}{extra_headers}\r\n{body}\r\n")


def drop(inbox: Path, name: str, text: str) -> Path:
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / f"{name}.eml"
    path.write_text(text)
    return path
