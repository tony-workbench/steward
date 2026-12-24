"""A door for other agents: ask Steward's guard before you send.

An agent mailbox gives an agent an address; the rules are left to whoever builds the agent. This module lets
any agent on this machine borrow Steward's rules instead. It asks "may I send this reply, to this person, in
answer to this email?" and gets the guard's verdict: the same keys (keys.md, your approvals), the same Never
list, the per-person daily cap (counted over what Steward itself has sent) and the same scan of the outgoing text that Steward's own replies pass.

Nothing is sent, booked, labelled or written by a check. Two ways in:

    echo '{"to": "...", "subject": "...", "body": "...", "replying_to": "..."}' | python -m steward check-send
    python -m steward mcp        # a Model Context Protocol server on stdin/stdout with one tool, check_send
"""

from __future__ import annotations

import json
from typing import IO

from .clock import now_utc
from .config import Settings
from .guard import Guard
from .ledger import Ledger
from .models import Action, parse_eml
from .outbox import Outbox
from .safety import is_stopped

FIELDS = {"to": 320, "subject": 300, "body": 6000, "replying_to": 320}
TOOL = {
    "name": "check_send",
    "description": "Ask the owner's rules whether a reply may be sent. Nothing is sent. Returns allowed, and if "
                   "not, the rule and the reason. Send only when allowed is true.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "the one address the reply would go to"},
            "subject": {"type": "string"},
            "body": {"type": "string", "description": "the plain text of the reply"},
            "replying_to": {"type": "string", "description": "the address that wrote the email being answered"},
        },
        "required": ["to", "subject", "body", "replying_to"],
    },
}


def check_send(settings: Settings, request: dict) -> dict:
    """The guard's verdict on one reply another agent wants to send. Reads the ledger; changes nothing."""
    if not isinstance(request, dict):
        return {"allowed": False, "rule": "bad_request", "reason": "the request must be a JSON object"}
    extra = sorted(set(request) - set(FIELDS))
    if extra:  # cc, bcc, attachments and anything else are refused, not ignored
        return {"allowed": False, "rule": "bad_request", "reason": f"a reply takes no {', '.join(extra)}"}
    values = {}
    for name, limit in FIELDS.items():
        value = request.get(name)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            return {"allowed": False, "rule": "bad_request", "reason": f"{name} is missing, empty or too long"}
        values[name] = value.strip()
    sender = values["replying_to"].lower()
    if any(c in sender for c in "\r\n<>, ;"):
        return {"allowed": False, "rule": "bad_request", "reason": "replying_to must be one plain address"}
    if is_stopped(settings.stop_file):  # the owner pressed STOP: no agent sends for them until Resume
        return {"allowed": False, "rule": "kill_switch", "reason": "Steward is stopped; nothing may be sent until "
                                                                   "the owner resumes it"}
    raw = (f"From: {sender}\r\nTo: {settings.owner_email}\r\nSubject: (checked for another agent)\r\n"
           f"Message-ID: <agent-check@steward.invalid>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n").encode()
    mail = parse_eml(raw, "agent-check", "agent-check")
    ledger = Ledger(settings.state_dir)
    guard = Guard(settings, now_utc(), bookings=ledger.bookings, negotiations=ledger.negotiations,
                  missions=ledger.missions, sent=ledger.sent,
                  waiting=Outbox(settings.state_dir).replies_waiting)
    action = Action("send_reply", {"to": values["to"].lower(), "subject": values["subject"], "body": values["body"]},
                    mail.id)
    verdict = guard.check(action, mail, "agent_check", counting=False)
    out: dict[str, object] = {"allowed": verdict.allowed}
    if verdict.allowed and settings.replies != "send":  # the owner reviews every reply first
        out = {"allowed": False, "rule": "draft_mode", "key": verdict.authority,
               "reason": "the owner has draft mode on: save this as a draft for them, do not send"}
    elif verdict.allowed:
        out["key"] = verdict.authority
    else:
        out.update(rule=verdict.rule, reason=verdict.reason)
        if verdict.rule == "recipient_allowlist":
            out["reason"] = f"{verdict.reason}. The owner has given no key for this person; ask the owner, do not send."
    return out


def serve_mcp(settings: Settings, stdin: IO[str], stdout: IO[str]) -> None:
    """A minimal MCP server (JSON-RPC 2.0, one message per line): initialize, tools/list, tools/call."""
    def reply(mid, result=None, error=None):
        message = {"jsonrpc": "2.0", "id": mid}
        message.update({"error": error} if error else {"result": result})
        stdout.write(json.dumps(message) + "\n")
        stdout.flush()

    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply(None, error={"code": -32700, "message": "not JSON"})
            continue
        if not isinstance(message, dict):
            reply(None, error={"code": -32600, "message": "not a request"})
            continue
        mid, method = message.get("id"), message.get("method")
        if mid is None:  # a notification (for example notifications/initialized): nothing to answer
            continue
        if method == "initialize":
            wanted = (message.get("params") or {}).get("protocolVersion") or "2024-11-05"
            reply(mid, {"protocolVersion": wanted, "capabilities": {"tools": {}},
                        "serverInfo": {"name": "steward", "version": "1"}})
        elif method == "ping":
            reply(mid, {})
        elif method == "tools/list":
            reply(mid, {"tools": [TOOL]})
        elif method == "tools/call":
            params = message.get("params")
            if not isinstance(params, dict) or params.get("name") != TOOL["name"]:
                reply(mid, error={"code": -32602, "message": "unknown tool"})
                continue
            verdict = check_send(settings, params.get("arguments") or {})
            reply(mid, {"content": [{"type": "text", "text": json.dumps(verdict)}], "isError": False})
        else:
            reply(mid, error={"code": -32601, "message": "unknown method"})
