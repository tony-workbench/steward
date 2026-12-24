"""Releasing an email Steward stopped.

A stopped email is never put to you as a question: it stays in your inbox labelled Steward/Suspicious
(in Gmail: Steward/Stopped) and is listed in the digest and on the approval page. One click there
(POST /api/v1/held/<id>/release) leaves a marker; the next run labels it Steward/Released, which in
Gmail takes the Stopped label off. Steward still sends nothing for it: releasing only means "I have
looked, it is fine", and the email is yours to answer.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from .clock import now_utc

if TYPE_CHECKING:
    from .config import Settings

SAFE = re.compile(r"^[0-9A-Za-z._:@+-]{1,120}$")


def _folder(settings) -> Path:
    return settings.state_dir / "release"


def _name(email_id: str) -> str:
    if not SAFE.fullmatch(email_id) or email_id in (".", ".."):
        raise ValueError("not an email id")
    return email_id.replace(":", "_").replace("/", "_")


def ask_release(settings: Settings, email_id: str) -> bool:
    """False if it was already released (or asked)."""
    folder = _folder(settings)
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / (_name(email_id) + ".ask")
    done = folder / (_name(email_id) + ".done")
    if marker.exists() or done.exists():
        return False
    marker.write_text(email_id + "\n" + now_utc().isoformat(timespec="seconds") + "\n")
    return True


def pending(settings: Settings) -> list[tuple[Path, str]]:
    folder = _folder(settings)
    out = []
    for marker in sorted(folder.glob("*.ask")) if folder.exists() else []:
        email_id = marker.read_text().splitlines()[0].strip()
        if SAFE.fullmatch(email_id):
            out.append((marker, email_id))
    return out


def finish(marker: Path) -> None:
    marker.replace(marker.with_suffix(".done"))


def released(settings: Settings) -> set[str]:
    folder = _folder(settings)
    return {p.read_text().splitlines()[0].strip() for p in folder.glob("*.*")} if folder.exists() else set()
