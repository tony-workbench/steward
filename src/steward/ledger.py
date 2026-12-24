"""What the agent remembers between runs about its own work, in `.steward/ledger.json`.

- questions: what it asked the owner, and the email each question is about;
- bookings: the events it created, so a later "can we move this?" or "I need to cancel"
  in the same thread can change that event and no other;
- negotiations: one record per meeting request it answered, with its state (new, proposed,
  held, confirmed, closed, declined, expired, cancelled), the times offered, the holds placed
  on the calendar, the people in the thread and the history of every transition (negotiate.py);
- missions: the tasks the owner approved at the bell or by email, each with its slip and step log,
  and permits: every OK the owner gave, used once (grants.py).

Only the agent writes this file, and only after a send or a booking actually went through.
Nothing an email says is stored here except cleaned one-line summaries.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from .outbox import atomic_write

if TYPE_CHECKING:
    from .models import Email

EMPTY: dict[str, dict] = {"questions": {}, "bookings": {}, "negotiations": {}, "missions": {}, "permits": {}, "correspondents": {}, "learning": {}, "sent": {}}


def _hours(earlier: str, later: str) -> float:
    try:
        return (datetime.fromisoformat(later) - datetime.fromisoformat(earlier)).total_seconds() / 3600
    except ValueError:
        return 1e9


class Ledger:
    def __init__(self, state_dir: Path):
        self.file = state_dir / "ledger.json"
        self.data = self._load()

    def _load(self) -> dict:
        try:
            data = json.loads(self.file.read_text()) if self.file.exists() else {}
        except (OSError, ValueError):
            data = {}
        out = {key: dict(data.get(key, {})) for key in EMPTY}
        for key, old in dict(data.get("proposals", {})).items():  # ledgers written before negotiations existed
            state = {"open": "proposed", "answered": "closed"}.get(old.get("status", ""), "closed")
            out["negotiations"].setdefault(key, {**old, "state": state, "participants": [old.get("sender", "")],
                                                 "holds": [], "offers": [], "round": 1,
                                                 "history": [{"state": state, "at": old.get("at", "")}]})
        return out

    def save(self) -> None:
        atomic_write(self.file, self.data)

    @property
    def questions(self) -> dict:
        return self.data["questions"]

    @property
    def bookings(self) -> dict:
        return self.data["bookings"]

    @property
    def negotiations(self) -> dict:
        return self.data["negotiations"]

    @property
    def missions(self) -> dict:
        """The tasks the owner approved (grants.py), with the log of every step taken under each."""
        return self.data["missions"]

    @property
    def permits(self) -> dict:
        """Every OK the owner gave, used once: used, expired, or refused (grants.py)."""
        return self.data["permits"]

    @property
    def sent(self) -> dict:
        """When each person was last written to: address -> times, kept for two days (the per-person daily cap)."""
        return self.data["sent"]

    def note_sent(self, to: str, at: str) -> None:
        times = [t for t in self.sent.get(to, []) if _hours(t, at) < 48]
        self.sent[to] = times + [at]

    def open_questions(self) -> dict:
        return {k: v for k, v in self.questions.items() if v.get("status") == "open"}

    def open_questions_view(self) -> list[dict]:
        """Open questions for the monitor. One whose email waits (question_budget.py) says why and the local
        time Steward asks again by email ("asks_at", HH:MM); it can be answered on the page meanwhile."""
        return [{"id": k, "about": v.get("about", ""), "options": v.get("options", []), "asked_at": v.get("asked_at", ""),
                 **({"email": "waiting", "asks_at": (v.get("wait") or {}).get("asks_at", ""),
                     "waiting_because": (v.get("wait") or {}).get("why", "")}
                    if v.get("emailed") in ("waiting", "queued") else
                    {"email": "not sent: you undid it"} if v.get("emailed") == "undone" else {"email": "sent"})}
                for k, v in self.open_questions().items()]

    def thread_record(self, mail: Email) -> tuple[str, str, dict] | None:
        """The booking or open negotiation this email answers: same thread, from the same person.

        A match needs the message ids the agent itself sent or answered (In-Reply-To and
        References), or the Gmail thread id, and the sender must be the person the agent
        was dealing with (for a negotiation: one of the thread's participants). Returns
        (kind, key, record) or None.
        """
        ids = set((mail.references or "").split())
        if getattr(mail, "in_reply_to", ""):
            ids.add(mail.in_reply_to)
        for kind in ("bookings", "negotiations"):
            for key, record in self.data[kind].items():
                if kind == "bookings" and (record.get("status") != "active" or record.get("sender") != mail.from_addr):
                    continue
                if kind == "negotiations" and (record.get("state") not in ("proposed", "held")
                                               or mail.from_addr not in record.get("participants", [])):
                    continue
                known = ({record.get("original_message_id"), record.get("reply_message_id"),
                          *record.get("thread_ids", [])} - {None, ""})
                same_thread = bool(record.get("gmail_thread")) and record.get("gmail_thread") == mail.thread_id
                if ids & known or same_thread:
                    return kind, key, record
        return None
