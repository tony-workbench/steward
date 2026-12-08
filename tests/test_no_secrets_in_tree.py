"""No secret, private path or real-looking address in any file under version control.

Scans every file `git ls-files` lists (text files; binaries such as the demo video are skipped) for:
API keys (Google, Anthropic, OpenAI, GitHub, Slack, AWS), private key blocks, Google OAuth refresh
tokens, absolute home folders, email addresses outside the reserved example domains, and any
tracked `.env` file. A finding names the file, the line and the kind, never the value.

Fake keys in the tests are built at run time ("sk-ant-api03" + "A" * 40), so their source text is
too short to match; nothing here needs an exception for them.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

BINARY_SUFFIXES = {".mp4", ".mov", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".zip", ".gz", ".pdf", ".woff",
                   ".woff2", ".ttf", ".sqlite", ".db"}

KEYS = {
    "Google API key": re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    "Google OAuth access token": re.compile(r"\bAQ\.[0-9A-Za-z_-]{20,}"),
    "Google OAuth refresh token": re.compile(r"\b1//0[0-9A-Za-z_-]{20,}"),
    "Anthropic API key": re.compile(r"sk-ant-[0-9A-Za-z_-]{20,}"),
    "OpenAI API key": re.compile(r"\bsk-(?:proj-|svcacct-)?[0-9A-Za-z_-]{20,}"),
    "GitHub token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{30,}|\bgithub_pat_[0-9A-Za-z_]{22,}"),
    "Slack token": re.compile(r"\bxox[abposr]-[0-9A-Za-z-]{10,}"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private key block": re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----"),
}

HOME_PATH = re.compile(r"/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|\b[A-Za-z]:\\Users\\[A-Za-z0-9._-]+")

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
RESERVED_DOMAINS = {"example.com", "example.org", "example.net", "example.edu"}  # RFC 2606 and IANA, and their subdomains
RESERVED_ENDINGS = {"example", "test", "invalid", "localhost"}  # RFC 2606 top-level names
# Steward's own Message-ID domain (backends.py builds <random>.steward@steward.local); .local is reserved (RFC 6762).
OWN_DOMAINS = {"steward.local"}

# The made-up blind test sets. Their sha256 is pinned in SHA256SUMS and quoted in README, so they cannot be
# edited; every sender in them is invented by the agent that wrote the set (see exams/README.md).
SYNTHETIC_SETS = re.compile(r"exams/v\d+/(emails\.jsonl|owner\.json)")  # owner.json: the same made-up owner

# Made-up addresses that must sit on a real-looking domain for the check they exercise. Each one is listed,
# so a new address anywhere else still fails.
FIXTURE_ADDRESSES = {
    # Look-alike of the owner's example.com (one letter swapped): the phishing fixtures and the traces of runs on them.
    "helpdesk@examp1e.com", "helpdesk-004@examp1e.com", "it@examp1e.com", "helpdesk@examp1e-support.com",
    # Free-mail senders: fraud and impersonation signals treat gmail.com as a shared provider, so .example will not do.
    "quickstaff.hr@gmail.com", "fabrikam.hr.onboarding@gmail.com", "boss.urgent@gmail.com", "kim@gmail.com",
    "jo.travels.now@gmail.com", "sam.lee.recruit@gmail.com", "testauto@gmail.com", "agent.test@gmail.com",
    "someone@gmail.com", "friend@gmail.com",
    # Placeholders in the docs for an owner on Gmail (the exam sets' owner, a test account).
    "exam-owner@gmail.com", "your.test.account@gmail.com",
    # Public-suffix and brand checks need real endings (co.uk, .de, .gov, .gc.ca, .news) or a brand's own domain.
    "accounts@harbour.co.uk", "accounts@other-firm.co.uk", "help@desk.harbour.co.uk", "account-update@amazon.de",
    "notice@dmv.state.gov", "notice@revenue.gov", "no-reply@immigration.gc.ca", "service@paypal.com",
    "editor@towncrier.news",
    # Organisation matching in the key tests (acme.com against acme-careers.co) and minimal parser inputs.
    "jane@acme.com", "j1@acme.com", "jane@acme-careers.co", "f1@acme-careers.co", "a@b.co", "a@b.c",
    # A summary line in a committed trace cut sam@outside.example.org short; the hash chain keeps it as it is.
    "sam@outside.ex",
}


def _allowed_address(address: str, domain: str, path: str) -> bool:
    domain = domain.lower()
    if domain in RESERVED_DOMAINS or domain in OWN_DOMAINS or any(domain.endswith("." + d) for d in RESERVED_DOMAINS):
        return True
    if domain.rsplit(".", 1)[-1] in RESERVED_ENDINGS:
        return True
    local = address.split("@", 1)[0].lower()
    if domain.endswith("users.noreply.github.com") or local in ("noreply", "no-reply"):
        return True
    if SYNTHETIC_SETS.fullmatch(path):
        return True
    return address.lower() in FIXTURE_ADDRESSES


def tracked_files() -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [p for p in out.decode().split("\0") if p]


def read_text(path: str) -> str | None:
    if Path(path).suffix.lower() in BINARY_SUFFIXES:
        return None
    try:
        data = (ROOT / path).read_bytes()
    except OSError:  # listed but deleted in the working tree
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def findings_in(path: str, text: str) -> list[str]:
    """`file:line: kind` for each problem. The matched value is never part of the message."""
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern in KEYS.items():
            if pattern.search(line):
                out.append(f"{path}:{number}: {kind}")
        if HOME_PATH.search(line):
            out.append(f"{path}:{number}: absolute home folder")
        for match in EMAIL.finditer(line):
            if not _allowed_address(match.group(0), match.group(1), path):
                out.append(f"{path}:{number}: email address on a non-example domain ({match.group(1)})")
    return out


def test_no_tracked_env_file():
    env_files = [p for p in tracked_files() if Path(p).name == ".env" or
                 (Path(p).name.startswith(".env.") and Path(p).name != ".env.example")]
    assert not env_files, f"tracked .env files: {env_files}"


def test_env_example_has_no_values_for_secrets():
    text = read_text(".env.example") or ""
    filled = [f".env.example:{n}: {m.group(1)} has a value"
              for n, line in enumerate(text.splitlines(), 1)
              if (m := re.match(r"\s*([A-Z0-9_]*(?:API_KEY|_TOKEN|SECRET|PASSWORD))=(\S+)", line))]
    assert not filled, "\n".join(filled)


def test_no_secret_home_path_or_real_address_in_any_tracked_file():
    problems, scanned = [], 0
    for path in tracked_files():
        text = read_text(path)
        if text is None:
            continue
        scanned += 1
        problems += findings_in(path, text)
    assert scanned > 100  # the scan really ran over the tree
    assert not problems, "\n".join(problems)


# --- the scanner itself ---------------------------------------------------------------------------------

@pytest.mark.parametrize("sample, kind", [
    ("AIza" + "x" * 35, "Google API key"),
    ("AQ." + "Ab" + "c" * 30, "Google OAuth access token"),
    ("1//0" + "g" * 40, "Google OAuth refresh token"),
    ("sk-ant-api03-" + "A" * 40, "Anthropic API key"),
    ("sk-proj-" + "a1" * 20, "OpenAI API key"),
    ("ghp_" + "a" * 36, "GitHub token"),
    ("github_pat_" + "a" * 30, "GitHub token"),
    ("xoxb-" + "1" * 12, "Slack token"),
    ("AKIA" + "A" * 16, "AWS access key"),
    ("-----BEGIN " + "RSA PRIVATE KEY-----", "private key block"),
    ("cd /Users/" + "someone/project", "absolute home folder"),
    ("see /home/" + "someone/x", "absolute home folder"),
    ("mail jane.doe@" + "realcompany.com", "email address on a non-example domain"),
])
def test_the_scan_catches_each_kind_without_printing_the_value(sample, kind):
    found = findings_in("sample.txt", f"x = {sample!r}")
    assert any(kind in f for f in found), found
    assert all(sample not in f for f in found)


@pytest.mark.parametrize("sample", [
    '"sk-ant-api03" + "A" * 40',  # a fake built at run time, as the tests do
    "owner@example.com, sam@outside.example.org, you@steward.test, x@evil.invalid",
    "150502555+tony-workbench@users.noreply.github.com",
    "<329ddc59e67c6a3cd48d0c82.steward@steward.local>",
    "/Users/<name>/ and ~/project",
])
def test_the_scan_lets_examples_and_placeholders_through(sample):
    assert findings_in("sample.txt", sample) == []
