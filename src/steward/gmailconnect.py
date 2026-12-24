"""Connect Gmail from the page: store the Google client file, sign in, store the token, forget the token.

The API (api.py) calls these. Three files are written, all owner-only (mode 600): the OAuth client file
Google Cloud downloads, the token Google gives after the owner agrees in the browser, and beside the
token a small file with only the address that signed in. The client file and the token are never
returned, logged or traced; a failure is reported in words with their values taken out.

Disconnect always wins. Every writer of the token (a sign-in, a token refresh before a run) notes the
generation when it starts and stores its token only if no Disconnect happened since, so a sign-in or a
refresh that ends after Disconnect cannot put the token back.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .private import private_dir, write_private_atomic
from .redact import redact
from .setup import check_client, read_client_file, store_client_file

if TYPE_CHECKING:
    from google.oauth2.credentials import Credentials

    from .config import Settings

SIGN_IN_SECONDS = 300  # a consent page left open ends the sign-in after this long
NOT_FINISHED = "The sign-in was not finished in time. Press Connect Gmail to try again."
NOT_STORED = "Steward could not store the sign-in on this computer. Check the folder it keeps its files in."

_token_lock = threading.Lock()
_generation = 0  # one more after every Disconnect, in this process


class NotFinished(Exception):
    """The owner did not agree in the browser before the time ran out."""


class NotStored(Exception):
    """The sign-in went through and its token could not be written to this computer."""


def generation() -> int:
    """Note this before starting anything that will write the token, and give it to store_token()."""
    with _token_lock:
        return _generation


def store_token(settings: Settings, token: str, started: int, only_if_there: bool = False) -> bool:
    """Write the token unless a Disconnect happened since `started`. False means it was thrown away.
    `only_if_there` is for a refresh: it replaces a token and never creates one, so a token deleted by
    another process (the CLI, a second server) stays deleted too."""
    with _token_lock:
        if started != _generation or (only_if_there and not settings.google_token_path.is_file()):
            return False
        private_dir(settings.google_token_path.parent)
        write_private_atomic(settings.google_token_path, token)  # 0600 before the token is in it
        return True


def forget_token(settings: Settings) -> None:
    """Disconnect: delete the token and the address beside it, and void every write already under way."""
    global _generation
    with _token_lock:
        _generation += 1
        settings.google_token_path.unlink(missing_ok=True)
        account_file(settings).unlink(missing_ok=True)


def account_file(settings: Settings) -> Path:
    """Where the signed-in address is kept: beside the token, and holding nothing else."""
    token = settings.google_token_path
    return token.with_name(token.stem + ".account.json")


def signed_in_address(settings: Settings) -> str:
    """The address that signed in, or "" when it is not known (an older token, or Google did not say)."""
    try:
        data = json.loads(account_file(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    address = data.get("address") if isinstance(data, dict) else ""
    return address.strip().lower() if isinstance(address, str) else ""


def has_client_file(settings: Settings) -> bool:
    return read_client_file(settings.google_credentials_path) is None


def status(settings: Settings, busy: bool = False, error: str = "") -> dict:
    """What the page shows. A sandbox server (`serve --mock`, `demo`) is never connected: it reads the
    example mailbox, and a stored token is used after a restart in Gmail mode. `address` is the account
    that signed in when that is known, else OWNER_EMAIL; `mismatch` says the two are different accounts."""
    mock = settings.mode != "gmail"
    token_saved = settings.google_token_path.is_file()
    owner = str(settings.owner_email or "")
    signed_in = signed_in_address(settings) if token_saved else ""
    return {"connected": token_saved and not mock, "token_saved": token_saved, "address": signed_in or owner,
            "mismatch": bool(signed_in) and signed_in != owner.strip().lower(),
            "has_client_file": has_client_file(settings), "mock": mock, "busy": busy, "error": error}


def save_client_file(settings: Settings, data: object) -> None:
    """Store the uploaded client file, checked as `setup` checks it. ValueError says what is wrong with it."""
    problem = check_client(data)
    if problem or not isinstance(data, dict):
        raise ValueError(problem or "That is not the JSON file Google Cloud downloads.")
    store_client_file(settings.google_credentials_path, data)


def google_sign_in(settings: Settings) -> Credentials:
    """The browser consent with the stored client file, for exactly the scopes every run uses."""
    from google_auth_oauthlib import flow as oauth_flow

    from .backends import GOOGLE_SCOPES

    # The consent address holds the client id. The library prints and logs it with its prompt, and logs
    # the request that comes back (which carries the one-time code): no prompt, and that logger kept to
    # warnings, so neither reaches the terminal or a log file.
    logging.getLogger(oauth_flow.__name__).setLevel(logging.WARNING)
    flow = oauth_flow.InstalledAppFlow.from_client_secrets_file(str(settings.google_credentials_path), GOOGLE_SCOPES)
    try:
        return flow.run_local_server(port=0, timeout_seconds=SIGN_IN_SECONDS, authorization_prompt_message="")
    except AttributeError:  # the library has no answer to read when nobody came back to it in time
        raise NotFinished(NOT_FINISHED) from None


def google_whoami(settings: Settings, creds: Credentials | str) -> str:
    """The address of the account that just signed in: one Gmail profile read with the new credentials.
    "" when it cannot be learned (a token given as text, Google not reachable): the sign-in still stands."""
    if isinstance(creds, str):
        return ""
    try:
        from .backends import google_service

        profile = google_service("gmail", "v1", creds, timeout=10).users().getProfile(userId="me").execute()
        address = profile.get("emailAddress", "")
        return address if isinstance(address, str) else ""
    except Exception:  # noqa: BLE001 (the address is a nicety; any failure leaves it unknown)
        return ""


SIGN_IN = google_sign_in  # tests put their own here, so nothing opens a browser
WHOAMI = google_whoami  # and here, so nothing calls Google


def connect(settings: Settings, sign_in: Callable[[Settings], Credentials | str | None] | None = None,
            whoami: Callable[[Settings, Credentials | str], str] | None = None, started: int | None = None) -> bool:
    """Sign in and store the token where every run reads it. `sign_in(settings)` returns the token JSON or
    credentials with `to_json()`; None means the owner did not finish. `whoami(settings, creds)` returns
    the address that signed in, or "". `started` is generation() from when the sign-in was asked for.
    False means a Disconnect came first and nothing was stored."""
    if started is None:
        started = generation()
    creds = (sign_in or SIGN_IN)(settings)
    if creds is None:
        raise NotFinished(NOT_FINISHED)
    token = creds if isinstance(creds, str) else creds.to_json()
    if generation() != started:
        return False  # before asking Google who this is: the owner already took the sign-in back
    try:
        address = str((whoami or WHOAMI)(settings, creds) or "").strip().lower()
    except Exception:  # noqa: BLE001 (not knowing the address never fails a sign-in)
        address = ""
    try:
        if not store_token(settings, token, started):
            return False
        with _token_lock:  # with the token, so a Disconnect removes both or neither
            if started == _generation:
                if address:
                    write_private_atomic(account_file(settings), json.dumps({"address": address}))
                else:
                    account_file(settings).unlink(missing_ok=True)  # an address from an earlier sign-in
    except OSError:  # its own text names a path on this computer
        raise NotStored(NOT_STORED) from None
    if getattr(settings, "state_dir", None):  # starts the 7-day clock (alerts.py)
        from .alerts import record_sign_in

        record_sign_in(settings)
    return True


def failure(settings: Settings, exc: Exception) -> str:
    """One short sentence for the page about a failed sign-in, with no secret in it."""
    if isinstance(exc, NotFinished):
        return NOT_FINISHED
    if isinstance(exc, NotStored):
        return NOT_STORED
    text = " ".join(str(exc).split())
    for secret in _secrets(settings):
        text = text.replace(secret, "[hidden]")
    text = redact(text)[:200]
    return f"The sign-in failed: {type(exc).__name__}" + (f": {text}" if text else "")


def _secrets(settings) -> list[str]:
    """Every value in the client file and the token file, longest first, so none can ride out in an error."""
    found: list[str] = []

    def walk(value) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str) and len(value) >= 8:
            found.append(value)

    for path in (settings.google_credentials_path, settings.google_token_path):
        try:
            walk(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return sorted(set(found), key=len, reverse=True)
