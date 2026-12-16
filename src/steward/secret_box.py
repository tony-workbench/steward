"""The AI service's API key encrypted at rest.

The AI service settings live in `.steward/ai.json`, so the key is stored there as AES-GCM ciphertext
("enc:v1:<base64 nonce+ciphertext>") and the 32-byte key that opens it sits beside it in `secret.key`
(owner read/write only). A copied or shared settings file then carries no usable key.

Reading never makes a key file: a sealed value whose `secret.key` is missing, empty or not 32 bytes cannot
be read, and says so (`SecretKeyError`). Only sealing a new value makes one, written whole to a private
temporary file and linked into place, so two processes starting at once end up with the same key.
"""

from __future__ import annotations

import base64
import os
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1:"
TAG = b"steward-settings"
KEY_BYTES = 32


class SecretKeyError(Exception):
    """The key file is missing or is not a key, or a sealed value does not open with it."""


class SecretBox:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "secret.key"

    def _read(self) -> bytes | None:
        """The 32-byte key, or None if there is no usable key file."""
        try:
            if self.path.stat().st_mode & 0o077:  # readable by others (copied, or made by an older tool): owner only
                os.chmod(self.path, 0o600)
            raw = self.path.read_bytes()
        except OSError:
            return None
        return raw if len(raw) == KEY_BYTES else None

    def _make(self) -> bytes:
        """A new key file, put in place whole. A file that is there but is not a key is replaced; if another
        process put a good one there first, that one is used."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="secret.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as out:  # mkstemp makes the file with mode 600
                out.write(AESGCM.generate_key(bit_length=KEY_BYTES * 8))
            try:
                os.link(tmp, self.path)  # fails if a key file is already there
            except FileExistsError:
                if self._read() is None:
                    os.replace(tmp, self.path)  # what is there is not a key
                    tmp = ""
            except OSError:  # a file system without hard links
                os.replace(tmp, self.path)
                tmp = ""
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        key = self._read()
        if key is None:
            raise SecretKeyError(f"{self.path.name} could not be written")
        return key

    def seal(self, text: str) -> str:
        if not text or text.startswith(PREFIX):
            return text
        key = self._read() or self._make()
        nonce = os.urandom(12)
        return PREFIX + base64.b64encode(nonce + AESGCM(key).encrypt(nonce, text.encode(), TAG)).decode()

    def open(self, value: str) -> str:
        if not value or not value.startswith(PREFIX):
            return value  # a plain value; sealed on the next save
        key = self._read()
        if key is None:
            raise SecretKeyError(f"{self.path.name} is missing or is not a {KEY_BYTES}-byte key")
        try:
            raw = base64.b64decode(value[len(PREFIX):])
            return AESGCM(key).decrypt(raw[:12], raw[12:], TAG).decode()
        except Exception:  # noqa: BLE001 - sealed with another key, or damaged
            raise SecretKeyError(f"the saved value does not open with {self.path.name}") from None
