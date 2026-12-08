"""The one place the agent reads the time of day for its own bookkeeping.

Real runs use the system clock. `python -m steward simulate` sets a virtual clock, so a whole
simulated week (follow-ups after 48 hours, offers that expire after 96) runs in seconds.
"""

from __future__ import annotations

from datetime import datetime, timezone

_virtual: datetime | None = None


def now_utc() -> datetime:
    return _virtual if _virtual is not None else datetime.now(timezone.utc)


def set_virtual(when: datetime | None) -> None:
    global _virtual
    _virtual = when.astimezone(timezone.utc) if when is not None else None
