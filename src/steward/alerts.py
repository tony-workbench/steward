"""Alerts for the owner: failed runs, recovery, and the Google sign-in clock.

A run that fails is one of two kinds:

- `credential`: Google refused the sign-in (`invalid_grant`, a revoked or expired token, HTTP 401,
  no token at all). Retrying cannot fix it, so the worker engages the kill switch at once and the
  alert says to run `python -m steward auth`.
- `transient`: anything else (Gmail unreachable, a timeout). The worker backs off as before.

Every alert is one record in `.steward/alerts.json` (mode 600): when, the step, the kind and, in
plain words, what to do. There is one alert per failure streak, not one per retry. The first run
that succeeds after a streak records a single `recovered` alert, and the next digest says so.

Google expires refresh tokens after 7 days while the app is in testing. `auth` records when the
sign-in happened (older tokens fall back to the token file's time, an estimate); from day 5 the digest,
the alerts and the monitor's banner say how many days are left. A refresh that still works after day 7
shows the app is not in testing: that is recorded and the warnings stop until the next `auth`.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

from .clock import now_utc
from .private import write_private_atomic
from .redact import redact
from .retry import status_of

if TYPE_CHECKING:
    from .config import Settings

ALERTS_FILE = "alerts.json"
SIGNED_IN_FILE = "signed_in.json"
KEEP = 200
SIGN_IN_DAYS = 7
SIGN_IN_WARN_DAYS = 5
AUTH = "python -m steward auth"
CREDENTIAL_WORDS = ("invalid_grant", "expired or revoked", "token has been expired", "no valid google token",
                    "unauthorized_client", "invalid_client")


def _now() -> datetime:
    return now_utc()  # the simulator's virtual clock moves the sign-in clock too


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


# ---- what kind of failure

def _chain(exc: BaseException) -> Iterator[BaseException]:
    seen = set()
    link: BaseException | None = exc
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        yield link
        link = link.__cause__ or link.__context__


def classify_error(exc: BaseException) -> str:
    """`credential` when Google refused the sign-in, otherwise `transient`."""
    for err in _chain(exc):
        if any(cls.__name__ == "RefreshError" for cls in type(err).__mro__):  # google.auth.exceptions
            return "credential"
        if status_of(err) == 401:
            return "credential"
        if any(word in str(err).lower() for word in CREDENTIAL_WORDS):
            return "credential"
    return "transient"


# ---- the alerts file

def _path(settings) -> Path:
    return settings.state_dir / ALERTS_FILE


def _load(settings) -> dict:
    try:
        data = json.loads(_path(settings).read_text())
    except (OSError, ValueError):
        data = {}
    return {"alerts": data.get("alerts") or [], "streak": data.get("streak"), "warned_for": data.get("warned_for", "")}


def _save(settings, data: dict) -> None:
    write_private_atomic(_path(settings), json.dumps(data, indent=1))  # the API thread never reads half a file


def _add(data: dict, kind: str, step: str, message: str, error: str = "", now: datetime | None = None) -> dict:
    alert = {"at": _iso(now or _now()), "kind": kind, "step": step or "run", "message": message}
    if error:  # an exception's text can quote a token or a key: never kept or shown as it is
        alert["error"] = redact(error)[:300]
    data["alerts"] = (data["alerts"] + [alert])[-KEEP:]
    return alert


def record(settings: Settings, kind: str, step: str, message: str, error: str = "") -> dict:
    data = _load(settings)
    alert = _add(data, kind, step, message, error)
    _save(settings, data)
    return alert


def _shown(alert: dict) -> dict:
    """An alert as the API returns it: its error redacted again (alerts written before redaction was added)."""
    return {**alert, "error": redact(str(alert["error"]))} if alert.get("error") else alert


def listing(settings: Settings, limit: int = 50) -> list[dict]:
    """Newest first."""
    return [_shown(a) for a in list(reversed(_load(settings)["alerts"]))[:limit]]


def failure_message(kind: str) -> str:
    if kind == "credential":
        return (f"Google refused Steward's sign-in (expired or revoked). Steward has stopped. "
                f"Run `{AUTH}` on this machine, then press Resume.")
    return "A run failed. Steward will try again with longer waits; if it keeps failing it stops and waits for you."


def failed_at(exc: BaseException, step: str) -> None:
    """Note on a failure the step it happened in; the caller of on_failure reads it back as `steward_step`."""
    try:
        object.__setattr__(exc, "steward_step", step)
    except AttributeError:  # an exception type that takes no new attributes: the alert names no step
        pass


def on_failure(settings: Settings, exc: BaseException, step: str = "") -> tuple[str, dict | None]:
    """Classify the failure and alert once per streak. Returns the kind and the new alert, if any."""
    kind = classify_error(exc)
    data = _load(settings)
    streak = data["streak"]
    error = f"{type(exc).__name__}: {exc}"
    if streak and not (kind == "credential" and streak["kind"] != "credential"):
        streak["runs"] = streak.get("runs", 1) + 1
        _save(settings, data)
        return kind, None
    alert = _add(data, kind, step, failure_message(kind), error)
    data["streak"] = {"kind": kind, "since": alert["at"], "runs": (streak or {}).get("runs", 0) + 1}
    _save(settings, data)
    return kind, alert


def on_stopped(settings: Settings, reason: str) -> dict:
    """The worker engaged the kill switch after too many failed runs."""
    return record(settings, "stopped", "worker", f"Steward stopped: {reason}. Fix the cause, then press Resume.")


def on_success(settings: Settings) -> dict | None:
    """A run went through. After a failure streak, record one `recovered` alert for the digest."""
    data = _load(settings)
    streak = data["streak"]
    if not streak:
        return None
    runs = streak.get("runs", 1)
    alert = _add(data, "recovered", "run",
                 f"Runs work again after {runs} failed run{'s' if runs != 1 else ''} (since {streak['since']}).")
    alert["in_digest"] = False
    data["streak"] = None
    _save(settings, data)
    return alert


def current(settings: Settings) -> dict | None:
    """What the banner shows: an open failure streak, else a sign-in that expires soon."""
    data = _load(settings)
    if data["streak"]:
        for alert in reversed(data["alerts"]):
            if alert["kind"] in ("credential", "transient", "stopped"):
                return _shown(alert)
    left = sign_in_days_left(settings)
    if left is not None and _warn_due(left):
        return {"at": _iso(_now()), "kind": "sign_in", "step": "sign-in check", "message": sign_in_message(left)}
    return None


# ---- the digest

def digest_lines(settings: Settings, now: datetime | None = None) -> list[str]:
    lines = [a["message"] for a in _load(settings)["alerts"] if a["kind"] == "recovered" and a.get("in_digest") is False]
    left = sign_in_days_left(settings, now)
    if left is not None and _warn_due(left):
        lines.append(sign_in_message(left))
    return lines


def mark_in_digest(settings: Settings, upto: str = "") -> None:
    """The digest went out: its notes are not repeated. `upto` (a queued digest's time) leaves out alerts
    recorded after the digest was written, so they wait for the next one."""
    data = _load(settings)
    changed = False
    limit = datetime.fromisoformat(upto) if upto else None
    for alert in data["alerts"]:
        if limit is not None and datetime.fromisoformat(alert["at"]) > limit:
            continue
        if alert.get("in_digest") is False:
            alert["in_digest"] = True
            changed = True
    if changed:
        _save(settings, data)


# ---- the sign-in clock

def _warn_due(left: int | None) -> bool:
    """From day 5 of the 7: the sign-in is close enough to its end to say so."""
    return left is not None and left <= SIGN_IN_DAYS - SIGN_IN_WARN_DAYS


def record_sign_in(settings: Settings, when: datetime | None = None, source: str = "auth") -> None:
    write_private_atomic(settings.state_dir / SIGNED_IN_FILE,
                         json.dumps({"at": _iso(when or _now()), "source": source}))


def forget_sign_in(settings: Settings) -> None:
    (settings.state_dir / SIGNED_IN_FILE).unlink(missing_ok=True)


def _sign_in_record(settings) -> dict:
    try:
        data = json.loads((settings.state_dir / SIGNED_IN_FILE).read_text())
        datetime.fromisoformat(data["at"])
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def signed_in_at(settings: Settings) -> datetime | None:
    """When `auth` last ran. For a token made before this was recorded, the token file's time is used instead
    and kept from then on. That fallback is an estimate: every refresh rewrites the token file, so its time
    is the last refresh, not the sign-in, and the real sign-in may be older than it says."""
    if not settings.google_token_path.exists():
        return None
    data = _sign_in_record(settings)
    if data:
        return datetime.fromisoformat(data["at"])
    when = datetime.fromtimestamp(settings.google_token_path.stat().st_mtime, timezone.utc)
    record_sign_in(settings, when, source="token_file")
    return when


def refreshed(settings: Settings, now: datetime | None = None) -> bool:
    """A refresh just worked. If the sign-in is already older than SIGN_IN_DAYS, the app is not in Google's
    testing mode (its refresh tokens do not end after 7 days): record that, and stop warning for this sign-in.
    Returns True when it was recorded now. A new `auth` starts the clock again."""
    if settings.mode != "gmail":
        return False
    when = signed_in_at(settings)
    data = _sign_in_record(settings)
    if when is None or not data or data.get("outlived_at"):
        return False
    now = now or _now()
    if now - when < timedelta(days=SIGN_IN_DAYS):
        return False
    write_private_atomic(settings.state_dir / SIGNED_IN_FILE, json.dumps({**data, "outlived_at": _iso(now)}))
    return True


def sign_in_days_left(settings: Settings, now: datetime | None = None) -> int | None:
    """Days until a testing-mode sign-in ends, or None: not Gmail, no token, or a sign-in that already
    outlived 7 days (a production app, whose sign-in does not end on a clock)."""
    if settings.mode != "gmail":
        return None
    when = signed_in_at(settings)
    if when is None or _sign_in_record(settings).get("outlived_at"):
        return None
    left = (when + timedelta(days=SIGN_IN_DAYS) - (now or _now())).total_seconds()
    return max(0, math.ceil(left / 86400))


def sign_in_message(days_left: int) -> str:
    if days_left <= 0:
        return f"Google sign-in has expired: run `{AUTH}`."
    return f"Google sign-in expires in {days_left} day{'s' if days_left != 1 else ''}: run `{AUTH}`."


def check_sign_in(settings: Settings, now: datetime | None = None) -> dict | None:
    """Before a live run: from day 5, record one sign-in alert per sign-in."""
    left = sign_in_days_left(settings, now)
    when = signed_in_at(settings)
    if left is None or when is None or not _warn_due(left):
        return None
    data = _load(settings)
    since = _iso(when)
    if data["warned_for"] == since:
        return None
    alert = _add(data, "sign_in", "sign-in check", sign_in_message(left), now=now)
    data["warned_for"] = since
    _save(settings, data)
    return alert
