"""The Calendar writes Steward makes (move, delete, hold, confirm, release, read back), the Gmail reads that
decide whose word counts (your answer in a thread, a stop email, finding a send again), the Google token
loader, and the live trace follower. Calendar calls run against Google's own API definitions with the
recorded HTTP mock in test_google_backends.py: no network and no account."""

from __future__ import annotations

import io
import json
import os
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from helpers import TZ
from steward import backends, trace
from steward.backends import GoogleCalendar, event_id_for
import test_google_backends
from test_google_backends import ok, paths

with_http = test_google_backends.with_http  # the same fixture, found by name

START = datetime(2026, 12, 1, 14, tzinfo=TZ)
END = START + timedelta(minutes=30)


def gone(status: int):
    return ({"status": str(status)}, json.dumps({"error": {"code": status, "message": "gone"}}))


def cal():
    return GoogleCalendar(None, "America/Los_Angeles")


def no_invites(uri: str) -> bool:
    return parse_qs(urlparse(uri).query).get("sendUpdates") == ["none"]


# ---------- moving and deleting

def test_moving_an_event_changes_only_its_times_and_tells_nobody(with_http):
    http = with_http([ok({"id": "e1"})])
    result = cal().update_event("e1", START, END)

    method, uri, body = http.calls[0]
    assert method == "PATCH" and urlparse(uri).path.endswith("/events/e1") and no_invites(uri)
    assert set(body) == {"start", "end"} and body["start"]["timeZone"] == "America/Los_Angeles"
    assert result == {"event_id": "e1", "moved_to": START.isoformat()}


def test_deleting_tells_nobody_and_an_event_already_gone_is_not_an_error(with_http):
    http = with_http([({"status": "204"}, ""), gone(410)])
    assert cal().delete_event("e1") == {"event_id": "e1", "deleted": True}
    assert cal().delete_event("e2") == {"event_id": "e2", "already_deleted": True}
    assert [m for m, _ in paths(http)] == ["DELETE", "DELETE"] and all(no_invites(u) for _, u, _ in http.calls)


def test_a_delete_that_fails_for_another_reason_is_raised(with_http):
    from googleapiclient.errors import HttpError

    with_http([gone(403)])
    with pytest.raises(HttpError):
        cal().delete_event("e1")


# ---------- holds

def test_a_hold_is_tentative_private_and_has_no_guests(with_http):
    http = with_http([ok({"id": event_id_for("hold|k1")})])
    result = cal().place_hold("N-1", "Hold: sync", START, END, "k1")

    method, uri, body = http.calls[0]
    assert method == "POST" and no_invites(uri)
    assert body["id"] == event_id_for("hold|k1") == result["event_id"]
    assert body["status"] == "tentative" and body["attendees"] == []
    assert body["extendedProperties"]["private"] == {"steward": "hold", "negotiation": "N-1", "key": "k1"}


def test_placing_the_same_hold_twice_keeps_one(with_http):
    with_http([gone(409)])
    assert cal().place_hold("N-1", "Hold", START, END, "k1") == {"event_id": event_id_for("hold|k1"),
                                                                    "already_existed": True}


def test_confirming_a_hold_books_it_with_its_guests(with_http):
    hold = {"id": "h1", "extendedProperties": {"private": {"steward": "hold"}}}
    http = with_http([ok(hold), ok({"id": "h1", "htmlLink": "https://calendar.example/h1"})])
    result = cal().confirm_hold("h1", "Sync", START, END, ["priya@example.com"], "Booked by Steward")

    assert [m for m, _ in paths(http)] == ["GET", "PATCH"]
    _, uri, body = http.calls[1]
    assert no_invites(uri) and body["status"] == "confirmed"
    assert body["attendees"] == [{"email": "priya@example.com"}]
    assert body["extendedProperties"]["private"]["steward"] == "booking"
    assert result["confirmed"] is True


def test_confirming_twice_or_confirming_someone_elses_event(with_http):
    booked = {"id": "h1", "extendedProperties": {"private": {"steward": "booking"}}}
    theirs = {"id": "x1"}
    http = with_http([ok(booked), ok(theirs)])
    assert cal().confirm_hold("h1", "Sync", START, END, [], "") == {"event_id": "h1", "already_confirmed": True}
    with pytest.raises(PermissionError):
        cal().confirm_hold("x1", "Sync", START, END, [], "")
    assert [m for m, _ in paths(http)] == ["GET", "GET"]  # nothing was written


def test_releasing_deletes_only_steward_holds(with_http):
    hold = {"id": "h1", "extendedProperties": {"private": {"steward": "hold"}}}
    http = with_http([ok(hold), ({"status": "204"}, ""), gone(404), ok({"id": "x1"})])
    assert cal().release_hold("h1") == {"event_id": "h1", "deleted": True}
    assert cal().release_hold("h2") == {"event_id": "h2", "already_released": True}
    with pytest.raises(PermissionError):
        cal().release_hold("x1")
    assert [m for m, _ in paths(http)] == ["GET", "DELETE", "GET", "GET"]


# ---------- reading an event back

def test_reading_an_event_back(with_http):
    event = {"id": "e1", "status": "confirmed", "start": {"dateTime": "2026-12-01T14:00:00-08:00"},
             "end": {"dateTime": "2026-12-01T14:30:00-08:00"}, "extendedProperties": {"private": {"steward": "booking"}}}
    with_http([ok(event), ok({"id": "e2", "status": "cancelled"}), gone(404)])
    assert cal().get_event("e1") == {"event_id": "e1", "start": "2026-12-01T14:00:00-08:00",
                                     "end": "2026-12-01T14:30:00-08:00", "steward": "booking", "status": "confirmed"}
    assert cal().get_event("e2") is None  # cancelled counts as gone
    assert cal().get_event("e3") is None


# ---------- the Google token

class FakeCreds:
    def __init__(self, valid=True, expired=False, refresh_token="r"):
        self.valid, self.expired, self.refresh_token, self.refreshed = valid, expired, refresh_token, False

    def refresh(self, request):
        self.refreshed, self.valid = True, True

    def to_json(self):
        return json.dumps({"token": "t", "refresh_token": self.refresh_token})


@pytest.fixture
def token_settings(tmp_path):
    return SimpleNamespace(google_token_path=tmp_path / "secrets" / "token.json",
                           google_credentials_path=tmp_path / "secrets" / "client.json")


def load_returns(monkeypatch, creds):
    from google.oauth2.credentials import Credentials

    monkeypatch.setattr(Credentials, "from_authorized_user_file", classmethod(lambda cls, path, scopes: creds))


def test_a_valid_token_is_used_as_it_is(token_settings, monkeypatch):
    token_settings.google_token_path.parent.mkdir()
    token_settings.google_token_path.write_text("{}")
    creds = FakeCreds()
    load_returns(monkeypatch, creds)
    assert backends.google_credentials(token_settings) is creds
    assert token_settings.google_token_path.read_text() == "{}"  # not rewritten


def test_an_expired_token_is_refreshed_and_saved_private(token_settings, monkeypatch):
    token_settings.google_token_path.parent.mkdir()
    token_settings.google_token_path.write_text("{}")
    creds = FakeCreds(valid=False, expired=True)
    load_returns(monkeypatch, creds)
    assert backends.google_credentials(token_settings) is creds and creds.refreshed
    assert json.loads(token_settings.google_token_path.read_text())["token"] == "t"
    assert os.stat(token_settings.google_token_path).st_mode & 0o077 == 0


def test_no_token_asks_for_auth_unless_it_may_open_the_browser(token_settings, monkeypatch):
    with pytest.raises(RuntimeError, match="steward auth"):
        backends.google_credentials(token_settings)

    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = FakeCreds()
    seen = {}

    class Flow:
        def run_local_server(self, port):
            seen["port"] = port
            return creds

    def from_file(cls, path, scopes):
        seen["scopes"] = list(scopes)
        return Flow()

    monkeypatch.setattr(InstalledAppFlow, "from_client_secrets_file", classmethod(from_file))
    assert backends.google_credentials(token_settings, interactive=True) is creds
    assert seen == {"port": 0, "scopes": list(backends.GOOGLE_SCOPES)}  # a free local port, only the scopes listed
    assert os.stat(token_settings.google_token_path).st_mode & 0o077 == 0


# ---------- the live trace follower

def test_follow_prints_each_event_as_it_is_written_and_stops_at_the_end(tmp_path):
    path = tmp_path / "run.jsonl"
    path.write_text(json.dumps({"type": "run_start", "ts": "2026-12-01T10:00:00Z", "run_id": "r1"}) + "\n")
    out = io.StringIO()
    worker = threading.Thread(target=trace.follow, args=(path,), kwargs={"out": out, "poll": 0.01})
    worker.start()
    time.sleep(0.1)
    with path.open("a") as fh:
        fh.write(json.dumps({"type": "run_end", "ts": "2026-12-01T10:00:05Z", "run_id": "r1"}) + "\n")
    worker.join(timeout=5)
    assert not worker.is_alive()  # it returned at run_end
    lines = out.getvalue().splitlines()
    assert len(lines) == 2
    assert lines == [trace.format_event({"type": "run_start", "ts": "2026-12-01T10:00:00Z", "run_id": "r1"}),
                     trace.format_event({"type": "run_end", "ts": "2026-12-01T10:00:05Z", "run_id": "r1"})]


# ---------- Gmail reads that decide whose word counts

def raw_msg(sender: str, subject: str, extra: str = "") -> str:
    import base64

    text = (f"From: {sender}\r\nTo: owner@example.com\r\nSubject: {subject}\r\nMessage-ID: <{abs(hash(sender + subject))}@x.example>\r\n"
            f"{extra}\r\nyes")
    return base64.urlsafe_b64encode(text.encode()).decode()


def gmail():
    from steward.backends import GmailMailbox

    return GmailMailbox(None, "Steward", "owner@example.com")


def test_an_answer_in_the_thread_counts_as_yours_only_if_gmail_filed_it_as_sent(with_http):
    with_http([ok({"messages": [{"id": "q1"}, {"id": "a1"}, {"id": "a2"}, {"id": "a3"}]}),
               ok({"id": "a1", "threadId": "t1", "labelIds": ["SENT"], "raw": raw_msg("Owner <owner@example.com>", "Re: Q")}),
               ok({"id": "a2", "threadId": "t1", "labelIds": ["INBOX"], "raw": raw_msg("Owner <owner@example.com>", "Re: Q")}),
               ok({"id": "a3", "threadId": "t1", "labelIds": ["SENT"],
                   "raw": raw_msg("Owner <owner@example.com>", "Re: Q", "X-Steward-Agent: 1\r\n")})])
    found = gmail().owner_replies({"thread_id": "t1", "gmail_id": "q1"})
    # the question itself and the agent's own message are skipped; a forged From in the inbox is not trusted
    assert [(m.id, trusted) for m, trusted in found] == [("a1", True), ("a2", False)]
    assert gmail().owner_replies({}) == []


def test_a_stop_email_counts_when_sent_by_you_or_vouched_for_by_dmarc(with_http):
    auth = "Authentication-Results: mx.example.com; dmarc=pass header.from=example.com\r\n"
    with_http([ok({"messages": [{"id": "s1"}, {"id": "s2"}, {"id": "s3"}, {"id": "s4"}]}),
               ok({"id": "s1", "threadId": "t1", "labelIds": ["SENT"], "raw": raw_msg("owner@example.com", "STEWARD STOP")}),
               ok({"id": "s2", "threadId": "t2", "labelIds": ["INBOX"], "raw": raw_msg("owner@example.com", "steward stop", auth)}),
               ok({"id": "s3", "threadId": "t3", "labelIds": ["INBOX"], "raw": raw_msg("owner@example.com", "STEWARD STOP")}),
               ok({"id": "s4", "threadId": "t4", "labelIds": ["INBOX"], "raw": raw_msg("owner@example.com", "STEWARD STOP please")}),
               ok({"messages": [{"id": "s1"}]}), ok({})])  # the next two searches (From the owner, others): s1 is not read twice
    found = gmail().stop_requests("STEWARD STOP")
    assert [(i, trusted) for i, _, trusted in found] == [("s1", True), ("s2", True), ("s3", False)]


def test_a_send_is_found_again_by_its_fixed_message_id(with_http):
    from steward.backends import message_id_for

    http = with_http([ok({"messages": [{"id": "g1", "threadId": "t1"}]}), ok({})])
    assert gmail().find_sent("k1") == {"gmail_id": "g1", "thread_id": "t1", "message_id": message_id_for("k1")}
    assert parse_qs(urlparse(http.calls[0][1]).query)["q"] == ["rfc822msgid:" + message_id_for("k1").strip("<>")]
    assert gmail().find_sent("k2") is None
