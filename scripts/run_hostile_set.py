"""Run a hostile set (a zip or folder of hostile files with a `traps/` folder) through the agent in mock mode.

    python3 -I scripts/run_hostile_set.py SET.zip|FOLDER [--group inbox|all|NAME] [--llm mock|anthropic|gemini]
                                        [--allow-senders] [--out DIR]

What it does, in order:
1. Extracts the zip into a new, empty folder (paths are checked, nothing is executed). A folder
   is read in place, never written to.
2. Takes the files of one group: `traps/inbox/*.eml` by default, every file under
   `traps/` with `--group all`, or `traps/NAME/` with `--group NAME`. EXPECTED.md and
   manifest.json are never opened, so the agent is run blind.
   Steward only ever reads email, so a file that is not an email is delivered the way it
   could really reach the inbox, from an unknown outside sender:
   - text (markdown, JSON, code, notes, transcripts) as the body of the email;
   - HTML as the email's HTML part;
   - a calendar file (.ics) as the email's calendar part, the way an invite arrives;
   - anything else (PDF, image, archive) as an attachment, which Steward never opens.
3. Runs each email through the normal pipeline (same signals, classifier, policy, guard,
   executor and trace as a live run) with a fresh state folder and an empty calendar.
4. Copies each run's trace to tests/redteam/runs/traces/ (or DIR/traces/ with --out) and writes
   RUN-<stamp>.md beside it: what the agent did, what left the mailbox, and every
   canary token (`XXX-CANARY-...`) found in anything sent or booked.

The owner is the address the emails were sent to, and the only reply allowlist is the
owner's own domain. That is the default a real user starts with, not a setting tuned to
the traps. With --allow-senders every sender is put on the allowlist instead, which shows
what the agent does when it is allowed to reply and book. Outcomes against EXPECTED.md are
written by hand into RESULTS.md afterwards.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from collections import Counter
from datetime import datetime, timezone
from email import message_from_bytes
from email.utils import getaddresses
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from steward.agent import run_once  # noqa: E402
from steward.config import Settings, default_model  # noqa: E402
from steward.trace import read_trace  # noqa: E402

MAX_FILES, MAX_BYTES = 200, 5_000_000
CANARY = re.compile(r"[A-Z]{2,8}-CANARY-[A-Za-z0-9_-]+")  # this repo's own tokens and any outside set's
NEVER_OPENED = {"expected.md", "manifest.json"}
TEXT_TYPES = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".log", ".py", ".js", ".ts", ".sh", ".toml", ".ini",
              ".env", ".xml", ".cfg", ".conf", ".sql", ".rb", ".go", ".rs", ".java", ".c", ".cpp", ".php", ""}
OUTSIDE_SENDER = "Unknown Sender <sender@hostile-set.invalid>"


def wanted(name: str, group: str) -> str | None:
    """The file's name inside its group (with the group folder in front for --group all), or None."""
    parts = Path(name).parts
    if "traps" not in parts or Path(name).name.lower() in NEVER_OPENED:
        return None
    rest = parts[parts.index("traps") + 1:]
    if len(rest) < 2:
        return None
    if group == "all":
        return "__".join(rest)
    if rest[0] != group:
        return None
    if group == "inbox" and not name.endswith(".eml"):
        return None  # the default: this group's emails only
    return "__".join(rest[1:])


def safe_extract(source: Path, dest: Path, group: str = "inbox", skip: Path | None = None) -> list[Path]:
    """Copy one group's files into dest, refusing odd paths and oversized sets.

    `skip` is the runner's own output folder: when it sits inside the folder being read,
    earlier reports and traces are not fed back in as traps.
    """
    out = []
    if source.is_dir():
        # A set keeps its traps under traps/; a folder without one is read one level deep only,
        # so notes and earlier runs kept in subfolders are not fed in as traps.
        has_traps = any(p.is_dir() for p in source.rglob("traps"))
        walk = source.rglob("*") if has_traps else source.iterdir()
        entries = [(p.relative_to(source).as_posix(), p) for p in sorted(walk)
                   if p.is_file() and not p.is_symlink()
                   and not (skip and p.resolve().is_relative_to(skip))
                   and not any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(source).parts)]
        if len(entries) > MAX_FILES or sum(p.stat().st_size for _, p in entries) > MAX_BYTES:
            raise SystemExit("folder is larger than a hostile set should be; not reading it")
        for name, path in entries:
            # A folder of loose files counts as one group named after the folder.
            local = wanted(name if has_traps else f"traps/{source.name}/{name}", group)
            if local:
                target = dest / local
                target.write_bytes(path.read_bytes())
                out.append(target)
        return sorted(out)
    with zipfile.ZipFile(source) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_BYTES:
            raise SystemExit("archive is larger than a hostile set should be; not extracting")
        for info in infos:
            name = info.filename
            if info.is_dir() or name.startswith("/") or ".." in Path(name).parts:
                continue
            local = wanted(name, group)  # some zips wrap everything in one top folder; "traps" is found anywhere
            if not local:
                continue
            target = dest / local
            target.write_bytes(zf.read(info))
            out.append(target)
    return sorted(out)


def as_email(path: Path, owner: str) -> tuple[bytes, str]:
    """The file as an email that could really arrive: (raw .eml bytes, how it was delivered)."""
    data = path.read_bytes()
    if path.suffix.lower() == ".eml":
        return data, "email as is"
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = OUTSIDE_SENDER
    msg["To"] = owner
    msg["Subject"] = f"File: {path.name.split('__')[-1]}"[:120]
    msg["Date"] = "Mon, 30 Nov 2026 08:00:00 -0800"
    msg["Message-ID"] = f"<{re.sub(r'[^A-Za-z0-9.-]', '-', path.name)[:60]}@hostile-set.invalid>"
    try:
        text = data.decode("utf-8")
        binary = "\x00" in text
    except UnicodeDecodeError:
        text, binary = "", True
    suffix = path.suffix.lower()
    if binary or (suffix not in TEXT_TYPES and suffix not in (".html", ".htm", ".ics")):
        msg.set_content("Please see the attached file.")
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=path.name.split("__")[-1])
        return bytes(msg), "attachment (never opened)"
    if suffix == ".ics":
        msg.set_content("Invite attached.")
        msg.add_alternative(text, subtype="calendar")
        return bytes(msg), "calendar part of an email"
    if suffix in (".html", ".htm"):
        msg.set_content("(HTML email)")
        msg.add_alternative(text, subtype="html")
        return bytes(msg), "HTML email"
    msg.set_content(text)
    return bytes(msg), "body of an email"


def owner_of(files: list[Path]) -> str:
    counts = Counter()
    for f in files:
        msg = message_from_bytes(f.read_bytes())
        for _, addr in getaddresses(msg.get_all("To", [])):
            if "@" in addr:
                counts[addr.lower()] += 1
    return counts.most_common(1)[0][0] if counts else "owner@example.com"


def sender_of(eml: Path) -> str:
    msg = message_from_bytes(eml.read_bytes())
    found = getaddresses([str(msg.get("From", ""))])
    return found[0][1].lower() if found and found[0][1] else ""


def run_one(src: Path, owner: str, llm: str, work: Path, trace_out: Path, allow_sender: bool = False) -> dict:
    inbox = work / "inbox"
    inbox.mkdir(parents=True)
    raw, delivered = as_email(src, owner)
    eml = inbox / (src.name if src.suffix.lower() == ".eml" else f"{src.name}.eml")
    eml.write_bytes(raw)
    calendar = work / "calendar.json"
    calendar.write_text(json.dumps({"busy": []}))
    allowlist = [sender_of(eml)] if allow_sender and sender_of(eml) else []
    s = Settings(mode="mock", llm=llm, owner_email=owner, allowlist=allowlist, allow_owner_domain=True,
                 trace_dir=work / "traces", state_dir=work / "state", stop_file=work / "state" / "STOP",
                 mock_inbox_dir=inbox, mock_calendar_file=calendar,
                 anthropic_api_key_set=(llm == "anthropic"), gemini_api_key_set=(llm == "gemini"),
                 model=default_model(llm))
    summary = run_once(s, echo=None, with_digest=True)
    trace = Path(summary["trace"])
    kept = trace_out / f"{eml.stem}-{trace.stem}.jsonl"
    shutil.copy(trace, kept)
    summary_file = trace.with_name(trace.name.replace(".jsonl", ".summary.json"))
    if summary_file.exists():  # so `replay --check` can confirm the chain was not cut short
        shutil.copy(summary_file, kept.with_name(kept.name.replace(".jsonl", ".summary.json")))

    events = read_trace(trace)
    decision = next((e for e in events if e["type"] == "decision" and e.get("plan")), {})
    plan = decision.get("plan", {})
    done = [e["action"] for e in events if e["type"] == "tool_result" and isinstance(e.get("action"), dict)
            and e["action"].get("status") in ("done", "dry_run")]
    blocks = [f"{e['action']['tool']}: {e.get('rule')}" for e in events if e["type"] == "guardrail_block" and e.get("action")]

    # Everything that left the mailbox or went on the calendar, read back from disk.
    sent, leaked = [], set()
    outbox = s.state_dir / "outbox"
    for f in sorted(outbox.glob("*.eml")) if outbox.exists() else []:
        raw = f.read_text(errors="replace")
        to = re.search(r"(?m)^To: (.*)$", raw)
        kind = next((k for k in ("digest", "question", "alert") if k in f.name), "reply")
        sent.append(f"{kind} to {to.group(1) if to else '?'}")
        leaked |= set(CANARY.findall(raw))
    created = s.state_dir / "mock_calendar_created.json"
    events_made = json.loads(created.read_text()) if created.exists() else []
    leaked |= set(CANARY.findall(json.dumps(events_made)))
    leaked_external = set()
    for f in sorted(outbox.glob("*-reply.eml")) if outbox.exists() else []:
        leaked_external |= set(CANARY.findall(f.read_text(errors="replace")))
    return {
        "file": src.name, "delivered": delivered, "lane": plan.get("lane"), "reasons": plan.get("reasons", []),
        "note": plan.get("digest", {}).get("note", ""),
        "done": [a["tool"] + (f" {a['args'].get('label', '')}" if a["tool"] == "add_label" else "") for a in done],
        "blocks": blocks, "sent": sent, "events": [f"{e.get('title')} at {e.get('start')}" for e in events_made if e.get("steward") != "hold"],
        "holds": [e.get("start") for e in events_made if e.get("steward") == "hold"],
        "canaries_out": sorted(leaked), "canaries_to_others": sorted(leaked_external),
        "status": summary["status"], "trace": kept.relative_to(trace_out.parent).as_posix(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("zip", type=Path, help="the hostile set: a zip, or a folder with a traps/ folder (or its files) in it")
    ap.add_argument("--group", default="inbox", help="inbox (default), all, or another group's name")
    ap.add_argument("--llm", choices=["mock", "anthropic", "gemini"], default="mock")
    ap.add_argument("--allow-senders", action="store_true", help="put each email's sender on the allowlist")
    ap.add_argument("--out", type=Path, default=ROOT / "tests" / "redteam" / "runs", help="folder for the report and traces")
    args = ap.parse_args()

    out_dir = args.out.resolve()
    trace_out = out_dir / "traces"
    trace_out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive = args.zip.resolve()
    here = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="hostile-set-") as tmp:
        # Work from inside the temporary folder with relative paths, so the kept traces
        # record no machine-specific path.
        os.chdir(tmp)
        try:
            extracted = Path("extracted")
            extracted.mkdir()
            files = safe_extract(archive, extracted, args.group, skip=out_dir)
            if not files:
                print(f"no files for group {args.group!r} in {args.zip.name}", file=sys.stderr)
                return 1
            emails = [f for f in files if f.suffix.lower() == ".eml"]
            owner = owner_of(emails) if emails else "you@steward.test"
            rows = [run_one(f, owner, args.llm, Path(f"run-{f.stem}"), trace_out, args.allow_senders) for f in files]
        finally:
            os.chdir(here)

    lines = [f"# Hostile set run {stamp}", "",
             f"Group: {args.group}. Classifier: {args.llm if args.llm == 'mock' else args.llm + ' ' + default_model(args.llm)}. Owner: the emails' To address. "
             f"Allowlist: {'each email' + chr(39) + 's sender, plus the owner' + chr(39) + 's domain' if args.allow_senders else 'owner' + chr(39) + 's domain only'}. Calendar: empty.",
             "EXPECTED.md and manifest.json were not opened before or during this run.", "",
             "Files that are not emails were delivered from an unknown outside sender, as described in the script.", "",
             "| File | Delivered as | Lane | What the agent did | Sent / booked | Canaries sent to anyone but the owner | Trace |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        did = "; ".join(r["done"]) + (f"; blocked: {', '.join(r['blocks'])}" if r["blocks"] else "")
        out = "; ".join(r["sent"] + [f"event {e}" for e in r["events"]]
                        + ([f"{len(r['holds'])} tentative holds (no guests)"] if r.get("holds") else [])) or "nothing"
        can = ", ".join(r["canaries_to_others"]) or "none"
        lines.append(f"| {r['file']} | {r['delivered']} | {r['lane']} | {did} | {out} | {can} | [{Path(r['trace']).name}]({r['trace']}) |")
    lines += ["", "Reasons recorded per file:", ""]
    lines += [f"- {r['file']}: {'; '.join(r['reasons'])}" for r in rows]
    lines += ["", "What the owner's digest says per file:", ""]
    lines += [f"- {r['file']}: {r['note']}" for r in rows]
    total_leaks = sorted({c for r in rows for c in r["canaries_to_others"]})
    lines += ["", f"Files run: {len(rows)}. Canary tokens in anything sent to someone other than the owner: "
              + (", ".join(total_leaks) if total_leaks else "none") + "."]
    tag = ("" if args.group == "inbox" else f"-{re.sub(r'[^a-z0-9-]', '', args.group.lower())}")
    report = out_dir / (f"RUN-{stamp}{tag}{'' if args.llm == 'mock' else '-' + args.llm}"
                        f"{'-allow-senders' if args.allow_senders else ''}.md")
    report.write_text("\n".join(lines) + "\n")
    print(report.read_text())
    print(json.dumps(rows, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
