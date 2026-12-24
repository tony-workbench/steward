"""Retries with bounded exponential backoff and full jitter, a per-call timeout, and a budget.

`Resilient` wraps the Gmail and Calendar backends. Every call:

- runs under the per-call timeout (`CALL_TIMEOUT_SECONDS`: the Google client's own socket timeout
  in Gmail mode, a watchdog thread in mock mode);
- is retried only when the error is one that can pass by itself: HTTP 408/429/500/502/503/504,
  a timeout, a dropped or refused connection. A 400, 403, 404 or a programming error is raised
  at once. A 429's Retry-After is honoured (up to the cap);
- waits `random(0, min(cap, base * 2^attempt))` between attempts (full jitter), at most
  `RETRY_ATTEMPTS` attempts in all;
- before it repeats a send, asks Gmail whether the last attempt got through after all (its
  idempotency key, see journal.py), so a lost answer never becomes a second email;
- counts against `MAX_RETRIES_PER_RUN`; going over trips the `retries` breaker, which engages
  the kill switch. A call that still fails is reported to the executor, which counts it towards
  the consecutive-errors breaker and stops that plan cleanly.

Each retry is a `retry` event in the trace. The kill switch is checked before every wait.
"""

from __future__ import annotations

import random
import threading
import time
from typing import TYPE_CHECKING, Callable, TypeVar

if TYPE_CHECKING:
    from .config import Settings
    from .safety import Breakers, KillSwitch
    from .trace import Tracer

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
SENDS = {"send_reply", "send_to_owner"}


def status_of(exc: BaseException) -> int | None:
    status = getattr(exc, "status", None)
    if status is None and getattr(exc, "resp", None) is not None:  # googleapiclient HttpError
        status = getattr(getattr(exc, "resp", None), "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def retryable(exc: BaseException) -> bool:
    if not isinstance(exc, Exception):
        return False  # a crash or Ctrl-C is never retried
    status = status_of(exc)
    if status is not None:
        return status in RETRYABLE_STATUS
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return type(exc).__name__ in ("ServerNotFoundError", "RemoteDisconnected", "IncompleteRead")


def retry_after(exc: BaseException) -> float:
    """The seconds the answer's Retry-After asks for (a Google client error or a urllib one), else 0."""
    value = getattr(exc, "retry_after", 0.0)
    headers = getattr(exc, "resp", None) or getattr(exc, "headers", None)
    if not value and headers is not None:
        try:
            value = float(headers.get("retry-after", 0))
        except (TypeError, ValueError, AttributeError):
            value = 0.0
    return float(value or 0.0)


T = TypeVar("T")


def with_timeout(fn: Callable[[], T], seconds: float) -> T | None:
    """Run fn, giving up after `seconds`. The abandoned call may still land: that is what the keys are for."""
    if not seconds or seconds <= 0:
        return fn()
    box: dict = {}

    def target():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 (handed back to the caller's thread)
            box["error"] = exc

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise TimeoutError(f"no answer in {seconds:g}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


class RetryBudget:
    def __init__(self, limit: int):
        self.limit, self.used = limit, 0


class Resilient:
    def __init__(self, inner: object, settings: Settings, tracer: Tracer, kill: KillSwitch,
                 breakers: Breakers | None = None, budget: RetryBudget | None = None,
                 sleep: Callable[[float], None] = time.sleep, rand: Callable[[], float] = random.random,
                 watchdog: bool | None = None):
        self._inner, self._s, self._tracer, self._kill, self._breakers = inner, settings, tracer, kill, breakers
        self._budget = budget or RetryBudget(settings.max_retries_per_run)
        self._sleep, self._rand = sleep, rand
        # Gmail mode: the client's socket timeout does it. Mock mode: a watchdog thread.
        self._watchdog = settings.mode != "gmail" if watchdog is None else watchdog

    @property
    def inner(self) -> object:
        return self._inner

    def around(self, other: object) -> "Resilient":
        """The same retries, timeouts, breakers and retry budget around another backend object."""
        return Resilient(other, self._s, self._tracer, self._kill, self._breakers, self._budget, self._sleep,
                         self._rand, self._watchdog)

    def __getattr__(self, name):
        target = getattr(self._inner, name)
        if not callable(target) or name.startswith("_"):
            return target

        def call(*args, **kwargs):
            return self._call(name, target, args, kwargs)

        return call

    def _call(self, name, target, args, kwargs):
        from .safety import KillSwitchEngaged

        s = self._s
        attempts = max(1, s.retry_attempts)
        timeout = s.call_timeout_seconds if self._watchdog else 0
        key = kwargs.get("key", "") if name in SENDS else ""
        for attempt in range(attempts):
            try:
                return with_timeout(lambda: target(*args, **kwargs), timeout)
            except Exception as exc:
                if not retryable(exc) or attempt + 1 >= attempts:
                    raise
                if key:  # did that send get through even though the answer was lost?
                    try:
                        hit = getattr(self._inner, "find_sent")(key)  # noqa: B009 (the wrapped backend is any object)
                    except Exception:  # noqa: BLE001 (could not look: send it again under the same key)
                        hit = None
                    if hit:
                        self._tracer.event("reconcile", f"{name}: the earlier attempt had gone out; not sent again",
                                           key=key, outcome="landed", result=hit)
                        return {**hit, "already_sent": True}
                self._budget.used += 1
                if self._budget.used > self._budget.limit:
                    reason = f"more than {self._budget.limit} retries in one run (last: {name})"
                    if self._breakers is not None:
                        self._breakers.trip("retries", reason)
                    raise
                delay = self._rand() * min(s.retry_cap_seconds, s.retry_base_seconds * (2 ** attempt))
                wait = max(delay, min(retry_after(exc), s.retry_cap_seconds))
                status = status_of(exc)
                self._tracer.event("retry", f"{name}: {type(exc).__name__}{f' {status}' if status else ''}; "
                                   f"attempt {attempt + 2} of {attempts} in {wait:.2f}s",
                                   tool=name, error=type(exc).__name__, status=status, attempt=attempt + 1,
                                   wait_seconds=round(wait, 3))
                if self._kill.engaged():
                    raise KillSwitchEngaged(self._kill.reason()) from None
                self._sleep(wait)
                if self._kill.engaged():
                    raise KillSwitchEngaged(self._kill.reason()) from None
        raise AssertionError("unreachable")
