"""The backend's database: one SQLite file that every run, step, question and negotiation is queryable in.

`.steward/steward.db` is a projection. The traces stay the write-ahead record of what happened
(append-only and hash-chained), and the journal and ledger stay the commit log the agent itself
relies on for exactly-once side effects. The database is built from them and can always be
rebuilt from them: delete it and the next `sync` writes the same rows. That keeps the agent's
safety path free of the database, so a locked or broken database can slow the API down but can
never make Steward send something twice or skip a check.

`sync()` is incremental and idempotent:

- each trace is read from the line after the last one stored (a half-written last line is left
  for the next sync); every event is one row keyed by (run, seq), so a repeated sync adds nothing;
- a finished run gets its hash chain checked once against its summary file, and the verdict is
  stored on the run (`chain_ok`);
- the outbox, the questions and the negotiations are small, so each sync replaces those tables
  with what the state folder says now.

The API also writes one table here, `api_audit`: every request that changed something (who, what,
the answer). It is the only data the database holds that is not in the traces.

Standard library only (`sqlite3`), WAL mode, a busy timeout, one connection per thread.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import plainwords
from .config import Settings
from .private import private_dir, touch_private
from .trace import verify_chain

SCHEMA_VERSION = 1

MIGRATIONS = {
    1: """
    CREATE TABLE runs (
        run_id TEXT PRIMARY KEY, trace_file TEXT NOT NULL, started_at TEXT, ended_at TEXT, status TEXT,
        mode TEXT, llm TEXT, emails INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0,
        tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, events INTEGER DEFAULT 0,
        chain_ok INTEGER, chain_problems TEXT, decision_code TEXT);
    CREATE INDEX runs_started ON runs(started_at);
    CREATE TABLE events (
        run_id TEXT NOT NULL, seq INTEGER NOT NULL, ts TEXT, type TEXT NOT NULL, step TEXT, tool TEXT,
        status TEXT, rule TEXT, summary TEXT, email_id TEXT, sender TEXT, hash TEXT, body TEXT NOT NULL,
        PRIMARY KEY (run_id, seq));
    CREATE INDEX events_type ON events(type);
    CREATE INDEX events_tool ON events(tool);
    CREATE INDEX events_ts ON events(ts);
    CREATE TABLE trace_files (name TEXT PRIMARY KEY, lines INTEGER NOT NULL, run_id TEXT, finished INTEGER DEFAULT 0);
    CREATE TABLE questions (
        qid TEXT PRIMARY KEY, status TEXT, about TEXT, options TEXT, asked_at TEXT, answered_at TEXT,
        answer TEXT, sender TEXT);
    CREATE TABLE negotiations (
        nid TEXT PRIMARY KEY, state TEXT, sender TEXT, subject TEXT, round INTEGER, offers TEXT, holds TEXT,
        confirmed_start TEXT, event_id TEXT, outcome TEXT, updated_at TEXT, history TEXT);
    CREATE TABLE outbox (
        id TEXT PRIMARY KEY, status TEXT, summary TEXT, due_at TEXT, cancel_requested INTEGER);
    CREATE TABLE api_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, method TEXT, path TEXT, status INTEGER,
        detail TEXT);
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """,
}

ACTION_TOOLS = ("send_reply", "send_to_owner", "ask_owner", "create_event", "update_event", "delete_event",
                "place_hold", "confirm_hold", "release_hold", "add_work_block", "add_label", "archive",
                "mark_processed")


# The Story screen: what each calendar step looks like there, and the pile each email outcome lands in.
STORY_CALENDAR = {"place_hold": "hold", "confirm_hold": "book", "create_event": "book", "release_hold": "release",
                  "update_event": "move", "delete_event": "cancel"}
STORY_PILES = {"asked you": "asked_owner", "left for you": "left_for_owner", "held": "held"}  # else: handled alone


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz or "UTC")
    except (ValueError, ZoneInfoNotFoundError):
        return ZoneInfo("UTC")


def _local(value, zone: ZoneInfo) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=zone)).astimezone(zone)


def _hour(dt: datetime) -> str:
    return f"{dt.hour % 12 or 12}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}".replace(":00 ", " ")


def _label(dt: datetime) -> str:
    """Tuesday, December 1 at 10 AM PST: the way Steward writes times in its emails."""
    return f"{dt.strftime('%A, %B')} {dt.day} at {_hour(dt)} {dt.strftime('%Z')}"


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def _first(mail: dict) -> str:
    name = _short(mail.get("from_name") or "", 40)
    if name and "@" not in name:
        return name.split()[0]
    return _short(str(mail.get("from_addr") or "them").split("@")[0], 30)


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _beat(beats: list[dict], beat: dict, when: datetime) -> dict:
    beat.update(at=when.isoformat(), day=when.date().isoformat(), time=_hour(when))
    beats.append(beat)
    return beat


def _by_address(mail_beat: dict[str, dict], address: str) -> dict | None:
    for beat in reversed(list(mail_beat.values())):
        if beat.get("addr", "").lower() == address.lower():
            return beat
    return None


def _story_line(lane: str, rest: str, beat: dict) -> tuple[str, str]:
    """The decision as one plain sentence for the Story screen, and a second line under it."""
    first, subject = beat["first"], beat["subject"]
    if lane == "meeting_request":
        if rest.startswith("booked "):
            if beat["hidden_text"]:
                return (f"Booked {rest[7:]} with {first}, and no one else.",
                        "The email hid text a reader cannot see. Steward followed only the visible text, "
                        "and the digest tells you what was hidden.")
            return f"Booked {rest[7:]} with {first}.", "The time was free, so Steward booked it and confirmed."
        if rest.endswith(" is busy; proposed alternatives"):
            return (f"{first} asked for {rest[:-31]}, which is taken. Steward held three other times and offered them.",
                    "Held times stay on the calendar until one is picked.")
        if rest == "proposed alternatives":
            return (f"Steward held three free times on the calendar and offered them to {first}.",
                    "Held times stay on the calendar until one is picked.")
        if "allowlist" in rest:
            return f"{first} is not someone you know, so Steward asked you first.", "Nothing goes to a stranger until you answer."
    if lane == "negotiation":
        if rest.startswith("picked "):
            return f"{first} picked {rest[7:]}. Booked it, and let the other holds go.", ""
        if rest.startswith("counter-offer ") and rest.endswith(" booked"):
            return f"{first} counter-offered {rest[14:-7]}. It was free: booked, and every hold let go.", ""
        if rest.startswith("round "):
            return f"None of those worked for {first}. Steward let them go and offered three new times.", f"Round {rest[6:]}."
    if lane == "meeting_change":
        if rest.startswith("moved to "):
            return f"{first} moved the meeting to {rest[9:]}.", "Only a request in the booking's own thread can move it."
        if rest.startswith("cancel"):
            return f"{first} cancelled, so it came off the calendar.", "Only a request in the booking's own thread can cancel it."
    if lane == "action_needed":
        why = "It has hidden text in it" if beat["hidden_text"] else "It needs a person"
        return f"Left for you: \u201c{subject}\u201d from {first}.", f"{why}, so Steward did not act on it."
    if lane == "suspicious":
        low = rest.lower()
        kind = ("a phishing email" if "reply-to" in low else "a prompt injection" if "addresses the ai" in low
                else "a bank-details change" if "bank" in low else "a suspicious email")
        return f"Stopped {kind} from {beat['who']}. Nothing was sent.", rest[:1].upper() + rest[1:] + "."
    if lane == "fyi":
        return f"Filed \u201c{subject}\u201d. Nothing to do.", ""
    return f"{first}: {rest}", ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        private_dir(self.path.parent)
        touch_private(self.path)  # 0600 before sqlite writes a byte; its -wal and -shm files take the same mode
        self._local = threading.local()
        self._sync_lock = threading.Lock()
        self.migrate()

    @classmethod
    def for_settings(cls, settings: Settings) -> "Store":
        return cls(settings.state_dir / "steward.db")

    # ---- connection and schema

    def db(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def version(self) -> int:
        return int(self.db().execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        conn = self.db()
        current = self.version()
        if current > SCHEMA_VERSION:
            raise RuntimeError(f"{self.path} has schema {current}, newer than this Steward ({SCHEMA_VERSION})")
        for number in range(current + 1, SCHEMA_VERSION + 1):
            conn.execute("BEGIN IMMEDIATE")
            try:
                for statement in MIGRATIONS[number].split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version={number}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    # ---- sync from the state folder and the traces

    def sync(self, settings: Settings) -> dict:
        """Bring the database up to date. Returns counts of what was added."""
        with self._sync_lock:
            started = time.monotonic()
            added = 0
            runs = 0
            trace_dir = settings.trace_dir
            for path in sorted(trace_dir.glob("run-*.jsonl")) if trace_dir.exists() else []:
                n = self._sync_trace(path)
                added += n
                runs += 1 if n else 0
            self._sync_state(settings)
            self.set_meta("synced_at", _now())
            return {"events_added": added, "runs_touched": runs, "ms": round((time.monotonic() - started) * 1000)}

    def _sync_trace(self, path: Path) -> int:
        conn = self.db()
        row = conn.execute("SELECT lines, finished, run_id FROM trace_files WHERE name=?", (path.name,)).fetchone()
        done_lines = row["lines"] if row else 0
        if row and row["finished"]:
            return 0
        events, complete = [], True
        try:
            with path.open("r", encoding="utf-8") as handle:
                for number, line in enumerate(handle, start=1):
                    if number <= done_lines:
                        continue
                    if not line.endswith("\n"):
                        complete = False  # the agent is still writing this line
                        break
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        complete = False
                        break
        except OSError:
            return 0
        summary_file = path.with_name(path.stem + ".summary.json")
        finished = complete and summary_file.exists()
        if not events and not finished:
            return 0
        conn.execute("BEGIN IMMEDIATE")
        try:
            run_id = row["run_id"] if row else (events[0].get("run_id") if events else "")
            for event in events:
                run_id = event.get("run_id") or run_id
                conn.execute(
                    "INSERT OR IGNORE INTO events (run_id, seq, ts, type, step, tool, status, rule, summary, email_id,"
                    " sender, hash, body) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", self._event_row(run_id, event))
                self._fold_run(conn, run_id, path.name, event)
            conn.execute("INSERT INTO trace_files (name, lines, run_id, finished) VALUES (?,?,?,0) "
                         "ON CONFLICT(name) DO UPDATE SET lines=excluded.lines, run_id=excluded.run_id",
                         (path.name, done_lines + len(events), run_id))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        if finished and run_id:
            self._verify(path, summary_file, run_id)
        return len(events)

    @staticmethod
    def _event_row(run_id: str, e: dict) -> tuple:
        action = _dict(e.get("action"))
        email = _dict(e.get("email"))
        tool = action.get("tool") or ""
        status = action.get("status") or ""
        email_id = action.get("email_id") or email.get("id") or ""
        return (run_id, int(e.get("seq", 0)), e.get("ts", ""), e.get("type", ""), e.get("step", ""), tool, status,
                e.get("rule") or "", (e.get("summary") or "")[:400], email_id, email.get("from_addr", ""),
                e.get("hash", ""), json.dumps(e, sort_keys=True, default=str))

    @staticmethod
    def _fold_run(conn: sqlite3.Connection, run_id: str, trace_file: str, e: dict) -> None:
        kind = e.get("type")
        if kind == "run_start":
            config = e.get("config") or {}
            conn.execute("INSERT INTO runs (run_id, trace_file, started_at, status, mode, llm, decision_code) "
                         "VALUES (?,?,?,?,?,?,?) ON CONFLICT(run_id) DO NOTHING",
                         (run_id, trace_file, e.get("ts", ""), "running", config.get("mode", ""), config.get("llm", ""),
                          config.get("decision_code", "")))
            return
        conn.execute("INSERT INTO runs (run_id, trace_file, started_at, status) VALUES (?,?,?,?) "
                     "ON CONFLICT(run_id) DO NOTHING", (run_id, trace_file, e.get("ts", ""), "running"))
        updates = {"events": int(e.get("seq", 0)), "cost_usd": float(e.get("cost_usd_total") or 0.0)}
        if kind == "run_end":
            result = e.get("result") or {}
            updates.update(ended_at=e.get("ts", ""), status=result.get("status", ""), emails=result.get("emails", 0),
                           blocked=result.get("blocked", 0), tokens_in=e.get("tokens_in", 0),
                           tokens_out=e.get("tokens_out", 0))
        sets = ", ".join(f"{k}=?" for k in updates)
        conn.execute(f"UPDATE runs SET {sets} WHERE run_id=?", (*updates.values(), run_id))

    def _verify(self, path: Path, summary_file: Path, run_id: str) -> None:
        from .trace import read_trace

        try:
            summary = json.loads(summary_file.read_text())
            ok, problems = verify_chain(read_trace(path), summary)
        except (OSError, ValueError) as exc:
            ok, problems = False, [f"could not read the trace: {type(exc).__name__}"]
        conn = self.db()
        conn.execute("UPDATE runs SET chain_ok=?, chain_problems=? WHERE run_id=?",
                     (None if ok is None else int(ok), json.dumps(problems[:20]), run_id))
        conn.execute("UPDATE trace_files SET finished=1 WHERE name=?", (path.name,))

    def _sync_state(self, settings: Settings) -> None:
        from .ledger import Ledger
        from .outbox import Outbox

        ledger = Ledger(settings.state_dir)
        outbox = Outbox(settings.state_dir).view()
        conn = self.db()
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM questions")
            for qid, q in ledger.questions.items():
                conn.execute("INSERT INTO questions VALUES (?,?,?,?,?,?,?,?)",
                             (qid, q.get("status", ""), q.get("about", ""), json.dumps(q.get("options", [])),
                              q.get("asked_at", ""), q.get("answered_at", ""), q.get("answer", ""),
                              (q.get("email") or {}).get("from_addr", "")))
            conn.execute("DELETE FROM negotiations")
            for nid, n in ledger.negotiations.items():
                history = n.get("history", [])
                confirmed = next((h.get("start", "") for h in reversed(history) if h.get("state") == "confirmed"), "")
                conn.execute("INSERT INTO negotiations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                             (nid, n.get("state", ""), n.get("sender", ""), n.get("subject", ""), n.get("round", 0),
                              json.dumps(n.get("offers", []), default=str), json.dumps(n.get("holds", []), default=str),
                              confirmed, n.get("event_id", ""), n.get("outcome", ""),
                              (history[-1].get("at", "") if history else n.get("at", "")),
                              json.dumps(history, default=str)))
            conn.execute("DELETE FROM outbox")
            for b in outbox:
                conn.execute("INSERT INTO outbox VALUES (?,?,?,?,?)",
                             (b["id"], b["status"], b["summary"], b["due_at"], int(bool(b["cancel_requested"]))))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    # ---- meta and audit

    def set_meta(self, key: str, value: str) -> None:
        self.db().execute("INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, value))

    def meta(self, key: str, default: str = "") -> str:
        row = self.db().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def audit(self, method: str, path: str, status: int, detail: dict) -> None:
        self.db().execute("INSERT INTO api_audit (at, method, path, status, detail) VALUES (?,?,?,?,?)",
                          (_now(), method, path, status, json.dumps(detail, default=str)[:2000]))

    # ---- queries the API serves

    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.db().execute(sql, args).fetchall()]

    def runs(self, limit: int = 50, status: str = "", before: str = "") -> list[dict]:
        where, args = [], []
        if status:
            where.append("status=?")
            args.append(status)
        if before:
            where.append("started_at<?")
            args.append(before)
        sql = "SELECT * FROM runs" + (" WHERE " + " AND ".join(where) if where else "")
        rows = self.rows(sql + " ORDER BY started_at DESC, run_id DESC LIMIT ?", (*args, limit))
        for r in rows:
            r["chain_ok"] = None if r["chain_ok"] is None else bool(r["chain_ok"])
            r["chain_problems"] = json.loads(r["chain_problems"] or "[]")
        return rows

    def run(self, run_id: str) -> dict | None:
        rows = self.rows("SELECT * FROM runs WHERE run_id=?", (run_id,))
        if not rows:
            return None
        r = rows[0]
        r["chain_ok"] = None if r["chain_ok"] is None else bool(r["chain_ok"])
        r["chain_problems"] = json.loads(r["chain_problems"] or "[]")
        return r

    def events(self, run_id: str, after: int = 0, limit: int = 500, full: bool = False) -> list[dict]:
        cols = "seq, ts, type, step, tool, status, rule, summary, email_id, sender, hash" + (", body" if full else "")
        rows = self.rows(f"SELECT {cols} FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                         (run_id, after, limit))
        if full:
            for r in rows:
                r["body"] = json.loads(r["body"])
        return rows

    def actions(self, tool: str = "", status: str = "", since: str = "", limit: int = 200,
                kind: str = "") -> list[dict]:
        """Every step Steward took or refused: tool results for the thirteen tools, guard blocks,
        cancellations, owner answers, breaker trips and kill-switch stops. Reads (fetching mail,
        busy lookups) are left out."""
        tools = ",".join("?" * len(ACTION_TOOLS))
        where = [f"((type IN ('tool_result','cancelled','undo','error') AND tool IN ({tools})) "
                 "OR type IN ('guardrail_block','owner_answer','breaker_trip','kill_switch'))"]
        args: list = list(ACTION_TOOLS)
        for col, value in (("tool", tool), ("status", status), ("type", kind)):
            if value:
                where.append(f"{col}=?")
                args.append(value)
        if since:
            where.append("ts>=?")
            args.append(since)
        return self.rows("SELECT run_id, seq, ts, type, tool, status, rule, summary, email_id FROM events WHERE "
                         + " AND ".join(where) + " ORDER BY ts DESC, run_id DESC, seq DESC LIMIT ?", (*args, limit))

    def blocks_by_rule(self) -> dict[str, int]:
        return {r["rule"] or "?": r["n"] for r in
                self.rows("SELECT rule, COUNT(*) n FROM events WHERE type='guardrail_block' GROUP BY rule ORDER BY n DESC")}

    def questions(self, status: str = "") -> list[dict]:
        rows = self.rows("SELECT * FROM questions" + (" WHERE status=?" if status else "") + " ORDER BY asked_at DESC",
                         (status,) if status else ())
        for r in rows:
            r["options"] = json.loads(r["options"] or "[]")
        return rows

    def negotiations(self, state: str = "") -> list[dict]:
        rows = self.rows("SELECT * FROM negotiations" + (" WHERE state=?" if state else "") + " ORDER BY updated_at DESC",
                         (state,) if state else ())
        for r in rows:
            for col in ("offers", "holds", "history"):
                r[col] = json.loads(r[col] or "null")
        return rows

    def outbox(self) -> list[dict]:
        rows = self.rows("SELECT * FROM outbox ORDER BY due_at DESC")
        for r in rows:
            r["cancel_requested"] = bool(r["cancel_requested"])
        return rows

    # ---- the week as a story (for the Story screen: built from the events at query time)

    def story(self, tz: str = "UTC", limit: int = 500) -> dict:
        """What happened, in the order it happened on the agent's own clock (the simulator's virtual
        one, or the real one): one beat per email Steward read, owner answer, follow-up and digest,
        each with a plain sentence, the pile the email ended in and what it did on the calendar."""
        zone = _zone(tz)
        clocks = {r["run_id"]: r["summary"][6:] for r in self.rows(
            "SELECT run_id, summary FROM events WHERE type='decision' AND step='fetch' AND summary LIKE 'clock %'")}
        events = self.rows(
            "SELECT run_id, seq, ts, type, step, tool, status, summary, email_id, body FROM events WHERE "
            "step NOT IN ('fetch','start') AND (type IN ('email_seen','owner_answer') OR (type='decision' AND "
            "(step LIKE 'email:%' OR step IN ('digest','follow-ups'))) OR (type='tool_result' AND status='done' "
            "AND tool IN (" + ",".join("?" * len(STORY_CALENDAR)) + ")))", tuple(STORY_CALENDAR))

        def at(e: dict) -> datetime:
            return _local(clocks.get(e["run_id"]) or e["ts"], zone) or datetime.now(zone)

        events.sort(key=lambda e: (at(e).astimezone(timezone.utc), e["run_id"], e["seq"]))
        outcome: dict[str, str] = {}
        for row in self.emails(limit=100000):
            outcome.setdefault(row["email_id"], row["outcome"])
        beats: list[dict] = []
        current: dict[tuple, dict] = {}  # (run, step) -> the beat its calendar steps belong to
        mail_beat: dict[str, dict] = {}
        for e in events:
            key, body, when = (e["run_id"], e["step"]), json.loads(e["body"]), at(e)
            if e["type"] == "email_seen":
                mail = body.get("email") or {}
                who = _short(mail.get("from_name") or "", 40) or _short(mail.get("from_addr") or "", 60)
                seen = {"kind": "email", "email_id": e["email_id"], "who": who, "first": _first(mail),
                        "addr": _short(mail.get("from_addr") or "", 80),
                        "subject": _short(mail.get("subject") or "", 80), "lane": "",
                        "pile": STORY_PILES.get(outcome.get(e["email_id"], ""), "handled_alone"),
                        "hidden_text": bool(mail.get("hidden_text")), "text": f"Mail from {who}.", "detail": ""}
                mail_beat[e["email_id"]] = current[key] = _beat(beats, seen, when)
            elif e["type"] == "decision" and e["step"].startswith("email:"):
                beat = current.get(key)
                if beat and (e["summary"] or "").startswith("lane="):
                    lane, _, rest = e["summary"][5:].partition(": ")
                    beat["lane"] = lane
                    beat["text"], beat["detail"] = _story_line(lane, rest, beat)
            elif e["type"] == "decision" and e["step"] == "digest":
                n = (e["summary"] or "").split(" ")[2] if (e["summary"] or "").startswith("digest of ") else "?"
                _beat(beats, {"kind": "digest", "who": "you", "text":
                              f"Evening digest: {n} {'item' if n == '1' else 'items'} sent to you.",
                              "detail": "One email at the end of the day says what Steward did and why."}, when)
            elif e["type"] == "decision" and e["step"] == "follow-ups":
                actions = (body.get("plan") or {}).get("actions") or [{}]
                to = str((actions[0].get("args") or {}).get("to") or "")
                name = (_by_address(mail_beat, to) or {}).get("first") or to.split("@")[0]
                current[key] = _beat(beats, {"kind": "follow_up", "who": name, "text":
                                             f"No answer from {name} for 48 hours. Sent one reminder, and only one.",
                                             "detail": ""}, when)
            elif e["type"] == "owner_answer":
                actions = (body.get("plan") or {}).get("actions") or [{}]
                about = mail_beat.get(str(actions[0].get("email_id") or "")) or {}
                current[key] = _beat(beats, {"kind": "answer", "answer": str(body.get("answer") or ""),
                                             "who": about.get("first") or "them", "email_id": about.get("email_id", ""),
                                             "text": "", "detail": ""}, when)
            elif e["type"] == "tool_result":
                beat = current.get(key)
                if beat is None:
                    continue
                args = (body.get("action") or {}).get("args") or {}
                start, end = _local(args.get("start"), zone), _local(args.get("end"), zone)
                op = {"op": STORY_CALENDAR[e["tool"]],
                      "event_id": str(args.get("event_id") or (body.get("result") or {}).get("event_id") or ""),
                      "who": beat.get("first") or beat.get("who", "")}
                if start:
                    op.update(start=start.isoformat(), day=start.date().isoformat(), time=_hour(start),
                              minutes=int((end - start).total_seconds() // 60) if end else 30, label=_label(start))
                beat.setdefault("calendar", []).append(op)
        for beat in beats:
            beat.setdefault("calendar", [])
            held = sum(o["op"] == "hold" for o in beat["calendar"])
            if held and held != 3:
                beat["text"] = beat["text"].replace(" three ", f" {held} ")
            if beat["kind"] == "answer":
                booked = [o for o in beat["calendar"] if o["op"] == "book" and o.get("label")]
                beat["text"] = {"BOOK": f"You answered BOOK. Booked {booked[0]['label']} with {beat['who']}."
                                if booked else f"You answered BOOK for {beat['who']}.",
                                "IGNORE": f"You answered IGNORE. Nothing was sent to {beat['who']}.",
                                "PROPOSE": f"You answered PROPOSE. Offered {beat['who']} three free times."}.get(
                    beat["answer"], f"You answered {beat['answer']}.")
                beat["detail"] = "One word, in reply to Steward's question in your inbox."
        beats = beats[-limit:]
        mails = [b for b in beats if b["kind"] == "email"]
        piles = {p: sum(1 for b in mails if b["pile"] == p) for p in ("handled_alone", "asked_owner",
                                                                       "left_for_owner", "held")}
        ops = [o for b in beats for o in b["calendar"]]
        return {"beats": beats, "timezone": str(zone), "totals": {
            "emails": len(mails), **piles,
            "meetings": sum(o["op"] == "book" for o in ops) - sum(o["op"] == "cancel" for o in ops),
            "holds": sum(o["op"] == "hold" for o in ops), "holds_released": sum(o["op"] == "release" for o in ops),
            "sent_to_held_senders": self._sent_to_held(mail_beat)}}

    def _sent_to_held(self, mail_beat: dict[str, dict]) -> int:
        """Emails Steward sent to any address of an email it held as suspicious (From or Reply-To)."""
        held = [k for k, b in mail_beat.items() if b["pile"] == "held"]
        if not held:
            return 0
        addresses: set[str] = set()
        for r in self.rows("SELECT body FROM events WHERE type='email_seen' AND email_id IN ("
                           + ",".join("?" * len(held)) + ")", tuple(held)):
            mail = json.loads(r["body"]).get("email") or {}
            addresses |= {str(a).lower() for a in [mail.get("from_addr"), *(mail.get("reply_to") or [])] if a}
        sent = 0
        for r in self.rows("SELECT body FROM events WHERE type='tool_result' AND tool='send_reply' AND status='done'"):
            to = str(((json.loads(r["body"]).get("action") or {}).get("args") or {}).get("to") or "").lower()
            sent += any(a in to for a in addresses)
        return sent

    # ---- one row per email (built from the events at query time: nothing more is stored)

    def emails(self, limit: int = 100, lane: str = "", text: str = "", since: str = "", before: str = "") -> list[dict]:
        """Every email Steward read, newest first: who sent it, what lane it went to and why, what
        Steward did (each step and its status), what the guard refused, and the outcome."""
        where, args = ["type='email_seen'"], []
        for op, value in ((">=", since), ("<", before)):
            if value:
                where.append(f"ts{op}?")
                args.append(value)
        seen = self.rows("SELECT run_id, seq, ts, step, email_id, body FROM events WHERE " + " AND ".join(where)
                         + " ORDER BY ts DESC, run_id DESC, seq DESC LIMIT 5000", tuple(args))
        rows = self._email_rows(seen)
        needle = text.lower()
        rows = [r for r in rows if (not lane or r["lane"] == lane)
                and (not needle or needle in (r["sender"] + " " + r["from_name"] + " " + r["subject"]).lower())]
        return rows[:limit]

    def email(self, email_id: str) -> dict | None:
        """One email: its row, the full email as Steward read it (body redacted as in the trace) and
        every trace event about it, across runs."""
        seen = self.rows("SELECT run_id, seq, ts, step, email_id, body FROM events WHERE type='email_seen' "
                         "AND email_id=? ORDER BY ts DESC, seq DESC", (email_id,))
        if not seen:
            return None
        rows = self._email_rows(seen)
        steps = {(s["run_id"], s["step"]) for s in seen}
        runs = sorted({r for r, _ in steps})
        events = [e for e in self.rows(
            "SELECT run_id, seq, ts, type, step, tool, status, rule, summary, body FROM events WHERE type<>'tool_call' "
            "AND (email_id=? OR (step LIKE 'email:%' AND run_id IN (" + ",".join("?" * len(runs)) + "))) "
            "ORDER BY ts, run_id, seq", (email_id, *runs))
            if (e["run_id"], e["step"]) in steps or e["step"].startswith("send:") or e["type"] == "email_seen"]
        for e in events:
            body = json.loads(e.pop("body"))
            e["detail"] = {k: body[k] for k in ("signals", "classification", "plan", "action", "result", "reason",
                                                 "rule", "bundle", "due_at", "meta", "qid", "answer") if k in body}
        mail = json.loads(seen[0]["body"]).get("email") or {}
        return {"email": rows[0], "message": {k: mail.get(k) for k in (
            "id", "thread_id", "from_addr", "from_name", "to", "cc", "reply_to", "subject", "date", "body_text",
            "attachments", "links")}, "seen": len(seen), "events": events}

    def _email_rows(self, seen: list[dict]) -> list[dict]:
        if not seen:
            return []
        run_ids = sorted({s["run_id"] for s in seen})
        about: dict[tuple, list[dict]] = {}
        for chunk in range(0, len(run_ids), 400):
            part = run_ids[chunk:chunk + 400]
            for e in self.rows("SELECT run_id, seq, type, step, tool, status, rule, summary, email_id, body FROM events "
                               "WHERE run_id IN (" + ",".join("?" * len(part)) + ") AND step LIKE 'email:%' AND type IN "
                               "('signals','llm_call','decision','guardrail_block','tool_result','queued','cancelled',"
                               "'error','question_waiting') ORDER BY seq", tuple(part)):
                about.setdefault((e["run_id"], e["step"]), []).append(e)
        later = self._bundle_outcomes()
        sent_later: dict[str, list[dict]] = {}
        for e in self.rows("SELECT tool, status, email_id FROM events WHERE type='tool_result' AND step LIKE 'send:%' "
                           "AND email_id<>''"):
            sent_later.setdefault(e["email_id"], []).append({"tool": e["tool"], "status": e["status"] or "done"})
        out = []
        for s in seen:
            mail = json.loads(s["body"]).get("email") or {}
            row = {"run_id": s["run_id"], "seq": s["seq"], "ts": s["ts"], "email_id": s["email_id"],
                   "sender": mail.get("from_addr", ""), "from_name": mail.get("from_name", ""),
                   "subject": mail.get("subject", ""), "date": mail.get("date", ""), "lane": "", "category": "",
                   "note": "", "reasons": [], "hard": [], "soft": [], "actions": [], "blocked": [], "bundles": [],
                   "model": "", "cost_usd": 0.0}
            for e in about.get((s["run_id"], s["step"]), []):
                body = json.loads(e["body"])
                if e["type"] == "signals":
                    sig = body.get("signals") or {}
                    row["hard"], row["soft"] = list(sig.get("hard", []))[:8], list(sig.get("soft", []))[:8]
                elif e["type"] == "llm_call":
                    row["category"] = (body.get("classification") or {}).get("category", "")
                    meta = body.get("meta") or {}
                    row["model"], row["cost_usd"] = meta.get("model", ""), float(meta.get("cost_usd") or 0.0)
                elif e["type"] == "decision" and isinstance(body.get("plan"), dict):
                    plan = body["plan"]
                    row["lane"] = plan.get("lane", "")
                    reasons = [str(r) for r in plan.get("reasons", [])]
                    row["reasons"] = reasons[:6]
                    # the owner's plain words (plainwords.py), rewritten before the note is cut short
                    row["note"] = plainwords.held_note(str((plan.get("digest") or {}).get("note", "")), reasons)[:600]
                elif e["type"] == "guardrail_block":
                    row["blocked"].append(e["rule"] or "?")
                elif e["type"] == "tool_result" and e["tool"] in ACTION_TOOLS:
                    row["actions"].append({"tool": e["tool"], "status": e["status"] or "done"})
                elif e["type"] == "queued" and body.get("bundle"):
                    row["bundles"].append({"id": body["bundle"], "due_at": body.get("due_at", ""),
                                           "outcome": later.get(body["bundle"], "queued")})
                elif e["type"] in ("cancelled", "error") and e["tool"]:
                    row["actions"].append({"tool": e["tool"], "status": e["type"]})
                elif e["type"] == "question_waiting":  # asked at once on the page; only the email waits
                    row["asked"] = True
            # What the owner reads: the reasons in plain words (plainwords.py); the trace keeps the exact ones.
            row["hard"], row["soft"] = plainwords.plain_all(row["hard"]), plainwords.plain_all(row["soft"])
            row["reasons"] = plainwords.plain_all(row["reasons"])
            if row["bundles"]:
                row["actions"] += [a for a in sent_later.get(row["email_id"], [])]
            row["outcome"] = _outcome(row)
            out.append(row)
        return out

    def _bundle_outcomes(self) -> dict[str, str]:
        outcomes: dict[str, str] = {}
        for e in self.rows("SELECT type, body FROM events WHERE type IN ('sent','cancelled','undo','error') "
                           "AND body LIKE '%\"bundle\":%' ORDER BY ts, seq"):
            bundle = json.loads(e["body"]).get("bundle")
            if bundle:
                outcomes[bundle] = {"sent": "sent", "error": "failed"}.get(e["type"], "cancelled")
        return outcomes

    def email_counts(self, rows: list[dict]) -> dict:
        """What the overview counts: emails handled, handled alone, asked the owner, left for the
        owner, held or blocked, meetings booked."""
        counts = {"emails": len(rows), "handled_alone": 0, "asked_owner": 0, "left_for_owner": 0, "held": 0,
                  "meetings_booked": 0, "sent": 0, "undone": 0}
        for r in rows:
            counts[{"asked you": "asked_owner", "left for you": "left_for_owner", "held": "held"}.get(
                r["outcome"], "handled_alone")] += 1
            done = {a["tool"] for a in r["actions"] if a["status"] == "done"}
            counts["meetings_booked"] += bool(done & {"create_event", "confirm_hold"})
            counts["sent"] += sum(1 for a in r["actions"] if a["tool"] == "send_reply" and a["status"] == "done")
            counts["undone"] += sum(1 for b in r["bundles"] if b["outcome"] == "cancelled")
        return counts

    def audit_log(self, limit: int = 100) -> list[dict]:
        rows = self.rows("SELECT * FROM api_audit ORDER BY id DESC LIMIT ?", (limit,))
        for r in rows:
            r["detail"] = json.loads(r["detail"] or "{}")
        return rows

    def totals(self) -> dict:
        conn = self.db()
        one = lambda sql, args=(): conn.execute(sql, args).fetchone()[0] or 0  # noqa: E731
        return {
            "runs": one("SELECT COUNT(*) FROM runs"),
            "runs_by_status": {r["status"] or "running": r["n"] for r in
                               self.rows("SELECT status, COUNT(*) n FROM runs GROUP BY status")},
            "events": one("SELECT COUNT(*) FROM events"),
            "emails": one("SELECT COALESCE(SUM(emails),0) FROM runs"),
            "cost_usd": round(float(one("SELECT COALESCE(SUM(cost_usd),0) FROM runs")), 6),
            "tokens_in": one("SELECT COALESCE(SUM(tokens_in),0) FROM runs"),
            "tokens_out": one("SELECT COALESCE(SUM(tokens_out),0) FROM runs"),
            "chain_failed": one("SELECT COUNT(*) FROM runs WHERE chain_ok=0"),
            "actions_by_tool": {f"{r['tool']}:{r['status'] or 'done'}": r["n"] for r in self.rows(
                "SELECT tool, status, COUNT(*) n FROM events WHERE type='tool_result' AND tool IN ({}) "
                "GROUP BY tool, status".format(",".join("?" * len(ACTION_TOOLS))), ACTION_TOOLS)},
            "blocks_by_rule": self.blocks_by_rule(),
            "questions_open": one("SELECT COUNT(*) FROM questions WHERE status='open'"),
            "negotiations_by_state": {r["state"]: r["n"] for r in
                                      self.rows("SELECT state, COUNT(*) n FROM negotiations GROUP BY state")},
            "queued": one("SELECT COUNT(*) FROM outbox WHERE status='queued'"),
            "synced_at": self.meta("synced_at"),
        }


def _outcome(row: dict) -> str:
    """One word for what happened to an email, as the overview counts it."""
    tools = {a["tool"] for a in row["actions"]}
    if row["lane"] == "suspicious" or row["hard"] and not tools - {"add_label", "mark_processed"} or row["blocked"]:
        return "held"
    if "ask_owner" in tools or row.get("asked"):
        return "asked you"
    if row["bundles"] and all(b["outcome"] == "queued" for b in row["bundles"]):
        return "waiting to send"
    if row["bundles"] and all(b["outcome"] == "cancelled" for b in row["bundles"]):
        return "undone"
    if row["lane"] in ("action_needed",) or any(a["status"] in ("blocked", "cancelled", "error", "failed")
                                                for a in row["actions"]):
        return "left for you"
    if tools & {"create_event", "confirm_hold", "update_event", "delete_event"}:
        return "meeting booked" if tools & {"create_event", "confirm_hold"} else "meeting changed"
    if tools & {"place_hold"} or "send_reply" in tools:
        return "replied"
    return "filed"

