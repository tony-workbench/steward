"""Draft mode (STEWARD_REPLIES=draft): Steward writes to no one.

Every reply is saved as a draft in its thread for the owner to send, a meeting goes on the owner's calendar
without its guest, and everything else (the guard, the undo window, the trace) is the same run.
"""

from __future__ import annotations

import json
import shutil
from email import message_from_bytes
from pathlib import Path

from steward.agent import run_once
from steward.backends import MockMailbox
from steward.config import Settings, load_settings
from steward.trace import read_trace

ROOT = Path(__file__).resolve().parents[1]
MEETING = ROOT / "examples" / "inbox" / "01-meeting-free.eml"


def run(tmp_path: Path, replies: str) -> tuple[Settings, dict]:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    shutil.copy(MEETING, inbox / MEETING.name)
    cal = tmp_path / "calendar.json"
    cal.write_text(json.dumps({"busy": []}))
    sender = message_from_bytes(MEETING.read_bytes())["From"].split("<")[-1].strip(">").lower()
    owner = message_from_bytes(MEETING.read_bytes())["To"].split("<")[-1].strip(">").lower()
    s = Settings(mode="mock", llm="mock", owner_email=owner, allowlist=[sender], allow_owner_domain=True,
                 undo_seconds=0, replies=replies, trace_dir=tmp_path / "traces", state_dir=tmp_path / "state",
                 stop_file=tmp_path / "state" / "STOP", mock_inbox_dir=inbox, mock_calendar_file=cal,
                 keys_file=tmp_path / "keys.md")
    return s, run_once(s, echo=None, with_digest=False)


def outsiders(folder: Path, owner: str) -> list[str]:
    found = []
    for f in sorted(folder.glob("*.eml")) if folder.exists() else []:
        to = str(message_from_bytes(f.read_bytes())["To"]).lower()
        if owner not in to:
            found.append(to)
    return found


def test_send_mode_replies_and_invites_as_before(tmp_path):
    s, _ = run(tmp_path, "send")
    assert outsiders(s.state_dir / "outbox", s.owner_email)
    assert not (s.state_dir / "drafts").exists()
    events = json.loads((s.state_dir / "mock_calendar_created.json").read_text())
    assert any(e["attendees"] for e in events)


def test_draft_mode_writes_to_no_one(tmp_path):
    s, summary = run(tmp_path, "draft")
    assert outsiders(s.state_dir / "outbox", s.owner_email) == []  # nothing left for anyone but the owner
    drafts = sorted((s.state_dir / "drafts").glob("*.eml"))
    assert len(drafts) == 1
    draft = message_from_bytes(drafts[0].read_bytes())
    assert draft["In-Reply-To"] and draft["X-Steward-Agent"]  # the same reply, in its thread, waiting
    events = json.loads((s.state_dir / "mock_calendar_created.json").read_text())
    assert events and all(e["attendees"] == [] for e in events)  # on the calendar, nobody invited
    assert any("not invited yet" in e["description"] for e in events)
    trace = read_trace(Path(summary["trace"]))
    assert trace[0]["config"]["replies"] == "draft"
    assert any("saved as a draft, not sent" in e.get("message", "") + e.get("summary", "") + json.dumps(e)
               for e in trace if e.get("type") == "tool_result")


def test_a_draft_already_saved_is_found_and_not_written_twice(tmp_path):
    box = MockMailbox(tmp_path / "inbox", tmp_path / "state", "owner@example.com")
    from tests.helpers import mail
    first = box.save_draft(mail(), "priya@example.com", "Re: Quick sync", "Tuesday works.", key="k1")
    assert first["draft"] and box.find_sent("k1")["draft"]
    assert box.find_sent("k2") is None


def test_any_word_but_send_means_draft(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for value, want in (("draft", "draft"), ("DRAFT", "draft"), ("send", "send"), ("", "send"), ("drafts", "draft"), ("off", "draft")):
        monkeypatch.setenv("STEWARD_REPLIES", value)
        assert load_settings().replies == want
