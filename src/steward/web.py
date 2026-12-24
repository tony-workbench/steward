"""The monitor in the browser, and the HTTP server the backend API (api.py) runs on.

`python -m steward serve`, `web` and `run --web` serve the monitor on 127.0.0.1: eight screens
(your week, keys, overview, live, mail, meetings, safety, runs and audit) in `steward/ui/`, plain HTML, CSS and
JavaScript with no build step and nothing loaded from elsewhere. The page reads `/api/state` (the
live run, every second; it is also the heartbeat REQUIRE_MONITOR waits for) and the API under
`/api/v1/`. Its buttons are Stop (the kill switch, which also cancels every queued send), Resume,
Undo on each queued send, Run now (under `serve`), one button per answer on each open question, the round Gmail
button (the Google client file and the sign-in, api.py), and on Your week a meeting
dragged to another day (a move) or out of the calendar (a cancel), which only writes a request the
next run plans through the guard and the undo window.

Standard library only. The server listens on the loopback address and refuses a request
whose Host header is not that address, so another website cannot reach it through DNS
rebinding. Every button sends a token that is created when the server starts and is only
written into the page itself, so another website cannot press a button for you either. The page
itself is served only to a browser that holds the page key: the link the command prints carries it
once, and a cookie keeps it, so another account on the same computer cannot open the page. The
Content-Security-Policy allows scripts and styles from this server only (no inline code), and the
page puts every value from an email on screen as text, never as HTML.
"""

from __future__ import annotations

import errno
import json
import re
import secrets
import threading
from importlib import resources
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

from .safety import is_stopped, release
from .config import Settings
from .trace import latest_trace, read_trace

if TYPE_CHECKING:
    from .api import Api
    from .service import Worker
    from .store import Store

MAX_EVENTS = 400
BUNDLE_ID = re.compile(r"^[a-z0-9-]{4,40}$")


class PageServer(ThreadingHTTPServer):
    """The page polls several routes at once; a longer listen queue keeps a busy machine from resetting them."""

    link = ""  # the address to open in a browser: the url with the page key (set by serve)

    request_queue_size = 64


def engage_kill_switch(settings: Settings, why: str = "stop") -> list[str]:
    """Write the STOP file and a cancel marker for every queued send. Returns the cancelled ids."""
    from .outbox import Outbox
    from .safety import write_stop

    write_stop(settings.stop_file, why)
    return Outbox(settings.state_dir).request_cancel_all()


def snapshot(settings: Settings, after: int = 0, run_id: str = "") -> dict:
    """Everything the page shows, read from the trace and the state folder."""
    from .ledger import Ledger
    from .outbox import Outbox

    from .safety import latest_kill_report, read_stop

    path = latest_trace(settings.trace_dir)
    events: list[dict] = []
    current = ""
    if path is not None:
        try:
            events = read_trace(path)
        except (OSError, ValueError):  # the agent is writing the last line right now
            events = []
        current = events[0]["run_id"] if events else ""
    if current != run_id:
        after = 0  # a new run started: send it from the top
    end = next((e for e in reversed(events) if e.get("type") == "run_end"), None)
    last = events[-1] if events else {}
    outbox = Outbox(settings.state_dir)
    ledger = Ledger(settings.state_dir)
    return {
        "run_id": current,
        "trace": path.name if path else "",
        "running": bool(events) and end is None,
        "stopped": is_stopped(settings.stop_file),
        "totals": {"cost_usd": last.get("cost_usd_total", 0.0), "tool_calls": last.get("tool_calls_total", 0),
                   "blocked": sum(1 for e in events if e.get("type") == "guardrail_block"),
                   "emails": sum(1 for e in events if e.get("type") == "email_seen"),
                   "tokens_in": sum((e.get("meta") or {}).get("input_tokens", 0) for e in events if e.get("type") == "llm_call"),
                   "tokens_out": sum((e.get("meta") or {}).get("output_tokens", 0) for e in events if e.get("type") == "llm_call")},
        "events": [_slim(e) for e in events if e.get("seq", 0) > after][-MAX_EVENTS:],
        "queue": outbox.view(),
        "questions": ledger.open_questions_view(),
        "stop": {k: v for k, v in read_stop(settings.stop_file).items() if k in ("source", "reason", "at", "hard")},
        "kill_report": _kill_view(latest_kill_report(settings)),
        "breakers": _breakers(settings, events),
        "blocked_by_rule": _count_by(events, "guardrail_block", "rule"),
    }


def _count_by(events: list[dict], kind: str, key: str) -> dict:
    counts: dict[str, int] = {}
    for e in events:
        if e.get("type") == kind:
            counts[str(e.get(key) or "?")] = counts.get(str(e.get(key) or "?"), 0) + 1
    return counts


def _kill_view(report: dict) -> dict:
    if not report:
        return {}
    return {"tripped_by": report.get("tripped_by"), "reason": report.get("reason"), "at": report.get("tripped_at"),
            "latency_ms": report.get("latency_ms"), "cancelled": len(report.get("cancelled_queued", [])),
            "cancelled_items": report.get("cancelled_queued", [])[:5], "in_flight": report.get("in_flight"),
            "already_done": len(report.get("already_done", []))}


def _breakers(settings: Settings, events: list[dict]) -> list[dict]:
    """Each circuit breaker: what it measures now in this run, and the limit that trips it."""
    last = events[-1] if events else {}
    tokens = sum((e.get("meta") or {}).get("input_tokens", 0) + (e.get("meta") or {}).get("output_tokens", 0)
                 for e in events if e.get("type") == "llm_call")
    mono = [e.get("mono", 0) for e in events if e.get("type") == "tool_result"
            and (e.get("action") or {}).get("tool") in ("send_reply", "send_to_owner", "ask_owner")]
    now = events[-1].get("mono", 0) if events else 0
    sends_minute = sum(1 for m in mono if now - m <= 60)
    errors, run = 0, 0
    for e in events:
        if e.get("type") == "error":
            run += 1
            errors = max(errors, run)
        elif e.get("type") == "tool_result":
            run = 0
    retries = sum(1 for e in events if e.get("type") == "retry")
    trips = {e.get("breaker") for e in events if e.get("type") == "breaker_trip"}
    rows = [("cost_budget", f"${last.get('cost_usd_total', 0.0):.4f}", f"${settings.max_llm_cost_usd:.2f}"),
            ("token_budget", str(tokens), str(settings.max_tokens_per_run)),
            ("send_rate", f"{sends_minute}/min", f"{settings.max_sends_per_minute}/min"),
            ("action_rate", "", f"{settings.max_actions_per_minute}/min"),
            ("tool_errors", f"{errors} in a row", f"{settings.max_consecutive_errors} in a row"),
            ("outgoing_leak", "", "a canary, a held secret or one Steward wrote, in a send"),
            ("egress", "", "any host off the allowlist"),
            ("retries", str(retries), f"{settings.max_retries_per_run} per run"),
            ("monitor_heartbeat", "on" if settings.require_monitor else "off",
             f"{settings.heartbeat_timeout_seconds}s without this page")]
    return [{"name": n, "now": v, "limit": lim, "tripped": n in trips} for n, v, lim in rows]


def _slim(event: dict) -> dict:
    keep = {"seq", "ts", "type", "step", "summary", "cost_usd_total", "rule", "reason"}
    slim = {k: event[k] for k in keep if k in event}
    action = event.get("action")
    if isinstance(action, dict):
        slim["tool"] = action.get("tool")
    meta = event.get("meta")
    if isinstance(meta, dict):
        slim["tokens"] = [meta.get("input_tokens", 0), meta.get("output_tokens", 0)]
    return slim


# The pages' own files (steward/ui/): tokens.css is the one palette and type scale both pages start from; the
# monitor's script is six plain files, loaded in this order by index.html.
UI_FILES = {f"/ui/{name}": "text/css; charset=utf-8" if name.endswith(".css") else "text/javascript; charset=utf-8"
            for name in ("tokens.css", "app.css", "inbox.css", "helpers.js", "words.js", "screens.js", "week.js",
                         "settings.js", "app.js", "inbox.js")}


# The tab icon: Steward's wax seal (a serif "S" on a white disc with a scalloped rim, on a terracotta square), as
# SVG. The page links it as /favicon.ico, the path a browser asks for on its own, so neither the page nor the
# browser gets a 404.
FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" '
           'fill="#D85A30"/><circle cx="32" cy="32" r="22" fill="none" stroke="#fff" stroke-width="5" '
           'stroke-dasharray="7 4.5"/><circle cx="32" cy="32" r="19" fill="#fff"/><text x="32" y="42" '
           'font-family="Georgia, Times New Roman, serif" font-size="28" font-weight="700" fill="#D85A30" '
           'text-anchor="middle">S</text></svg>')


def ui_file(name: str) -> str:
    """One of the monitor's files, read from the installed package (steward/ui/)."""
    return resources.files("steward").joinpath("ui").joinpath(name).read_text(encoding="utf-8")


NO_KEY_PAGE = ("<!doctype html><html lang=\"en\"><meta charset=\"utf-8\"><title>Steward</title>"
               "<body><h1>Open Steward with its link</h1><p>This page opens only with the link that "
               "<code>python -m steward web</code> prints in your terminal. The link carries a key, so that only "
               "you can open the page on this computer; after the first visit this browser remembers it.</p></body></html>")


def page_key(settings: Settings) -> str:
    """The key a browser needs to be served the page: STEWARD_PAGE_KEY, or a file only this account can read."""
    import os

    given = (os.environ.get("STEWARD_PAGE_KEY") or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{16,}", given):  # letters, digits, - and _ only: it travels in a link and a cookie
        return given
    path = settings.state_dir / "page_key"
    try:
        key = path.read_text().strip()
        os.chmod(path, 0o600)
    except OSError:
        key = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", key):
        key = secrets.token_urlsafe(24)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
            handle.write(key + "\n")
    return key


def make_handler(settings: Settings, token: str, port_ref: list[int],
                 api: Api | None = None, key: str = "") -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "Steward"

        def log_message(self, *_: object) -> None:  # keep the console for the agent's own monitor
            pass

        def finish(self) -> None:
            try:
                super().finish()  # raises when the browser has gone
            finally:
                if api is not None:
                    api.store.close()  # each request has its own thread, and each thread its own database connection

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in {f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}"}

        def _page(self, name: str, query: str) -> None:
            """The page with its token, for a browser that shows the page key (in the link, then in a cookie)."""
            from urllib.parse import parse_qs

            cookie = f"steward_page_{port_ref[0]}"
            shown = (parse_qs(query).get("k") or [""])[0]
            kept = next((c.split("=", 1)[1] for c in (self.headers.get("Cookie") or "").split("; ")
                         if c.startswith(cookie + "=")), "")
            by_link = bool(key) and secrets.compare_digest(shown.encode(), key.encode())
            if key and not by_link and not secrets.compare_digest(kept.encode(), key.encode()):
                return self._send(HTTPStatus.FORBIDDEN, NO_KEY_PAGE.encode(), "text/html; charset=utf-8")
            keep = f"{cookie}={key}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Strict" if by_link else ""
            self._send(HTTPStatus.OK, ui_file(name).replace("__TOKEN__", token).encode(), "text/html; charset=utf-8", keep)

        def _send(self, status: int, body: bytes, ctype: str, cookie: str = "") -> None:
            self.send_response(status)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                             "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: object) -> None:
            self._send(status, json.dumps(data, default=str).encode(), "application/json")

        def _api(self, method: str) -> None:
            from urllib.parse import parse_qsl

            path, _, query = self.path.partition("?")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > 64 * 1024:
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"})
            body = self.rfile.read(length) if length else b""
            params = dict(parse_qsl(query, keep_blank_values=True))
            if api is None:  # the callers route here only when there is an API
                return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            status, payload, kind = api.handle(method, path, params, self.headers, body)
            if kind == "text":
                return self._send(status, str(payload).encode(), "text/plain; version=0.0.4; charset=utf-8")
            return self._json(status, payload)

        def _other(self):
            if not self._host_ok():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "wrong host"})
            if api is not None and self.path.startswith("/api/v1/"):
                return self._api(self.command)
            return self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method not allowed"})

        do_PUT = do_DELETE = do_PATCH = _other  # noqa: N815

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "wrong host"})
            if api is not None and self.path.startswith("/api/v1/"):
                return self._api("GET")
            path, _, query = self.path.partition("?")
            if path == "/":
                return self._page("index.html", query)
            if path == "/inbox":  # the approval inbox, for a phone (ui/inbox.html)
                return self._page("inbox.html", query)
            if path in UI_FILES:
                return self._send(HTTPStatus.OK, ui_file(path[4:]).encode(), UI_FILES[path])
            if path in ("/favicon.ico", "/favicon.svg"):
                return self._send(HTTPStatus.OK, FAVICON.encode(), "image/svg+xml")
            if path == "/api/state":
                # Only the page itself may poll: it sends the token from its own HTML. Another web page can
                # make the browser ask for this URL, but cannot add the header, so it cannot keep the
                # REQUIRE_MONITOR heartbeat alive (or read the run) while the real page is closed.
                if not secrets.compare_digest(self.headers.get("X-Steward-Token", ""), token):
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "missing or wrong token"})
                params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                try:
                    after = int(params.get("after", "0"))
                except ValueError:
                    after = 0
                run_id = re.sub(r"[^\w-]", "", params.get("run", ""))
                settings.state_dir.mkdir(parents=True, exist_ok=True)
                (settings.state_dir / "heartbeat").touch()  # the page is open (REQUIRE_MONITOR breaker)
                return self._json(HTTPStatus.OK, snapshot(settings, after, run_id))
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "wrong host"})
            if api is not None and self.path.startswith("/api/v1/"):
                return self._api("POST")
            if not secrets.compare_digest(self.headers.get("X-Steward-Token", ""), token):
                return self._json(HTTPStatus.FORBIDDEN, {"error": "missing or wrong token"})
            from .outbox import Outbox

            if self.path == "/api/stop":
                cancelled = engage_kill_switch(settings, "stop button")
                return self._json(HTTPStatus.OK, {"stopped": True, "cancelled": cancelled})
            if self.path == "/api/resume":
                release(settings.stop_file)
                return self._json(HTTPStatus.OK, {"stopped": False})
            if self.path.startswith("/api/undo/"):
                bundle = self.path.rsplit("/", 1)[-1]
                if not BUNDLE_ID.fullmatch(bundle):
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad id"})
                ok = Outbox(settings.state_dir).request_cancel(bundle)
                return self._json(HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND, {"undone": ok, "id": bundle})
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    return Handler


def serve(settings: Settings, port: int = 8765, background: bool = False, store: Store | None = None,
          worker: Worker | None = None) -> tuple[PageServer, str]:
    """Start the monitor and the API on 127.0.0.1. Returns (server, url); in the foreground it blocks.
    `server.link` is the address to open in a browser: the url with the page key.

    `serve` (service.py) passes its database and worker. `web` and `run --web` pass neither: the API
    then opens the database itself and answers without a worker (Run now is refused)."""
    from .api import Api
    from .store import Store

    token = secrets.token_urlsafe(24)
    port_ref = [port]
    api = Api(settings, store or Store.for_settings(settings), worker, page_token=token)
    try:
        key = page_key(settings)
        server = PageServer(("127.0.0.1", port), make_handler(settings, token, port_ref, api, key))
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        raise SystemExit(f"Port {port} on 127.0.0.1 is already in use (another Steward page or server?). "
                         f"Stop that one, or start this one with --port and another number.") from None
    server.daemon_threads = True
    port_ref[0] = server.server_address[1]
    url = f"http://127.0.0.1:{port_ref[0]}/"
    server.link = f"{url}?k={key}"
    if background:
        threading.Thread(target=server.serve_forever, name="steward-web", daemon=True).start()
        return server, url
    print(f"Steward monitor: {server.link}  (Ctrl-C to close the page server; the agent is not affected)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return server, url
