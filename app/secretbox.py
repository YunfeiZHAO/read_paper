"""Encrypt device-local secrets (OAuth refresh tokens, API keys) at rest.

The key comes from ``READPAPER_SECRET_KEY`` (the macOS app keeps it in the Keychain and passes
it at launch; a server sets it in ``.env``). Without it, a random key is created once in
``DATA_DIR/secret.key`` (mode 0600) so development still works — but then the key sits next to
the data it protects, so set the env var anywhere that matters.

Encrypted values are stored as ``enc:v1:<fernet token>``. Values without the prefix are legacy
plaintext and are returned as-is (they get encrypted the next time they're written).
"""
from __future__ import annotations

import base64
import hashlib
import os
import threading
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from . import config

PREFIX = "enc:v1:"
_lock = threading.Lock()
_fernet: Optional[Fernet] = None


def _load_key() -> bytes:
    env = os.environ.get("READPAPER_SECRET_KEY", "").strip()
    if env:
        # Any string works: derive a proper 32-byte Fernet key from it.
        return base64.urlsafe_b64encode(hashlib.sha256(env.encode("utf-8")).digest())
    path = config.DATA_DIR / "secret.key"
    if path.is_file():
        return path.read_bytes().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
    return key


def _box() -> Fernet:
    global _fernet
    with _lock:
        if _fernet is None:
            _fernet = Fernet(_load_key())
        return _fernet


def reset() -> None:
    """Forget the cached key (tests)."""
    global _fernet
    with _lock:
        _fernet = None


def encrypt(value: Optional[str]) -> Optional[str]:
    if value is None or value == "" or value.startswith(PREFIX):
        return value
    return PREFIX + _box().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(value: Optional[str]) -> Optional[str]:
    if not value or not value.startswith(PREFIX):
        return value
    try:
        return _box().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except InvalidToken:
        return None  # key changed: the secret is unrecoverable, treat as unset
