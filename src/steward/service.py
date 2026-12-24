"""The long-running backend: `python -m steward serve`.

One process, three parts:

- the **worker** runs the agent (`agent.run_once`) on a schedule in the main thread, so the
  kill switch's signal handlers work exactly as in `run`;
- the **database** (store.py) is brought up to date after every run and before the API answers;
- the **API and monitor page** (api.py, web.py) run in a background thread on 127.0.0.1.

How the worker behaves:

| Situation | What it does |
|---|---|
| Every `POLL_SECONDS` | one run: owner answers, negotiations, follow-ups, new mail, then the outbox |
| `POST /api/v1/runs` (or Run now on the page) | a run straight away, unless the kill switch is on |
| A queued send comes due or is undone | wakes up and handles it, not at the next poll |
| A run fails (Gmail unreachable...) | backs off 2x, 4x, 8x, 16x the interval; after five failures in a row it engages the kill switch itself, so a broken setup cannot loop, and waits for Resume |
| Google refuses the sign-in (`invalid_grant`, revoked, 401) | no retry: the kill switch goes on at once and the alert says to run `python -m steward auth` |
| Any failure streak, and the first run that works after it | one alert each in `.steward/alerts.json` (alerts.py), shown on the page; the recovery also goes in the next digest |
| Before a run with Gmail | a sign-in older than 5 days is warned about; the token is refreshed first, so a dead sign-in stops the worker before any mail is read |
| Stop (page, API, `steward stop`, a breaker, the STOP email) | the run in progress stops and cancels what is queued, as in `run`; the worker then **pauses** and the API stays up, so you can see what happened and press Resume |
| Ctrl-C or SIGTERM | the same stop, then the process exits. The STOP file stays, so the next `serve` starts paused: nothing restarts by itself |
| Another `serve` or `run` on the same state folder | refused at start (an exclusive lock on `.steward/agent.lock`), so two agents never work one mailbox |

The database is a read model built from the traces and the state folder; the worker never
reads it to decide anything. If it cannot be written, the worker logs that and carries on.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, TextIO
from zoneinfo import ZoneInfo

from . import alerts
from .config import Settings
from .safety import KillSwitch, is_stopped, read_stop, write_stop

if TYPE_CHECKING:
    from .store import Store

MAX_FAILURES = 5


class AlreadyRunning(RuntimeError):
    pass


class AgentLock:
    """An exclusive lock on `.steward/agent.lock`, held for as long as an agent process works this
    state folder. The operating system releases it if the process dies, so a crash never leaves a
    stale lock behind."""

    def __init__(self, state_dir: Path):
        self.path = state_dir / "agent.lock"
        self._fh: TextIO | None = None

    def acquire(self, what: str) -> "AgentLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        try:
            if sys.platform == "win32":  # pragma: no cover (the demo machine is a Mac; CI is Linux)
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.seek(0)
            holder = fh.read().strip()
            fh.close()
            raise AlreadyRunning(f"another Steward is already working this state folder ({holder or 'unknown'})") from None
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"pid": os.getpid(), "what": what,
                             "since": datetime.now(timezone.utc).isoformat(timespec="seconds")}) + "\n")
        fh.flush()
        self._fh = fh
        return self

    def release(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.release()


class Worker:
    """Runs the agent on a schedule; the API asks it for its status and for an extra run."""

    def __init__(self, settings: Settings, store: Store | None = None, echo: TextIO | None = None,
                 run_fn: Callable | None = None, clock: Callable[[], float] = time.time):
        self.settings = settings
        self.store = store
        self.echo = echo
        self._run_fn = run_fn
        self._clock = clock
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self.started_at = clock()
        self._born = time.time()  # wall clock, to tell this process's own Ctrl-C from one left by an earlier process
        self.state = "starting"
        self.runs = 0
        self.failures = 0
        self.last_run: dict = {}
        self.last_error = ""
        self.next_run_at: float | None = None
        self.sync_error = ""
        self.shutdown = False

    # ---- what the API calls

    def request_run(self) -> tuple[bool, str]:
        if is_stopped(self.settings.stop_file):
            return False, "the kill switch is engaged; resume first"
        if self.state == "running":
            self._wake.set()  # the next run starts as soon as this one ends
            return False, "a run is in progress; the next one starts when it ends"
        self._wake.set()
        return True, "a run starts now"

    def poke(self) -> None:
        """Something changed (resume, undo): look again now rather than at the next poll."""
        self._wake.set()

    def status(self) -> dict:
        with self._lock:
            return {"state": self.state, "pid": os.getpid(),
                    "started_at": _iso(self.started_at), "uptime_s": round(self._clock() - self.started_at),
                    "runs": self.runs, "consecutive_failures": self.failures, "last_error": self.last_error,
                    "last_run": dict(self.last_run), "next_run_at": _iso(self.next_run_at) if self.next_run_at else None,
                    "poll_seconds": self.settings.poll_seconds, "database_error": self.sync_error}

    # ---- the loop (main thread)

    def _set(self, **fields) -> None:
        with self._lock:
            for key, value in fields.items():
                setattr(self, key, value)

    def _sync(self) -> None:
        if self.store is None:
            return
        try:
            self.store.sync(self.settings)
            self._set(sync_error="")
        except Exception as exc:  # noqa: BLE001 (the database is a read model: a failure here never stops the agent)
            self._set(sync_error=f"{type(exc).__name__}: {exc}")
            print(f"database sync failed ({type(exc).__name__}: {exc}); the agent carries on",
                  file=self.echo or sys.stderr)

    def _digest_due(self) -> bool:
        s = self.settings
        from .agent import digest_day
        from .clock import now_utc

        local = now_utc().astimezone(ZoneInfo(s.timezone))
        last = s.state_dir / "last_digest"
        return local.hour >= s.digest_hour and (not last.exists() or last.read_text() != digest_day(s))

    def _preflight(self) -> None:
        """With Gmail: warn about an ageing sign-in, then refresh the token so a dead one fails here."""
        if self.settings.mode != "gmail" or is_stopped(self.settings.stop_file):
            return  # a stopped run only cancels what is queued; let it try
        from . import backends

        try:
            backends.refresh_google_token(self.settings)
        except Exception as exc:
            alerts.check_sign_in(self.settings)
            alerts.failed_at(exc, "sign-in check")
            raise
        alerts.refreshed(self.settings)  # still working after day 7: not a testing app, no more warnings
        alerts.check_sign_in(self.settings)

    def _run(self) -> dict:
        from .agent import run_once

        run_fn = self._run_fn or run_once
        self._set(state="running", next_run_at=None)
        kind = ""
        try:
            self._preflight()
            summary = run_fn(self.settings, echo=self.echo, with_digest=self._digest_due(), wait_outbox=False)
            if summary.get("status") == "ok":  # a killed run did not show that runs work again
                self._set(failures=0, last_error="")
                alerts.on_success(self.settings)
        except Exception as exc:  # noqa: BLE001 (e.g. Gmail unreachable; the trace has the error)
            summary = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            kind, _ = alerts.on_failure(self.settings, exc, getattr(exc, "steward_step", ""))
            self._set(failures=self.failures + 1, last_error=summary["error"])
            print(f"run failed ({summary['error']}); "
                  + ("Google refused the sign-in, stopping" if kind == "credential" else "backing off"),
                  file=self.echo or sys.stderr)
        self._set(runs=self.runs + 1, last_run={
            "status": summary.get("status"), "emails": summary.get("emails", 0),
            "trace": Path(summary["trace"]).name if summary.get("trace") else "",
            "ended_at": _iso(self._clock())})
        self._sync()
        if kind == "credential":
            write_stop(self.settings.stop_file, "worker",
                       f"Google refused the sign-in; run `{alerts.AUTH}`, then Resume")
        elif self.failures >= MAX_FAILURES:
            reason = f"{MAX_FAILURES} failed runs in a row; check the newest trace"
            write_stop(self.settings.stop_file, "worker", reason)
            alerts.on_stopped(self.settings, reason)
        return summary

    def _due_soon(self) -> bool:
        from .outbox import Outbox

        outbox = Outbox(self.settings.state_dir)
        now = datetime.now(timezone.utc)
        return any(outbox.cancel_requested(b["id"]) or datetime.fromisoformat(b["due_at"]) <= now
                   for b in outbox.queued())

    def loop(self, max_runs: int | None = None, tick: float = 0.2) -> str:
        """Run until a signal (or `max_runs`, for tests). Returns why it ended."""
        from .outbox import Outbox

        kill = KillSwitch(self.settings.stop_file)
        kill.install()
        self._sync()
        outbox = Outbox(self.settings.state_dir)
        cancelled_once = False
        while not self.shutdown:
            if max_runs is not None and self.runs >= max_runs:
                return "max_runs"
            stop = read_stop(self.settings.stop_file)
            if stop.get("source") == "signal" and float(stop.get("at_epoch") or 0) >= self._born:
                if outbox.queued():
                    self._run()  # the run sees the switch at once and cancels what is queued
                self._set(state="stopped")
                return "signal"
            if stop:
                if outbox.queued() and not cancelled_once:
                    cancelled_once = True
                    self._run()  # cancel what is still waiting to go out, then pause
                    continue
                self._set(state="paused", next_run_at=None)
                self._wake.clear()
                self._wake.wait(timeout=1.0)
                continue
            cancelled_once = False
            self._wake.clear()  # a wake that comes during the run (a drag, an answer) starts the next run at once
            self._run()
            if read_stop(self.settings.stop_file):
                continue
            wait = self.settings.poll_seconds * (2 ** min(self.failures, 4))
            self._set(state="backing_off" if self.failures else "idle", next_run_at=self._clock() + wait)
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline and not self.shutdown:
                if self._wake.wait(timeout=tick):
                    break
                if is_stopped(self.settings.stop_file) or self._due_soon():
                    break
        self._set(state="stopped")
        return "shutdown"


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


def serve(settings: Settings, port: int = 8765, worker: bool = True, echo: TextIO | None = sys.stdout,
          max_runs: int | None = None) -> int:
    """`python -m steward serve`: lock, database, API in the background, worker in the foreground."""
    from .store import Store
    from .web import serve as serve_http

    lock = AgentLock(settings.state_dir)
    if worker:
        try:
            lock.acquire("serve")
        except AlreadyRunning as exc:
            print(str(exc), file=sys.stderr)
            return 3
    store = Store.for_settings(settings)
    w = Worker(settings, store, echo=echo)
    server, url = serve_http(settings, port=port, background=True, store=store, worker=w if worker else None)
    from .api import token_source

    print(f"Steward backend: {server.link}  (API: {url}api/v1/, token: {token_source(settings)})", file=sys.stderr, flush=True)
    left = read_stop(settings.stop_file)
    if worker and left:  # e.g. the Ctrl-C that ended the last session: it stays on until someone resumes
        print(f"The kill switch is on ({left.get('source', '?')}: {left.get('reason', '')}). Nothing runs until you press "
              "Resume on the page or run `python -m steward resume`.", file=sys.stderr, flush=True)
    try:
        if worker:
            reason = w.loop(max_runs=max_runs)
            print(f"worker ended ({reason}).", file=sys.stderr)
        else:
            store.sync(settings)
            print("read-only: no worker; the API serves the database and the state folder. Ctrl-C to quit.",
                  file=sys.stderr, flush=True)
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        w.shutdown = True
        server.shutdown()
        server.server_close()
        try:
            store.sync(settings)
        except Exception:  # noqa: BLE001 (best effort on the way out)
            pass
        lock.release()
    return 0
