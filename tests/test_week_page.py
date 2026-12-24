"""The "Your week" screen as the demo uses it, end to end: the page's own app.js (run under Node with
the small DOM in tests/ui/dom.mjs) against a live sandbox server with its worker, as `steward demo`
serves it. tests/ui/week_flow.mjs plays the week, drags meetings, presses Undo, rings the bell and
answers BOOK, and presses STOP with a letter waiting to send, and checks what the page sends and draws.

What it cannot see is layout and paint (that is checked by eye in a browser); it skips without Node."""

from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from steward.lab import simulate
from steward.service import Worker
from steward.store import Store
from steward.web import serve

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def run_page(script: str, tmp_path, undo_seconds: int) -> subprocess.CompletedProcess:
    """One tests/ui script on the page of a live sandbox server with its worker, as `steward demo` serves it."""
    base = tmp_path / "sim-week"
    simulate.run_week(base)
    s = simulate.demo_settings(base, undo_seconds=undo_seconds)
    store = Store.for_settings(s)
    worker = Worker(s, store)
    thread = threading.Thread(target=worker.loop, kwargs={"tick": 0.05}, daemon=True)
    thread.start()
    server, url = serve(s, port=0, background=True, store=store, worker=worker)
    try:
        return subprocess.run([NODE, str(ROOT / "tests/ui" / script), str(ROOT / "src/steward/ui/app.js"),
                               url.rstrip("/")], capture_output=True, text=True, timeout=240)
    finally:
        worker.shutdown = True
        worker.poke()
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@pytest.mark.skipif(NODE is None, reason="needs Node to run the page's script")
def test_the_demo_works_on_the_page_itself(tmp_path, monkeypatch):
    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    out = run_page("week_flow.mjs", tmp_path, undo_seconds=2)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "all passed" in out.stdout


@pytest.mark.skipif(NODE is None, reason="needs Node to run the page's script")
def test_the_week_stays_right_when_things_happen_at_once(tmp_path, monkeypatch):
    """tests/ui/week_races.mjs: a scrub or Now during Play, a poll answering during a drag, a cancelled drag,
    Undo across redraws, reduced motion, and Now on a today two weeks after the story began."""
    monkeypatch.delenv("STEWARD_API_TOKEN", raising=False)
    out = run_page("week_races.mjs", tmp_path, undo_seconds=8)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "all passed" in out.stdout
