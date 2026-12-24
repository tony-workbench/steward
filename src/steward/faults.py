"""Fault injection for the mock Gmail and Calendar backends (mock mode only).

A `FaultPlan` is a list of rules. Each rule names a backend method (or "*"), when to fire
(skip the first `after` matching calls) and what to do:

- `429`, `500`, `503`: an HTTP error the API could return (429 carries Retry-After);
- `timeout`: the call does not answer (raised before it reaches the backend);
- `hang`: the call blocks for `seconds`, so the per-call timeout has to cut it off;
- `lost_response`: the call goes through, then the connection drops before the answer;
- `network`: the connection is refused;
- `fatal`: a 400 that no retry will fix;
- `crash`: the process dies here (`InjectedCrash`, a BaseException nothing in the agent catches),
  with `point` "before" (the call never reaches the backend) or "after" (it landed, the result
  was never recorded);
- `stop`: the owner presses Stop at this point (the kill switch file is written).

The executor also calls `point("after_record", tool)` once the journal has the result, so a crash
can be placed after the record and before the next step. `python -m steward chaos` and
tests/test_chaos.py use this to crash at every side-effect boundary of a run.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

MUTATING = {"send_reply", "send_to_owner", "add_label", "archive", "mark_processed", "create_event",
            "update_event", "delete_event", "place_hold", "confirm_hold", "release_hold", "add_work_block"}


class InjectedCrash(BaseException):
    """Stands in for the process being killed. BaseException, so no `except Exception` hides it."""


class TransientError(Exception):
    def __init__(self, status: int, retry_after: float = 0.0):
        super().__init__(f"HTTP {status} (injected)")
        self.status = status
        self.retry_after = retry_after


@dataclass
class Rule:
    method: str
    kind: str
    after: int = 0  # matching calls to let through first
    times: int = 1  # how many matching calls to hit (0 = every one after `after`)
    point: str = "before"  # crash/stop: "before" or "after" the backend call
    seconds: float = 2.0  # hang
    seen: int = 0
    fired: int = 0

    def matches(self, method: str, point: str) -> bool:
        if self.method not in ("*", method):
            return False
        if self.kind in ("crash", "stop") and self.point != point:
            return False
        if self.kind not in ("crash", "stop", "lost_response") and point != "before":
            return False
        if self.kind == "lost_response" and point != "after":
            return False
        return True


@dataclass
class FaultPlan:
    rules: list[Rule] = field(default_factory=list)
    stop_file: Path | None = None
    log: list[str] = field(default_factory=list)  # every mutating call that reached a backend, in order
    after_stop: list[str] = field(default_factory=list)  # mutating calls made after Stop was pressed
    stopped: bool = False

    def fire(self, method: str, point: str) -> None:
        for rule in self.rules:
            if not rule.matches(method, point):
                continue
            rule.seen += 1
            if rule.seen <= rule.after or (rule.times and rule.fired >= rule.times):
                continue
            rule.fired += 1
            self._act(rule, method, point)

    def _act(self, rule: Rule, method: str, point: str) -> None:
        kind = rule.kind
        if kind in ("429", "500", "502", "503", "504"):
            raise TransientError(int(kind), retry_after=0.01 if kind == "429" else 0.0)
        if kind == "fatal":
            raise TransientError(400)
        if kind == "timeout":
            raise TimeoutError(f"{method}: no answer (injected)")
        if kind == "lost_response":
            raise ConnectionResetError(f"{method}: connection dropped after the request was sent (injected)")
        if kind == "network":
            raise ConnectionRefusedError(f"{method}: connection refused (injected)")
        if kind == "hang":
            time.sleep(rule.seconds)
            return
        if kind == "crash":
            raise InjectedCrash(f"process killed {point} {method}")
        if kind == "stop":
            self.press_stop(f"Stop pressed {point} {method} (injected)")

    def press_stop(self, reason: str) -> None:
        from .safety import KillSwitch

        self.stopped = True
        if self.stop_file is not None:
            KillSwitch(self.stop_file).trip("chaos", reason)


ACTIVE: FaultPlan | None = None


def activate(plan: FaultPlan | None) -> None:
    global ACTIVE
    ACTIVE = plan


def point(name: str, tool: str) -> None:
    """A boundary inside the executor (after the journal recorded a result)."""
    if ACTIVE is not None:
        ACTIVE.fire(f"{name}:{tool}", "before")


class Faulty:
    """Wraps a backend; every call passes through the active plan's rules."""

    def __init__(self, inner: object, plan: FaultPlan):
        self._inner, self._plan = inner, plan

    def __getattr__(self, name):
        target = getattr(self._inner, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            plan = self._plan
            plan.fire(name, "before")
            result = target(*args, **kwargs)
            if name in MUTATING:
                plan.log.append(name)
                if plan.stopped:
                    plan.after_stop.append(name)
            plan.fire(name, "after")
            return result

        return call
