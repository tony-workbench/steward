"""One malformed header must not stop the run.

Python 3.10's email parser raises IndexError on `Message-ID: <[x@example.com>` (3.13 reads it). Here the parser is
made to fail the same way on any Python, so the test checks the fallback wherever it runs."""

import email.policy

from steward.backends import MockMailbox
from steward.models import parse_eml

_real = email.policy.EmailPolicy.header_fetch_parse


def _fails_like_310(self, name, value):
    if name.lower() in ("message-id", "to") and "[" in str(value):
        raise IndexError("list index out of range")
    return _real(self, name, value)


def eml(msg_id, to="owner@example.com", subject="Lunch on Friday?"):
    return (f"From: Dana Ortiz <dana@example.com>\r\nTo: {to}\r\nSubject: {subject}\r\n"
            f"Date: Mon, 30 Nov 2026 08:00:00 -0800\r\nMessage-ID: {msg_id}\r\n"
            "Authentication-Results: mx.example.com; dmarc=pass header.from=example.com\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n\r\nAre you free for lunch on Friday?").encode()


def test_a_header_the_parser_cannot_read_is_cleaned_not_fatal(monkeypatch):
    monkeypatch.setattr(email.policy.EmailPolicy, "header_fetch_parse", _fails_like_310)
    m = parse_eml(eml("<[x@example.com>", to='"Owner" <owner@[example.com>'), "bad")
    assert m.message_id == "<x@example.com>"
    assert m.from_addr == "dana@example.com" and m.subject == "Lunch on Friday?"
    assert "Authentication-Results" in m.headers and "Message-ID" in m.headers  # names keep their case
    assert "Are you free" in m.body_text


def test_a_readable_email_is_parsed_exactly_as_before():
    raw = eml("<ok-1@example.com>")
    m = parse_eml(raw, "ok")
    assert m.message_id == "<ok-1@example.com>" and m.to == ["owner@example.com"]


def test_the_mock_inbox_reads_the_next_email_after_a_malformed_one(tmp_path, monkeypatch):
    monkeypatch.setattr(email.policy.EmailPolicy, "header_fetch_parse", _fails_like_310)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "01.eml").write_bytes(eml("<[x@example.com>"))
    (inbox / "02.eml").write_bytes(eml("<ok-2@example.com>", subject="Invoice 22"))
    mails = MockMailbox(inbox, tmp_path / "state").list_new(10)
    assert [m.subject for m in mails] == ["Lunch on Friday?", "Invoice 22"]
