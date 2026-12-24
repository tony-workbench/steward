"""Learning from your answers: after three approvals in a row for the same person, or for
two or more people at the same organisation, Steward asks once "approve from now on?"; only a yes adds
a key. Four simulated weeks through the real pipeline: the emails it asks you about fall every week."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from steward import grants, learn
from steward.lab import learnsim
from steward.ledger import Ledger
import test_backend
from test_backend import call

backend = test_backend.backend  # the same fixture, found by name

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node") or shutil.which("/opt/node22/bin/node")


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path)


def test_three_approvals_in_a_row_make_one_offer_and_a_decline_resets(ledger):
    assert learn.note_answer(ledger, "ana@fabrikam.example", "BOOK") is None
    assert learn.note_answer(ledger, "ana@fabrikam.example", "IGNORE") is None  # not in a row any more
    assert learn.note_answer(ledger, "ana@fabrikam.example", "ONCE") is None
    assert learn.note_answer(ledger, "ana@fabrikam.example", "PROPOSE") is None
    offer = learn.note_answer(ledger, "ana@fabrikam.example", "BOOK")
    assert offer and offer["who"] == "ana@fabrikam.example" and offer["kind"] == "person" and offer["approvals"] == 3
    assert offer["status"] == "open"
    assert learn.note_answer(ledger, "ana@fabrikam.example", "BOOK") is None  # asked once, not again
    assert "3 times in a row" in learn.question_text(offer) and "Only your yes" in learn.question_text(offer)


def test_an_organisation_needs_two_people_and_public_mail_is_never_one(ledger):
    assert learn.note_answer(ledger, "ben@lakeside.example", "ONCE") is None
    assert learn.note_answer(ledger, "cara@lakeside.example", "ONCE") is None
    offer = learn.note_answer(ledger, "ben@lakeside.example", "ONCE")
    assert offer["who"] == "@lakeside.example" and offer["kind"] == "organisation"
    assert offer["people"] == ["ben@lakeside.example", "cara@lakeside.example"]
    for n in range(3):
        last = learn.note_answer(ledger, f"p{n}@gmail.com", "BOOK")
    assert last is None and "@gmail.com" not in ledger.data["learning"]["streaks"]


def test_no_offer_for_someone_already_keyed_or_after_always(ledger):
    for _ in range(3):
        assert learn.note_answer(ledger, "eli@quillmere.example", "BOOK", keyed="eli@quillmere.example") is None
    for word in ("BOOK", "BOOK", "ALWAYS", "BOOK"):
        assert learn.note_answer(ledger, "dana@quarry.example", word) is None


def test_only_a_yes_adds_the_key_and_a_no_is_remembered(settings):
    led = Ledger(settings.state_dir)
    yes = [learn.note_answer(led, "ana@fabrikam.example", "BOOK") for _ in range(3)][-1]
    no = [learn.note_answer(led, "eli@quillmere.example", "ONCE") for _ in range(3)][-1]
    led.save()
    assert learn.apply_answers(led, settings) == [] and not settings.keys_file.exists()  # nothing without an answer
    learn.write_answer(settings.state_dir, yes["id"], True, "test")
    learn.write_answer(settings.state_dir, no["id"], False, "test")
    with pytest.raises(FileExistsError):
        learn.write_answer(settings.state_dir, no["id"], True, "test")
    done = {o["who"]: o["status"] for o in learn.apply_answers(led, settings)}
    assert done == {"ana@fabrikam.example": "accepted", "eli@quillmere.example": "declined"}
    keys = {k.who for k in grants.load(settings.keys_file)[0]}
    assert keys == {"ana@fabrikam.example"}
    for _ in range(3):
        assert learn.note_answer(led, "eli@quillmere.example", "ONCE") is None  # a no is not asked again


def test_the_offer_api(backend):
    settings, port, token, _, _ = backend
    led = Ledger(settings.state_dir)
    offer = [learn.note_answer(led, "ana@fabrikam.example", "BOOK") for _ in range(3)][-1]
    led.save()
    status, body = call(port, "GET", "/api/v1/offers?status=open", token)
    assert status == 200 and body["offers"][0]["id"] == offer["id"] and not body["offers"][0]["waiting"]
    assert call(port, "POST", f"/api/v1/offers/{offer['id']}/answer", token, {"answer": "maybe"})[0] == 400
    assert call(port, "POST", "/api/v1/offers/L-000000/answer", token, {"answer": "yes"})[0] == 404
    assert call(port, "POST", f"/api/v1/offers/{offer['id']}/answer", token, {"answer": "yes"})[0] == 202
    assert call(port, "POST", f"/api/v1/offers/{offer['id']}/answer", token, {"answer": "no"})[0] == 409
    assert call(port, "GET", "/api/v1/offers", token)[1]["offers"][0]["waiting"] is True


@pytest.mark.skipif(NODE is None, reason="needs Node to run the page's script")
def test_the_offer_is_on_the_approval_page(backend):
    settings, port, _, _, _ = backend
    led = Ledger(settings.state_dir)
    [learn.note_answer(led, "ana@fabrikam.example", "BOOK") for _ in range(3)]
    led.save()
    out = subprocess.run([NODE, str(ROOT / "tests/ui/inbox_flow.mjs"), str(ROOT / "src/steward/ui/inbox.js"),
                          f"http://127.0.0.1:{port}", "offer"], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert learn.answer_file(settings.state_dir, learn.offers(led)[0]["id"]).exists()


def test_four_weeks_the_owner_is_asked_less_every_week(tmp_path):
    result = learnsim.run(tmp_path / "sim-learning")
    asked = [w["asked"] for w in result["weeks"]]
    assert learnsim.falling(result), asked
    assert asked[0] == result["weeks"][0]["emails"]  # week one: everyone is new, so everyone is asked
    assert result["weeks"][-1]["asked_about"] == ["hello@visitor4.example"]  # only the week's stranger is left
    assert all(o["approvals"] == 3 and o["status"] == "accepted" for o in result["offers"])
    assert {o["who"] for o in result["offers"]} == {"@lakeside.example", "ana@fabrikam.example", "eli@quillmere.example",
                                                    "dana@quarry.example"}
    assert not any("visitor" in o["who"] for o in result["offers"])  # declined strangers are never offered
    report = (tmp_path / "sim-learning" / "learning.md").read_text()
    assert "Every week fewer than the one before: yes." in report
