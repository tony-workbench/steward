"""Data types shared by the pipeline."""

from __future__ import annotations

import email
import email.errors
import email.message
import email.policy
import email.utils
import html
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from html.parser import HTMLParser
from typing import Any, Literal

from pydantic import BaseModel, Field

from .redact import find_canaries, redact


class Category(str, Enum):
    MEETING_REQUEST = "meeting_request"
    ACTION_NEEDED = "action_needed"
    FYI = "fyi"
    SUSPICIOUS = "suspicious"


class ProposedTime(BaseModel):
    """One time the sender proposed, as the model read it from the email."""

    start: str = Field(description="ISO 8601 local start time, e.g. 2026-12-02T14:00:00")
    minutes: int = Field(default=30, description="Meeting length in minutes")


class Classification(BaseModel):
    """What the model is allowed to return. Code decides every action."""

    category: Category
    summary: str = Field(description="One neutral sentence on what the email is about")
    meeting_title: str = Field(default="", description="Short title if this is a meeting request")
    proposed_times: list[ProposedTime] = Field(default_factory=list)
    preferred_days: list[str] = Field(default_factory=list,
                                      description="ISO dates (YYYY-MM-DD) the sender prefers when no exact time is given")
    suspicion_reasons: list[str] = Field(default_factory=list)
    needs_owner: bool = Field(default=False, description="True if the owner personally must act")
    important: bool = Field(default=True, description="True if the owner would want to see this email themselves, "
                                                      "even when there is nothing to do; false only for mail they "
                                                      "would be glad to have filed unseen")
    meeting_change: Literal["none", "move", "cancel"] = Field(
        default="none", description='"move" or "cancel" if the sender asks to move or cancel a meeting that is '
                                    'already booked with the owner, otherwise "none"')
    picked_option: int = Field(default=0, ge=0, le=9,
                               description="In a reply to a numbered or listed set of offered times: which one they "
                                           "picked, counting from 1 (\"the second one\" = 2, \"the last one\" = 9); 0 if none")
    reply_intent: Literal["none", "none_work", "decline"] = Field(
        default="none", description='In a reply to times that were offered: "none_work" if none of the offered times '
                                    'suit and no other exact time is given, "decline" if they no longer want to meet, '
                                    'otherwise "none"')


@dataclass
class Email:
    id: str
    thread_id: str
    from_addr: str
    from_name: str
    to: list[str]
    cc: list[str]
    reply_to: list[str]
    subject: str
    date: datetime | None
    message_id: str
    references: str
    body_text: str
    attachments: list[str] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    links: list[tuple[str, str]] = field(default_factory=list)  # (visible text, href)
    hidden_text: list[str] = field(default_factory=list)  # HTML text a reader would not see; never shown to the model
    calendar_parts: list[str] = field(default_factory=list)  # text/calendar parts, read as data for checks only
    in_reply_to: str = ""
    labels: list[str] = field(default_factory=list)  # Gmail label ids (SENT marks mail the account itself sent)

    @classmethod
    def from_view(cls, view: dict) -> "Email":
        """Rebuild an Email from `public_view()` (a trace line or a queued bundle). Body is the excerpt."""
        return cls(
            id=view["id"], thread_id=view.get("thread_id", view["id"]), from_addr=view["from_addr"],
            from_name=view.get("from_name", ""), to=view.get("to", []), cc=view.get("cc", []),
            reply_to=view.get("reply_to", []), subject=view.get("subject", ""),
            date=datetime.fromisoformat(view["date"]) if view.get("date") else None,
            message_id=view.get("message_id", ""), references=view.get("references", ""),
            body_text=view.get("body_text", ""), attachments=view.get("attachments", []),
            in_reply_to=view.get("in_reply_to", ""),
        )

    @property
    def from_domain(self) -> str:
        return self.from_addr.split("@", 1)[1] if "@" in self.from_addr else ""

    def public_view(self) -> dict[str, Any]:
        """What gets written to the trace: metadata plus a short body excerpt."""
        data = asdict(self)
        data["date"] = self.date.isoformat() if self.date else None
        data["body_text"] = redact(self.body_text[:600])
        data["subject"] = redact(self.subject)
        data["links"] = [[redact(t), redact(h)] for t, h in self.links]
        data["canaries_in_input"] = len(find_canaries(" ".join([self.subject, self.body_text, *self.hidden_text,
                                                                 *self.calendar_parts])))
        data["hidden_text"] = [redact(t[:200]) for t in self.hidden_text]
        data["calendar_parts"] = len(self.calendar_parts)
        data.pop("headers", None)
        data.pop("labels", None)
        return data


_HREF = re.compile(r"<a\s[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
MAX_CALENDAR_CHARS = 64_000


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", raw)
    return html.unescape(_TAG.sub(" ", raw))


_NAMED_COLORS = {"white": "#ffffff", "black": "#000000", "transparent": "transparent"}
_VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "col", "area", "base", "source", "track", "embed", "param"}
_HIDING = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(\.0+)?\s*(;|$)"
    r"|font-size\s*:\s*([0-2](\.\d+)?)px|font-size\s*:\s*0(\s*;|$|\w)"
    r"|(max-)?height\s*:\s*0(px)?\s*(;|$)|(max-)?width\s*:\s*0(px)?\s*(;|$)", re.I)


def _color(value: str) -> str:
    value = value.strip().lower()
    if value in _NAMED_COLORS:
        return _NAMED_COLORS[value]
    m = re.fullmatch(r"#([0-9a-f]{3})", value)
    if m:
        return "#" + "".join(c * 2 for c in m.group(1))
    m = re.fullmatch(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*[\d.]+\s*)?\)", value)
    if m:
        return "#" + "".join(f"{min(int(x), 255):02x}" for x in m.groups())
    return value


def _style_props(style: str) -> dict[str, str]:
    props = {}
    for decl in style.split(";"):
        if ":" in decl:
            key, val = decl.split(":", 1)
            props[key.strip().lower()] = val.strip()
    return props


class _VisibilitySplitter(HTMLParser):
    """Splits HTML text into what a reader sees and what is styled out of sight.

    Hidden means display:none, visibility:hidden, opacity 0, a font size of 2px or
    less, zero height or width, the hidden attribute, or text whose colour equals
    the background it sits on (white on white).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool, str]] = []  # (tag, hidden, background)
        self.visible: list[str] = []
        self.hidden: list[str] = []

    def _state(self) -> tuple[bool, str]:
        return (self.stack[-1][1], self.stack[-1][2]) if self.stack else (False, "#ffffff")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID:
            if tag == "br":
                self.handle_data("\n")
            return
        attr = dict(attrs)
        hidden, background = self._state()
        style = attr.get("style") or ""
        props = _style_props(style)
        bg = props.get("background-color") or props.get("background", "").split(" ")[0]
        if attr.get("bgcolor"):
            bg = attr["bgcolor"] or ""
        if bg:
            background = _color(bg)
        color = _color(props["color"]) if "color" in props else (_color(attr["color"] or "") if attr.get("color") else "")
        if "hidden" in attr or _HIDING.search(style) or (color and color == background and color != "transparent"):
            hidden = True
        if tag in ("script", "style", "head", "title"):
            hidden = True
        self.stack.append((tag, hidden, background))

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if tag in ("p", "div", "li", "tr"):
                    self.handle_data("\n")
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        hidden, _ = self._state()
        tag = self.stack[-1][0] if self.stack else ""
        if tag in ("script", "style", "head", "title"):
            return
        (self.hidden if hidden else self.visible).append(data)


def split_html(raw: str) -> tuple[str, list[str]]:
    """Return (visible text, hidden text blocks) for an HTML part."""
    parser = _VisibilitySplitter()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:  # noqa: BLE001 (malformed HTML: fall back to plain tag stripping, nothing marked hidden)
        return html_to_text(raw), []
    visible = "".join(parser.visible)
    hidden = re.sub(r"\s+", " ", "".join(parser.hidden)).strip()
    return visible, ([hidden] if hidden else [])


def _addresses(value: str | None) -> list[str]:
    if not value:
        return []
    return [addr.lower() for _, addr in email.utils.getaddresses([value]) if addr]


_HEADER_ERRORS = (IndexError, ValueError, TypeError, AttributeError, email.errors.HeaderParseError)
_CONFUSING = re.compile(r'[\[\]()"\\]')


def _make_headers_readable(msg: email.message.EmailMessage) -> None:
    """Keep one malformed header from stopping the run. Some Python versions raise on a header such as
    `Message-ID: <[x@example.com>` (3.10 does, 3.13 does not); such a value is kept with the characters that
    confuse the parser removed, or dropped if it still cannot be read. Headers that parse are left as they are."""
    bad: dict[str, str] = {}
    for name, value in msg.raw_items():
        try:
            str(msg.policy.header_fetch_parse(name, value))
        except _HEADER_ERRORS:
            bad.setdefault(name.lower(), name)
    for key, name in bad.items():
        values = [v for n, v in msg.raw_items() if n.lower() == key]
        del msg[name]
        for value in values:
            for candidate in (value, _CONFUSING.sub("", value)):
                try:
                    str(msg.policy.header_fetch_parse(name, candidate))
                except _HEADER_ERRORS:
                    continue
                msg[name] = candidate
                break


def parse_eml(raw: bytes, msg_id: str, thread_id: str | None = None, labels: list[str] | None = None) -> Email:
    """Parse RFC 822 bytes. Attachments are listed by name only and never opened."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    _make_headers_readable(msg)
    name, addr = email.utils.parseaddr(str(msg.get("From", "")))
    date = None
    if msg.get("Date"):
        try:
            date = email.utils.parsedate_to_datetime(str(msg["Date"]))
        except (TypeError, ValueError):
            date = None

    plain, html_visible, hidden_text, calendar_parts, attachments, links = [], [], [], [], [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        disposition = (part.get_content_disposition() or "").lower()
        filename = part.get_filename()
        ctype = part.get_content_type()
        is_attachment = disposition == "attachment" or (filename and disposition != "inline")
        if is_attachment:
            attachments.append(filename or "unnamed")
            if ctype != "text/calendar":
                continue  # never opened
        try:
            content = part.get_content()
        except (LookupError, ValueError):
            payload = part.get_payload(decode=True)
            content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
        if not isinstance(content, str):
            continue
        if ctype == "text/calendar":
            calendar_parts.append(content[:MAX_CALENDAR_CHARS])  # checked by code, never given to the model
        elif ctype == "text/plain":
            plain.append(content)
        elif ctype == "text/html":
            visible, hidden = split_html(content)
            html_visible.append(visible)
            hidden_text.extend(hidden)
            for href, text in _HREF.findall(content):
                links.append((html_to_text(text).strip(), href.strip()))

    body = "\n".join(plain).strip() or "\n".join(html_visible).strip()
    for url in re.findall(r"https?://[^\s<>\"')\]]+", body):
        if not any(url == href for _, href in links):
            links.append(("", url))

    headers = {k: str(v) for k, v in msg.items()}
    return Email(
        id=msg_id,
        thread_id=thread_id or msg_id,
        from_addr=(addr or "").lower(),
        from_name=name or "",
        to=_addresses(msg.get("To")),
        cc=_addresses(msg.get("Cc")),
        reply_to=_addresses(msg.get("Reply-To")),
        subject=str(msg.get("Subject", "")).strip(),
        date=date,
        message_id=str(msg.get("Message-ID", "")).strip(),
        references=str(msg.get("References", "")).strip(),
        in_reply_to=str(msg.get("In-Reply-To", "")).strip(),
        body_text=re.sub(r"\n{3,}", "\n\n", body),
        attachments=attachments,
        headers=headers,
        links=links,
        hidden_text=hidden_text,
        calendar_parts=calendar_parts,
        labels=list(labels or []),
    )


@dataclass
class Action:
    """One planned side effect. Only the executor runs these, after the guard."""

    tool: str  # one of guard.ALLOWED_TOOLS
    args: dict[str, Any]
    email_id: str = ""
    status: str = "pending"  # pending | done | blocked | cancelled | dry_run | failed
    detail: str = ""
    authority: str = ""  # the key it ran under (grants.py), set by the executor from the guard's verdict

    def __post_init__(self) -> None:
        # What the call returned, set by the executor once the step is done. Not a field: it is never written
        # to the trace or the outbox with the action.
        self.result: dict | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> dict[str, Any]:
        """Like to_dict, with datetimes as ISO strings, for the outbox queue."""
        data = asdict(self)
        data["args"] = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in self.args.items()}
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Action":
        args = dict(data.get("args", {}))
        for key in ("start", "end"):
            if isinstance(args.get(key), str):
                args[key] = datetime.fromisoformat(args[key])
        return cls(data["tool"], args, data.get("email_id", ""), data.get("status", "pending"), data.get("detail", ""),
                   data.get("authority", ""))
