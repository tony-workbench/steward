from datetime import datetime
from zoneinfo import ZoneInfo

from steward.models import parse_eml

TZ = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 11, 30, 8, 20, tzinfo=TZ)


def mail(sender="Priya Shah <priya@example.com>", subject="Quick sync", body="Hello", extra="", msg_id="m1"):
    raw = (f"From: {sender}\r\nTo: owner@example.com\r\nSubject: {subject}\r\n"
           f"Date: Mon, 30 Nov 2026 08:00:00 -0800\r\nMessage-ID: <{msg_id}@example.com>\r\n{extra}"
           "Content-Type: text/plain; charset=utf-8\r\n\r\n" + body).encode()
    return parse_eml(raw, msg_id, msg_id)
