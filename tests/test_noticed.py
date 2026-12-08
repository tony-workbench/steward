"""What Steward noticed: once, at the first run, up to three starting keys from who the owner wrote to in
the last 30 days (the Sent mail), each with its count; never for the owner, a covered or suspicious
sender, or anyone offered before; a yes adds the same Book key "Always for this person" adds, a no is
remembered. All in mock mode: the mock mailbox's owner_sent folder is the Sent mail."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from steward import __main__ as cli
from steward import grants, learn, noticed
from steward.agent import run_once
from steward.backends import MockMailbox
from steward.ledger import Ledger
from steward.mockmail import make_eml
import test_backend
from test_backend import call

backend = test_backend.backend  # the same fixture, found by name

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node") or shutil.which("/opt/node22/bin/node")
NOW = datetime(2026, 11, 30, 16, 20, tzinfo=timezone.utc)  # 8:20 AM in the example inbox's time zone
OWNER = "owner@example.com"


def sent(folder: Path, to: str, days_ago: float, n: int, cc: str = "", extra: str = "") -> None:
    """`n` emails from the owner to `to`, one a day, the oldest `days_ago` days before NOW."""
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        when = NOW - timedelta(days=days_ago - i)
        key = f"{len(list(folder.glob('*.eml'))):03d}"
        (folder / f"{key}.eml").write_text(make_eml(OWNER, f"Re: note {key}", "Thanks.", f"<s{key}@example.com>",
                                                    when=when, to=to, cc=cc, extra_headers=extra))


@pytest.fixture
def outbox(settings):
    """A month of the owner's Sent mail: who is worth a starting key, and who never is."""
    folder = settings.state_dir / "owner_sent"
    sent(folder, "Ben <ben@partner.example>", 25, 4)
    sent(folder, "cara@partner.example", 24, 3, cc="dev@partner.example")  # an organisation: 3 people, 10 emails
    sent(folder, "Ana Ruiz <ana@fabrikam.example>", 20, 6, cc=OWNER)  # the owner on Cc never counts
    sent(folder, "gus@lakeside.example", 18, 4)
    sent(folder, "eli@quillmere.example", 15, 3)  # over the bar, but the fourth: never more than three
    sent(folder, "quickstaff.hr@gmail.com", 22, 5)  # personal mail that calls itself HR
    sent(folder, "Payroll Team <someone@gmail.com>", 21, 5)  # and by its name
    sent(folder, "kim@fabrikarn.example", 19, 5)  # imitates fabrikam.example, which the owner writes to
    sent(folder, "new@fresh.example", 4, 5)  # first written to four days ago
    sent(folder, "noreply@shop.example", 20, 5)  # automated
    sent(folder, "old@past.example", 60, 5)  # more than 30 days ago: none of it counts
    sent(folder, "max@steward.example", 10, 5, extra="X-Steward-Agent: automated reply\r\n")  # Steward's own sends
    return settings


def look(settings, force: bool = False):
    led = Ledger(settings.state_dir)
    return led, noticed.look(settings, led, MockMailbox(settings.mock_inbox_dir, settings.state_dir, OWNER), NOW, force)


def test_at_most_three_starting_keys_from_the_sent_mail_with_their_counts(outbox):
    led, result = look(outbox)
    offers = {o["who"]: o for o in result["offers"]}
    assert list(offers) == ["@partner.example", "ana@fabrikam.example", "gus@lakeside.example"]
    org, ana = offers["@partner.example"], offers["ana@fabrikam.example"]
    assert org["kind"] == "organisation" and org["sent"] == 10 and org["people"] == [
        "ben@partner.example", "cara@partner.example", "dev@partner.example"]
    assert ana["kind"] == "person" and ana["sent"] == 6 and ana["origin"] == "noticed" and ana["status"] == "open"
    assert learn.question_text(ana).startswith("You wrote to ana@fabrikam.example 6 times in 30 days. "
                                               "Book their meetings without asking?")
    assert "3 people at partner.example 10 times" in learn.question_text(org)
    assert all(o["origin"] == "noticed" for o in learn.offers(led))
    assert not outbox.keys_file.exists()  # nothing is applied without a yes
    whys = {s["who"]: s["why"] for s in result["skipped"]}
    assert "calls itself hr" in whys["quickstaff.hr@gmail.com"].lower() and "payroll" in whys["someone@gmail.com"].lower()
    assert "imitates fabrikam.example" in whys["kim@fabrikarn.example"]
    assert whys["new@fresh.example"].startswith("new:")
    every = {*offers, *whys}
    for never in (OWNER, "noreply@shop.example", "old@past.example", "max@steward.example", "eli@quillmere.example"):
        assert never not in every
    assert not any(w.endswith("@partner.example") and not w.startswith("@") for w in every)  # their org is offered
    assert result["emails"] == 45  # 55 Sent emails: 5 too old, 5 of Steward's own


def test_once_and_a_no_is_never_offered_again(outbox):
    led, first = look(outbox)
    assert look(outbox)[1] is None  # once: the first run looked, later runs do not
    ana = next(o for o in first["offers"] if o["who"] == "ana@fabrikam.example")
    gus = next(o for o in first["offers"] if o["who"] == "gus@lakeside.example")
    learn.write_answer(outbox.state_dir, ana["id"], False, "test")  # No, keep asking
    learn.write_answer(outbox.state_dir, gus["id"], True, "test")
    done = {o["who"]: o["status"] for o in learn.apply_answers(Ledger(outbox.state_dir), outbox)}
    assert done == {"ana@fabrikam.example": "declined", "gus@lakeside.example": "accepted"}
    grants.refresh(outbox)
    led, again = look(outbox, force=True)  # asked to look again
    assert [o["who"] for o in again["offers"]] == ["eli@quillmere.example"]  # ana is never back; eli fits now
    assert "ana@fabrikam.example" not in {s["who"] for s in again["skipped"]}
    assert len([o for o in learn.offers(led, "open") if o["origin"] == "noticed"]) <= noticed.MOST
    for _ in range(3):  # and the learning offer after three approvals stays quiet for her too
        assert learn.note_answer(led, "ana@fabrikam.example", "BOOK") is None


def test_a_yes_adds_the_same_book_key_always_adds_and_it_can_be_revoked(outbox):
    led, result = look(outbox)
    org = next(o for o in result["offers"] if o["kind"] == "organisation")
    learn.write_answer(outbox.state_dir, org["id"], True, "test")
    learn.apply_answers(Ledger(outbox.state_dir), outbox)
    keys, _ = grants.load(outbox.keys_file)
    assert [(k.who, k.kind, k.until, k.on) for k in keys] == [("@partner.example", "book", None, True)]
    grants.refresh(outbox)
    assert grants.standing_key("ben@partner.example", outbox) == "@partner.example"
    assert grants.turn_off(outbox.keys_file, "@partner.example")


def test_keys_never_list_and_owner_domain_are_not_offered(outbox):
    grants.add(outbox.keys_file, "ana@fabrikam.example", "book")
    grants.add(outbox.keys_file, "@partner.example", "never")
    sent(outbox.state_dir / "owner_sent", "colleague@example.com", 20, 5)  # the owner's own domain is keyed already
    grants.refresh(outbox)
    _, result = look(outbox)
    whys = {s["who"]: s["why"] for s in result["skipped"]}
    assert whys["ana@fabrikam.example"] == "already has a key" and whys["@partner.example"] == "on your Never list"
    assert whys["colleague@example.com"] == "already has a key"
    assert "ana@fabrikam.example" not in {o["who"] for o in result["offers"]}


def test_a_domain_steward_held_is_never_offered(outbox):
    led = Ledger(outbox.state_dir)
    led.data["correspondents"] = {"domains": {"lakeside.example": {"emails": 0, "held": True, "threads": []}}}
    led.save()
    _, result = look(outbox)
    assert "gus@lakeside.example" not in {o["who"] for o in result["offers"]}
    assert {s["who"]: s["why"] for s in result["skipped"]}["gus@lakeside.example"].startswith("Steward held mail")


def test_the_first_run_looks_once_and_records_it_in_the_trace(outbox):
    outbox.mock_now = "2026-11-30T08:20:00-08:00"
    run_once(outbox, echo=None, wait_outbox=False)
    led = Ledger(outbox.state_dir)
    assert len(learn.offers(led, "open")) == 3 and led.data["learning"]["noticed"]["looks"] == 1
    events = [json.loads(line) for p in sorted(outbox.trace_dir.glob("*.jsonl")) for line in p.read_text().splitlines()]
    seen = [e for e in events if e.get("rule") == "noticed_offer"]
    assert len(seen) == 1 and len(seen[0]["noticed"]["offers"]) == 3 and "nothing changes until you say yes" in seen[0]["summary"]
    assert not outbox.keys_file.exists()
    run_once(outbox, echo=None, wait_outbox=False)  # the second run does not look again
    events = [json.loads(line) for p in sorted(outbox.trace_dir.glob("*.jsonl")) for line in p.read_text().splitlines()]
    assert len([e for e in events if e.get("rule") == "noticed_offer"]) == 1
    assert Ledger(outbox.state_dir).data["learning"]["noticed"]["looks"] == 1


def test_a_sent_mail_read_that_fails_is_traced_and_tried_again_at_the_next_run(outbox, monkeypatch):
    outbox.mock_now = "2026-11-30T08:20:00-08:00"
    real = MockMailbox.sent_mail
    tries, down = [], [True]  # unreachable for the whole first run (the read is retried inside it), then back

    def flaky(self, days, limit):
        tries.append(days)
        if down[0]:
            raise ConnectionError("Gmail unreachable")
        return real(self, days, limit)

    monkeypatch.setattr(MockMailbox, "sent_mail", flaky)
    first = run_once(outbox, echo=None, wait_outbox=False)
    assert first["status"] == "ok" and first["emails"] > 0  # the run carries on and ends normally
    events = [json.loads(line) for line in Path(first["trace"]).read_text().splitlines()]
    errors = [e for e in events if e["type"] == "error" and e.get("rule") == "noticed_offer"]
    assert len(errors) == 1 and "ConnectionError" in errors[0]["summary"] and "next run" in errors[0]["summary"]
    assert "noticed" not in Ledger(outbox.state_dir).data.get("learning", {})
    assert events[-1]["type"] == "run_end" and events[-1]["result"]["status"] == "ok"
    first_tries, down[0] = len(tries), False
    second = run_once(outbox, echo=None, wait_outbox=False)  # the next run looks again, and this time it reads
    assert first_tries >= 1 and len(tries) == first_tries + 1
    led = Ledger(outbox.state_dir)
    assert led.data["learning"]["noticed"]["looks"] == 1 and len(learn.offers(led, "open")) == 3
    events = [json.loads(line) for line in Path(second["trace"]).read_text().splitlines()]
    assert [e["type"] for e in events if e.get("rule") == "noticed_offer"] == ["decision"]


def test_a_dry_run_does_not_look(outbox):
    outbox.mock_now = "2026-11-30T08:20:00-08:00"
    outbox.dry_run = True
    run_once(outbox, echo=None, wait_outbox=False)
    assert "noticed" not in Ledger(outbox.state_dir).data["learning"]


def test_the_notice_command_looks_again(outbox, capsys):
    outbox.mock_now = "2026-11-30T08:20:00-08:00"
    other = outbox.state_dir.parent / "sent-fixture"
    sent(other, "ivy@harbor.example", 12, 4)
    assert cli._notice(outbox, argparse.Namespace(mock=True, sent=other)) == 0
    out = capsys.readouterr().out
    assert "ivy@harbor.example 4 times in 30 days" in out and "python -m steward offer" in out
    assert not noticed.request_file(outbox.state_dir).exists()
    assert [o["who"] for o in learn.offers(Ledger(outbox.state_dir))] == ["ivy@harbor.example"]


def test_the_api_lists_answers_and_asks_again_with_the_token_and_the_audit(backend, outbox):
    settings, port, token, store, _ = backend
    _, result = look(settings)
    ana = next(o for o in result["offers"] if o["who"] == "ana@fabrikam.example")
    status, body = call(port, "GET", "/api/v1/offers?status=open", token)
    row = next(o for o in body["offers"] if o["id"] == ana["id"])
    assert status == 200 and row["origin"] == "noticed" and row["sent"] == 6 and row["question"].startswith("You wrote to")
    assert call(port, "POST", f"/api/v1/offers/{ana['id']}/answer", None, {"answer": "yes"})[0] == 401
    assert call(port, "POST", "/api/v1/noticed", None)[0] == 401
    assert call(port, "POST", f"/api/v1/offers/{ana['id']}/answer", token, {"answer": "yes"})[0] == 202
    assert not settings.keys_file.exists()  # the next run applies it
    assert call(port, "POST", "/api/v1/noticed", token)[0] == 202 and noticed.request_file(settings.state_dir).exists()
    audit = call(port, "GET", "/api/v1/audit", token)[1]
    paths = [r["path"] for r in audit.get("audit", audit.get("changes", []))]
    assert f"/api/v1/offers/{ana['id']}/answer" in paths and "/api/v1/noticed" in paths
    learn.apply_answers(Ledger(settings.state_dir), settings)
    grants_ = call(port, "GET", "/api/v1/grants", token)[1]["grants"]
    key = next(g for g in grants_ if g["who"] == "ana@fabrikam.example")
    assert key["scope"] == grants.SCOPES["ALWAYS"] and key["revoke"]["path"] == "/api/v1/keys/off"


@pytest.mark.skipif(NODE is None, reason="needs Node to run the page's script")
def test_the_noticed_keys_are_on_the_approval_page(backend, outbox):
    settings, port, _, _, _ = backend
    look(settings)
    out = subprocess.run([NODE, str(ROOT / "tests/ui/inbox_flow.mjs"), str(ROOT / "src/steward/ui/inbox.js"),
                          f"http://127.0.0.1:{port}", "noticed"], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    ana = next(o for o in learn.offers(Ledger(settings.state_dir)) if o["who"] == "ana@fabrikam.example")
    assert json.loads(learn.answer_file(settings.state_dir, ana["id"]).read_text())["answer"] == "no"


def test_the_demo_copies_of_the_page_match():
    for name in ("inbox.js", "inbox.css"):
        assert (ROOT / "docs/demo" / name).read_bytes() == (ROOT / "src/steward/ui" / name).read_bytes()
