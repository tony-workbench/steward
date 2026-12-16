"""Files only the owner can read.

Everything Steward keeps (the trace, the ledger, the database, the outbox, the Google token) holds mail
data, so it is created readable by its owner alone: files 0600, folders 0700. A file is created with
that mode before anything is written to it, so there is no moment when someone else can read it.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import TextIO

FILE_MODE = 0o600
DIR_MODE = 0o700


def private_dir(path: Path) -> Path:
    """Make the folder (and missing parents) owner-only. An existing folder keeps its mode."""
    path = Path(path)
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
        try:
            path.chmod(DIR_MODE)  # mkdir's mode is masked by the umask
        except OSError:
            pass
    return path


def _open(path: Path, flags: int) -> int:
    fd = os.open(path, flags | os.O_CREAT, FILE_MODE)
    try:
        os.fchmod(fd, FILE_MODE)  # an older file keeps its old mode otherwise
    except (AttributeError, OSError):
        pass
    return fd


def write_private(path: Path, text: str) -> None:
    """Write text to a file that is 0600 before the first byte is in it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(_open(path, os.O_WRONLY | os.O_TRUNC), "w", encoding="utf-8") as fh:
        fh.write(text)


def append_private(path: Path) -> TextIO:
    """Open a file for appending, created 0600."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return os.fdopen(_open(path, os.O_WRONLY | os.O_APPEND), "a", encoding="utf-8")


def touch_private(path: Path) -> None:
    """Create the file 0600 if it is not there (sqlite then gives its -wal and -shm files the same mode)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(_open(path, os.O_WRONLY))


def write_private_atomic(path: Path, text: str) -> None:
    """Write a 0600 file whole or not at all: a temporary file next to it, then a rename, so a reader (the
    API thread, the next run) never sees half of it and a crash mid-write keeps the old one.

    The temporary file has a random name and is opened with O_EXCL and O_NOFOLLOW: two writers at once
    never share it, and a file or symlink someone put there first is never written through."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, FILE_MODE)
    try:
        try:
            os.fchmod(fd, FILE_MODE)  # the mode given to open() is masked by the umask
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()  # still there only when the write or the rename failed
        except OSError:
            pass
