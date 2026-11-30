"""Request signing recovered from the Android ``libnative_signer.so``.

Both signatures are plain SHA-256 over concatenated UTF-8 strings terminated
by a deobfuscated key.  They mirror ``Java_com_talent_record_NativeSigner_*``
exactly; see ``references/10-native-signing.md`` for the ELF evidence.

``sign_zhiyun`` signs the audio API and ASR WebSocket (seconds), while
``sign_translate`` signs the translation WebSocket AUTH frame (milliseconds).
"""

from __future__ import annotations

import hashlib
import uuid

__all__ = [
    "APP_KEY",
    "KEY_ID",
    "TRANSLATE_KEY",
    "ZHIYUN_KEY",
    "new_salt",
    "sign_translate",
    "sign_zhiyun",
]

APP_KEY = "79b70890a9425aa9"
KEY_ID = 19

# Decoded type-0 and type-1 payloads of the native key blob at ELF vaddr 0x988.
ZHIYUN_KEY = "gtDRTBHtvx3DqE3pHbO4XsvSXZ1gGwBp"
TRANSLATE_KEY = "poAC1diNwwh3CPjR"


def sign_zhiyun(ts: int, salt: str, app_key: str = APP_KEY) -> str:
    """Return ``sha256(app_key + salt + ts_seconds + key0)`` as lowercase hex.

    ``ts`` is Unix time in seconds.  Callers signing an upload pass the
    already-skewed value (``server_seconds + 240``).
    """
    payload = f"{app_key}{salt}{int(ts)}{ZHIYUN_KEY}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def sign_translate(ts_ms: int, salt: str, key_id: int = KEY_ID) -> str:
    """Return ``sha256(ts_ms + key_id + salt + key1)`` as lowercase hex.

    ``ts_ms`` is Unix time in milliseconds; the same value goes into the AUTH
    frame's ``timestamp`` field.  ``salt`` must be the server's
    ``CONN_ESTABLISHED`` salt, not a client-generated UUID.
    """
    payload = f"{int(ts_ms)}{int(key_id)}{salt}{TRANSLATE_KEY}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def new_salt() -> str:
    """Return a fresh UUID v4 string for signed HTTP/ASR requests."""
    return str(uuid.uuid4())
