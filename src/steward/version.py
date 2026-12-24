"""Which version of the decision rules made a trace.

Replay re-derives every decision with the code it runs on. A trace made before a rule changed
will decide differently today, and that is a rule change, not tampering (the hash chain is what
shows a trace is unaltered). Each run records a short hash of the files that decide, so replay can
say which of the two it is looking at.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

DECISION_FILES = ("policy.py", "followup.py", "negotiate.py", "invite.py", "timeparse.py", "models.py", "signals.py",
                  "owner.py", "notices.py", "domains.py", "config.py", "redact.py", "decision.py", "llm.py",
                  "providers.py", "aiservice.py")


def decision_code() -> str:
    here = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for name in DECISION_FILES:
        digest.update(name.encode() + b"\0" + (here / name).read_bytes() + b"\0")
    return digest.hexdigest()[:12]


def package_version() -> str:
    """The installed package's version (pyproject.toml), or the source tree's when run from a checkout."""
    try:
        from importlib.metadata import version

        return version("steward")
    except Exception:  # noqa: BLE001 (not installed: running from src/)
        from . import __version__

        return __version__
