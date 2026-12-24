import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from steward.config import Settings  # noqa: E402


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Mock-mode settings that write only inside the test's temporary folder. The example inbox's clock is
    8:20 AM, inside the default quiet hours (22-9), so they are off here; test_question_budget.py turns them on."""
    inbox = tmp_path / "inbox"
    shutil.copytree(ROOT / "examples" / "inbox", inbox)
    return Settings(
        mode="mock", llm="mock", owner_email="owner@example.com", allowlist=[], allow_owner_domain=True,
        trace_dir=tmp_path / "traces", state_dir=tmp_path / "state", stop_file=tmp_path / "state" / "STOP",
        mock_inbox_dir=inbox, mock_calendar_file=ROOT / "examples" / "calendar.json", keys_file=tmp_path / "keys.md",
        quiet_hours="",
    )


PAGE_KEY = "page-key-for-the-tests"


@pytest.fixture(autouse=True)
def a_known_page_key(monkeypatch):
    """The monitor serves its page only with the page key (web.py); the tests name one, as STEWARD_PAGE_KEY allows."""
    monkeypatch.setenv("STEWARD_PAGE_KEY", PAGE_KEY)


@pytest.fixture(autouse=True)
def isolate_model_environment(tmp_path, monkeypatch):
    before = dict(os.environ)
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "STEWARD_LLM", "STEWARD_MODEL"):
        monkeypatch.delenv(key, raising=False)
    yield
    os.environ.clear()  # reading an .env file sets variables for the whole process: the next test starts without them
    os.environ.update(before)
