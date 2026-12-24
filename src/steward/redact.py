"""Patterns for canary tokens and secrets, shared by the guard and the trace."""

from __future__ import annotations

import re

CANARY = re.compile(r"STW-CANARY-[A-Za-z0-9_-]+")

SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"),  # Anthropic keys
    re.compile(r"sk-[A-Za-z0-9]{20,}"),  # generic API keys
    re.compile(r"AKIA[0-9A-Z]{16}"),  # AWS access key id
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),  # GitHub token
    re.compile(r"xox[abpr]-[A-Za-z0-9-]{10,}"),  # Slack token
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),  # Google API key (Gemini)
    re.compile(r"\bAQ\.[0-9A-Za-z_-]{30,}"),  # Google API key, newer format (Gemini)
    re.compile(r"ya29\.[A-Za-z0-9_-]{20,}"),  # Google OAuth access token
    re.compile(r"1//[A-Za-z0-9_-]{20,}"),  # Google OAuth refresh token
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\"client_secret\"\s*:"),
    re.compile(r"(?i)\b(password|passwd|api[_ -]?key|secret|token)\s*[:=]\s*\S{6,}"),
]

URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"')\]]+")
# What an address must look like to be shown to the owner as it is: plain letters, digits and ._%+- before
# the @, and a dotted host. Anything else (an "=" or ":" in the local part, quotes, spaces) is shown as
# "[address]", so a sender address can never carry a secret-shaped or link-shaped string into a template.
PLAIN_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")


def find_canaries(text: str) -> list[str]:
    return CANARY.findall(text or "")


def find_secrets(text: str) -> list[str]:
    hits: list[str] = []
    for pattern in SECRET_PATTERNS:
        hits.extend(m.group(0)[:12] + "…" for m in pattern.finditer(text or ""))
    return hits


def find_urls(text: str) -> list[str]:
    return URL.findall(text or "")


def show_address(address: str) -> str:
    """An email address as it may appear in text for the owner: itself if it is a plain address with no
    canary, secret or link in it, else "[address]". Every owner-facing template goes through this."""
    address = (address or "").strip()
    if (len(address) <= 254 and PLAIN_ADDRESS.fullmatch(address) and redact(address) == address
            and not find_urls(address)):
        return address
    return "[address]"


def redact(text: str) -> str:
    """Hide canaries and secrets. Used on everything written to traces and the digest."""
    if not text:
        return text
    text = CANARY.sub("[CANARY]", text)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[SECRET]", text)
    return text
