"""Network egress allowlist, enforced in the process before any connection is opened.

Steward needs to reach exactly two services: Google's APIs (Gmail, Calendar, sign-in) and the
model API. Everything else is refused, whatever an email, a model answer or a library asks for:

- `socket.getaddrinfo` is wrapped, so a direct connection to any other host fails before a
  DNS lookup happens (this covers every library, since they all resolve names this way);
- `httplib2.Http.request` (the Google client) is wrapped too, so when an HTTPS proxy is in
  use, where DNS only ever sees the proxy, the real target host is still checked.

A refused connection is written to the trace and trips the kill switch: an agent that tries to
talk to an unknown host has gone wrong, and it should stop rather than carry on.
"""

from __future__ import annotations

import contextlib
import os
import socket
import threading
import urllib.parse
from typing import Callable, Iterable, Iterator

GOOGLE_SUFFIXES = (".googleapis.com", ".google.com")
FIXED_HOSTS = {"api.anthropic.com", "oauth2.googleapis.com", "accounts.google.com", "localhost", "127.0.0.1", "::1"}


class EgressBlocked(ConnectionRefusedError):
    pass


_lock = threading.Lock()
_state: dict = {"installed": False, "extra": set(), "on_block": None, "enforce": False}
_orig_getaddrinfo = socket.getaddrinfo
_local = threading.local()


def proxy_hosts() -> set[str]:
    hosts = set()
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(key)
        if value:
            host = urllib.parse.urlsplit(value if "://" in value else f"http://{value}").hostname
            if host:
                hosts.add(host.lower())
    return hosts


def allowed(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    if host in FIXED_HOSTS or host in _state["extra"] or host in proxy_hosts():
        return True
    return host.endswith(GOOGLE_SUFFIXES)


def _refuse(host: str):
    callback: Callable[[str], None] | None = None if getattr(_local, "quiet", False) else _state["on_block"]
    if callback is not None:
        try:
            callback(host)
        finally:
            pass
    raise EgressBlocked(f"egress allowlist: {host} is not an allowed host")


def _guarded_getaddrinfo(host, *args, **kwargs):
    if _state["enforce"] and isinstance(host, (str, bytes)):
        name = host.decode() if isinstance(host, bytes) else host
        if not allowed(name):
            _refuse(name)
    return _orig_getaddrinfo(host, *args, **kwargs)


def install(extra_hosts: Iterable[str] = (), on_block: Callable[[str], None] | None = None) -> None:
    """Turn the allowlist on for this process (idempotent; a later call replaces the callback)."""
    with _lock:
        _state["extra"] = {h.lower() for h in extra_hosts}
        _state["on_block"] = on_block
        _state["enforce"] = True
        if _state["installed"]:
            return
        socket.getaddrinfo = _guarded_getaddrinfo
        try:
            import httplib2

            original = httplib2.Http.request

            def request(self, uri, *args, **kwargs):
                if _state["enforce"]:
                    host = urllib.parse.urlsplit(uri).hostname or ""
                    if not allowed(host):
                        _refuse(host)
                return original(self, uri, *args, **kwargs)

            httplib2.Http.request = request
        except ImportError:
            pass
        _state["installed"] = True


def allow_also(hosts: Iterable[str]) -> None:
    """Add hosts to this process's allowlist now, so the page can check the AI service address just saved.
    Nothing is taken off here: a run in progress may still be talking to the address saved before, and
    refusing it mid-run would stop the agent. The next run's `install` sets the list from the settings, and
    from then on a host that is no longer saved is no longer allowed."""
    with _lock:
        _state["extra"] = set(_state["extra"]) | {h.lower() for h in hosts}


@contextlib.contextmanager
def quiet() -> Iterator[None]:
    """Inside this block, in this thread, a refused host still raises EgressBlocked but does not call the
    run's callback: a settings page asking about an address must never be what stops the agent."""
    before = getattr(_local, "quiet", False)
    _local.quiet = True
    try:
        yield
    finally:
        _local.quiet = before


def disable() -> None:
    """Tests only: leave the wrappers in place but stop enforcing."""
    _state["enforce"] = False
    _state["on_block"] = None
