"""The one decision path, shared by a live run (`agent.run`) and by shadow mode and `exam`.

Both read an email the same way: the signals from the email and what Steward has seen before
(`evidence`), then the classifier, then `policy.plan_email`, then the history is updated with the
outcome (`remember`). Shadow mode and `exam` only translate the resulting plan into a verdict; they
add no rule of their own, so a score measured offline is the score of a live run."""

from __future__ import annotations

from datetime import datetime

from . import history
from .config import Settings
from .models import Email
from .signals import Signals, check


def evidence(mail: Email, settings: Settings, store: dict, known: list[str], wrote: dict | None = None,
             now: datetime | None = None) -> Signals:
    """Signals for one email, given the domains you deal with (`known`: keys, the allowlist, bookings) and
    the history of the inbox so far (`store`)."""
    owner = settings.owner_email
    learned = history.known(store, owner, wrote=wrote, now=now)
    return check(mail, owner.split("@")[-1], sorted({*known, *learned}),
                 seen=history.seen(store, owner), earlier=history.earlier(store, mail))


def remember(store: dict, mail: Email, held: bool, in_reply_to_counts: bool = True) -> None:
    """Count this email after the decision (the decision itself used the earlier state)."""
    history.observe(store, mail, suspicious=held, in_reply_to_counts=in_reply_to_counts)
