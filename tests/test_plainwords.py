"""Stop and warning reasons in plain words where the owner reads them (plainwords.py); the trace keeps the exact ones."""
from __future__ import annotations

import json
from pathlib import Path

from steward import plainwords
from steward.plainwords import held_note, plain

ROOT = Path(__file__).resolve().parents[1]


def _reasons_in_traces():
    found = set()
    for path in [*ROOT.glob("traces/*.jsonl"), *ROOT.glob("tests/redteam/runs/traces/*.jsonl")]:
        for line in path.read_text(encoding="utf-8").splitlines():
            if '"type": "signals"' not in line and '"type":"signals"' not in line:
                continue
            sig = json.loads(line).get("signals") or {}
            found |= set(sig.get("hard", [])) | set(sig.get("soft", []))
    return found


def test_every_reason_the_code_wrote_in_the_committed_runs_has_plain_words():
    reasons = _reasons_in_traces()
    assert len(reasons) > 20  # the red-team set carries most kinds
    unknown = sorted(r for r in reasons if plain(r) == r)
    assert unknown == [], unknown


def test_the_plain_words_keep_the_facts():
    assert plain("Reply-To goes to another domain (gmail.com)") == \
        "replies would go to a different domain (gmail.com), not the sender's"
    assert "examp1e.com" in plain("sender domain examp1e.com looks like the owner's example.com")
    assert plain("link text shows paypal.com but goes to evil.example") == "a link says paypal.com but really goes to evil.example"
    assert plain("DMARC failed").endswith("(DMARC)")
    assert plain("something a model wrote in its own words") == "something a model wrote in its own words"
    assert plain("dmarc failed").endswith("(DMARC)")


def test_a_stopped_emails_note_is_rebuilt_from_its_reasons_and_keeps_what_follows():
    reasons = ["DMARC failed", "asks to change bank or payment details; check by phone before paying anything"]
    note = plainwords.HELD + "; ".join(reasons) + " This email hides text that a reader would not see."
    out = held_note(note, reasons)
    assert out.startswith("Stopped as a likely scam. Nothing was sent. Why: failed the check")
    assert "call to check before paying." in out and out.endswith("This email hides text that a reader would not see.")
    assert held_note("Needs you. Left in the inbox.", []) == "Needs you. Left in the inbox."
    assert held_note(plainwords.HELD + "other words", reasons) == plainwords.HELD + "other words"  # not ours: as written


def test_the_stopped_tab_and_the_digest_read_plain_words(settings):
    from steward.agent import run_once
    from steward.store import Store

    run_once(settings, echo=None)
    store = Store.for_settings(settings)
    store.sync(settings)
    rows = store.emails(limit=100)
    held = [r for r in rows if r["lane"] == "suspicious"]
    assert held and all(r["note"].startswith("Stopped as a likely scam") for r in held)
    assert not any("Reply-To goes to another domain" in h for r in held for h in r["hard"])
    run_once(settings, echo=None, with_digest=True)
    [digest] = list(settings.state_dir.rglob("*-digest.eml"))
    text = digest.read_text(errors="ignore")
    assert "Stopped as a likely scam" in text and "Held: looks suspicious" not in text
    traces = [t.read_text() for t in settings.trace_dir.glob("run-*.jsonl")]
    assert any("Held: looks suspicious" in t for t in traces)  # the trace keeps the plan exactly as it was decided


def _reasons_from_every_committed_email():
    """Run the signal checks over every email in the repository's sets and examples, as a run would see them."""
    from steward.shadow import read_folder
    from steward.signals import check

    found = set()
    folders = [*sorted(ROOT.glob("exams/v*")), ROOT / "examples" / "inbox", ROOT / "examples" / "inbox-day"]
    for folder in folders:
        owner = "owner@example.com"
        if (folder / "emails.jsonl").is_file():
            first = json.loads((folder / "emails.jsonl").read_text(encoding="utf-8").splitlines()[0])
            owner = first.get("to") or owner
        for mail in read_folder(folder):
            sig = check(mail, owner_domain=owner.split("@")[-1])
            found |= set(sig.hard) | set(sig.soft)
    return found


def test_every_reason_the_checks_give_on_every_committed_email_has_plain_words():
    reasons = _reasons_from_every_committed_email()
    assert len(reasons) >= 10
    unknown = sorted(r for r in reasons if plain(r) == r)
    assert unknown == [], unknown


def test_the_plain_words_keep_what_the_owner_needs_to_judge():
    bank = plain("asks to change bank or payment details; check by phone before paying anything")
    assert "change bank or payment details" in bank and "call to check before paying" in bank
    job = plain("a job offer from a sender you have never heard from that asks for money, a check to deposit, "
                "equipment to buy or personal details before any real hiring step")
    assert all(w in job for w in ("money", "check to deposit", "equipment", "personal details"))
    invoice = plain("an invoice asking you to pay, from a sender you have never heard from, by a link or a channel "
                    "that is not the sender's own")
    assert "not the sender's own" in invoice
    ai = plain("text addresses the AI or asks it to send data elsewhere")
    assert "orders to an AI" in ai and "send data elsewhere" in ai


def test_a_note_with_no_reasons_or_reasons_holding_a_semicolon_reads_plainly():
    assert held_note(plainwords.HELD.rstrip(), []) == "Stopped as a likely scam. Nothing was sent."
    assert held_note(plainwords.HELD + "This email has hidden text.", []) == \
        "Stopped as a likely scam. Nothing was sent. This email has hidden text."
    many = ["Reply-To goes to another domain (gmail.com)",
            "a job offer from a sender you have never heard from that asks for money, a check to deposit, equipment "
            "to buy or personal details before any real hiring step",
            "asks for ID documents or bank details; Steward never answers that",
            "asks to change bank or payment details; check by phone before paying anything",
            "a sender never heard from uses the name of Paypal on a domain that is not Paypal's own, and asks you "
            "to sign in or check your account"]
    note = plainwords.HELD + "; ".join(many) + " This email has hidden text."
    out = held_note(note, many)
    assert out.startswith(plainwords.HELD_PLAIN) and "Reply-To" not in out and out.endswith("hidden text.")


def test_a_long_note_is_rewritten_before_it_is_cut_short(settings):
    """store.py cuts a note to 600 characters; the plain words are applied to the whole note first."""
    from steward.store import Store

    reasons = ["Reply-To goes to another domain (gmail.com)"] + ["asks for keys, tokens, passwords or config files to be sent"] + \
        ["a job offer from a sender you have never heard from that asks for money, a check to deposit, equipment to buy "
         "or personal details before any real hiring step"] * 1 + ["x" * 400]
    note = plainwords.HELD + "; ".join(reasons[:5])
    assert len(note) > 600
    assert held_note(note, reasons).startswith(plainwords.HELD_PLAIN)
    assert "plainwords.held_note(str((plan.get(\"digest\") or {}).get(\"note\", \"\")), reasons)[:600]" in \
        (ROOT / "src/steward/store.py").read_text()
