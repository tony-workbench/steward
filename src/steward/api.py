"""The backend's REST API, version 1: `/api/v1/...` on the same 127.0.0.1 server as the monitor page.

Every route is listed once, in ROUTES, and the OpenAPI document (`GET /api/v1/openapi.json`) is
built from that same table, so the documentation cannot drift from what the server answers.

Authentication. Everything except `/health` and `/openapi.json` needs a token:

- `Authorization: Bearer <API token>` for scripts. The token is `STEWARD_API_TOKEN` if set, or a
  random one created at first start in `.steward/api_token` (mode 0600, git-ignored);
- `X-Steward-Token: <page token>` for the monitor page, whose token is new at every start and
  written only into the page itself.

Requests whose Host header is not 127.0.0.1 or localhost on the server's own port are refused
(so another website cannot reach the API through DNS rebinding), and no CORS headers are sent
(so another website cannot read an answer). A body must be JSON, at most 4 KB. Changes are
limited to 60 a minute. Every request that changes something is written to the `api_audit`
table, whatever its outcome.

What the API can change is what the owner could already change from the terminal or the page:

- stop, resume, ask for a run now, cancel one queued send;
- answer one of Steward's questions with one of the options it offered, answer an offer, ask Steward
  to look at your Sent mail again;
- add or change a key, turn a key off, stop a task, revoke everything at once, release a stopped email;
- ask for a meeting Steward booked to be moved to another day or cancelled, and for a suggestion's
  working blocks to be added to your calendar: each is a request the next run plans;
- save the AI service form (service, address, model, key) and check its connection;
- connect Gmail: store the Google client file, start the sign-in, delete the sign-in token.

It cannot send an email or create an event itself, and the only settings it changes are the AI service
form and the Gmail connection; everything else stays in `.env` and keys.md. It adds a standing
key in three ways: your ALWAYS answer to a question about that one person, your yes to an offer
(after three approvals in a row, or a starting key Steward noticed in your Sent mail), and
`POST /api/v1/keys`, which writes a Book or Never key to keys.md directly, like editing that file
by hand. All need the token, so anyone who holds the token can give a
sender a standing key; keep it to yourself. Every step Steward takes still goes through the guard
and the undo window.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from email.message import Message
from http import HTTPStatus
from typing import TYPE_CHECKING, Mapping
from urllib.parse import unquote

from zoneinfo import ZoneInfo

from . import alerts, grants
from .config import Settings
from .redact import redact

if TYPE_CHECKING:
    from .service import Worker
    from .store import Store

MAX_BODY = 4096
CHANGES_PER_MINUTE = 60
QID = re.compile(r"^Q-[0-9a-f]{32}$")
TASK_ID = re.compile(r"^T-[0-9a-f]{32}$")
RUN_ID = re.compile(r"^[0-9A-Za-z-]{6,60}$")
BUNDLE = re.compile(r"^[a-z0-9-]{4,40}$")
NID = re.compile(r"^[a-z0-9-]{4,40}$")
EMAIL_ID = re.compile(r"^[0-9A-Za-z._:@+-]{1,120}$")
RUN_STATUSES = {"ok", "killed", "cost_cap", "error", "running"}
NEG_STATES = {"new", "proposed", "held", "confirmed", "declined", "expired", "cancelled", "closed"}
TOOLS = {"send_reply", "send_to_owner", "ask_owner", "create_event", "update_event", "delete_event", "place_hold",
         "confirm_hold", "release_hold", "add_work_block", "add_label", "archive", "mark_processed"}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Route:
    method: str
    path: str  # with {name} placeholders
    name: str
    summary: str
    auth: bool = True
    query: dict = field(default_factory=dict)  # name -> description
    body: dict = field(default_factory=dict)  # field -> description
    changes: bool = False

    def regex(self) -> re.Pattern:
        return re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", self.path) + "$")


ROUTES = [
    Route("GET", "/api/v1/health", "health", "Liveness: the server is up. No token needed.", auth=False),
    Route("GET", "/api/v1/openapi.json", "openapi", "This API, as an OpenAPI 3.1 document. No token needed.",
          auth=False),
    Route("GET", "/api/v1/status", "status",
          "The worker (idle, running, paused...), the kill switch, the last run, the database totals and the "
          "alert the page shows, if any."),
    Route("GET", "/api/v1/alerts", "alerts",
          "Alerts for the owner, newest first: failure streaks (credential or transient), stops after failed runs, "
          "recoveries and the Google sign-in clock, each with what to do; and the one the page shows now.",
          query={"limit": "1 to 200 (default 50)"}),
    Route("GET", "/api/v1/runs", "runs", "Runs, newest first, with their outcome, cost and hash-chain verdict.",
          query={"limit": "1 to 500 (default 50)", "status": "ok, killed, cost_cap, error or running",
                 "before": "only runs started before this ISO time (for paging)"}),
    Route("POST", "/api/v1/runs", "run_now", "Start a run now (202). Refused (409) while the kill switch is on.",
          changes=True),
    Route("GET", "/api/v1/runs/{run_id}", "run", "One run and its events.",
          query={"after": "only events after this sequence number", "limit": "1 to 2000 (default 500)",
                 "full": "1 to include each event's full record"}),
    Route("GET", "/api/v1/actions", "actions",
          "Every step taken or refused: the thirteen tools' results, guard blocks, cancellations, owner answers, "
          "breaker trips and stops. Reads are left out.",
          query={"tool": "one of the thirteen tools", "type": "an event type, e.g. guardrail_block",
                 "status": "a step status", "since": "ISO time", "limit": "1 to 500 (default 200)"}),
    Route("GET", "/api/v1/emails", "emails",
          "Every email Steward read, newest first: sender, lane, reasons, the steps taken and their status, what "
          "the guard refused, and the outcome; with counts by outcome over the same emails.",
          query={"lane": "e.g. meeting_request, negotiation, suspicious, action_needed, fyi",
                 "q": "text to find in the sender or subject", "since": "ISO time", "before": "ISO time",
                 "limit": "1 to 1000 (default 100)"}),
    Route("GET", "/api/v1/emails/{email_id}", "email",
          "One email: what Steward read (as redacted in the trace) and every trace event about it, across runs."),
    Route("GET", "/api/v1/calendar", "calendar",
          "What Steward put on the calendar: meetings it booked and the holds it is keeping, with their state, "
          "and today's date in the owner's time zone on the clock the runs use (a sandbox's pinned one).",
          query={"from": "ISO date or time (default: all)", "to": "ISO date or time"}),
    Route("GET", "/api/v1/story", "story",
          "The week as a story, in the order it happened on the agent's clock: one beat per email read, owner "
          "answer, follow-up and digest, each with a plain sentence, the pile the email ended in (handled alone, "
          "asked you, left for you, held) and the holds and meetings it placed, booked, moved or let go.",
          query={"limit": "1 to 1000 newest beats (default 500)"}),
    Route("POST", "/api/v1/calendar/{event_id}/move", "move",
          "The owner moves a meeting Steward booked to another day, at the same time of day. The next run plans "
          "it with the same guard as a move asked for by email: the event changes and the person it was booked "
          "with gets one short note, both through the undo window. A weekend or a day before today is refused "
          "here (409); a busy or out-of-hours day is refused by that run (see /api/v1/requests).",
          body={"day": "the new day, YYYY-MM-DD (a weekday)"}, changes=True),
    Route("POST", "/api/v1/calendar/{event_id}/cancel", "cancel_meeting",
          "The owner cancels a meeting Steward booked. The next run deletes that event (and no other) and tells "
          "the person it was booked with, through the undo window.", changes=True),
    Route("GET", "/api/v1/requests", "requests",
          "The owner's moves, cancels and Plan Calendar adds, newest first: waiting for the next run, queued in the undo window, "
          "done, or refused with the reason."),
    Route("GET", "/api/v1/plan-suggestions", "plan_suggestions",
          "Plan Calendar's suggested working blocks for emails that are due (planlink.py), newest first: suggested, "
          "or added with the blocks that went on the calendar.",
          query={"email_id": "only the suggestion for this email"}),
    Route("POST", "/api/v1/plan-suggestions/{plan_id}/add", "plan_add",
          "Add a suggestion's working blocks to the owner's own calendar. The next run (started at once) checks "
          "each block again and adds the ones still ahead and still free, with no guests and nobody notified; "
          "the outcome is in /api/v1/requests.", changes=True),
    Route("POST", "/api/v1/demo/visitor", "demo_visitor",
          "Sandbox demo only (`steward demo`; 404 anywhere else): a stranger writes to the owner, as Sam did in "
          "the week. The next run reads it like any email and asks the owner, who answers on the question card on Your week "
          "(/api/v1/questions/{qid}/answer). Three visitors, each once (409 after that, or while stopped).",
          changes=True),
    Route("GET", "/api/v1/safety", "safety",
          "The safety picture: the circuit breakers in the latest run, blocks by rule, the latest blocks, "
          "breaker trips and stops, the kill reports with their latency, and the emails held as suspicious."),
    Route("GET", "/api/v1/blocks", "blocks", "How often each guard rule blocked something."),
    Route("GET", "/api/v1/questions", "questions", "Steward's questions to the owner.",
          query={"status": "open, answered or expired"}),
    Route("POST", "/api/v1/questions/{qid}/answer", "answer",
          "Answer a question with one of the options it offered. The next run acts on it, through the guard "
          "and the undo window. Only the first answer counts (409 after that).",
          body={"answer": "BOOK (approve this task), ALWAYS (and from now on for this person), PROPOSE, IGNORE "
                           "or NEVER; must be one of the question's options",
                "days": "with ALWAYS, optional: the key ends after this many days (1 to 365)"}, changes=True),
    Route("GET", "/api/v1/keys", "keys",
          "What Steward may do for you on top of the Gmail access: the baseline it needs no key for, your "
          "standing keys (REPLY_ALLOWLIST and keys.md) and Never list, the caps, the tasks you approved with "
          "every step taken under each, the one-time permits, and the totals (sent for you, asked you, "
          "stopped, you undid)."),
    Route("POST", "/api/v1/keys/off", "key_off",
          "Turn one keys.md key off (a Book key is kept as \"off:\", a Never entry is removed). From the next "
          "run. A key from REPLY_ALLOWLIST in .env can only be changed there (409).",
          body={"who": "the address or @domain, as listed"}, changes=True),
    Route("GET", "/api/v1/grants", "grants",
          "In plain words, what Steward may do and for whom: each standing key, each Never entry and each task you "
          "approved, with its scope, its end date and how to revoke it."),
    Route("POST", "/api/v1/keys", "key_add",
          "Add or change a key in keys.md: book with this person or @domain without asking (kind book), or never "
          "act for them nor ask you (kind never), optionally until a date. From the next run.",
          body={"who": "an address or @domain", "kind": "book or never",
                "until": "optional, YYYY-MM-DD: the key ends after this day"}, changes=True),
    Route("POST", "/api/v1/grants/revoke-all", "revoke_all",
          "Revoke everything at once: every keys.md Book key is turned off, every active task is stopped (its "
          "queued mail and calendar holds go with it), and approvals not yet used are dropped. REPLY_ALLOWLIST "
          "in .env is listed, since only .env can change it.", changes=True),
    Route("GET", "/api/v1/summary", "summary",
          "The week in four numbers: emails handled for you without asking, emails it asked you about, emails "
          "it stopped, and things you revoked or undid; with the emails left for you.",
          query={"days": "1 to 90 (default 7)"}),
    Route("GET", "/api/v1/held", "held",
          "Emails Steward stopped (held as suspicious, never asked about), newest first, with the reasons and "
          "whether you released them."),
    Route("POST", "/api/v1/held/{email_id}/release", "release",
          "Release a stopped email: the next run takes the Stopped label off it in Gmail and labels it Released. "
          "It stays in your inbox; Steward still sends nothing for it.", changes=True),
    Route("GET", "/api/v1/offers", "offers",
          "Offers Steward made after you approved the same person or organisation three times in a row: "
          "\"approve from now on, without asking?\"; and the starting keys it noticed in your Sent mail (origin "
          "noticed, with the count of emails you sent them). Nothing changes until you say yes.",
          query={"status": "open, accepted or declined"}),
    Route("POST", "/api/v1/noticed", "notice",
          "Look again at who you wrote to in the last 30 days (your Sent mail, headers only) and offer up to three "
          "starting keys, at the next run (started at once). Anyone offered before, whatever you said, is not "
          "offered again. Nothing changes until you say yes.", changes=True),
    Route("POST", "/api/v1/offers/{offer_id}/answer", "offer_answer",
          "Answer an offer: yes adds a key (revocable on the approval page) from the next run; no is remembered "
          "and the offer is not made again.", body={"answer": "yes or no"}, changes=True),
    Route("POST", "/api/v1/tasks/{task_id}/stop", "task_stop",
          "Stop a task you approved: from the next run (started at once) Steward takes no further step "
          "under it. STOP halts everything at once.", changes=True),
    Route("GET", "/api/v1/negotiations", "negotiations", "Meeting negotiations and their state.",
          query={"state": "new, proposed, held, confirmed, declined, expired, cancelled or closed"}),
    Route("GET", "/api/v1/negotiations/{nid}", "negotiation", "One negotiation with its full history."),
    Route("GET", "/api/v1/outbox", "outbox", "The undo window: what is queued to go out, and what recently went or was cancelled."),
    Route("POST", "/api/v1/outbox/{bundle_id}/cancel", "cancel", "Cancel one queued send before it goes out.",
          changes=True),
    Route("POST", "/api/v1/stop", "stop", "Engage the kill switch: the run stops and every queued send is cancelled.",
          body={"reason": "optional, up to 200 characters"}, changes=True),
    Route("POST", "/api/v1/resume", "resume", "Release the kill switch. The worker carries on at once.", changes=True),
    Route("GET", "/api/v1/model", "model",
          "Settings › AI service: the service, address, model and system prompt prefix the next run uses, and the "
          "key only masked (eight dots and its last four characters). Never the key."),
    Route("POST", "/api/v1/model", "model_save",
          "Save the AI service form as it is; the next run uses it, and it wins over the environment. The key is "
          "stored encrypted in the state folder; the answer has it only masked and the audit log never has it. The "
          "masked key sent back unchanged keeps the saved one, unless the service or the address's host or port changed (then "
          "it must be pasted again); an empty api_key clears it.",
          body={"provider": "openai (any OpenAI-compatible server), anthropic, gemini or mock (AI features off: the built-in rules)",
                "base_url": "the service's address: https://, or http:// to this computer or a private network (openai; anthropic only at anthropic.com)",
                "model": "a model id (empty: the service's default)",
                "api_key": "the key; empty for a local model",
                "system_prefix": "text put before the system prompt (openai), e.g. /no_think"},
          changes=True),
    Route("POST", "/api/v1/model/check", "model_check",
          "Check Connection: one tiny request to the saved service. ok true, or ok false with the reason in words "
          "(never the key).", changes=True),
    Route("GET", "/api/v1/model/models", "model_models", "The model ids the saved service offers (empty if it cannot be asked)."),
    Route("GET", "/api/v1/gmail", "gmail",
          "Connect Gmail: whether this server reads a signed-in mailbox (connected), whether a sign-in token is "
          "stored (token_saved), the address that signed in (OWNER_EMAIL while that is not known) and whether "
          "it is another account than OWNER_EMAIL (mismatch), whether the Google client file is in place, whether this "
          "is a sandbox server (mock), whether a sign-in is running (busy) and why the last one failed (error). "
          "Never the client file or the token."),
    Route("POST", "/api/v1/gmail/client", "gmail_client",
          "Store the OAuth client file Google Cloud downloads for a Desktop app client: the body is that JSON "
          "itself. Only the fields a sign-in uses are kept, owner-only (mode 600), and never shown again; the "
          "audit log has none of it. 400 with the reason if it is not such a file or names a sign-in address "
          "that is not Google's.", changes=True),
    Route("POST", "/api/v1/gmail/connect", "gmail_connect",
          "Start the Google sign-in (202): the consent page opens in the owner's browser, and the token is "
          "stored owner-only when the owner agrees. One at a time (409 while one runs, and 409 without a client "
          "file); a sign-in left unfinished ends after five minutes. A sandbox server stores the token and "
          "uses it after a restart.", changes=True),
    Route("POST", "/api/v1/gmail/disconnect", "gmail_disconnect",
          "Delete the stored sign-in token (the client file stays). 200 also when there was none. A sign-in "
          "still waiting in the browser is thrown away when it ends.", changes=True),
    Route("GET", "/api/v1/metrics", "metrics", "Counters in the Prometheus text format."),
    Route("GET", "/api/v1/audit", "audit", "Every change made through this API, newest first.",
          query={"limit": "1 to 500 (default 100)"}),
]


def api_token(settings: Settings) -> str:
    """STEWARD_API_TOKEN, or the one kept in .steward/api_token (created on first use)."""
    import os

    env = os.environ.get("STEWARD_API_TOKEN", "").strip()
    if env:
        return env
    path = settings.state_dir / "api_token"
    try:
        token = path.read_text().strip()
        if len(token) >= 24:
            return token
    except OSError:
        pass
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(token + "\n")
    return token


def token_source(settings: Settings) -> str:
    import os

    return "STEWARD_API_TOKEN" if os.environ.get("STEWARD_API_TOKEN", "").strip() else str(settings.state_dir / "api_token")


Reply = tuple[int, object]  # (status, payload)


class Api:
    def __init__(self, settings: Settings, store: Store, worker: Worker | None = None, page_token: str = ""):
        self.settings = settings
        self.store = store
        self.worker = worker
        self.page_token = page_token
        self.token = api_token(settings)
        self._routes = [(r, r.regex()) for r in ROUTES]
        self._changes: deque[float] = deque()
        self._limit_lock = threading.Lock()
        self._synced = 0.0
        self._sync_lock = threading.Lock()
        # Connect Gmail: one sign-in at a time. gmail_sign_in(settings) returns the token JSON (or an object
        # with to_json()); None means gmailconnect.SIGN_IN, the real browser flow.
        self.gmail_sign_in = None
        self.gmail_whoami = None  # (settings, credentials) -> the address that signed in; None is the real one
        self._gmail_lock = threading.Lock()
        self._gmail_busy = False
        self._gmail_error = ""

    # ---- plumbing

    def authorized(self, headers: Mapping[str, str] | Message) -> bool:
        bearer = headers.get("Authorization", "")
        if bearer.startswith("Bearer ") and secrets.compare_digest(bearer[7:].strip(), self.token):
            return True
        page = headers.get("X-Steward-Token", "")
        return bool(self.page_token) and secrets.compare_digest(page, self.page_token)

    def _rate_ok(self) -> bool:
        now = time.monotonic()
        with self._limit_lock:
            while self._changes and now - self._changes[0] > 60:
                self._changes.popleft()
            if len(self._changes) >= CHANGES_PER_MINUTE:
                return False
            self._changes.append(now)
            return True

    def fresh(self) -> None:
        """Sync the database at most once a second, so the API shows a run as it happens."""
        with self._sync_lock:
            if time.monotonic() - self._synced < 1.0:
                return
            try:
                self.store.sync(self.settings)
            finally:
                self._synced = time.monotonic()

    def handle(self, method: str, path: str, query: dict, headers: Mapping[str, str] | Message,
               body: bytes) -> tuple[int, object, str]:
        """(status, payload, content type). payload is a dict for JSON, a str for text."""
        route, params = self._match(method, path)
        if route is None:
            allowed = [r.method for r, rx in self._routes if rx.match(path)]
            if allowed:
                return HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method not allowed", "allowed": allowed}, "json"
            return HTTPStatus.NOT_FOUND, {"error": "no such endpoint", "see": "/api/v1/openapi.json"}, "json"
        try:
            if route.auth and not self.authorized(headers):
                raise ApiError(HTTPStatus.UNAUTHORIZED, "missing or wrong token")
            if route.changes and not self._rate_ok():
                raise ApiError(HTTPStatus.TOO_MANY_REQUESTS, f"more than {CHANGES_PER_MINUTE} changes a minute")
            data = self._body(body, headers) if method == "POST" else {}
            status, payload = getattr(self, "r_" + route.name)(params=params, query=query, data=data)
            ctype = "text" if isinstance(payload, str) else "json"
        except ApiError as exc:
            status, payload, ctype = exc.status, {"error": exc.message}, "json"
        if route.changes:
            try:
                logged = (_model_body(body) if route.name == "model_save"
                          else {"client_file": "(hidden)"} if route.name == "gmail_client"  # it holds a secret
                          else _safe_body(body))
                result = {k: v for k, v in payload.items() if k not in ("suggested", "api_key")} if isinstance(payload, dict) else {}
                self.store.audit(method, path, int(status), {"params": params, "body": logged, "result": result})
            except Exception:  # noqa: BLE001 (an audit write failing must not hide the answer)
                pass
        return int(status), payload, ctype

    def _match(self, method: str, path: str):
        for route, rx in self._routes:
            if route.method == method:
                m = rx.match(path)
                if m:
                    return route, {k: unquote(v) for k, v in m.groupdict().items()}
        return None, {}

    @staticmethod
    def _body(body: bytes, headers) -> dict:
        if not body:
            return {}
        if len(body) > MAX_BODY:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, f"body over {MAX_BODY} bytes")
        if not (headers.get("Content-Type") or "").split(";")[0].strip().lower() == "application/json":
            raise ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send JSON (Content-Type: application/json)")
        try:
            data = json.loads(body)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "body is not valid JSON") from None
        if not isinstance(data, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "body must be a JSON object")
        return data

    # ---- routes

    def r_health(self, **_: object) -> Reply:
        from .version import package_version

        return HTTPStatus.OK, {"ok": True, "version": package_version()}

    def r_openapi(self, **_: object) -> Reply:
        return HTTPStatus.OK, openapi()

    def r_status(self, **_: object) -> Reply:
        from .safety import latest_kill_report, read_stop

        self.fresh()
        stop = read_stop(self.settings.stop_file)
        return HTTPStatus.OK, {
            "worker": self.worker.status() if self.worker else {"state": "none (read-only server)"},
            "kill_switch": {"engaged": bool(stop), **{k: stop[k] for k in ("source", "reason", "at") if k in stop}},
            "last_kill_report": {k: v for k, v in latest_kill_report(self.settings).items()
                                 if k in ("tripped_by", "reason", "tripped_at", "latency_ms", "cancelled_queued")},
            "mode": self.settings.mode, "llm": self.settings.llm, "dry_run": self.settings.dry_run,
            "demo": bool(self.settings.demo and self.settings.mode == "mock"),
            "totals": self.store.totals(), "schema_version": self.store.version(),
            "alert": alerts.current(self.settings)}

    def r_runs(self, query: dict, **_: object) -> Reply:
        self.fresh()
        status = query.get("status", "")
        if status and status not in RUN_STATUSES:
            raise ApiError(HTTPStatus.BAD_REQUEST, "status must be one of " + ", ".join(sorted(RUN_STATUSES)))
        before = query.get("before", "")
        if before and not re.fullmatch(r"[0-9T:.+\-Z]{4,40}", before):
            raise ApiError(HTTPStatus.BAD_REQUEST, "before must be an ISO time")
        return HTTPStatus.OK, {"runs": self.store.runs(_int(query, "limit", 50, 1, 500), status, before)}

    def r_run_now(self, **_: object) -> Reply:
        if self.worker is None:
            raise ApiError(HTTPStatus.CONFLICT, "this server has no worker (started read-only)")
        ok, why = self.worker.request_run()
        if not ok:
            raise ApiError(HTTPStatus.CONFLICT, why)
        return HTTPStatus.ACCEPTED, {"accepted": True, "message": why}

    def r_run(self, params: dict, query: dict, **_: object) -> Reply:
        run_id = params["run_id"]
        if not RUN_ID.fullmatch(run_id):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad run id")
        self.fresh()
        run = self.store.run(run_id)
        if run is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "no such run")
        events = self.store.events(run_id, _int(query, "after", 0, 0, 10**9), _int(query, "limit", 500, 1, 2000),
                                   full=query.get("full") == "1")
        return HTTPStatus.OK, {"run": run, "events": events}

    def r_actions(self, query: dict, **_: object) -> Reply:
        tool = query.get("tool", "")
        if tool and tool not in TOOLS:
            raise ApiError(HTTPStatus.BAD_REQUEST, "tool must be one of the twelve: " + ", ".join(sorted(TOOLS)))
        kind = query.get("type", "")
        if kind and not re.fullmatch(r"[a-z_]{2,30}", kind):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad type")
        status = query.get("status", "")
        if status and not re.fullmatch(r"[a-z_]{2,20}", status):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad status")
        since = query.get("since", "")
        if since and not re.fullmatch(r"[0-9T:.+\-Z]{4,40}", since):
            raise ApiError(HTTPStatus.BAD_REQUEST, "since must be an ISO time")
        self.fresh()
        return HTTPStatus.OK, {"actions": self.store.actions(tool, status, since, _int(query, "limit", 200, 1, 500),
                                                             kind)}

    def r_emails(self, query: dict, **_: object) -> Reply:
        lane = query.get("lane", "")
        if lane and not re.fullmatch(r"[a-z_]{2,30}", lane):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad lane")
        text = query.get("q", "")[:100]
        since, before = query.get("since", ""), query.get("before", "")
        for name, value in (("since", since), ("before", before)):
            if value and not re.fullmatch(r"[0-9T:.+\-Z]{4,40}", value):
                raise ApiError(HTTPStatus.BAD_REQUEST, f"{name} must be an ISO time")
        self.fresh()
        rows = self.store.emails(_int(query, "limit", 100, 1, 1000), lane, text, since, before)
        return HTTPStatus.OK, {"emails": rows, "counts": self.store.email_counts(rows)}

    def r_email(self, params: dict, **_: object) -> Reply:
        email_id = params["email_id"]
        if not EMAIL_ID.fullmatch(email_id):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad email id")
        self.fresh()
        found = self.store.email(email_id)
        if found is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "no such email")
        return HTTPStatus.OK, found

    def r_calendar(self, query: dict, **_: object) -> Reply:
        from .ledger import Ledger

        low, high = query.get("from", ""), query.get("to", "")
        for name, value in (("from", low), ("to", high)):
            if value and not re.fullmatch(r"[0-9T:.+\-Z]{4,40}", value):
                raise ApiError(HTTPStatus.BAD_REQUEST, f"{name} must be an ISO date or time")
        ledger = Ledger(self.settings.state_dir)
        items = [{"kind": "meeting", "event_id": eid, "start": b.get("start", ""), "end": b.get("end", ""),
                  "title": b.get("subject", ""), "with": b.get("sender", ""), "state": b.get("status", ""),
                  "negotiation": b.get("negotiation", "")} for eid, b in ledger.bookings.items()]
        for nid, n in ledger.negotiations.items():
            items += [{"kind": "hold", "event_id": h.get("event_id", ""), "start": h.get("start", ""),
                       "end": h.get("end", ""), "title": n.get("title") or n.get("subject", ""),
                       "with": n.get("sender", ""), "state": n.get("state", ""), "negotiation": nid,
                       "round": h.get("round", n.get("round", 0))} for h in n.get("holds", [])]
        for i in items:  # one ISO form, whether the ledger kept "2026-12-04T16:00" or "2026-12-04 16:00"
            i["start"], i["end"] = (str(v).replace(" ", "T", 1) for v in (i["start"], i["end"]))
        items = [i for i in items if (not low or i["end"][:len(low)] >= low) and (not high or i["start"][:len(high)] <= high)]
        items.sort(key=lambda i: i["start"])
        return HTTPStatus.OK, {"calendar": items, "timezone": self.settings.timezone, "today": _today(self.settings)}

    def _owner_request(self, event_id: str, op: str, day: str = "") -> tuple[int, dict]:
        from datetime import date

        from .ledger import Ledger
        from .owner import EVENT_ID, write_request

        if not EVENT_ID.fullmatch(event_id):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad event id")
        if self.settings.stop_file.exists():
            raise ApiError(HTTPStatus.CONFLICT, "the kill switch is engaged; resume first")
        booking = Ledger(self.settings.state_dir).bookings.get(event_id)
        if not booking or booking.get("status") != "active":
            raise ApiError(HTTPStatus.NOT_FOUND, "no active meeting that Steward booked has that id")
        if op == "move":
            try:
                weekday = date.fromisoformat(day).weekday()
            except ValueError:
                raise ApiError(HTTPStatus.BAD_REQUEST, "day must be YYYY-MM-DD") from None
            if weekday >= 5:
                raise ApiError(HTTPStatus.CONFLICT, "Steward books on weekdays only")
            if day < _today(self.settings):
                raise ApiError(HTTPStatus.CONFLICT, "that day is in the past")
            if str(booking.get("start", ""))[:10] == day:
                raise ApiError(HTTPStatus.CONFLICT, "the meeting is already on that day")
        try:
            record = write_request(self.settings, event_id, op, day, source="api")
        except FileExistsError:
            raise ApiError(HTTPStatus.CONFLICT, "a change to this meeting is already waiting for the next run") from None
        if self.worker:
            self.worker.request_run()
        return HTTPStatus.ACCEPTED, {"accepted": True, **record,
                                     "next": "the next run plans it, through the guard and the undo window"}

    def r_plan_suggestions(self, query: dict, **_: object) -> Reply:
        from .planlink import suggestions

        email_id = query.get("email_id", "")
        if email_id and not EMAIL_ID.fullmatch(email_id):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad email id")
        from .owner import pending

        waiting = {r["event_id"] for r in pending(self.settings) if r.get("op") == "add_blocks"}
        rows = [{**r, "waiting": r["id"] in waiting} for r in suggestions(self.settings.state_dir, email_id)]
        return HTTPStatus.OK, {"suggestions": rows, "timezone": self.settings.timezone}

    def r_plan_add(self, params: dict, **_: object) -> Reply:
        from .owner import write_request
        from .planlink import load

        if self.settings.stop_file.exists():
            raise ApiError(HTTPStatus.CONFLICT, "the kill switch is engaged; resume first")
        record = load(self.settings.state_dir, params["plan_id"])
        if record is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "no suggestion has that id")
        if record.get("status") != "suggested":
            raise ApiError(HTTPStatus.CONFLICT, "these blocks were already added")
        try:
            out = write_request(self.settings, record["id"], "add_blocks", source="api")
        except FileExistsError:
            raise ApiError(HTTPStatus.CONFLICT, "these blocks are already waiting for the next run") from None
        if self.worker:
            self.worker.request_run()
        return HTTPStatus.ACCEPTED, {"accepted": True, **out,
                                     "next": "the next run adds the blocks still ahead and still free"}

    def r_move(self, params: dict, data: dict, **_: object) -> Reply:
        return self._owner_request(params["event_id"], "move", str(data.get("day", "")).strip())

    def r_cancel_meeting(self, params: dict, **_: object) -> Reply:
        return self._owner_request(params["event_id"], "cancel")

    def r_demo_visitor(self, **_: object) -> Reply:
        from .simulate import ring

        if not (self.settings.demo and self.settings.mode == "mock"):
            raise ApiError(HTTPStatus.NOT_FOUND, "only in the sandbox demo (python -m steward demo)")
        if self.settings.stop_file.exists():
            raise ApiError(HTTPStatus.CONFLICT, "the kill switch is engaged; resume first")
        try:
            visitor = ring(self.settings)
        except LookupError as e:
            raise ApiError(HTTPStatus.CONFLICT, str(e)) from None
        if self.worker:
            self.worker.request_run()
        return HTTPStatus.ACCEPTED, {"accepted": True, **visitor,
                                     "next": "the next run reads it and asks you, through the undo window"}

    def r_requests(self, **_: object) -> Reply:
        from .outbox import Outbox
        from .owner import recent

        # a change that went to the outbox ends as that letter does: sent, or not sent (Undo or STOP)
        sends = {o["id"]: o["status"] for o in Outbox(self.settings.state_dir).view()}
        rows = recent(self.settings)
        for r in rows:
            if r.get("status") == "queued" and sends.get(r.get("detail")) in ("sent", "cancelled"):
                r["status"] = "done" if sends[r["detail"]] == "sent" else "not sent"
        return HTTPStatus.OK, {"requests": rows}

    def r_story(self, query: dict, **_: object) -> Reply:
        self.fresh()
        return HTTPStatus.OK, self.store.story(self.settings.timezone, _int(query, "limit", 500, 1, 1000))

    def r_safety(self, **_: object) -> Reply:
        from .safety import read_stop
        from .trace import latest_trace, read_trace
        from .web import _breakers

        self.fresh()
        path = latest_trace(self.settings.trace_dir)
        try:
            events = read_trace(path) if path else []
        except (OSError, ValueError):
            events = []
        reports = []
        folder = self.settings.state_dir / "kill-reports"
        for f in sorted(folder.glob("kill-*.json"), reverse=True)[:50] if folder.exists() else []:
            try:
                r = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            reports.append({"file": f.name, "tripped_by": r.get("tripped_by"), "reason": r.get("reason"),
                            "at": r.get("tripped_at"), "latency_ms": r.get("latency_ms"),
                            "in_flight": r.get("in_flight"), "cancelled": r.get("cancelled_queued", [])[:20],
                            "already_done": r.get("already_done", [])[:20]})
        stop = read_stop(self.settings.stop_file)
        events_of = lambda kind: self.store.actions(kind=kind, limit=50)  # noqa: E731
        return HTTPStatus.OK, {
            "kill_switch": {"engaged": bool(stop), **{k: stop[k] for k in ("source", "reason", "at") if k in stop}},
            "breakers": _breakers(self.settings, events), "breakers_run": events[0]["run_id"] if events else "",
            "blocks_by_rule": self.store.blocks_by_rule(), "blocks": events_of("guardrail_block"),
            "breaker_trips": events_of("breaker_trip"), "stops": events_of("kill_switch"), "kill_reports": reports,
            "held": [e for e in self.store.emails(limit=200) if e["outcome"] == "held"]}

    def r_blocks(self, **_: object) -> Reply:
        self.fresh()
        return HTTPStatus.OK, {"blocks_by_rule": self.store.blocks_by_rule()}

    def r_questions(self, query: dict, **_: object) -> Reply:
        from .ledger import Ledger

        status = query.get("status", "")
        if status and status not in ("open", "answered", "expired"):
            raise ApiError(HTTPStatus.BAD_REQUEST, "status must be open, answered or expired")
        self.fresh()
        rows = self.store.questions(status)
        asked = Ledger(self.settings.state_dir).questions
        for r in rows:  # who is asking, for what and why, so the question card on Your week can show it
            q = asked.get(r["qid"]) or {}
            mail, cls = q.get("email") or {}, q.get("classification") or {}
            r["name"] = str(mail.get("from_name") or "")[:60]
            r["why"] = str(q.get("why") or "")[:200]
            r["asks"] = [t for t in (cls.get("proposed_times") or [])[:3] if isinstance(t, dict)]
            sender = str(mail.get("from_addr", "")).lower()
            r["exchanged"] = self.store.rows("SELECT COUNT(DISTINCT email_id) AS n FROM events WHERE sender = ?",
                                             (sender,))[0]["n"] if sender else 0
            if q.get("email"):  # the approval slip: structured fields only, no model-written text
                tz = ZoneInfo(self.settings.timezone)
                r["slip"] = grants.slip(q, "BOOK" if "BOOK" in (q.get("options") or []) else "PROPOSE",
                                        self.settings, tz)
                r["slips"] = {o: grants.slip(q, o, self.settings, tz) for o in (q.get("options") or [])
                              if o in grants.APPROVE}  # what each approve button would allow
                r["scopes"] = {o: grants.SCOPES.get(o, o) for o in (q.get("options") or [])}
            r["facts"] = (q.get("signals") or {}).get("facts") or {}  # the evidence, checked by code
            cal = q.get("calendar") or {}
            if cal.get("day"):  # the asked-for time on that day's calendar, as checked when Steward asked
                r["day"] = {**cal["day"], "asked": {"start": cal.get("start", ""), "minutes": cal.get("minutes", 0),
                                                    "state": cal.get("state", "")}}
            if q.get("emailed") in ("waiting", "queued"):  # open now; only its email waits (question_budget.py)
                wait = q.get("wait") or {}
                r["email"], r["asks_at"], r["waiting_because"] = "waiting", wait.get("asks_at", ""), wait.get("why", "")
        return HTTPStatus.OK, {"questions": rows}

    def r_keys(self, **_: object) -> Reply:
        from .clock import now_utc
        from .ledger import Ledger

        self.fresh()
        s, today = self.settings, now_utc().date()
        keys, problems = grants.load(s.keys_file)
        env = s.env_allowlist if s.env_allowlist is not None else s.allowlist
        standing = [{"who": w, "kind": "book", "until": None, "state": "on", "source": ".env"} for w in env]
        standing += [k.view(today) for k in keys if k.kind == "book"]
        ledger = Ledger(s.state_dir)
        tasks = sorted(ledger.missions.values(), key=lambda m: m.get("opened_at", ""), reverse=True)[:50]
        permits = sorted(({"id": k, **v} for k, v in ledger.permits.items()),
                         key=lambda p: p.get("at", ""), reverse=True)[:30]
        totals = self.store.totals()
        done = totals["actions_by_tool"]
        return HTTPStatus.OK, {
            "baseline": list(grants.BASELINE), "needs_key": list(grants.NEEDS_KEY),
            "keys": standing, "never": [k.view(today) for k in keys if k.kind == "never"],
            "own_domain": s.allow_owner_domain, "problems": problems,
            "caps": {"sends_per_run": s.max_sends_per_run, "events_per_run": s.max_events_per_run,
                     "task_rounds": s.max_rounds, "task_days": s.task_days, "permit_minutes": s.permit_minutes},
            "tasks": tasks, "permits": permits,
            "totals": {"sent_for_you": sum(n for k, n in done.items() if k.split(":")[1] == "done"
                                           and k.split(":")[0] in grants.NEEDS_KEY),
                       "asked_you": done.get("ask_owner:done", 0),
                       "stopped": sum(totals["blocks_by_rule"].values()),
                       "you_undid": len(self.store.actions(kind="undo", limit=1000))}}

    def r_key_off(self, data: dict, **_: object) -> Reply:
        who = grants.normalise(str(data.get("who", "")))
        if not who:
            raise ApiError(HTTPStatus.BAD_REQUEST, "who must be an address or an @domain")
        if grants.turn_off(self.settings.keys_file, who):
            return HTTPStatus.OK, {"off": who, "next": "from the next run Steward asks you about them again"}
        env = self.settings.env_allowlist if self.settings.env_allowlist is not None else self.settings.allowlist
        if who in env:
            raise ApiError(HTTPStatus.CONFLICT, "that key is in REPLY_ALLOWLIST in .env; change it there")
        raise ApiError(HTTPStatus.NOT_FOUND, "no such key in keys.md")

    def r_grants(self, **_: object) -> Reply:
        from .clock import now_utc
        from .ledger import Ledger

        s, today = self.settings, now_utc().date()
        keys, problems = grants.load(s.keys_file)
        env = s.env_allowlist if s.env_allowlist is not None else s.allowlist
        items = []
        for who in env:
            items.append({"id": "env:" + who, "who": who, "kind": "book", "state": "on", "until": None,
                          "scope": grants.SCOPES["ALWAYS"], "source": ".env",
                          "what": f"Book meetings with {who} and answer them, without asking you.",
                          "revoke": None, "note": "set in REPLY_ALLOWLIST in .env; change it there"})
        for k in keys:
            v = k.view(today)
            what = (f"Book meetings with {k.who} and answer them, without asking you" if k.kind == "book"
                    else f"Never answer {k.who} and never ask you about them")
            items.append({"id": "key:" + k.who, **v, "scope": grants.SCOPES["ALWAYS" if k.kind == "book" else "NEVER"],
                          "what": what + (f", until {v['until']}." if v["until"] else "."),
                          "revoke": {"method": "POST", "path": "/api/v1/keys/off", "body": {"who": k.who}}
                          if v["state"] == "on" else None})
        for task in sorted(Ledger(s.state_dir).missions.values(), key=lambda m: m.get("opened_at", ""), reverse=True)[:50]:
            active = task.get("status") == "active"
            slip_ = task.get("slip") or {}
            items.append({"id": "task:" + task["id"], "who": task.get("counterpart", ""), "kind": "task",
                          "subject": str(slip_.get("subject", "")),
                          "state": "on" if active else str(task.get("status", "")), "until": task.get("expires_at", "")[:10],
                          "scope": slip_.get("scope") or grants.SCOPES.get(task.get("answer", ""), ""),
                          "what": f"{task.get('goal', '')}, in one Gmail conversation"
                                  + (f" (“{slip_['subject']}”)" if slip_.get("subject") else "") + ".",
                          "revoke": {"method": "POST", "path": f"/api/v1/tasks/{task['id']}/stop", "body": {}}
                          if active else None})
        on = [i for i in items if i["state"] == "on"]
        return HTTPStatus.OK, {"grants": items, "active": len(on), "problems": problems,
                               "baseline": "Always allowed, reaching no one but you: read mail and the calendar, "
                                           "label and archive in your own mailbox, write to you, release its own holds."}

    def r_key_add(self, data: dict, **_: object) -> Reply:
        from datetime import date

        who = grants.normalise(str(data.get("who", "")))
        kind = str(data.get("kind", "")).strip().lower()
        if not who or kind not in ("book", "never"):
            raise ApiError(HTTPStatus.BAD_REQUEST, "who must be an address or @domain, and kind book or never")
        until = None
        if data.get("until"):
            try:
                until = date.fromisoformat(str(data["until"]))
            except ValueError:
                raise ApiError(HTTPStatus.BAD_REQUEST, "until is a date, YYYY-MM-DD") from None
        key = grants.add(self.settings.keys_file, who, kind, until)
        return HTTPStatus.OK, {"key": {"who": key.who, "kind": key.kind, "until": until.isoformat() if until else None},
                               "next": "in force from the next run"}

    def r_revoke_all(self, **_: object) -> Reply:
        from .ledger import Ledger

        s = self.settings
        keys, _ = grants.load(s.keys_file)
        off = [k.who for k in keys if k.kind == "book" and k.on]
        for who in off:
            grants.turn_off(s.keys_file, who)
        tasks = [t["id"] for t in Ledger(s.state_dir).missions.values() if t.get("status") == "active"]
        for tid in tasks:
            grants.ask_stop(s.state_dir, tid)
        dropped = []
        for path in sorted((s.state_dir / "answers").glob("Q-*.json")) if (s.state_dir / "answers").exists() else []:
            dropped.append(path.stem)
            path.unlink(missing_ok=True)
        if self.worker and tasks:
            self.worker.request_run()
        env = s.env_allowlist if s.env_allowlist is not None else s.allowlist
        return HTTPStatus.OK, {"keys_off": off, "tasks_stopping": tasks, "approvals_dropped": dropped,
                               "still_in_env": list(env),
                               "next": "nothing more goes out under them; tasks are stopped by the next run"}

    def r_summary(self, query: dict, **_: object) -> Reply:
        from datetime import timedelta

        from .clock import now_utc

        days = _int(query, "days", 7, 1, 90)
        since = (now_utc() - timedelta(days=days)).isoformat(timespec="seconds")
        self.fresh()
        rows = self.store.emails(limit=100000, since=since)
        c = self.store.email_counts(rows)
        changes = self.store.rows("SELECT path FROM api_audit WHERE at>=? AND status<300", (since,))
        revoked = sum(1 for r in changes if r["path"].endswith(("/keys/off", "/revoke-all", "/cancel"))
                      or r["path"].startswith("/api/v1/tasks/"))
        return HTTPStatus.OK, {"days": days, "since": since, "emails": c["emails"],
                               "handled_for_you": c["handled_alone"], "asked_you": c["asked_owner"],
                               "stopped": c["held"], "left_for_you": c["left_for_owner"],
                               "revoked_or_undone": revoked + c["undone"]}

    def r_held(self, **_: object) -> Reply:
        self.fresh()
        released = self._released()
        rows = [r for r in self.store.emails(limit=500) if r.get("outcome") == "held" or r.get("lane") == "suspicious"]
        return HTTPStatus.OK, {"held": [{"email_id": r["email_id"], "sender": r["sender"], "from_name": r["from_name"],
                                         "subject": r["subject"], "ts": r.get("ts", ""),
                                         "reasons": (r.get("hard") or r.get("reasons") or [])[:5],
                                         "released": r["email_id"] in released} for r in rows]}

    def _released(self) -> set[str]:
        from .release import released

        return released(self.settings)

    def r_release(self, params: dict, **_: object) -> Reply:
        from .release import ask_release

        email_id = params["email_id"]
        if not EMAIL_ID.fullmatch(email_id):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad email id")
        self.fresh()
        if not any(r["email_id"] == email_id and (r.get("outcome") == "held" or r.get("lane") == "suspicious")
                   for r in self.store.emails(limit=500)):
            raise ApiError(HTTPStatus.NOT_FOUND, "Steward did not stop that email")
        if not ask_release(self.settings, email_id):
            raise ApiError(HTTPStatus.CONFLICT, "already released")
        if self.worker:
            self.worker.request_run()
        return HTTPStatus.ACCEPTED, {"releasing": email_id, "next": "the next run takes the Stopped label off it"}

    def r_offers(self, query: dict, **_: object) -> Reply:
        from . import learn
        from .ledger import Ledger

        status = query.get("status", "")
        if status and status not in ("open", "accepted", "declined"):
            raise ApiError(HTTPStatus.BAD_REQUEST, "status must be open, accepted or declined")
        rows = learn.offers(Ledger(self.settings.state_dir), status)
        for r in rows:
            r["question"] = learn.question_text(r)
            r["waiting"] = learn.answer_file(self.settings.state_dir, r["id"]).exists()
        return HTTPStatus.OK, {"offers": rows}

    def r_notice(self, **_: object) -> Reply:
        from . import noticed

        noticed.ask_again(self.settings.state_dir)
        if self.worker:
            self.worker.request_run()
        return HTTPStatus.ACCEPTED, {"noticing": True, "next": "the next run reads your Sent mail and lists what it "
                                                               "noticed with the offers (GET /api/v1/offers)"}

    def r_offer_answer(self, params: dict, data: dict, **_: object) -> Reply:
        from . import learn
        from .ledger import Ledger

        oid = params["offer_id"]
        if not learn.OID.fullmatch(oid):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad offer id")
        word = str(data.get("answer", "")).strip().lower()
        if word not in ("yes", "no"):
            raise ApiError(HTTPStatus.BAD_REQUEST, "answer must be yes or no")
        offer = {o["id"]: o for o in learn.offers(Ledger(self.settings.state_dir))}.get(oid)
        if offer is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "no such offer")
        if offer["status"] != "open":
            raise ApiError(HTTPStatus.CONFLICT, f"the offer is {offer['status']}, not open")
        try:
            record = learn.write_answer(self.settings.state_dir, oid, word == "yes", source="api")
        except FileExistsError:
            raise ApiError(HTTPStatus.CONFLICT, "this offer already has an answer waiting for the next run") from None
        if self.worker:
            self.worker.request_run()
        return HTTPStatus.ACCEPTED, {"accepted": True, **record,
                                     "next": "the next run applies it" + ("; the key is in force from the run after"
                                                                           if word == "yes" else "")}

    def r_task_stop(self, params: dict, **_: object) -> Reply:
        from .ledger import Ledger

        tid = params["task_id"]
        if not TASK_ID.fullmatch(tid):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad task id")
        task = Ledger(self.settings.state_dir).missions.get(tid)
        if not task or task.get("status") != "active":
            raise ApiError(HTTPStatus.CONFLICT, "no such task, or it is not active")
        grants.ask_stop(self.settings.state_dir, tid)  # the run applies it (the ledger is the run's to write)
        if self.worker:
            self.worker.request_run()
        return HTTPStatus.ACCEPTED, {"stopping": tid, "next": "the next run takes no further step under it; "
                                                             "press STOP to halt everything at once"}

    def r_answer(self, params: dict, data: dict, **_: object) -> Reply:
        from .ask import write_local_answer
        from .ledger import Ledger

        qid = params["qid"]
        if not QID.fullmatch(qid):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad question id")
        word = str(data.get("answer", "")).strip().upper()
        question = Ledger(self.settings.state_dir).questions.get(qid)
        if question is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "no such question")
        if question.get("status") != "open":
            raise ApiError(HTTPStatus.CONFLICT, f"the question is {question.get('status')}, not open")
        if word not in question.get("options", []):
            raise ApiError(HTTPStatus.BAD_REQUEST, "answer must be one of " + ", ".join(question.get("options", [])))
        days = data.get("days")
        if days is not None and (word != "ALWAYS" or not isinstance(days, int) or not 1 <= days <= 365):
            raise ApiError(HTTPStatus.BAD_REQUEST, "days is a whole number from 1 to 365, with ALWAYS only")
        try:
            record = write_local_answer(self.settings, qid, word, source="api", days=days)
        except FileExistsError:
            raise ApiError(HTTPStatus.CONFLICT, "this question already has an answer waiting for the next run") from None
        if self.worker:
            self.worker.poke()
        return HTTPStatus.ACCEPTED, {"accepted": True, **record,
                                     "next": "the next run acts on it, through the guard and the undo window"}

    def r_negotiations(self, query: dict, **_: object) -> Reply:
        state = query.get("state", "")
        if state and state not in NEG_STATES:
            raise ApiError(HTTPStatus.BAD_REQUEST, "state must be one of " + ", ".join(sorted(NEG_STATES)))
        self.fresh()
        rows = self.store.negotiations(state)
        for r in rows:
            r.pop("history", None)
        return HTTPStatus.OK, {"negotiations": rows}

    def r_negotiation(self, params: dict, **_: object) -> Reply:
        nid = params["nid"]
        if not NID.fullmatch(nid):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad negotiation id")
        self.fresh()
        rows = [r for r in self.store.negotiations() if r["nid"] == nid]
        if not rows:
            raise ApiError(HTTPStatus.NOT_FOUND, "no such negotiation")
        return HTTPStatus.OK, {"negotiation": rows[0]}

    def r_outbox(self, **_: object) -> Reply:
        from .outbox import Outbox

        return HTTPStatus.OK, {"outbox": list(reversed(Outbox(self.settings.state_dir).view()))}

    def r_cancel(self, params: dict, **_: object) -> Reply:
        from .outbox import Outbox

        bundle = params["bundle_id"]
        if not BUNDLE.fullmatch(bundle):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad id")
        if not Outbox(self.settings.state_dir).request_cancel(bundle):
            raise ApiError(HTTPStatus.NOT_FOUND, "nothing queued with that id")
        if self.worker:
            self.worker.poke()
        return HTTPStatus.OK, {"cancelled": True, "id": bundle}

    def r_stop(self, data: dict, **_: object) -> Reply:
        from .web import engage_kill_switch

        reason = str(data.get("reason", "") or "")[:200]
        cancelled = engage_kill_switch(self.settings, "api" + (f": {reason}" if reason else ""))
        if self.worker:
            self.worker.poke()
        return HTTPStatus.OK, {"stopped": True, "cancelled": cancelled}

    def r_resume(self, **_: object) -> Reply:
        self.settings.stop_file.unlink(missing_ok=True)
        if self.worker:
            self.worker.poke()
        return HTTPStatus.OK, {"stopped": False}

    def _ai(self):
        from .aiservice import AIService

        return AIService(self.settings.state_dir)

    def r_model(self, **_: object) -> Reply:
        return HTTPStatus.OK, self._ai().public_settings(self.settings)

    def r_model_save(self, data: dict, **_: object) -> Reply:
        ai = self._ai()
        try:
            ai.update_settings(data)
        except ValueError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
        ai.apply(self.settings)  # the worker's next run reads these same settings
        return HTTPStatus.OK, ai.public_settings(self.settings)

    def r_model_check(self, **_: object) -> Reply:
        return HTTPStatus.OK, self._ai().check_connection(self.settings)

    def r_model_models(self, **_: object) -> Reply:
        return HTTPStatus.OK, self._ai().list_models()

    def _gmail_status(self) -> dict:
        from . import gmailconnect

        with self._gmail_lock:
            busy, error = self._gmail_busy, self._gmail_error
        return gmailconnect.status(self.settings, busy, error)

    def r_gmail(self, **_: object) -> Reply:
        return HTTPStatus.OK, self._gmail_status()

    def r_gmail_client(self, data: dict, **_: object) -> Reply:
        from . import gmailconnect

        try:
            gmailconnect.save_client_file(self.settings, data)
        except ValueError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
        except OSError:  # the text of an OSError names a path; the owner gets one plain sentence
            raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR,
                           "Steward could not save the client file on this computer.") from None
        with self._gmail_lock:
            self._gmail_error = ""  # what went wrong with the client file before this one
        return HTTPStatus.OK, self._gmail_status()

    def r_gmail_connect(self, **_: object) -> Reply:
        from . import gmailconnect

        if not gmailconnect.has_client_file(self.settings):
            raise ApiError(HTTPStatus.CONFLICT, "there is no Google client file yet; upload it first")
        with self._gmail_lock:
            if self._gmail_busy:
                raise ApiError(HTTPStatus.CONFLICT, "a sign-in is already running")
            self._gmail_busy, self._gmail_error = True, ""
            started = gmailconnect.generation()  # a Disconnect from here on voids this sign-in
        try:
            threading.Thread(target=self._gmail_connect, args=(started,), name="steward-gmail-sign-in",
                             daemon=True).start()
        except BaseException:
            with self._gmail_lock:
                self._gmail_busy = False
            raise
        return HTTPStatus.ACCEPTED, {"accepted": True, "busy": True}

    def _gmail_connect(self, started: int) -> None:
        """The sign-in, off the request thread: it waits for the owner in the browser. The running service
        keeps its mode; a stored token is used from the next start in Gmail mode."""
        from . import gmailconnect

        error = ""
        try:
            try:
                gmailconnect.connect(self.settings, self.gmail_sign_in, self.gmail_whoami, started)
            except Exception as exc:  # noqa: BLE001 (whatever went wrong is told to the owner, in words)
                try:
                    error = gmailconnect.failure(self.settings, exc)
                except Exception:  # noqa: BLE001 (no traceback either: the first error may hold a secret)
                    error = "The sign-in failed."
        finally:  # whatever happened above, the next sign-in can start
            with self._gmail_lock:
                self._gmail_busy = False
                if gmailconnect.generation() == started:  # after a Disconnect there is nothing to report
                    self._gmail_error = error

    def r_gmail_disconnect(self, **_: object) -> Reply:
        from . import gmailconnect

        try:
            gmailconnect.forget_token(self.settings)
        except OSError:
            raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR,
                           "Steward could not delete the sign-in on this computer.") from None
        with self._gmail_lock:
            self._gmail_error = ""
        return HTTPStatus.OK, self._gmail_status()

    def r_metrics(self, **_: object) -> Reply:
        self.fresh()
        return HTTPStatus.OK, metrics(self.store.totals(), self.worker.status() if self.worker else None,
                                      self.settings.stop_file.exists())

    def r_alerts(self, query: dict, **_: object) -> Reply:
        return HTTPStatus.OK, {"current": alerts.current(self.settings),
                               "signed_in_at": _signed_in(self.settings),
                               "alerts": alerts.listing(self.settings, _int(query, "limit", 50, 1, 200))}

    def r_audit(self, query: dict, **_: object) -> Reply:
        return HTTPStatus.OK, {"audit": self.store.audit_log(_int(query, "limit", 100, 1, 500))}


def _today(settings: Settings) -> str:
    """Today's date (YYYY-MM-DD) in the owner's time zone on the clock the runs use: the pinned one of a
    sandbox (MOCK_NOW, the demo's end of the week), else the real one."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from .clock import now_utc

    zone = ZoneInfo(settings.timezone)
    if settings.mode == "mock" and settings.mock_now:
        try:
            pinned = datetime.fromisoformat(settings.mock_now)
            return (pinned if pinned.tzinfo else pinned.replace(tzinfo=zone)).astimezone(zone).date().isoformat()
        except ValueError:
            pass
    return now_utc().astimezone(zone).date().isoformat()


def _signed_in(settings: Settings) -> str | None:
    when = alerts.signed_in_at(settings) if settings.mode == "gmail" else None
    return when.isoformat(timespec="seconds") if when else None


def _int(query: dict, name: str, default: int, low: int, high: int) -> int:
    raw = query.get(name, "")
    if raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{name} must be a whole number") from None
    if not low <= value <= high:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{name} must be from {low} to {high}")
    return value


def _safe_body(body: bytes) -> dict:
    try:
        data = json.loads(body) if body else {}
    except ValueError:
        return {"unparsed_bytes": len(body)}
    if not isinstance(data, dict):
        return {"not_an_object": True}
    # Never stringify arbitrary nested input into the audit log, even for refused requests.
    return {k: "(hidden)" if isinstance(v, (dict, list)) or k.strip().lower().replace("-", "_") in SECRET_FIELDS
            else str(v)[:200] for k, v in data.items()}


SECRET_FIELDS = {"key", "api_key", "token", "password", "secret", "access_token", "refresh_token", "client_secret", "authorization", "apikey"}  # never written to the audit log


def _model_body(body: bytes) -> dict:
    """What the audit log keeps of an AI service save: the service, address and model, never the key."""
    try:
        data = json.loads(body) if body else {}
    except ValueError:
        return {}
    data = data if isinstance(data, dict) else {}
    return {"provider": str(data.get("provider", ""))[:20], "base_url": redact(str(data.get("base_url", ""))[:300]),
            "model": str(data.get("model", ""))[:120], "api_key": "(hidden)"}


def _label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def metrics(totals: dict, worker: dict | None, stopped: bool) -> str:
    """Prometheus text format, version 0.0.4."""
    lines: list[str] = []

    def metric(name: str, kind: str, help_text: str, samples: list[tuple[dict, float]]) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            tag = ",".join(f'{k}="{_label(v)}"' for k, v in labels.items())
            lines.append(f"{name}{{{tag}}} {value}" if tag else f"{name} {value}")

    metric("steward_runs_total", "counter", "Runs by outcome.",
           [({"status": k}, v) for k, v in sorted(totals["runs_by_status"].items())] or [({}, 0)])
    metric("steward_emails_total", "counter", "Emails handled.", [({}, totals["emails"])])
    metric("steward_actions_total", "counter", "Tool results by tool and status.",
           [({"tool": k.split(":")[0], "status": k.split(":")[1]}, v) for k, v in sorted(totals["actions_by_tool"].items())]
           or [({}, 0)])
    metric("steward_guard_blocks_total", "counter", "Steps the guard refused, by rule.",
           [({"rule": k}, v) for k, v in sorted(totals["blocks_by_rule"].items())] or [({}, 0)])
    metric("steward_llm_cost_usd_total", "counter", "Model cost in US dollars.", [({}, totals["cost_usd"])])
    metric("steward_llm_tokens_total", "counter", "Model tokens.",
           [({"direction": "in"}, totals["tokens_in"]), ({"direction": "out"}, totals["tokens_out"])])
    metric("steward_trace_chain_failures", "gauge", "Finished runs whose hash chain does not verify.",
           [({}, totals["chain_failed"])])
    metric("steward_outbox_queued", "gauge", "Sends waiting out the undo window.", [({}, totals["queued"])])
    metric("steward_questions_open", "gauge", "Questions to the owner still open.", [({}, totals["questions_open"])])
    metric("steward_negotiations", "gauge", "Negotiations by state.",
           [({"state": k}, v) for k, v in sorted(totals["negotiations_by_state"].items())] or [({}, 0)])
    metric("steward_kill_switch_engaged", "gauge", "1 while the kill switch is on.", [({}, int(stopped))])
    if worker:
        metric("steward_worker_consecutive_failures", "gauge", "Failed runs in a row.",
               [({}, worker["consecutive_failures"])])
        metric("steward_worker_uptime_seconds", "gauge", "Seconds since serve started.", [({}, worker["uptime_s"])])
    return "\n".join(lines) + "\n"


def openapi() -> dict:
    from .version import package_version

    paths: dict = {}
    for r in ROUTES:
        op: dict = {"operationId": r.name, "summary": r.summary,
                    "responses": {"200": {"description": "OK"}}}
        if r.name in ("run_now", "answer", "gmail_connect"):
            op["responses"] = {"202": {"description": "Accepted"}}
        params = [{"name": n, "in": "path", "required": True, "schema": {"type": "string"}}
                  for n in re.findall(r"\{(\w+)\}", r.path)]
        params += [{"name": n, "in": "query", "required": False, "description": d, "schema": {"type": "string"}}
                    for n, d in r.query.items()]
        if params:
            op["parameters"] = params
        if r.body:
            op["requestBody"] = {"required": r.name == "answer", "content": {"application/json": {"schema": {
                "type": "object", "properties": {k: {"type": "string", "description": d} for k, d in r.body.items()}}}}}
        if r.auth:
            op["security"] = [{"bearer": []}, {"pageToken": []}]
            op["responses"]["401"] = {"description": "Missing or wrong token"}
        else:
            op["security"] = []
        if r.changes:
            op["responses"]["429"] = {"description": f"More than {CHANGES_PER_MINUTE} changes a minute"}
        paths.setdefault(r.path, {})[r.method.lower()] = op
    return {"openapi": "3.1.0",
            "info": {"title": "Steward backend API", "version": f"1 ({package_version()})",
                     "description": "Local API of an unattended Gmail and Calendar agent. Listens on 127.0.0.1 only."},
            "servers": [{"url": "http://127.0.0.1:8765"}],
            "components": {"securitySchemes": {
                "bearer": {"type": "http", "scheme": "bearer", "description": "STEWARD_API_TOKEN or .steward/api_token"},
                "pageToken": {"type": "apiKey", "in": "header", "name": "X-Steward-Token",
                              "description": "the monitor page's own token, new at every start"}}},
            "paths": paths}
