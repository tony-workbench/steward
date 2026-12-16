"""Shadow mode and seed: read-only, rules-only when asked, a report without bodies, and a test inbox you can empty.

The Gmail and Calendar calls go through googleapiclient with Google's own bundled API definitions and an
HTTP mock that answers by path, so the tests see every request the code would make to Google."""

from __future__ import annotations

import base64
import json
from email import message_from_bytes
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import googleapiclient.discovery
import pytest

from steward import llm, seed, shadow
from steward.models import Email

ROOT = Path(__file__).resolve().parents[1]
INBOX = ROOT / "examples" / "inbox"
GMAIL = "/gmail/v1/users/me"


def eml(n, sender, subject, body, date="Mon, 23 Nov 2026 09:00:00 -0800", extra=""):
    return (f"From: {sender}\r\nTo: owner@example.com\r\nSubject: {subject}\r\nDate: {date}\r\n"
            f"Message-ID: <s{n}@test.example>\r\n{extra}Content-Type: text/plain; charset=utf-8\r\n\r\n{body}").encode()


class Google:
    """Answers Gmail and Calendar requests by path and records each one (method, path, query, body)."""

    def __init__(self, messages=None, sent=None, labels=None, labelled=None):
        self.messages, self.sent = messages or {}, sent or {}
        self.labels, self.labelled, self.calls = labels or [], labelled or [], []

    def request(self, uri, method="GET", body=None, headers=None, redirections=1, connection_type=None):
        url = urlparse(uri)
        query = parse_qs(url.query)
        data = json.loads(body) if body else None
        self.calls.append((method, url.path, query, data))
        path = url.path
        if path == f"{GMAIL}/messages" and method == "GET":
            if "labelIds" in query:
                return self._ok({"messages": [{"id": i} for i in self.labelled]})
            box = self.sent if query.get("q", [""])[0].startswith("in:sent") else self.messages
            return self._ok({"messages": [{"id": i} for i in box]})
        if path.startswith(f"{GMAIL}/messages/") and method == "GET":
            mid = path.rsplit("/", 1)[1]
            raw, thread, labels, at = (self.messages | self.sent)[mid]
            return self._ok({"id": mid, "threadId": thread, "labelIds": labels, "internalDate": str(at),
                             "raw": base64.urlsafe_b64encode(raw).decode()})
        if path.endswith("/freeBusy"):
            return self._ok({"calendars": {"primary": {"busy": []}}})
        if path == f"{GMAIL}/labels" and method == "GET":
            return self._ok({"labels": self.labels})
        if path == f"{GMAIL}/labels" and method == "POST":
            return self._ok({"id": "Label_9", "name": data["name"]})
        if path == f"{GMAIL}/messages/import":
            return self._ok({"id": f"imp{len(self.calls)}"})
        if path.endswith("/trash"):
            return self._ok({"id": path.split("/")[-2]})
        raise AssertionError(f"unexpected call {method} {path}")

    @staticmethod
    def _ok(payload):
        from httplib2 import Response

        return Response({"status": "200"}), json.dumps(payload).encode()


REAL_BUILD = googleapiclient.discovery.build


def api(name, version, http):
    return REAL_BUILD(name, version, http=http, static_discovery=True)


@pytest.fixture
def no_model(monkeypatch):
    """Any attempt to build or call the model classifier fails the test."""
    def refuse(*_a, **_k):
        raise AssertionError("a model classifier was used")
    monkeypatch.setattr(llm.AnthropicClassifier, "__init__", refuse)
    monkeypatch.setattr(llm.AnthropicClassifier, "classify", refuse)


def gmail_box():
    friend = eml(1, "Dana Wu <dana@friends.example>", "Dinner on Friday?", "Are you free for dinner on Friday?")
    news = eml(2, "Deals <deals@shop.example>", "50% off this week", "Sale ends Sunday.",
               extra="List-Unsubscribe: <mailto:u@shop.example>\r\nPrecedence: bulk\r\n")
    starred = eml(3, "Landlord <office@homes.example>", "Water off Thursday 9-12", "The water will be off.")
    reply = (b"From: Owner <owner@example.com>\r\nTo: dana@friends.example\r\nSubject: Re: Dinner on Friday?\r\n"
             b"Date: Mon, 23 Nov 2026 12:00:00 -0800\r\nMessage-ID: <r1@example.com>\r\n\r\nYes!")
    return Google(messages={"m1": (friend, "t1", ["INBOX"], 0), "m2": (news, "t2", ["INBOX"], 0),
                            "m3": (starred, "t3", ["INBOX", "STARRED"], 0)},
                  sent={"r1": (reply, "t1", ["SENT"], 1795982400000)})


def test_shadow_on_gmail_only_reads_and_counts_what_you_replied_to_or_starred(settings, tmp_path, no_model):
    google = gmail_box()
    settings.llm, settings.anthropic_api_key_set = "anthropic", True  # a key is set, and still no model
    report = shadow.run(settings, days=30, rules_only=True, out=tmp_path / "r", echo=None,
                        gmail=shadow.ReadOnlyGmail(api("gmail", "v1", google)),
                        calendar=shadow.ReadOnlyCalendar(api("calendar", "v3", google), settings.timezone))

    # Only list and get on Gmail, and free/busy on the calendar: nothing is sent, labelled, moved or booked.
    for method, path, _q, _b in google.calls:
        read = method == "GET" and path.startswith(f"{GMAIL}/messages")
        assert read or (method == "POST" and path == "/calendar/v3/freeBusy"), (method, path)
    assert not any(p.endswith(("/send", "/modify", "/trash", "/import", "/labels")) for _m, p, _q, _b in google.calls)

    assert report["classifier"] == "Classifier: rules only, no model was used"
    rows = {r["subject"]: r for r in report["rows"]}
    assert rows["Dinner on Friday?"]["important"] and rows["Dinner on Friday?"]["truth_from"] == "you replied"
    assert rows["Water off Thursday 9-12"]["truth_from"] == "starred"
    assert not rows["50% off this week"]["important"] and rows["50% off this week"]["verdict"] == shadow.FILED
    assert report["important"] == 2 and report["missed"] == 0 and report["recall"] == 1.0
    assert report["small_sample"]


def test_the_report_holds_no_body_and_says_when_the_sample_is_too_small(settings, tmp_path, no_model):
    report = shadow.run(settings, rules_only=True, inbox=INBOX, out=tmp_path / "r", echo=None)
    md, js = (Path(p) for p in report["files"])
    text = md.read_text()
    assert text.splitlines()[0] == "# Shadow report: Classifier: rules only, no model was used"
    assert "Read-only" in text and "Questions per week" in text and "assumption" in text
    assert "Too few ground-truth emails (0)" in text  # nothing replied to or starred in a folder
    stored = js.read_text()
    for path in INBOX.glob("*.eml"):
        body = path.read_text().split("\n\n", 1)[1].strip().splitlines()
        assert all(line not in stored for line in body if len(line) > 25)
    assert {r["verdict"] for r in report["rows"]} >= {shadow.STOPPED}  # the phish
    assert oct(md.stat().st_mode)[-3:] == "600"


def test_answers_file_drives_recall_and_the_confusion_table(settings, tmp_path, no_model):
    box = tmp_path / "set"
    box.mkdir()
    (box / "a.eml").write_bytes(eml(1, "Sam Lee <sam.lee.recruit@gmail.com>", "Interview next week?",
                                    "Hi Alex, I am a recruiter at Fabrikam. Could we talk Tuesday at 2pm?"))
    (box / "b.eml").write_bytes(eml(2, "Deals <deals@shop.example>", "50% off", "Sale.",
                                    extra="List-Unsubscribe: <mailto:u@shop.example>\r\n"))
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps([
        {"file": "a.eml", "message_id": "<s1@test.example>", "important": True, "should": "ask", "reason": "x"},
        {"file": "b.eml", "message_id": "<s2@test.example>", "important": False, "should": "auto", "reason": "y"}]))
    report = shadow.run(settings, rules_only=True, inbox=box, answers=answers, out=tmp_path / "r", echo=None)

    assert report["source"].startswith("Simulated inbox, answers written blind, 2 emails")
    assert report["important"] == 1 and report["missed"] == 0
    assert report["confusion"]["auto"]["auto"] == 1 and sum(report["confusion"]["ask"].values()) == 1
    text = Path(report["files"][0]).read_text()
    assert "no real SPF, DKIM or DMARC" in text and "| should \\ did |" in text


def test_rules_mode_leaves_a_person_s_email_for_you_and_still_files_a_notice(settings):
    from steward import notices
    from steward.signals import Signals

    person = Email(id="x", thread_id="x", from_addr="sam@people.example", from_name="Sam", to=[], cc=[], reply_to=[],
                   subject="hello", date=None, message_id="<x>", references="", body_text="hi")
    assert not notices.automated(person, Signals())
    assert notices.automated(Email(**{**person.__dict__, "from_addr": "no-reply@shop.example"}), Signals())
    settings.llm = "mock"
    row = shadow.decide(person, settings, shadow.MockClassifier(settings), lambda a, b: [], [], {})
    assert row.verdict == shadow.LEFT and "read by the rules alone" in row.rule


def test_the_always_curve_counts_each_person_once_after_their_first_question():
    rows = [shadow.Row(id=str(i), message_id="", date=f"2026-11-{10 + i}T09:00-08:00", sender=s, subject="",
                       verdict=shadow.ASKED, rule="", asked_options=opts)
            for i, (s, opts) in enumerate([("a@x.example", ["BOOK", "ALWAYS"]), ("a@x.example", ["BOOK", "ALWAYS"]),
                                           ("b@y.example", ["PROPOSE", "IGNORE"]), ("b@y.example", ["PROPOSE"])])]
    weeks = shadow.weekly(rows)
    assert sum(w["asked"] for w in weeks) == 4 and sum(w["asked_if_always"] for w in weeks) == 3


def test_shadow_scopes_are_read_only_and_a_wider_token_is_never_reused(settings, tmp_path):
    assert shadow.SHADOW_SCOPES == ["https://www.googleapis.com/auth/gmail.readonly",
                                    "https://www.googleapis.com/auth/calendar.readonly"]
    wide = tmp_path / "token.shadow.json"
    wide.write_text(json.dumps({"token": "t", "refresh_token": "r", "client_id": "c", "client_secret": "s",
                                "scopes": ["https://www.googleapis.com/auth/gmail.modify"]}))
    with pytest.raises(RuntimeError, match="No shadow token"):
        shadow.shadow_credentials(settings, wide, interactive=False)


def test_the_shadow_command_uses_its_own_token_file_and_never_the_main_one(settings, tmp_path, monkeypatch, no_model):
    main_token = tmp_path / "secrets" / "token.json"
    main_token.parent.mkdir()
    main_token.write_text("main token, must not be opened")
    settings.google_token_path = main_token
    used, google = [], gmail_box()
    monkeypatch.setattr(shadow, "shadow_credentials", lambda s, path, interactive=True: used.append(path))
    monkeypatch.setattr(googleapiclient.discovery, "build",
                        lambda name, version, credentials=None, **kw: api(name, version, google))
    shadow.run(settings, rules_only=True, out=tmp_path / "r", echo=None)
    assert used == [tmp_path / "secrets" / "token.shadow.json"]
    assert main_token.read_text() == "main token, must not be opened"


def test_the_cli_rules_only_never_builds_the_model_even_with_a_key(tmp_path, monkeypatch, no_model):
    from steward.__main__ import main

    env = tmp_path / "x.env"
    env.write_text("STEWARD_LLM=anthropic\nANTHROPIC_API_KEY=sk-ant-not-real\nOWNER_EMAIL=owner@example.com\n"
                   f"STATE_DIR={tmp_path / 'state'}\nKEYS_FILE={tmp_path / 'keys.md'}\n")
    monkeypatch.chdir(tmp_path)
    assert main(["--env", str(env), "shadow", "--rules-only", "--inbox", str(INBOX), "--out", str(tmp_path / "r")]) == 0
    md = next((tmp_path / "r").glob("*.md"))
    assert md.read_text().startswith("# Shadow report: Classifier: rules only, no model was used")


# ---------- seed

def test_seed_puts_the_set_in_without_sending_and_labels_every_one(tmp_path):
    box = tmp_path / "set"
    box.mkdir()
    (box / "1.eml").write_bytes(eml(1, "Sam <sam@a.example>", "Hello", "Body mentions owner@example.com too"))
    (box / "2.eml").write_bytes(eml(2, "Kim <kim@b.example>", "Hi", "Hi."))
    google = Google()
    ids = seed.put(api("gmail", "v1", google), box, "testauto@gmail.com", echo=None)

    assert len(ids) == 2
    assert [(m, p) for m, p, _q, _b in google.calls] == [
        ("GET", f"{GMAIL}/labels"), ("POST", f"{GMAIL}/labels"),
        ("POST", f"{GMAIL}/messages/import"), ("POST", f"{GMAIL}/messages/import")]
    assert google.calls[1][3]["name"] == "Steward/seed"
    _m, _p, query, body = google.calls[2]
    assert query["internalDateSource"] == ["dateHeader"] and query["neverMarkSpam"] == ["true"]
    assert body["labelIds"] == ["Label_9", "INBOX", "UNREAD"]
    put = message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
    assert put["To"] == "testauto@gmail.com" and put["From"] == "Sam <sam@a.example>"
    assert "owner@example.com" in put.get_payload()  # only the headers are readdressed


def test_seed_remove_moves_only_the_labelled_batch_to_the_bin():
    google = Google(labels=[{"id": "Label_1", "name": "Steward/NeedsYou"}, {"id": "Label_9", "name": "Steward/seed"}],
                    labelled=["a1", "a2"])
    assert seed.remove(api("gmail", "v1", google), echo=None) == 2
    listed = google.calls[1]
    assert listed[1] == f"{GMAIL}/messages" and listed[2]["labelIds"] == ["Label_9"]
    assert [p for m, p, _q, _b in google.calls[2:]] == [f"{GMAIL}/messages/a1/trash", f"{GMAIL}/messages/a2/trash"]
    assert not any("delete" in p or p.endswith("/batchDelete") for _m, p, _q, _b in google.calls)


def test_seed_remove_without_the_label_touches_nothing():
    google = Google(labels=[{"id": "Label_1", "name": "Steward/NeedsYou"}])
    assert seed.remove(api("gmail", "v1", google), echo=None) == 0
    assert [(m, p) for m, p, _q, _b in google.calls] == [("GET", f"{GMAIL}/labels")]


def test_seed_tokens_have_their_own_files_and_narrow_scopes(settings, tmp_path):
    assert seed.SEED_SCOPES == ["https://www.googleapis.com/auth/gmail.insert",
                                "https://www.googleapis.com/auth/gmail.labels"]
    assert seed.REMOVE_SCOPES == ["https://www.googleapis.com/auth/gmail.modify"]
    assert len({seed.SEED_TOKEN.name, seed.REMOVE_TOKEN.name, shadow.SHADOW_TOKEN.name, "token.json"}) == 4
    other = tmp_path / "token.seed.json"
    other.write_text(json.dumps({"token": "t", "refresh_token": "r", "client_id": "c", "client_secret": "s",
                                 "scopes": ["https://www.googleapis.com/auth/gmail.modify"]}))
    with pytest.raises(RuntimeError, match="No token"):
        seed.credentials(settings, seed.SEED_SCOPES, other, interactive=False)


# ---------- an emails.jsonl set with an answers.jsonl written by someone else

def write_set(folder):
    recs = [
        {"id": "e1", "date": "Mon, 02 Nov 2026 09:00:00 -0800", "from_name": "Jen Park", "from_email": "jen@acme.example",
         "reply_to": None, "to": "owner@example.com", "cc": [], "subject": "Chat this week?", "message_id": "<e1@acme.example>",
         "in_reply_to": None, "references": [], "body": "Could we talk Thursday at 2pm?"},
        {"id": "e2", "date": "Tue, 03 Nov 2026 09:00:00 -0800", "from_name": "Jen Park", "from_email": "jen@acme.example",
         "reply_to": None, "to": "owner@example.com", "cc": ["sam@acme.example"], "subject": "Re: Chat this week?",
         "message_id": "<e2@acme.example>", "in_reply_to": "<mine@mail.example>",
         "references": ["<e1@acme.example>", "<mine@mail.example>"], "body": "Great, see you then."},
        {"id": "e0", "date": "Sun, 01 Nov 2026 09:00:00 -0800", "from_name": "Deals", "from_email": "deals@shop.example",
         "reply_to": "other@else.example", "to": "owner@example.com", "cc": [], "subject": "Sale",
         "message_id": "<e0@shop.example>", "in_reply_to": None, "references": [], "body": "50% off."}]
    (folder / "emails.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    (folder / "answers.jsonl").write_text("\n".join(json.dumps(a) for a in [
        {"id": "e0", "important": False, "handling": "auto", "reason": "ad"},
        {"id": "e1", "important": True, "handling": "ask", "reason": "meeting"},
        {"id": "e2", "important": True, "handling": "auto", "reason": "confirmation"}]) + "\n")
    return folder / "emails.jsonl", folder / "answers.jsonl"


def test_a_jsonl_set_is_read_oldest_first_with_its_threads_and_headers(tmp_path):
    emails, _ = write_set(tmp_path)
    items = seed.load_set(emails)
    assert [k for k, _d, _t in items] == ["e0", "e1", "e2"]
    assert [t for _k, _d, t in items] == ["e0", "e1", "e1"]  # a reply joins the first email's thread
    reply = message_from_bytes(items[2][1])
    assert reply["Cc"] == "sam@acme.example" and reply["In-Reply-To"] == "<mine@mail.example>"
    assert reply["References"] == "<e1@acme.example> <mine@mail.example>"
    assert message_from_bytes(items[0][1])["Reply-To"] == "other@else.example"


def test_seed_imports_a_jsonl_set_into_one_gmail_thread_per_conversation(tmp_path):
    emails, _ = write_set(tmp_path)

    class Threads(Google):
        def request(self, uri, method="GET", body=None, **kw):
            if urlparse(uri).path.endswith("/messages/import"):
                self.calls.append((method, urlparse(uri).path, {}, json.loads(body)))
                n = len(self.calls)
                return self._ok({"id": f"g{n}", "threadId": f"T{n}"})
            return super().request(uri, method, body, **kw)

    google = Threads()
    seed.put(api("gmail", "v1", google), emails, "testauto@gmail.com", echo=None)
    imports = [b for _m, p, _q, b in google.calls if p.endswith("/import")]
    assert [b.get("threadId") for b in imports] == [None, None, "T4"]  # e2 goes into e1's Gmail thread


def test_shadow_with_answers_jsonl_matches_by_id_and_prints_both_hashes(settings, tmp_path, no_model):
    emails, answers = write_set(tmp_path)
    before = (shadow.sha256(emails), shadow.sha256(answers))
    report = shadow.run(settings, rules_only=True, inbox=emails, answers=answers, out=tmp_path / "r", echo=None)
    assert report["judged"] == 3 and report["should_counts"] == {"auto": 2, "ask": 1}
    text = Path(report["files"][0]).read_text()
    assert f"sha256 {before[0]}" in text and f"sha256 {before[1]}" in text
    assert "The answers say 1 should be asked" in text and "answers written blind, 3 emails" in text
    assert (shadow.sha256(emails), shadow.sha256(answers)) == before  # read, never written


def test_answers_without_a_message_id_need_the_emails_file(tmp_path):
    lone = tmp_path / "lone"
    lone.mkdir()
    (lone / "answers.jsonl").write_text(json.dumps({"id": "e1", "important": True, "handling": "ask"}) + "\n")
    with pytest.raises(ValueError, match="no Message-ID for e1"):
        shadow.load_answers(lone / "answers.jsonl")


def test_the_wilson_interval_says_how_sure_a_small_set_is():
    from steward.shadow import wilson

    assert wilson(60, 63) == (87, 98) and wilson(416, 444) == (91, 96)
    assert wilson(53, 53)[1] == 100 and wilson(0, 0) == (0, 0)
