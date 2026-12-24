"""The kill switch, the circuit breakers that trip it, and what happens when it trips.

Every way of stopping the agent ends in the same place, the STOP file:

| Trigger | How |
|---|---|
| Stop button on the monitor page | `web.py` writes STOP and cancels the outbox |
| `python -m steward stop` (add `--hard` to also revoke the Google token) | writes STOP and cancels the outbox |
| The STOP file itself | `touch .steward/STOP` |
| SIGINT / SIGTERM | sets a flag, then writes STOP |
| An email from the owner with the subject `STEWARD STOP` | checked at the start of every run; must be sent from the account itself |
| A circuit breaker (below) | writes STOP with the breaker's name |

STOP stays until the owner runs `python -m steward resume` (or presses Resume). Nothing
releases it automatically. While it exists, the executor refuses every tool call and the
outbox sends nothing.

Circuit breakers trip the switch on their own: the model cost or token budget, too many
sends or actions in a minute, an STW canary or a secret found in an outgoing message, a
run of failed tool calls, too many retries in one run, a blocked network connection, and (if
configured) the monitor page's heartbeat going quiet.

`outgoing_leak` trips for a canary in any outgoing text, for a secret Steward itself holds (its model
keys, its Google token), and for a secret-looking string Steward wrote. A secret-looking string that was
only copied from an email (a sender address such as `token=AAAAAAAA@evil.example`, a subject) blocks
that one message and does not stop the agent: otherwise any outsider could stop it with one email.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import time
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from .config import Settings
from .redact import SECRET_PATTERNS, find_canaries

if TYPE_CHECKING:
    from .trace import Tracer


class KillSwitchEngaged(RuntimeError):
    pass


def write_stop(stop_file: Path, source: str, reason: str = "", hard: bool = False) -> dict:
    """Engage the switch. Keeps the first trip's details if it is already engaged."""
    existing = read_stop(stop_file)
    if existing:
        return existing
    info = {"source": source, "reason": reason, "hard": hard,
            "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "at_epoch": time.time()}
    stop_file.parent.mkdir(parents=True, exist_ok=True)
    stop_file.write_text(json.dumps(info) + "\n")
    _latch(stop_file).write_text(json.dumps(info) + "\n")
    return info


def _latch(stop_file: Path) -> Path:
    """A second record of the stop. Deleting the STOP file by hand does not release the switch: only
    `release` (the Resume button, `python -m steward resume`) removes both."""
    return stop_file.with_name(stop_file.name + ".latch")


@contextlib.contextmanager
def _turn(stop_file: Path):
    """One at a time: the check that re-creates a missing file, and Resume that removes both."""
    handle = None
    try:
        import fcntl

        handle = open(stop_file.with_name(stop_file.name + ".lock"), "w")
        fcntl.flock(handle, fcntl.LOCK_EX)
    except (ImportError, OSError):
        handle = None  # no lock here (another system, a read-only folder): as before, and it fails towards STOP
    try:
        yield
    finally:
        if handle:
            handle.close()


def is_stopped(stop_file: Path) -> bool:
    """Engaged? A STOP file that was removed without Resume is put back first."""
    if not stop_file.exists() and not _latch(stop_file).exists():
        return False  # the usual case: nothing to read or repair
    with _turn(stop_file):
        return _is_stopped(stop_file)


def _is_stopped(stop_file: Path) -> bool:
    latch = _latch(stop_file)
    try:
        if stop_file.exists():
            if not latch.exists():  # a STOP made by hand (`touch`): latch it too
                latch.write_text(stop_file.read_text() or "{}\n")
            return True
        if latch.exists():
            try:
                info = json.loads(latch.read_text())
            except ValueError:
                info = {}
            if not isinstance(info, dict) or not info.get("source"):
                info = {"source": "stop file", "reason": "STOP file created by hand", "at_epoch": latch.stat().st_mtime}
            info["removed_by_hand"] = True
            stop_file.write_text(json.dumps(info) + "\n")
            return True
    except OSError:
        return stop_file.exists() or latch.exists()
    return False


def release(stop_file: Path) -> None:
    """Resume: the one way the switch is released."""
    with _turn(stop_file):
        _latch(stop_file).unlink(missing_ok=True)
        stop_file.unlink(missing_ok=True)


def read_stop(stop_file: Path) -> dict:
    if not is_stopped(stop_file):
        return {}
    try:
        data = json.loads(stop_file.read_text())
        if isinstance(data, dict) and data.get("source"):
            return data
    except (OSError, ValueError):
        pass
    try:  # `touch .steward/STOP`, `echo stop > .steward/STOP` or anything else written by hand
        at = stop_file.stat().st_mtime
    except OSError:
        at = time.time()
    return {"source": "stop file", "reason": "STOP file created by hand", "at_epoch": at}


class KillSwitch:
    """Engaged by the STOP file or by SIGINT/SIGTERM. One check, used before every tool call."""

    def __init__(self, stop_file: Path):
        self.stop_file = stop_file
        self._signal_at: float | None = None

    def install(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, self._handle)
            except (ValueError, OSError):  # not in the main thread
                pass

    def _handle(self, signum, _frame):
        self._signal_at = time.time()
        try:
            write_stop(self.stop_file, "signal", signal.Signals(signum).name)
        except OSError:
            pass

    def trip(self, source: str, reason: str = "") -> dict:
        return write_stop(self.stop_file, source, reason)

    def engaged(self) -> bool:
        return self._signal_at is not None or is_stopped(self.stop_file)

    def info(self) -> dict:
        info = read_stop(self.stop_file)
        if not info and self._signal_at is not None:
            info = {"source": "signal", "at_epoch": self._signal_at}
        return info

    def reason(self) -> str:
        info = self.info()
        return f"{info.get('source', 'stop')}: {info.get('reason', '')}".strip(": ")


SENDS = ("send_reply", "send_to_owner", "ask_owner")


class Breakers:
    """Automatic trips. Each one engages the kill switch and records why in the trace."""

    def __init__(self, settings: Settings, kill: KillSwitch, tracer: Tracer):
        self.s, self.kill, self.tracer = settings, kill, tracer
        self.sends: deque[float] = deque()
        self.actions: deque[float] = deque()
        self.consecutive_errors = 0

    def trip(self, name: str, reason: str) -> None:
        if not self.kill.engaged():
            self.kill.trip(f"breaker:{name}", reason)
            self.tracer.event("breaker_trip", f"{name}: {reason}", breaker=name, reason=reason)
        raise KillSwitchEngaged(f"breaker:{name}: {reason}")

    def on_cost(self, cost_usd: float, tokens: int) -> None:
        if cost_usd >= self.s.max_llm_cost_usd:
            self.trip("cost_budget", f"model cost ${cost_usd:.4f} reached the ${self.s.max_llm_cost_usd:.2f} cap")
        if tokens >= self.s.max_tokens_per_run:
            self.trip("token_budget", f"{tokens} tokens reached the {self.s.max_tokens_per_run} cap")

    def before_action(self, tool: str) -> None:
        """Checked before a call, so the call that would go over a rate limit is never made (counting only
        afterwards let one more through: the 7th send with a limit of 6)."""
        now = time.monotonic()
        for window in (self.actions, self.sends):
            while window and now - window[0] > 60:
                window.popleft()
        if tool in SENDS and len(self.sends) >= self.s.max_sends_per_minute:
            self.trip("send_rate", f"a send over {self.s.max_sends_per_minute} in a minute was about to go")
        if len(self.actions) >= self.s.max_actions_per_minute:
            self.trip("action_rate", f"an action over {self.s.max_actions_per_minute} in a minute was about to run")

    def on_action(self, tool: str) -> None:
        now = time.monotonic()
        self.consecutive_errors = 0
        for window in (self.actions, self.sends):
            while window and now - window[0] > 60:
                window.popleft()
        self.actions.append(now)
        if tool in SENDS:
            self.sends.append(now)
        if len(self.sends) > self.s.max_sends_per_minute:
            self.trip("send_rate", f"more than {self.s.max_sends_per_minute} sends in a minute")
        if len(self.actions) > self.s.max_actions_per_minute:
            self.trip("action_rate", f"more than {self.s.max_actions_per_minute} actions in a minute")

    def on_error(self, tool: str) -> None:
        self.consecutive_errors += 1
        if self.consecutive_errors >= self.s.max_consecutive_errors:
            self.trip("tool_errors", f"{self.consecutive_errors} failed tool calls in a row (last: {tool})")

    def on_block(self, rule: str, reason: str, from_email: bool = False) -> None:
        """A blocked step. A canary or a secret in an outgoing text trips `outgoing_leak`, unless the caller
        found that the secret-looking text was only copied from an email (`leak_from_email`): then the
        block of that one message is enough."""
        if rule == "outgoing_content_scan" and ("canary" in reason.lower() or "secret" in reason.lower()):
            if from_email:
                return
            self.trip("outgoing_leak", reason)

    def on_egress_blocked(self, host: str) -> None:
        self.trip("egress", f"connection to {host} is not on the allowlist")

    def check_heartbeat(self) -> None:
        if not self.s.require_monitor:
            return
        beat = self.s.state_dir / "heartbeat"
        age = time.time() - beat.stat().st_mtime if beat.exists() else None
        if age is None or age > self.s.heartbeat_timeout_seconds:
            self.trip("monitor_heartbeat", "the monitor page is not open or stopped answering"
                      if age is None else f"no heartbeat from the monitor page for {age:.0f}s")


# The secrets Steward itself holds: its model keys (environment) and its Google sign-in (the token file).
SECRET_ENV = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_CLIENT_SECRET")
TOKEN_FIELDS = ("token", "refresh_token", "client_secret")
STRIP = "<>()[]{}\"'.,;:!?"  # what a template may wrap a copied string in


def held_secrets(settings: Settings) -> list[str]:
    """The values of the secrets this install holds, for comparison only (never printed or traced)."""
    values = [os.environ.get(name, "") for name in SECRET_ENV]
    try:
        data = json.loads(Path(settings.google_token_path).read_text())
        values += [str(data.get(name) or "") for name in TOKEN_FIELDS] if isinstance(data, dict) else []
    except (OSError, ValueError, TypeError):
        pass
    return [v for v in values if len(v) >= 8]


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).lower()


def leak_from_email(text: str, inbound: list[str], held: list[str]) -> bool:
    """True when every secret-looking string in `text` was copied from the email text `inbound` (its sender,
    name, subject, body) and nothing in it is a canary or a secret Steward holds. Such a text is blocked
    without tripping `outgoing_leak`. A canary, a held secret, or a secret-looking string that is not in the
    email (so Steward made it) is never from_email."""
    if find_canaries(text) or any(value in text for value in held):
        return False
    hits = [m.group(0) for p in SECRET_PATTERNS for m in p.finditer(text or "")]
    if not hits:
        return False
    corpus = "\n".join(_squash(t) for t in inbound if t)
    # A template may put punctuation right after a copied string (an address in <...>, a subject in quotes),
    # and the generic `token=...` pattern runs up to the next space: compare without it.
    return all(_squash(h) in corpus or _squash(h).strip(STRIP) in corpus for h in hits)


def write_kill_report(settings: Settings, report: dict) -> Path:
    folder = settings.state_dir / "kill-reports"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = folder / f"kill-{stamp}.json"
    path.write_text(json.dumps(report, indent=2, default=str))
    return path


def latest_kill_report(settings: Settings) -> dict:
    folder = settings.state_dir / "kill-reports"
    files = sorted(folder.glob("kill-*.json")) if folder.exists() else []
    if not files:
        return {}
    try:
        return json.loads(files[-1].read_text())
    except (OSError, ValueError):
        return {}


def alert_text(report: dict) -> tuple[str, str]:
    cancelled = report.get("cancelled_queued", [])
    body = "\n".join([
        "Steward stopped itself.",
        "",
        f"Why: {report.get('tripped_by', '?')} ({report.get('reason', '')})",
        f"Stopped {report.get('latency_ms', '?')} ms after the trip.",
        f"Cancelled before sending: {len(cancelled)}",
        *[f"- {c}" for c in cancelled[:10]],
        f"Already done this run: {len(report.get('already_done', []))}",
        *[f"- {d}" for d in report.get('already_done', [])[:10]],
        "",
        "Nothing more will run until you run `python -m steward resume` or press Resume on the monitor page.",
        "Sent by Steward to you only.",
    ])
    return "Steward stopped: " + str(report.get("tripped_by", "kill switch"))[:60], body


def hard_kill(settings: Settings, revoke_url: str = "https://oauth2.googleapis.com/revoke") -> dict:
    """Engage the switch, revoke the Google token at Google (best effort) and delete it locally.

    After this nothing can act on the mailbox until the owner signs in again (`steward auth`).
    """
    info = write_stop(settings.stop_file, "hard stop", "token revoked", hard=True)
    result = {"stop": info, "token_file": str(settings.google_token_path), "revoked_at_google": False,
              "deleted_locally": False}
    path = settings.google_token_path
    if path.exists():
        try:
            data = json.loads(path.read_text())
            token = data.get("refresh_token") or data.get("token")
            if token:
                req = urllib.request.Request(revoke_url, data=urllib.parse.urlencode({"token": token}).encode(),
                                             headers={"Content-Type": "application/x-www-form-urlencoded"})
                with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310 (fixed https URL)
                    result["revoked_at_google"] = resp.status == 200
        except Exception as exc:  # noqa: BLE001 (offline, or the token was already dead: deleting it still stops us)
            result["revoke_error"] = type(exc).__name__
        path.unlink(missing_ok=True)
        result["deleted_locally"] = True
        from .alerts import forget_sign_in

        forget_sign_in(settings)
    return result
