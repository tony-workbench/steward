"""Every route of the REST API, listed once, and the OpenAPI document built from that same table, so the
documentation cannot drift from what the server answers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

CHANGES_PER_MINUTE = 60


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
