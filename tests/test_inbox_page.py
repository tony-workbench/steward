"""The approval inbox for a phone: the page's own inbox.js, run under Node with the
small DOM in tests/ui/dom.mjs, against a live server. tests/ui/inbox_flow.mjs presses every kind of
button (answer, release, revoke, revoke all, tabs) and checks what reaches the API and what the
page shows (in English, the page's only language), and that empty panels say why. Skips without Node."""

from __future__ import annotations

import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from steward import grants
from steward.agent import run_once
from steward.ledger import Ledger
import test_backend
from test_grants import OUTSIDER

backend = test_backend.backend  # the same fixture, found by name

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node") or (shutil.which("/opt/node22/bin/node"))


def flow(url: str, mode: str) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, str(ROOT / "tests/ui/inbox_flow.mjs"), str(ROOT / "src/steward/ui/inbox.js"), url, mode],
                          capture_output=True, text=True, timeout=120)


@pytest.mark.skipif(NODE is None, reason="needs Node to run the page's script")
def test_every_button_on_the_approval_inbox_calls_the_api(backend):
    settings, port, _, _, _ = backend
    (settings.mock_inbox_dir / "zz-outsider.eml").write_text(OUTSIDER.format(mid="o1"))
    settings.undo_seconds = 0
    run_once(settings, echo=None)
    assert any(q["status"] == "open" for q in Ledger(settings.state_dir).questions.values())
    grants.add(settings.keys_file, "ana@example.net", "book", date(2099, 12, 31))
    out = flow(f"http://127.0.0.1:{port}", "full")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "OK full" in out.stdout
    answers = list((settings.state_dir / "answers").glob("Q-*.json"))
    assert answers == []  # Revoke all dropped the approvals not yet acted on ...
    assert not grants.load(settings.keys_file)[0][0].on  # ... and turned the key off


@pytest.mark.skipif(NODE is None, reason="needs Node to run the page's script")
def test_empty_panels_say_why(backend):
    _, port, _, _, _ = backend
    out = flow(f"http://127.0.0.1:{port}", "empty")
    assert out.returncode == 0, out.stdout + out.stderr


def test_the_page_is_served_with_its_token_and_files(backend):
    import urllib.request

    _, port, _, _, _ = backend
    page = urllib.request.urlopen(f"http://127.0.0.1:{port}/inbox?k=page-key-for-the-tests").read().decode()
    assert '<meta name="steward-token" content="' in page and "__TOKEN__" not in page
    for f in ("/ui/inbox.js", "/ui/inbox.css"):
        assert urllib.request.urlopen(f"http://127.0.0.1:{port}{f}").status == 200


@pytest.mark.skipif(NODE is None, reason="needs Node to run the page's script")
def test_the_inbox_says_when_it_is_loading_and_when_loading_failed():
    out = subprocess.run([NODE, str(ROOT / "tests/ui/inbox_states.mjs"), str(ROOT / "src/steward/ui/inbox.html"),
                          str(ROOT / "src/steward/ui/inbox.js")], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "OK states" in out.stdout


def test_both_pages_have_one_main_heading_and_announce_their_messages():
    for name in ("index.html", "inbox.html"):
        page = (ROOT / "src/steward/ui" / name).read_text()
        assert page.count("<h1") == 1, name
    assert 'id="toast" role="status" aria-live="polite"' in (ROOT / "src/steward/ui/inbox.html").read_text()
    assert 'id="week-toast" role="status" aria-live="polite"' in (ROOT / "src/steward/ui/index.html").read_text()


def test_text_on_a_coloured_background_keeps_4_5_to_1_in_light_and_dark():
    """WCAG AA for every text and background pair of the one palette (ui/tokens.css), in both colour schemes; and
    the pages' own stylesheets take every colour and font size from it."""
    import re

    def rgb(hexcolor: str) -> list[int]:
        return [int(hexcolor[i:i + 2], 16) for i in (1, 3, 5)]

    def lum(colour: list[int]) -> float:
        c = [v / 255 for v in colour]
        c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    def ratio(a: list[int], b: list[int]) -> float:
        x, y = sorted((lum(a), lum(b)), reverse=True)
        return (x + 0.05) / (y + 0.05)

    css = (ROOT / "src/steward/ui/tokens.css").read_text()
    light_part, dark_part = css.split("@media (prefers-color-scheme: dark)")
    light = dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{6})", light_part))
    dark = dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{6})", dark_part.split("\n}")[0]))
    assert light and set(light) == set(dark)  # the dark scheme answers every colour of the light one

    meanings = ("good", "warn", "stop", "neutral", "info")
    grounds = ("bg", "surface", "inset")
    pairs = [(ink, ground) for ink in ("text", "muted") for ground in grounds + tuple(m + "-tint" for m in meanings)]
    pairs += [("action", ground) for ground in grounds + tuple(m + "-tint" for m in meanings)] + [("on-action", "action"), ("bg", "text"), ("surface", "text")]
    for m in meanings:  # its readable shade on the page, a card, an inset and its own tint; and text on its fill
        pairs += [(m + "-text", ground) for ground in grounds + (m + "-tint",)] + [("on-" + m, m)]
    for name, scheme in (("light", light), ("dark", dark)):
        for ink, ground in pairs:
            assert ratio(rgb(scheme[ink]), rgb(scheme[ground])) >= 4.5, (name, ink, ground)
        # a meeting being moved on the week picture: the action colour on its own 10% wash
        wash = [round(a * .10 + s * .90) for a, s in zip(rgb(scheme["action"]), rgb(scheme["surface"]))]
        assert ratio(rgb(scheme["action"]), wash) >= 4.5, name

    # One palette, one type scale: outside tokens.css a stylesheet names no colour (but Gmail's own three) and
    # no font size but a step of the scale (the week picture's sizes are its drawing's units, in .wk rules).
    gmail = {"#4285F4", "#34A853", "#EA4335"}
    assert re.findall(r"--fs-\d: \d+px", css) == [f"--fs-{i}: {px}px" for i, px in enumerate((12, 14, 16, 20, 28, 36), 1)]
    step = r"var\(--fs-\d\)"
    for sheet in ("src/steward/ui/app.css", "src/steward/ui/inbox.css", "docs/demo/demo.css", "docs/demo/week-demo.css"):
        text = (ROOT / sheet).read_text()
        assert set(re.findall(r"(?<=[\s:(,])#[0-9A-Fa-f]{3,8}\b(?=[\s;,)])", text)) <= gmail, sheet
        assert "prefers-color-scheme" not in text and "rgb(" not in text, sheet
        other = [line for line in text.splitlines()
                 if re.search(rf"font-size: (?!{step}|clamp\({step}, [\d.]+vw, {step}\)|inherit)", line)
                 or re.search(rf"font: (?!inherit|{step}/)", line)]
        assert all(line.lstrip().startswith(".wk") for line in other), (sheet, other)
    for page, sheets in (("src/steward/ui/index.html", ["/ui/tokens.css", "/ui/app.css"]),
                         ("src/steward/ui/inbox.html", ["/ui/tokens.css", "/ui/inbox.css"]),
                         ("docs/demo/index.html", ["tokens.css", "inbox.css", "demo.css"])):
        assert re.findall(r'<link rel="stylesheet" href="([^"]+)">', (ROOT / page).read_text()) == sheets, page
