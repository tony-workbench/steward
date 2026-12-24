"""The OpenAI-compatible service and each service's model list: anything that speaks the OpenAI
chat/completions API (a local MLX or Ollama server, llama.cpp, vLLM, OpenAI). Standard library HTTP only. No redirect is followed, so the key header can never
be carried to another host; an answer is read up to 1 MB and within a deadline; a server on this computer
or a private network address is reached directly, never through a proxy.

`OpenAICompatibleClassifier` sends the same system prompt and the same rendered email as the Anthropic and
Gemini classifiers in llm.py, checks the answer with the same `parse_answer`, and asks again the same way
when an answer does not fit. Like them it has no tools and cannot act. Whatever a server sends back, the
result is a `Classification` or a `ClassifierError`, never another exception.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING, Any, Callable

from .config import FALLBACK_PRICE, PRICES_PER_MTOK
from .llm import (MAX_REASKS, MAX_RETRY_AFTER, SYSTEM_PROMPT, ClassifierError, owner_label, parse_answer, render_email,
                  what_was_wrong)
from .models import Category, Classification
from .redact import redact
from .retry import retry_after

if TYPE_CHECKING:
    from .config import Settings
    from .models import Email
    from .signals import Signals

ANTHROPIC_URL = "https://api.anthropic.com"
GEMINI_HOST = "generativelanguage.googleapis.com"
GEMINI_MODELS_URL = f"https://{GEMINI_HOST}/v1beta/models?pageSize=1000"
THINKING = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)  # a local reasoning model's notes before its answer
MAX_ANSWER_BYTES = 1_000_000
# One try waits this long at most and all tries together this long, under the 90 s after which the run gives
# up on an email (agent.classify_with_cancel), so a second try can still happen.
TRY_SECONDS = 40.0
ALL_TRIES_SECONDS = 85.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object,
                         **kwargs: object) -> None:  # a redirect would carry the key header to another host
        return None


HOST_CHARS = re.compile(r"[a-z0-9.-]+")


def _reads_as_number(host: str) -> bool:
    """True if the system would read this name as an IPv4 address written another way (127.1, 0177.0.0.1)."""
    try:
        socket.inet_aton(host)
    except (OSError, ValueError):
        return False
    return True


def _ip(host: str):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def host_of(address: str) -> str:
    try:
        return (urllib.parse.urlsplit(address).hostname or "").lower()
    except ValueError:
        return ""


def endpoint(address: str) -> str:
    """"host:port" of an address: what a saved key belongs to."""
    try:
        parts = urllib.parse.urlsplit(address)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return ""
    return f"{host}:{port or (443 if parts.scheme == 'https' else 80)}" if host else ""


def on_this_network(address: str) -> bool:
    """True for a server on this computer or a private network address: a local model, which costs nothing."""
    host = host_of(address)
    if host == "localhost":
        return True
    ip = _ip(host)
    return bool(ip) and (ip.is_loopback or ip.is_private) and not ip.is_link_local


def address_problem(address: str) -> str:
    """Why this is not an address Steward will call ("" if it is one): https, or http only to this computer
    or a private network address; a host name of letters, digits, dots and hyphens only (an international
    name as punycode), or a plain IP address; no name or password, no ? or # part; never a link-local address
    (169.254.0.0/16 is where cloud machines keep their own credentials), however its number is written."""
    if not address or any(c.isspace() or ord(c) < 32 for c in address):
        return "That is not an address."
    try:
        parts = urllib.parse.urlsplit(address)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return "That is not an address."
    if parts.scheme not in ("http", "https") or not host:
        return "The address must start with http:// or https://."
    if parts.username or parts.password or "@" in parts.netloc:
        return "The address must not hold a name or password; put the key in the API key field."
    if parts.query or parts.fragment or "?" in address or "#" in address:
        return "The address must not have a ? or # part."
    host = host.lower()
    ip = _ip(host)
    if ip is None:
        if not HOST_CHARS.fullmatch(host) or ".." in host or host.startswith((".", "-")):
            return "The host name may hold only letters, digits, dots and hyphens."
        if host.isdigit() or host.startswith("0x") or _reads_as_number(host):
            return "Write an IP address in its usual form, like 192.168.1.20."  # 2852039166 or 0xa9fea9fe is 169.254.169.254
    elif ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return "That address is not allowed."
    if parts.scheme == "http" and not on_this_network(address):
        return "Use https:// unless the service is on this computer or a private network address."
    return ""


def is_anthropic(address: str) -> bool:
    """An address at anthropic.com, judged by its host name, never by what else is in it."""
    host = host_of(address)
    return bool(HOST_CHARS.fullmatch(host)) and (host == "anthropic.com" or host.endswith(".anthropic.com"))


def anthropic_base(address: str) -> str:
    """Anthropic's own address, or the one given if its host is at anthropic.com."""
    return (address if address and is_anthropic(address) and not address_problem(address) else ANTHROPIC_URL).rstrip("/")


def _open(request: urllib.request.Request, timeout: float):
    handlers: list = [_NoRedirect]
    if on_this_network(request.full_url):
        handlers.append(urllib.request.ProxyHandler({}))  # HTTP(S)_PROXY is not used for a local server
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def read_body(response: http.client.HTTPResponse | urllib.error.HTTPError, deadline: float, cap: int = MAX_ANSWER_BYTES) -> bytes:
    """The answer's bytes, read piece by piece: at most `cap` bytes and not past `deadline` (a per-read
    timeout alone does not stop a server that sends one byte at a time)."""
    read = getattr(response, "read1", None) or response.read
    chunks, size = [], 0
    while True:
        if time.monotonic() > deadline:
            raise ClassifierError("the service answered too slowly")
        chunk = read(65536)
        if not chunk:
            break
        size += len(chunk)
        if size > cap:
            raise ClassifierError(f"the service's answer is larger than {max(1, cap // 1_000_000)} MB")
        chunks.append(chunk)
    return b"".join(chunks)


def read_json(response: http.client.HTTPResponse | urllib.error.HTTPError, deadline: float, cap: int = MAX_ANSWER_BYTES) -> Any:
    return json.loads(read_body(response, deadline, cap).decode("utf-8"))


def error_detail(exc: urllib.error.HTTPError, deadline: float) -> str:
    """The message in an error answer's body, read under the same deadline and a small cap; "" if it cannot
    be read in time or is not the usual shape. The status code alone is enough to go on."""
    try:
        error = json.loads(read_body(exc, deadline, 20_000).decode("utf-8", "replace")).get("error", {})
        return str(error.get("message", "") if isinstance(error, dict) else error)
    except Exception:  # noqa: BLE001
        return ""


def _get(url: str, headers: dict, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    with _open(urllib.request.Request(url, headers=headers), timeout) as response:
        return read_json(response, deadline)


def list_models(provider: str, *, base_url: str = "", api_key: str = "") -> list[str]:
    """Model ids the service offers. The key goes in a header, never in the URL."""
    try:
        if provider == "gemini":
            data = _get(GEMINI_MODELS_URL, {"x-goog-api-key": api_key})
            return sorted(m["name"].removeprefix("models/") for m in data.get("models", [])
                          if "generateContent" in m.get("supportedGenerationMethods", ["generateContent"]))
        if provider == "anthropic":
            data = _get(f"{anthropic_base(base_url)}/v1/models?limit=1000",
                        {"x-api-key": api_key, "anthropic-version": "2023-06-01"})
        else:
            data = _get(base_url.rstrip("/") + "/models", {"Authorization": f"Bearer {api_key}"} if api_key else {})
        return sorted(str(m["id"])[:200] for m in data.get("data", []))
    except (AttributeError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise ValueError("the service sent a model list Steward cannot read") from exc


class OpenAITransport:
    """POSTs one chat/completions request. A key, if there is one, goes in the Authorization header. Errors
    that can pass by themselves (429, 500, 502, 503, 504, a connection that could not be made or was dropped)
    are tried again twice with backoff while there is time. A server that does not answer in time is not
    asked again: a slow local model would then be writing several answers at once. Anything else becomes a
    ClassifierError that never holds the key."""

    RETRY_STATUS = {429, 500, 502, 503, 504}

    def __init__(self, base_url: str, api_key: str = "", timeout: float = TRY_SECONDS, retries: int = 2,
                 backoff: float = 1.0, sleep: Callable[[float], None] = time.sleep,
                 opener: Callable[[urllib.request.Request, float], http.client.HTTPResponse] | None = None,
                 total: float = ALL_TRIES_SECONDS, max_bytes: int = MAX_ANSWER_BYTES):
        self.base_url, self.api_key = base_url.rstrip("/"), api_key
        self.timeout, self.retries, self.backoff, self.sleep = timeout, retries, backoff, sleep
        self.total, self.max_bytes = total, max_bytes
        self.opener = opener

    def clean(self, text: str) -> str:
        text = redact(text or "")
        return text.replace(self.api_key, "[SECRET]") if self.api_key else text

    def post(self, body: dict) -> dict:
        data = json.dumps(body).encode("utf-8")
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        give_up = time.monotonic() + self.total
        for attempt in range(self.retries + 1):
            left = give_up - time.monotonic()
            if left <= 0:
                raise ClassifierError("network error: no time left to try again")
            wait = min(self.timeout, left)
            request = urllib.request.Request(f"{self.base_url}/chat/completions", data=data, method="POST", headers=headers)
            again = attempt < self.retries
            deadline = time.monotonic() + wait
            try:
                with (self.opener or _open)(request, wait) as response:
                    answer = read_json(response, deadline, self.max_bytes)
                if not isinstance(answer, dict):
                    raise ClassifierError("API answer is not a JSON object")
                return answer
            except ClassifierError:
                raise
            except urllib.error.HTTPError as exc:
                detail = error_detail(exc, deadline)
                exc.close()
                if exc.code in self.RETRY_STATUS and again:
                    self.sleep(max(self.backoff * (2 ** attempt), min(retry_after(exc), MAX_RETRY_AFTER, wait)))
                    continue
                raise ClassifierError(f"API error {exc.code}: {self.clean(str(detail))[:200]}") from None
            except TimeoutError:  # connected, then no answer in time (a refused or timed-out connect is a URLError)
                raise ClassifierError("network error: the service did not answer in time") from None
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                if again:
                    self.sleep(self.backoff * (2 ** attempt))
                    continue
                raise ClassifierError(f"network error: {type(exc).__name__}") from None
            except ValueError:  # a body that is not JSON
                raise ClassifierError("API answer is not JSON") from None
        raise ClassifierError("unreachable")


def answer_text(data: object) -> tuple[str, str]:
    """(the text, the finish reason) of a chat/completions answer, whatever shape the server sent."""
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return "", "no_choice"
    message = choices[0].get("message")
    content = message.get("content") if isinstance(message, dict) else None
    finish = choices[0].get("finish_reason")
    return (content if isinstance(content, str) else ""), (finish if isinstance(finish, str) and finish else "stop")


def token_count(data: object, name: str) -> int:
    """A token count from the answer's `usage`, or 0 if it is missing, not a number or negative."""
    usage = data.get("usage") if isinstance(data, dict) else None
    value = usage.get(name) if isinstance(usage, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100_000_000:
        return 0
    return int(value)


def with_prefix(prefix: str, system: str) -> str:
    """The system prompt after the saved prefix (on its own line unless the prefix already ends in a space)."""
    prefix = prefix or ""
    return (prefix if not prefix or prefix[-1].isspace() else prefix + "\n") + system


class OpenAICompatibleClassifier:
    """The same request as the other classifiers, sent to an OpenAI-compatible server: the system prompt
    (after `system_prefix`, e.g. "/no_think" for SmolLM3 or Qwen3), the rendered email, and
    `response_format: json_object`. The answer is checked by `parse_answer`; one that is cut off, filtered,
    of an unexpected shape or still not in the schema after the re-asks is handled as suspicious, like a
    refusal."""

    name = "openai"

    def __init__(self, settings: Settings, base_url: str = "", api_key: str = "", system_prefix: str = "",
                 transport: OpenAITransport | None = None):
        if transport is None:
            problem = address_problem(base_url)
            if problem:
                raise ClassifierError(f"the OpenAI-compatible service has no usable address: {problem}")
            transport = OpenAITransport(base_url, api_key)
        self.transport = transport
        self.model = settings.model
        self.settings = settings
        self.system = with_prefix(system_prefix, SYSTEM_PROMPT)
        # A model on this computer or a private network address costs nothing. Any other is priced from the
        # table, and one the table does not know at its most expensive row, so the cost cap errs on the safe
        # side; if such a server reports no token counts, they are estimated from the text at that top price.
        self.local = on_this_network(base_url)
        self.price = (0.0, 0.0) if self.local else PRICES_PER_MTOK.get(self.model, FALLBACK_PRICE)

    def classify(self, mail: Email, sig: Signals) -> tuple[Classification, dict]:
        started = time.monotonic()
        messages = [{"role": "system", "content": self.system},
                    {"role": "user", "content": render_email(mail, sig, owner_label(self.settings), self.settings.timezone)}]
        tokens_in = tokens_out = 0
        cost = 0.0
        estimated = False
        reasons: list[str] = []
        while True:
            data = self.transport.post({"model": self.model, "max_tokens": 2000, "messages": messages,
                                        "response_format": {"type": "json_object"}})
            try:
                text, finish = answer_text(data)
                used_in, used_out = token_count(data, "prompt_tokens"), token_count(data, "completion_tokens")
                p_in, p_out = self.price
                if not (used_in or used_out) and not self.local:  # no usage reported by a server that may charge
                    used_in = sum(len(m["content"]) for m in messages) // 4
                    used_out = len(text) // 4
                    p_in, p_out = FALLBACK_PRICE
                    estimated = True
                tokens_in += used_in
                tokens_out += used_out
                cost += (used_in * p_in + used_out * p_out) / 1_000_000
                parsed, error = None, None
                if text and finish not in ("length", "content_filter", "no_choice"):  # a cut-off is not asked again
                    try:
                        parsed = parse_answer(THINKING.sub("", text))
                    except ValueError as exc:
                        error = exc
                model = data.get("model") if isinstance(data, dict) else None
                request_id = data.get("id") if isinstance(data, dict) else None
            except ClassifierError:
                raise
            except Exception as exc:  # noqa: BLE001 - no answer shape may fail the run
                raise ClassifierError(f"API answer has an unexpected shape ({type(exc).__name__})") from None
            if error is None or len(reasons) >= MAX_REASKS:
                break
            reasons.append(what_was_wrong(error))
            messages = messages + [{"role": "assistant", "content": text}, {"role": "user", "content": reasons[-1]}]
        meta: dict[str, Any] = {
            "model": (model if isinstance(model, str) and model else self.model)[:120],
            "request_id": request_id[:120] if isinstance(request_id, str) and request_id else None,
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "cost_usd": round(cost, 6),
            "latency_s": round(time.monotonic() - started, 2),
            "stop_reason": finish[:40],
            "reasks": len(reasons),
        }
        if estimated:
            meta["usage_estimated"] = True
        if reasons:
            meta["reask_reasons"] = reasons
        if parsed is None:
            return Classification(
                category=Category.SUSPICIOUS,
                summary="The classifier declined or returned no usable answer.",
                suspicion_reasons=[f"classifier stop_reason={finish[:40]}"],
                needs_owner=True,
            ), meta
        return parsed, meta
