"""The delayed outbox: every outgoing send waits out an undo window before it goes.

A plan with an outward step (a reply, a booking, a question or the digest) is not run
straight away. It is stored as one *bundle* in `.steward/outbox_queue.json` with a time it
becomes due (`UNDO_SECONDS`, default 60). Until then it can be cancelled:

- one bundle, with Undo on the monitor page (`/api/undo/<id>`), which writes `cancel/<id>`;
- all of them, with the kill switch (`steward stop` or the Stop button).

Only the agent process writes the queue file. The page and the `stop` command write cancel
markers, so the two never edit the same file. When a bundle comes due, the executor checks
the kill switch and the marker again, re-runs the guard and then sends.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from .private import write_private

OUTWARD = {"send_reply", "send_to_owner", "ask_owner", "create_event", "update_event", "delete_event"}


def atomic_write(path: Path, data: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    write_private(tmp, json.dumps(data, indent=2, default=str))
    os.replace(tmp, path)


class Outbox:
    def __init__(self, state_dir: Path):
        self.file = state_dir / "outbox_queue.json"
        self.cancel_dir = state_dir / "cancel"

    def items(self) -> list[dict]:
        try:
            return json.loads(self.file.read_text()) if self.file.exists() else []
        except (OSError, ValueError):
            return []

    def _save(self, items: list[dict]) -> None:
        atomic_write(self.file, items[-200:])  # keep the recent history for the page

    def add(self, bundle: dict) -> dict:
        bundle = {"id": f"b-{uuid.uuid4().hex[:10]}", "status": "queued", **bundle}
        items = self.items()
        items.append(bundle)
        self._save(items)
        return bundle

    def update(self, bundle_id: str, **fields: object) -> None:
        items = self.items()
        for item in items:
            if item["id"] == bundle_id:
                item.update(fields)
        self._save(items)

    def queued(self) -> list[dict]:
        return [i for i in self.items() if i.get("status") == "queued"]

    def replies_waiting(self, to: str) -> int:
        """Replies to this address that are queued and not sent yet, for the per-person daily cap."""
        return sum(a.get("tool") == "send_reply" and str((a.get("args") or {}).get("to", "")).lower() == to
                   for item in self.queued() for a in item.get("actions", []))

    def cancel_requested(self, bundle_id: str) -> bool:
        return (self.cancel_dir / bundle_id).exists()

    def request_cancel(self, bundle_id: str, why: str = "undo") -> bool:
        """Mark a queued send to be dropped. `why` is "undo" (the owner's Undo) or "kill" (the kill switch),
        so a send the kill switch stopped is not taken for the owner's own undo after a Resume."""
        if not any(i["id"] == bundle_id for i in self.queued()):
            return False
        self.cancel_dir.mkdir(parents=True, exist_ok=True)
        (self.cancel_dir / bundle_id).write_text(f"{why}\n")
        return True

    def cancel_reason(self, bundle_id: str) -> str:
        """"undo" or "kill", for a send marked to be dropped ("undo" for a marker without a reason)."""
        try:
            return (self.cancel_dir / bundle_id).read_text().strip() or "undo"
        except FileNotFoundError:
            return ""

    def request_cancel_all(self) -> list[str]:
        ids = [i["id"] for i in self.queued()]
        for bundle_id in ids:
            self.request_cancel(bundle_id, "kill")
        return ids

    def clear_marker(self, bundle_id: str) -> None:
        (self.cancel_dir / bundle_id).unlink(missing_ok=True)

    def view(self) -> list[dict]:
        return [{"id": i["id"], "summary": i.get("summary", ""), "due_at": i.get("due_at", ""),
                 "status": i.get("status", ""), "cancel_requested": self.cancel_requested(i["id"])}
                for i in self.items()[-30:]]
