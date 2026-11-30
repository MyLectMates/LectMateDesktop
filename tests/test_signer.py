"""Native-derived signing vectors and key invariants.

Expected digests below were produced by emulating the shipped
``libnative_signer.so`` JNI entry points under Unicorn (AArch64), with the
native TLV key decode and the native SHA-256 routines actually executing.
They are hard-coded here so the tests never derive expectations from the
implementation under test.

See ``references/10-native-signing.md`` for the disassembly evidence and the
verification procedure.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lectmate import signer

# (timestamp_seconds, salt, app_key, expected lowercase sha256)
ZHIYUN_VECTORS = [
    (
        1710000000,
        "00000000-0000-4000-8000-000000000000",
        "79b70890a9425aa9",
        "40ac4f2e0df0450b1d5de93dda9cba06be14bcc15aa7939818f133e28e339cda",
    ),
    (
        1712345678,
        "123e4567-e89b-42d3-a456-426614174000",
        "79b70890a9425aa9",
        "26c6b4f8b8995a5d8876925445384f75fec5d4e00fa7cb5ae1ad7945f7c138a3",
    ),
    (
        1715000000,
        "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        "custom-app-key",
        "401a668f5062eb941ce967b2bd74ef77be52bbb31f347f6e29259134b94bfd0e",
    ),
]

# (timestamp_milliseconds, salt, key_id, expected lowercase sha256)
TRANSLATE_VECTORS = [
    (
        1710000000123,
        "00000000-0000-4000-8000-000000000000",
        19,
        "8f6562306e535c5fbc3d9ff446ba63fcace31811ac827de639fea33012ed04c6",
    ),
    (
        1725000000999,
        "123e4567-e89b-42d3-a456-426614174000",
        19,
        "3d44664d90e3e09d5ed56fd51bd8ce54b27cb86fbc3f10a3b325c2774ffbc56f",
    ),
    (
        1715000000456,
        "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff",
        7,
        "403f88f76ca0ac6ee01b66ff72f488e4fd9f37f4f8e7bb7e06697293953aa75f",
    ),
]

# Raw payloads copied from the native key blob at ELF vaddr 0x988 (the two
# 3-byte TLV headers are type=0/len=32 and type=1/len=16).
ENC_ZHIYUN = bytes.fromhex(
    "c2a0476035d2f79a6b3448eea84d0416"
    "dda6bc1609f3d98d55665afd8e8f6526"
)
ENC_TRANSLATE = bytes.fromhex("d5bb427150f4d6a06a3b13999a585d34")


def _decode_native_key(payload: bytes) -> bytes:
    return bytes(
        value ^ ((index * 0x2F - 0x5B) & 0xFF)
        for index, value in enumerate(payload)
    )


@pytest.mark.parametrize(("ts", "salt", "app_key", "expected"), ZHIYUN_VECTORS)
def test_sign_zhiyun_native_vectors(ts, salt, app_key, expected):
    assert signer.sign_zhiyun(ts, salt, app_key) == expected


@pytest.mark.parametrize(("ts_ms", "salt", "key_id", "expected"), TRANSLATE_VECTORS)
def test_sign_translate_native_vectors(ts_ms, salt, key_id, expected):
    assert signer.sign_translate(ts_ms, salt, key_id) == expected


def test_sign_zhiyun_default_app_key_and_keywords():
    ts, salt, _, expected = ZHIYUN_VECTORS[0]
    assert signer.sign_zhiyun(ts, salt) == expected
    assert signer.sign_zhiyun(ts, salt, app_key=signer.APP_KEY) == expected


def test_sign_translate_default_key_id_and_keywords():
    ts_ms, salt, _, expected = TRANSLATE_VECTORS[0]
    assert signer.sign_translate(ts_ms, salt) == expected
    assert signer.sign_translate(ts_ms, salt, key_id=signer.KEY_ID) == expected


def test_decoded_native_keys():
    assert _decode_native_key(ENC_ZHIYUN).decode("ascii") == signer.ZHIYUN_KEY
    assert _decode_native_key(ENC_TRANSLATE).decode("ascii") == signer.TRANSLATE_KEY
    assert len(signer.ZHIYUN_KEY.encode("ascii")) == 32
    assert len(signer.TRANSLATE_KEY.encode("ascii")) == 16
    assert signer.APP_KEY == "79b70890a9425aa9"
    assert signer.KEY_ID == 19


def test_new_salt_is_uuid4():
    first = signer.new_salt()
    second = signer.new_salt()
    assert first != second
    assert isinstance(first, str)
    assert uuid.UUID(first).version == 4
    assert str(uuid.UUID(first)) == first
