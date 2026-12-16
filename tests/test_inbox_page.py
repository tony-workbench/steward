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
    page = urllib.request.urlopen(f"http://127.0.0.1:{port}/inbox").read().decode()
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
    """WCAG AA for the badge on the tabs and the two coloured buttons on the monitor, in both colour schemes."""
    import re

    def lum(hexcolor: str) -> float:
        h = hexcolor.lstrip("#")
        h = "".join(c * 2 for c in h) if len(h) == 3 else h
        rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        rgb = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]

    def ratio(a: str, b: str) -> float:
        x, y = sorted((lum(a), lum(b)), reverse=True)
        return (x + 0.05) / (y + 0.05)

    def schemes(css: str) -> list[dict[str, str]]:
        light = dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{3,6})", css.split("@media (prefers-color-scheme: dark)")[0]))
        dark_block = css.split("@media (prefers-color-scheme: dark)")[1].split("\n}")[0]
        return [light, {**light, **dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{3,6})", dark_block))}]

    for scheme in schemes((ROOT / "src/steward/ui/inbox.css").read_text()):
        assert ratio(scheme["on-accent"], scheme["accent"]) >= 4.5, scheme
        assert ratio(scheme["on-action"], scheme["action"]) >= 4.5, scheme  # the orange main button
    for scheme in schemes((ROOT / "src/steward/ui/app.css").read_text()):
        for background in ("red", "action"):
            assert ratio(scheme["on-color"], scheme[background]) >= 4.5, (background, scheme)
