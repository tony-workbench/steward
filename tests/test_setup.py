"""`python -m steward setup`: the questions, .env, the Google client file, sign-in and the start."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from steward import setup
from steward.config import load_settings

CLIENT = {"installed": {"client_id": "123.apps.googleusercontent.com", "client_secret": "not-a-real-secret",
                        "redirect_uris": ["http://localhost"]}}


class Script(setup.Io):
    """Answers the wizard's questions in order and records what it said and opened."""

    def __init__(self, answers, secret=""):
        self.answers, self.secret_answer, self.said, self.opened, self.asked = list(answers), secret, [], [], []
        super().__init__(ask=self._ask, secret=lambda _p: self.secret_answer, say=self.said.append,
                         open_url=self.opened.append)

    def _ask(self, prompt):
        self.asked.append(prompt)
        if not self.answers:
            raise AssertionError(f"no answer left for: {prompt}")
        return self.answers.pop(0)


def client_file(tmp_path, data=CLIENT, name="client_secret_download.json"):
    path = tmp_path / "Downloads" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data))
    return path


@pytest.fixture
def root(tmp_path, monkeypatch):
    project = tmp_path / "steward"
    project.mkdir()
    (project / ".env.example").write_text("# example\nSTEWARD_MODE=mock\nOWNER_EMAIL=you@example.com\n"
                                          "REPLY_ALLOWLIST=\nSTEWARD_TIMEZONE=America/Los_Angeles\nPOLL_SECONDS=60\n")
    for key in ("STEWARD_MODE", "OWNER_EMAIL", "REPLY_ALLOWLIST", "STEWARD_TIMEZONE", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return project


def wizard(root, io, signed=None, started=None, code=0):
    signed = [] if signed is None else signed
    started = [] if started is None else started
    return setup.run(Path(".env"), io=io, root=root, sign_in=signed.append,
                     start=lambda argv: started.append(argv) or code), signed, started


def test_three_answers_and_the_file_take_you_from_nothing_to_a_running_steward(root, tmp_path, monkeypatch):
    download = client_file(tmp_path)
    io = Script(["Tony@Example.org", "ana@example.com, example.net", "Europe/Berlin",
                 *[""] * len(setup.GOOGLE_STEPS), f"'{download}'", ""], secret="sk-ant-test-key")
    result, signed, started = wizard(root, io)
    assert result == 0

    env = root / ".env"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    text = env.read_text()
    assert "POLL_SECONDS=60" in text and "# example" in text  # a new .env starts from the example
    monkeypatch.chdir(root)
    s = load_settings(env)
    assert (s.mode, s.owner_email, s.timezone) == ("gmail", "tony@example.org", "Europe/Berlin")
    assert s.allowlist == ["ana@example.com", "@example.net"] and not s.anthropic_api_key_set
    assert "sk-ant-test-key" not in text

    placed = root / "secrets/credentials.json"
    assert json.loads(placed.read_text()) == setup.clean_client(CLIENT) and stat.S_IMODE(placed.stat().st_mode) == 0o600
    assert stat.S_IMODE(placed.parent.stat().st_mode) == 0o700
    assert download.exists()  # the download is copied, not moved
    assert io.opened == [url for _, url in setup.GOOGLE_STEPS]
    assert signed == [root / ".env"]
    assert started == [["--env", str(root / ".env"), "run", "--dry-run", "--once"],
                       ["--env", str(root / ".env"), "run", "--web", "--open"]]
    said = "\n".join(io.said)
    assert "sk-ant-test-key" not in said and "not-a-real-secret" not in said


def test_a_wrong_answer_is_asked_again_and_says_why(root, tmp_path):
    download = client_file(tmp_path)
    io = Script(["tony", "tony@example.org", "ana", "ana@example.com", "Berlin", "Europe/Berlin",
                 *["s"] * len(setup.GOOGLE_STEPS), str(download), "n"])
    result, _, started = wizard(root, io)
    assert result == 0 and io.opened == []  # s skips a page
    said = "\n".join(io.said)
    assert "does not look like an email" in said and "domains like @example.com" in said
    assert "America/Los_Angeles or Europe/Berlin" in said
    assert len(started) == 1 and "Not started" in said  # no to "Start Steward now?" runs only the first look


@pytest.mark.parametrize("data,why", [
    ({"web": {"client_id": "x", "client_secret": "y"}}, "Web application"),
    ({"type": "service_account", "private_key": "z"}, "not an OAuth client"),
    ([1, 2], "not the JSON file"),
])
def test_only_a_desktop_app_client_file_is_put_in_place(root, tmp_path, data, why):
    bad = client_file(tmp_path, data, name="bad.json")
    good = client_file(tmp_path)
    io = Script(["tony@example.org", "", "UTC", *["s"] * len(setup.GOOGLE_STEPS), str(bad),
                 str(tmp_path / "missing.json"), str(good).replace(" ", "\\ "), "n"])
    assert wizard(root, io)[0] == 0
    said = "\n".join(io.said)
    assert why in said and "There is no file there" in said
    assert json.loads((root / "secrets/credentials.json").read_text()) == setup.clean_client(CLIENT)


def test_stopping_without_the_file_keeps_the_answers_and_signs_nothing_in(root):
    io = Script(["tony@example.org", "", "UTC", *["s"] * len(setup.GOOGLE_STEPS), ""])
    result, signed, started = wizard(root, io)
    assert result == 1 and signed == [] and started == []
    assert "OWNER_EMAIL=tony@example.org" in (root / ".env").read_text()
    assert not (root / "secrets/credentials.json").exists()


def test_running_it_again_keeps_the_rest_of_env_the_key_and_the_sign_in(root, tmp_path):
    (root / ".env").write_text("STEWARD_MODE=mock\nOWNER_EMAIL=old@example.org\nANTHROPIC_API_KEY=sk-ant-kept\n"
                               "MAX_SENDS_PER_RUN=3\n")
    (root / "secrets").mkdir()
    (root / "secrets/credentials.json").write_text(json.dumps(CLIENT))
    (root / "secrets/token.json").write_text("{}")
    io = Script(["", "", "", "", "y"], secret="should-not-be-asked")
    result, signed, started = wizard(root, io)
    assert result == 0 and signed == [] and len(started) == 2
    text = (root / ".env").read_text()
    assert "OWNER_EMAIL=old@example.org" in text and "ANTHROPIC_API_KEY=sk-ant-kept" in text
    assert "MAX_SENDS_PER_RUN=3" in text and "STEWARD_MODE=gmail" in text
    assert "should-not-be-asked" not in text and io.opened == []


def test_signing_in_again_starts_from_no_token_and_a_failed_first_look_starts_nothing(root):
    (root / "secrets").mkdir()
    (root / "secrets/credentials.json").write_text(json.dumps(CLIENT))
    token = root / "secrets/token.json"
    token.write_text("{}")
    seen = []
    io = Script(["tony@example.org", "", "UTC", "y"])
    result = setup.run(Path(".env"), io=io, root=root, sign_in=lambda _e: seen.append(token.exists()),
                       start=lambda argv: 2)
    assert seen == [False] and result == 2
    assert "nothing was changed" in "\n".join(io.said)


def test_a_failed_sign_in_says_why_and_stops(root):
    (root / "secrets").mkdir()
    (root / "secrets/credentials.json").write_text(json.dumps(CLIENT))

    def refuse(_env):
        raise RuntimeError("access_denied")

    io = Script(["tony@example.org", "", "UTC"])
    assert setup.run(Path(".env"), io=io, root=root, sign_in=refuse, start=lambda a: 0) == 1
    assert "did not finish: RuntimeError: access_denied" in "\n".join(io.said)


def test_the_time_zone_default_is_a_real_zone(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert setup.local_timezone() == "Asia/Tokyo"
    monkeypatch.setenv("TZ", "Not/AZone")
    assert setup.check_timezone(setup.local_timezone())


def test_the_command_is_there():
    from steward.__main__ import main

    with pytest.raises(SystemExit) as out:
        main(["setup", "--help"])
    assert out.value.code == 0


def test_run_web_open_opens_the_page_on_your_week(tmp_path, monkeypatch):
    import webbrowser

    from steward.__main__ import main

    repo = Path(__file__).resolve().parents[1]
    opened = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MOCK_CALENDAR_FILE", str(repo / "examples/calendar.json"))
    monkeypatch.setenv("UNDO_SECONDS", "0")
    code = main(["--env", str(tmp_path / "none.env"), "run", "--mock", "--mock-llm", "--inbox",
                 str(repo / "examples/inbox"), "--once", "--quiet", "--web", "--port", "0", "--open"])
    assert code == 0 and len(opened) == 1
    assert opened[0].startswith("file://") and "page-key" not in opened[0]  # the key is not in the browser's arguments
    opener = next(tmp_path.rglob("open.html"))
    assert "/?k=page-key-for-the-tests#week" in opener.read_text() and opener.stat().st_mode & 0o777 == 0o600


def test_env_writes_are_private_whole_and_tidy(tmp_path):
    import stat

    from steward.setup import write_env

    env = tmp_path / ".env"
    env.write_text("export GEMINI_API_KEY=old\nOWNER_EMAIL=a@b.c\nSTEWARD_LLM=gemini\nSTEWARD_LLM=anthropic\n")
    env.chmod(0o644)
    write_env(env, {"STEWARD_LLM": "mock"}, remove=("GEMINI_API_KEY",))
    assert env.read_text() == "OWNER_EMAIL=a@b.c\nSTEWARD_LLM=mock\n"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600 and list(tmp_path.iterdir()) == [env]
