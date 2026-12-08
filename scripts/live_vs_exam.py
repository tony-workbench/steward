"""Check that an offline score is the score of a live run.

Runs the real agent (`agent.run_once`, mock mailbox, built-in rules, an empty calendar) on a set's
`emails.jsonl` and compares each email's verdict with the one `exam --rules` wrote in its report. It reads
`emails.jsonl` only, never `answers.jsonl`, and writes only under WORKDIR.

    python -m steward exam path/to/v4 --rules --out out
    python scripts/live_vs_exam.py path/to/v4 out/v4/report-rules.json work/v4

Prints how many emails differ and which; exits 1 if any do."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from steward import shadow  # noqa: E402
from steward.agent import run_once  # noqa: E402
from steward.config import Settings  # noqa: E402
from steward.exam import set_owner  # noqa: E402
from steward.seed import record_to_eml  # noqa: E402
from steward.trace import read_trace  # noqa: E402


def when(value: str) -> datetime:
    return datetime.fromisoformat(value) if value[:4].isdigit() else parsedate_to_datetime(value)


def main(setdir: Path, report: Path, work: Path) -> int:
    shutil.rmtree(work, ignore_errors=True)
    inbox = work / "inbox"
    inbox.mkdir(parents=True)
    owner = set_owner(setdir / "emails.jsonl")
    records = [json.loads(line) for line in (setdir / "emails.jsonl").read_text(encoding="utf-8").splitlines()
               if line.strip()]
    for r in records:
        (inbox / f"{r['id']}.eml").write_bytes(record_to_eml(r, owner))
    calendar = work / "calendar.json"
    calendar.write_text('{"busy": []}')
    s = Settings(mode="mock", llm="mock", owner_email=owner, allowlist=[], allow_owner_domain=True,
                 trace_dir=work / "traces", state_dir=work / "state", stop_file=work / "state" / "STOP",
                 mock_inbox_dir=inbox, mock_calendar_file=calendar, keys_file=work / "keys.md")
    s.mock_now = max(when(r["date"]) for r in records).isoformat()
    s.undo_seconds = 0
    s.max_emails_per_run = s.max_actions_per_run = s.max_actions_per_minute = 100_000  # one pass, no rate cap
    live: dict[str, str] = {}
    for _ in range(10):  # until a run decides nothing new
        before = len(live)
        summary = run_once(s, echo=None)
        for event in read_trace(Path(summary["trace"])):
            if event["type"] == "decision" and "plan" in event:
                eid = next((a["email_id"] for a in event["plan"]["actions"] if a.get("email_id")), None)
                if eid:
                    live.setdefault(eid.removesuffix(".eml"), shadow.verdict_from_dict(event["plan"]))
        if len(live) == before:
            break
    offline = {row["id"]: row["verdict"] for row in json.loads(report.read_text())["rows"]}
    differ = {k: (offline.get(k), live.get(k)) for k in offline if offline.get(k) != live.get(k)}
    print(f"{setdir.name}: the live run decided {len(live)} of {len(offline)}; {len(differ)} differ from the exam")
    for k, (exam_v, live_v) in sorted(differ.items()):
        print(f"  {k}: exam {exam_v}, live {live_v}")
    return 1 if differ else 0


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
