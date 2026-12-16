"""Per-run JSONL trace and the live console monitor.

Every run writes traces/run-<id>.jsonl. One line per event: what the agent saw,
what it decided, which tool it called with which arguments, and what came back.
The file is append-only and flushed after each line, so `steward monitor` can
follow it live and `steward replay` can rebuild the run afterwards.

The lines are hash-chained: each record carries `prev_hash` (the previous record's hash,
64 zeros for the first) and `hash`, the SHA-256 of the record without its own `hash`, in
canonical JSON. Changing, removing or reordering any line breaks every hash after it, which
`steward replay --check` reports. When the run ends, traces/run-<id>.summary.json records the
final hash and the counts, so a truncated trace (lines cut off the end) is caught too.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from .redact import redact
from .private import append_private, private_dir, write_private

GENESIS = "0" * 64


def canonical(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def record_hash(record: dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()


def verify_chain(events: list[dict[str, Any]], summary: dict | None = None) -> tuple[bool | None, list[str]]:
    """(True, []) if every hash holds; (None, [...]) for an older trace without hashes."""
    if not events or "hash" not in events[0]:
        return None, ["this trace predates the hash chain; it cannot be verified"]
    problems, prev = [], GENESIS
    for i, event in enumerate(events):
        if event.get("prev_hash") != prev:
            problems.append(f"line {i + 1} (seq {event.get('seq')}): prev_hash does not match the line before it")
        if record_hash(event) != event.get("hash"):
            problems.append(f"line {i + 1} (seq {event.get('seq')}): contents changed after it was written")
        if event.get("seq") != i + 1:
            problems.append(f"line {i + 1}: sequence number {event.get('seq')} out of order (line removed or moved)")
        prev = event.get("hash", "")
    if summary:
        if summary.get("final_hash") != prev:
            problems.append("the last line's hash differs from the one recorded when the run ended (lines cut off?)")
        if summary.get("events") != len(events):
            problems.append(f"the run ended with {summary.get('events')} lines; the trace now has {len(events)}")
    return not problems, problems

ICONS = {
    "run_start": "▶",
    "email_seen": "✉",
    "signals": "⚑",
    "llm_call": "◆",
    "decision": "→",
    "tool_call": "⚙",
    "tool_result": "✓",
    "guardrail_block": "⛔",
    "cancelled": "✖",
    "kill_switch": "■",
    "error": "!",
    "queued": "⏳",
    "sent": "➤",
    "undo": "↶",
    "owner_question": "?",
    "question_waiting": "⏸",
    "owner_answer": "☑",
    "owner_ask": "¿",
    "run_end": "■",
}


def format_event(event: dict[str, Any]) -> str:
    kind = event.get("type", "?")
    icon = ICONS.get(kind, "·")
    step = event.get("step", "")
    cost = event.get("cost_usd_total")
    head = f"{event.get('seq', 0):>4} {icon} {kind:<15} {step:<22}"
    detail = event.get("summary") or ""
    tail = f"  [${cost:.4f}]" if isinstance(cost, (int, float)) else ""
    return f"{head} {detail}{tail}"


class Tracer:
    def __init__(self, trace_dir: Path, echo: TextIO | None = sys.stdout, run_id: str | None = None):
        private_dir(trace_dir)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.run_id = run_id or f"{stamp}-{uuid.uuid4().hex[:6]}"
        self.path = trace_dir / f"run-{self.run_id}.jsonl"
        self._fh = append_private(self.path)
        self._echo = echo
        self.seq = 0
        self.cost_usd = 0.0
        self.tokens_in = 0
        self.tokens_out = 0
        self.tool_calls = 0
        self.step = "start"
        self.prev_hash = GENESIS
        self.counts: dict[str, int] = {}

    def set_step(self, step: str) -> None:
        self.step = step

    def add_cost(self, usd: float, tokens_in: int, tokens_out: int) -> None:
        self.cost_usd += usd
        self.tokens_in += tokens_in
        self.tokens_out += tokens_out

    def event(self, kind: str, summary: str = "", **data: Any) -> dict[str, Any]:
        self.seq += 1
        if kind == "tool_call":
            self.tool_calls += 1
        record = {
            "seq": self.seq,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "mono": round(time.monotonic(), 3),
            "run_id": self.run_id,
            "type": kind,
            "step": self.step,
            "summary": redact(summary),
            "cost_usd_total": round(self.cost_usd, 6),
            "tool_calls_total": self.tool_calls,
            **{k: _jsonable(v) for k, v in data.items()},
            "prev_hash": self.prev_hash,
        }
        record = json.loads(json.dumps(record, ensure_ascii=False, default=str))  # hash exactly what is stored
        record["hash"] = record_hash(record)
        self.prev_hash = record["hash"]
        self.counts[kind] = self.counts.get(kind, 0) + 1
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._fh.flush()
        if self._echo is not None:
            print(format_event(record), file=self._echo, flush=True)
        return record

    @property
    def summary_path(self) -> Path:
        return self.path.with_name(self.path.name.replace(".jsonl", ".summary.json"))

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()
            write_private(self.summary_path, json.dumps({
                "run_id": self.run_id, "trace": self.path.name, "events": self.seq, "final_hash": self.prev_hash,
                "hash_algorithm": "sha256 over canonical JSON, chained by prev_hash", "counts": self.counts,
                "cost_usd": round(self.cost_usd, 6), "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
                "tool_calls": self.tool_calls,
                "closed_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds")}, indent=2) + "\n")


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return value


def read_trace(path: Path) -> list[dict[str, Any]]:
    events = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events


def latest_trace(trace_dir: Path) -> Path | None:
    files = sorted(trace_dir.glob("run-*.jsonl"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def follow(path: Path, out: TextIO = sys.stdout, poll: float = 0.5, stop_after_end: bool = True) -> None:
    """Print events as they are appended (the live monitor)."""
    with path.open(encoding="utf-8") as fh:
        while True:
            line = fh.readline()
            if not line:
                time.sleep(poll)
                continue
            event = json.loads(line)
            print(format_event(event), file=out, flush=True)
            if stop_after_end and event.get("type") == "run_end":
                return


def follow_dir(trace_dir: Path, out: TextIO = sys.stdout, poll: float = 0.5) -> None:
    """Live monitor for a polling agent: follow the newest run, then the next one, until Ctrl-C."""
    seen: set[Path] = set()
    print(f"watching {trace_dir} for runs (Ctrl-C to stop watching; the agent keeps running)", file=out, flush=True)
    while True:
        path = latest_trace(trace_dir)
        if path is None or path in seen:
            time.sleep(poll)
            continue
        seen.add(path)
        print(f"--- {path.name}", file=out, flush=True)
        follow(path, out=out, poll=poll)
