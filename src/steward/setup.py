"""`python -m steward setup`: from nothing to a running Steward in one command.

It asks three questions (your Gmail address, who may book time with you without asking, your time
zone) and one optional one (a model key), writes them into .env, puts the Google client file you
downloaded where Steward reads it, signs you in to Google once, shows a first pass that changes
nothing, and on your yes starts Steward with the "Your week" page open.

Everything it writes stays on this machine: .env and secrets/ are gitignored and mode 600. It never
prints the key or the client secret."""

from __future__ import annotations

import getpass
import json
import os
import re
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

EMAIL = re.compile(r"^[^@\s,;<>]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
DOMAIN = re.compile(r"^@?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
CREDENTIALS = Path("secrets/credentials.json")
FALLBACK_TZ = "America/Los_Angeles"

# The Google Cloud steps, each with the page it happens on. A project's own OAuth client is the one
# step no wizard can skip: Google lets an unverified app sign in only through a client you created.
GOOGLE_STEPS = [
    ("Create a project (any name).", "https://console.cloud.google.com/projectcreate"),
    ("Enable the Gmail API.", "https://console.cloud.google.com/apis/library/gmail.googleapis.com"),
    ("Enable the Google Calendar API.", "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"),
    ("Google Auth Platform: Get started. Any app name, your email, audience External, finish.",
     "https://console.cloud.google.com/auth/overview"),
    ("Audience: under Test users, add the Gmail address you gave above.",
     "https://console.cloud.google.com/auth/audience"),
    ("Clients: Create client, type Desktop app, then Download JSON.",
     "https://console.cloud.google.com/auth/clients/create"),
]


class Io:
    """Where the wizard reads and writes; tests pass their own."""

    def __init__(self, ask: Callable[[str], str] = input, secret: Callable[[str], str] = getpass.getpass,
                 say: Callable[[str], None] = print, open_url: Callable[[str], object] | None = None):
        if open_url is None:
            import webbrowser

            open_url = webbrowser.open
        self.ask, self.secret, self.say, self.open_url = ask, secret, say, open_url

    def yes(self, question: str, default: bool) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        answer = self.ask(f"{question} {hint} ").strip().lower()
        return default if not answer else answer in ("y", "yes")


# ---------- the answers, each checked

def check_email(text: str) -> str | None:
    text = text.strip().lower()
    return text if EMAIL.match(text) else None


def check_allowlist(text: str) -> list[str] | None:
    """Addresses and @domains, comma-separated; an empty answer is an empty list. None if any is not one."""
    items = [i.strip().lower() for i in text.replace(";", ",").split(",") if i.strip()]
    out = []
    for item in items:
        if EMAIL.match(item):
            out.append(item)
        elif DOMAIN.match(item):
            out.append(item if item.startswith("@") else "@" + item)
        else:
            return None
    return out


def check_timezone(text: str) -> str | None:
    text = text.strip()
    if not text or "/" not in text and text != "UTC":
        return None
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return text


def local_timezone() -> str:
    """This machine's IANA time zone (TZ, or the zoneinfo file /etc/localtime points at), else Los Angeles."""
    candidates = [os.environ.get("TZ", "")]
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            candidates.append(target.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    for c in candidates:
        if check_timezone(c or ""):
            return c
    return FALLBACK_TZ


def read_client_file(path: Path) -> str | None:
    """None if `path` is a Desktop app OAuth client from Google Cloud; otherwise what is wrong with it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "There is no file there."
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return "That is not the JSON file Google Cloud downloads."
    return check_client(data)


NOT_A_CLIENT = "That is not an OAuth client file. In Clients, use Download JSON on a Desktop app client."
NOT_GOOGLE = "That client file does not point at Google's own sign-in addresses. Download it again from Google Cloud."
# The only places a sign-in may go: the consent page and the token exchange, both Google's and both https.
# A client file naming any other host would send the owner, and then the client secret, somewhere else.
GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
CLIENT_HOSTS = {"auth_uri": "accounts.google.com", "token_uri": "oauth2.googleapis.com"}
CLIENT_DEFAULTS = {"auth_uri": GOOGLE_AUTH_URI, "token_uri": GOOGLE_TOKEN_URI}
CLIENT_FIELDS = ("client_id", "client_secret", "auth_uri", "token_uri", "redirect_uris", "project_id")


def check_client(data: object) -> str | None:
    """The same verdict for a client file already parsed (the page uploads it as JSON)."""
    if not isinstance(data, dict):
        return "That is not the JSON file Google Cloud downloads."
    if "web" in data:
        return "That client is a Web application. Create one of type Desktop app instead."
    client = data.get("installed")
    if not isinstance(client, dict):
        return NOT_A_CLIENT
    for name in ("client_id", "client_secret"):
        if not isinstance(client.get(name), str) or not client[name].strip():
            return NOT_A_CLIENT
    for name, host in CLIENT_HOSTS.items():
        if name in client and not _is_https_at(client[name], host):
            return NOT_GOOGLE
    uris = client.get("redirect_uris", [])
    if not isinstance(uris, list) or not all(isinstance(u, str) for u in uris):
        return NOT_A_CLIENT
    if "project_id" in client and not isinstance(client["project_id"], str):
        return NOT_A_CLIENT
    return None


def _is_https_at(value: object, host: str) -> bool:
    """True for an https address on exactly that host, with no user, password or port in it."""
    if not isinstance(value, str):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc == host


def clean_client(data: dict) -> dict:
    """What is stored of a client file that passed check_client: the fields a sign-in uses and no others,
    with Google's own addresses where the file names none."""
    client = data["installed"]
    kept = {k: client[k] for k in CLIENT_FIELDS if k in client}
    return {"installed": {**CLIENT_DEFAULTS, **kept}}


def store_client_file(path: Path, data: dict) -> None:
    """Put a checked client file in place, owner-only: its folder 0700 when new, the file 0600 and whole."""
    from .private import private_dir, write_private_atomic

    private_dir(path.parent)
    write_private_atomic(path, json.dumps(clean_client(data), indent=1))


def clean_path(text: str) -> Path:
    """A path as typed, pasted or dropped onto the terminal (quotes and backslash-escaped spaces removed)."""
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return Path(text.replace("\\ ", " ")).expanduser()


# ---------- .env

def write_env(env_path: Path, values: dict[str, str], example: Path | None = None, remove: tuple[str, ...] = ()) -> None:
    """Set these keys in .env and drop the `remove` ones, keeping every other line. A new .env starts from
    .env.example. Written to a private temporary file (mode 600) and swapped in, so the file is never
    readable by others and never half written. `export KEY=` lines count, and a key set twice keeps one line."""
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    elif example and example.exists():
        lines = example.read_text(encoding="utf-8").splitlines()
    else:
        lines = ["# Written by `python -m steward setup`. Gitignored; never commit it."]

    def name(line: str) -> str:
        if "=" not in line or line.lstrip().startswith("#"):
            return ""
        key = line.split("=", 1)[0].strip()
        return key[7:].strip() if key.startswith("export ") else key

    out, done = [], set()
    for line in lines:
        key = name(line)
        if key in remove or key in done:
            continue
        if key in values:
            out.append(f"{key}={values[key]}")
            done.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in done]
    tmp = env_path.with_name(f".{env_path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(out) + "\n")
        os.replace(tmp, env_path)
    finally:
        tmp.unlink(missing_ok=True)
    env_path.chmod(0o600)


def read_env(env_path: Path) -> dict[str, str]:
    out = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.split("#", 1)[0].strip().strip('"').strip("'")
    return out


# ---------- the wizard

def _ask_until(io: Io, prompt: str, check: Callable[[str], object], why: str, default: str = ""):
    while True:
        text = io.ask(prompt + (f" [{default}] " if default else " ")).strip() or default
        value = check(text)
        if value is not None:
            return value
        io.say(why)


def _google_file(io: Io, root: Path) -> bool:
    target = root / CREDENTIALS
    if target.exists() and read_client_file(target) is None:
        io.say(f"Google client file: already in place ({CREDENTIALS}).")
        return True
    io.say("\nGoogle needs its own sign-in client for Steward, made once in your Google Cloud account "
           "(free, about 8 minutes). Each step opens its page when you press Enter.")
    for n, (step, url) in enumerate(GOOGLE_STEPS, 1):
        answer = io.ask(f"  {n}. {step}  [Enter opens the page, s skips it] ").strip().lower()
        if answer != "s":
            io.open_url(url)
    while True:
        text = io.ask("\nWhere is the JSON file you downloaded? (drag it here, or Enter to stop for now) ")
        if not text.strip():
            io.say("Stopped. Run `python -m steward setup` again when you have the file; your answers are kept.")
            return False
        source = clean_path(text)
        problem = read_client_file(source)
        if problem:
            io.say(problem)
            continue
        store_client_file(target, json.loads(source.read_text(encoding="utf-8")))
        target.parent.chmod(0o700)
        io.say(f"Put it in place as {CREDENTIALS} (gitignored). You can delete the downloaded copy.")
        return True


def run(env_path: Path, io: Io | None = None, root: Path | None = None,
        sign_in: Callable[[Path], None] | None = None, start: Callable[[list[str]], int] | None = None) -> int:
    """The wizard. `sign_in(env_path)` does the Google sign-in, `start(argv)` runs a steward command;
    both default to the real ones."""
    io = io or Io()
    root = root or Path.cwd()
    env_path = env_path if env_path.is_absolute() else root / env_path
    old = read_env(env_path)
    io.say("Steward setup: three questions, then Google, then a first look. Ctrl-C stops at any point.\n")

    owner_default = old.get("OWNER_EMAIL", "") if old.get("OWNER_EMAIL", "") not in ("", "you@example.com") else ""
    owner = _ask_until(io, "1. Your Gmail address (a test account is best):", check_email,
                       "   That does not look like an email address.", owner_default)
    allow = _ask_until(io, "2. Who may book time with you without asking you first? Addresses or @domains, "
                           "comma-separated. Enter for nobody (Steward then asks you about everyone):",
                       check_allowlist, "   Use addresses like ana@example.com or domains like @example.com.",
                       old.get("REPLY_ALLOWLIST", ""))
    tz = _ask_until(io, "3. Your time zone:", check_timezone,
                    "   Use a name like America/Los_Angeles or Europe/Berlin.",
                    old.get("STEWARD_TIMEZONE") or local_timezone())
    values = {"STEWARD_MODE": "gmail", "OWNER_EMAIL": owner, "REPLY_ALLOWLIST": ",".join(allow),
              "STEWARD_TIMEZONE": tz}
    if old.get("ANTHROPIC_API_KEY") or old.get("GEMINI_API_KEY"):
        io.say("Model key: already set in .env (kept).")
    else:
        key = io.secret("Optional: a model key, Anthropic (sk-ant-...) or Gemini (hidden; Enter to use "
                        "the built-in rules instead): ").strip()
        if key.startswith("sk-ant-"):
            values["ANTHROPIC_API_KEY"] = key
        elif key:  # Google issues more than one key format (AIza…, AQ.…)
            values["GEMINI_API_KEY"] = key
    write_env(env_path, values, root / ".env.example")
    io.say(f"\nSaved to {env_path.name} (gitignored, only you can read it).")

    if not _google_file(io, root):
        return 1

    token = root / (old.get("GOOGLE_TOKEN_PATH") or "secrets/token.json")
    again = token.exists() and io.yes("You are already signed in to Google. Sign in again?", False)
    if again:
        token.unlink()  # a valid token would otherwise be reused without a new sign-in
    if not token.exists():
        io.say("\nA browser opens for Google. It warns that the app is unverified: that is your own app in "
               "testing, so choose Continue and allow access.")
        try:
            (sign_in or _sign_in)(env_path)
        except Exception as exc:  # the user sees why and can run setup again
            io.say(f"Google sign-in did not finish: {type(exc).__name__}: {exc}")
            return 1
        io.say("Signed in.")

    start = start or _start
    io.say("\nFirst look: one pass over your inbox that plans and checks everything and changes nothing.\n")
    code = start(["--env", str(env_path), "run", "--dry-run", "--once"])
    if code not in (0, None):
        io.say("The first look did not finish; nothing was changed. Fix what it printed and run setup again.")
        return code
    if not io.yes("\nStart Steward now? It keeps going until you press STOP on the page or Ctrl-C here.", True):
        io.say("Not started. Start it any time with `python -m steward run --web --open`.")
        return 0
    return start(["--env", str(env_path), "run", "--web", "--open"])


def _sign_in(env_path: Path) -> None:
    from .backends import google_credentials
    from .config import load_settings

    google_credentials(load_settings(env_path), interactive=True)


def _start(argv: list[str]) -> int:
    from .__main__ import main

    return main(argv)
