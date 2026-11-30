# 10 Native signing (`libnative_signer.so`)

The Android client signs requests with two JNI functions that live in the
stripped AArch64 library `../artifacts/native/libnative_signer.so` (9896 bytes, ET_DYN).
The Java layer only exposes:

```java
NativeSigner.signZhiyun(long timestampSeconds, String appKey, String salt)
NativeSigner.signTranslate(long timestampMs, int keyId, String salt)
```

This document records the static evidence, the recovered construction, the
native-derived vectors, and the live acceptance of the result.

## 1. Result

All values are lowercase hexadecimal SHA-256 digests (64 characters).

```text
sign_zhiyun(ts_sec, app_key, salt) =
    sha256( app_key + salt + decimal(ts_sec) + KEY0 )

sign_translate(ts_ms, key_id, salt) =
    sha256( decimal(ts_ms) + decimal(key_id) + salt + KEY1 )
```

The `+` is byte concatenation of UTF-8 strings with no separators and no NUL
terminators. `ts_sec` is formatted with `%lld`; `key_id` is formatted with
`%d`. `sign_translate` does **not** include `appKey`.

## 2. ELF evidence

`readelf`-equivalent facts (pyelftools):

| Symbol / object | Virtual address | Size | Notes |
|---|---:|---:|---|
| `Java_com_talent_record_NativeSigner_signZhiyun` | `0xd74` | `0x36c` | exported `STT_FUNC` |
| `Java_com_talent_record_NativeSigner_signTranslate` | `0x1184` | `0x2e0` | exported `STT_FUNC` |
| `sha256_init` | `0x1618` | `0x20` | exported `STT_FUNC` |
| `sha256_update` | `0x1638` | `0xe4` | exported `STT_FUNC` |
| `sha256_final` | `0x198c` | `0x24c` | exported `STT_FUNC` |
| `native_key_blob` | `0x988` | `54` | `STT_OBJECT` |
| `native_key_blob_len` | `0x9c0` | `4` | `STT_OBJECT`, value `0x36` |

Relevant sections: `.text` at `0xd14` / size `0xed8`, `.plt` at `0x1bf0` /
size `0x100`, `.rodata` at `0x840` / size `0x184`.

The blob and length are reached through GOT entries:

- `.rela.dyn` relocation at `0x5e98` -> `native_key_blob_len`
- `.rela.dyn` relocation at `0x5ea0` -> `native_key_blob`

`signZhiyun` loads them at `0xef4`:

```asm
adrp x8, #0x5000
ldr  x8, [x8, #0xe98]      ; native_key_blob_len
adrp x9, #0x5000
ldr  x9, [x9, #0xea0]      ; native_key_blob
```

## 3. Key blob: TLV layout and deobfuscation

`native_key_blob` at `0x988` (54 bytes) is a sequence of three-byte headers
followed by payloads:

```text
u8 type | u16 little-endian length | payload[length]
```

```text
0x988: 00 20 00 | c2 a0 47 60 ... 8f 65 26 01   type 0, len 32 (0x0020)
0x9ab: 01 10 00 | d5 bb 42 71 ... 5d 34          type 1, len 16 (0x0010)
0x9c0: 36 00 00 00                                native_key_blob_len = 54
```

Exact ranges:

| Entry | Header | Length | Encrypted payload |
|---|---|---:|---|
| type 0 | `0x988`..`0x98a` | 32 | `0x98b`..`0x9aa` |
| type 1 | `0x9ab`..`0x9ad` | 16 | `0x9ae`..`0x9bd` |

Encrypted bytes:

```text
type0: c2a0476035d2f79a6b3448eea84d0416dda6bc1609f3d98d55665afd8e8f6526
type1: d5bb427150f4d6a06a3b13999a585d34
```

Each payload byte is XORed with a position-dependent stream. The scalar tail
at `0x1074`..`0x10a0` is unambiguous:

```asm
mov  w10, #0x2f
mov  w11, #-0x5b
madd w14, w13, w10, w11    ; w14 = i * 0x2f - 0x5b  (low 8 bits)
ldrb w15, [x9, x13]
eor  w14, w14, w15
strb w14, [x12, x13]
```

Therefore:

```text
key[i] = payload[i] ^ ((i * 0x2F - 0x5B) & 0xFF)
```

The vectorized main loop at `0xfa0`..`0x1004` multiplies the byte index vector
(`0x860` = `0..15`) by `0x2F`, adds `0xA5` (= `-0x5B`) for the first 16 bytes
and `0x95` for the second 16; `0x95` equals `0xA5 + 16*0x2F (mod 256)`, so it
is the same formula for indices 16..31. Decoded keys:

```text
KEY0 (type 0, 32 bytes) = gtDRTBHtvx3DqE3pHbO4XsvSXZ1gGwBp
KEY1 (type 1, 16 bytes) = poAC1diNwwh3CPjR
```

`signZhiyun` walks entries and processes the one whose type is 0 (`cbnz w15`
at `0xf3c` skips all non-zero types). `signTranslate` selects type 1
explicitly (`cmp w15, #1` at `0x12e4`).

## 4. Exact concatenation

### `signZhiyun`

1. `0x10e0` formats the Java `long` argument into a stack buffer with the
   `.rodata` format at `0x878` = `"%lld"` (`adr x3, #0x878` at `0xdac`).
2. `GetStringUTFChars` is called for the app key (vtable slot `0x548` at
   `0xdd8`) and the salt (`0xe28`); each is copied with `strdup` (PLT `0x1c50`).
3. The four pointers are stored contiguously at `0x10bc`/`0x10c0`:
   app key, salt, formatted timestamp, decoded type-0 key.
4. `0x1464` calls `sha256_init` (PLT `0x1c80`), then loops over the four
   C strings calling `strlen` (`0x1c90`) + `sha256_update` (`0x1ca0`), then
   `sha256_final` (`0x1cb0`).
5. Each of the 32 digest bytes is formatted with `.rodata` `0x880` = `"%02x"`
   at `0x14dc`, then returned through `NewStringUTF` (vtable slot `0x538` at
   `0x150c`).

Byte order: `appKey || salt || decimal(ts) || KEY0`.

### `signTranslate`

1. `0x11b8` formats the millisecond `long` with `"%lld"` (`0x878`).
2. `0x11d0` formats the `int keyId` with `"%d"` (`0x87d`).
3. `GetStringUTFChars` reads the salt (`0x1200`), then `strdup` (`0x1264`).
4. The pointer array at `0x1290`..`0x12ac` is: timestamp, key id, salt; the
   decoded type-1 key is appended at `0x1444`.
5. The same `0x1464` SHA-256/hex/NewStringUTF helper is used.

Byte order: `decimal(ts_ms) || decimal(key_id) || salt || KEY1`.

## 5. Timestamp units and signed endpoints

| Endpoint / frame | Timestamp | Salt | Signer |
|---|---|---|---|
| `POST /api/audio/prepare` | server-corrected Unix seconds | new UUID v4 per request | `signZhiyun` |
| `POST /api/audio/upload` | server-corrected seconds **+ 240** | new UUID v4 per slice | `signZhiyun` over the skewed value |
| `POST /api/audio/merge` | server-corrected seconds | new UUID v4 | `signZhiyun` |
| `POST /api/audio/get_progress` | server-corrected seconds | new UUID v4 | `signZhiyun` |
| `POST /api/audio/get_result` | server-corrected seconds | new UUID v4 | `signZhiyun` |
| ASR WebSocket `wss://openapi-sg.youdao.com/stream_asropenapi` | seconds | new UUID v4 per connection | `signZhiyun` |
| Translation AUTH on `wss://inter.youdao.com/interds/ws/translate` | local `currentTimeMillis`, milliseconds | **server `data.salt` from `CONN_ESTABLISHED`** | `signTranslate` with `keyId = 19` |

Audio HTTP requests carry `appKey`, `salt`, `curtime`, `sign`, `signType=v4`.
The ASR query additionally carries `langType`, `version=v1`, `channel=1`,
`format=wav`, `rate=16000`. The translation AUTH frame carries
`{"keyId": 19, "salt", "sign", "timestamp"}`; the `timestamp` sent is the same
millisecond value that was signed.

Important: only **upload** uses `curtime + 240`, and the signature is computed
over the incremented value. Prepare/merge/progress/result and ASR use plain
seconds. The translation AUTH salt is not a client UUID; it is the salt the
server sends in `CONN_ESTABLISHED`.

The summarize / keyword / ASR-log endpoints are not signed by this library in
the documented flow; they use device fields (`keyfrom`, `product`, `model`,
`imei`).

## 6. Emulation verification (Unicorn)

The two JNI entry points were executed under Unicorn 2.1.4 (AArch64) with
Capstone 5.0.9 for disassembly and pyelftools 0.33 for ELF parsing:

- both `PT_LOAD` segments were mapped at a non-zero base (`0x10000000`);
- GOT `0x5e98`/`0x5ea0` were resolved to `native_key_blob_len` /
  `native_key_blob`;
- GOT `0x5ef8` / `0x5f08` / `0x5f10` were resolved to the native
  `sha256_init` / `sha256_update` / `sha256_final` at `0x1618` / `0x1638` /
  `0x198c`, so the SHA-256 implementation itself ran as native AArch64 code;
- `TPIDR_EL0` pointed at a mapped canary for the stack-protector checks;
- a fake `JNIEnv` vtable supplied `NewStringUTF` (`0x538`),
  `GetStringUTFChars` (`0x548`), `ReleaseStringUTFChars` (`0x550`),
  `ExceptionCheck` (`0x720`) and `ExceptionClear` (`0x88`);
- libc formatting/allocation (`strdup`, `strlen`, `memcpy`, `memset`, `free`,
  `snprintf`, `sprintf`) and the JNI callbacks were Python hooks.

Thus the key-blob TLV walk, key deobfuscation, argument concatenation, and
SHA-256 ran as the shipped native instructions. Every emulated result matched
an independent `hashlib.sha256` computation of the byte order above.

## 7. Vectors and verification

Native-derived vectors (fixed salts; also pinned in `tests/test_signer.py`):

| Function | `ts` | `salt` | extra | expected |
|---|---:|---|---|---|
| `sign_zhiyun` | `1710000000` | `00000000-0000-4000-8000-000000000000` | default `APP_KEY` | `40ac4f2e0df0450b1d5de93dda9cba06be14bcc15aa7939818f133e28e339cda` |
| `sign_zhiyun` | `1712345678` | `123e4567-e89b-42d3-a456-426614174000` | default `APP_KEY` | `26c6b4f8b8995a5d8876925445384f75fec5d4e00fa7cb5ae1ad7945f7c138a3` |
| `sign_zhiyun` | `1715000000` | `aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee` | `app_key="custom-app-key"` | `401a668f5062eb941ce967b2bd74ef77be52bbb31f347f6e29259134b94bfd0e` |
| `sign_translate` | `1710000000123` | `00000000-0000-4000-8000-000000000000` | `key_id=19` | `8f6562306e535c5fbc3d9ff446ba63fcace31811ac827de639fea33012ed04c6` |
| `sign_translate` | `1725000000999` | `123e4567-e89b-42d3-a456-426614174000` | `key_id=19` | `3d44664d90e3e09d5ed56fd51bd8ce54b27cb86fbc3f10a3b325c2774ffbc56f` |
| `sign_translate` | `1715000000456` | `bbbbbbbb-cccc-4ddd-8eee-ffffffffffff` | `key_id=7` | `403f88f76ca0ac6ee01b66ff72f488e4fd9f37f4f8e7bb7e06697293953aa75f` |

Reproduce with the implementation:

```bash
cd LectMateDesktop
python -c "from lectmate.signer import sign_zhiyun; print(sign_zhiyun(1710000000, '00000000-0000-4000-8000-000000000000'))"
# 40ac4f2e0df0450b1d5de93dda9cba06be14bcc15aa7939818f133e28e339cda

python -c "from lectmate.signer import sign_translate; print(sign_translate(1710000000123, '00000000-0000-4000-8000-000000000000'))"
# 8f6562306e535c5fbc3d9ff446ba63fcace31811ac827de639fea33012ed04c6
```

Independent check with no signer code:

```bash
python -c "import hashlib; print(hashlib.sha256(b'79b70890a9425aa9' b'00000000-0000-4000-8000-000000000000' b'1710000000' b'gtDRTBHtvx3DqE3pHbO4XsvSXZ1gGwBp').hexdigest())"
# 40ac4f2e0df0450b1d5de93dda9cba06be14bcc15aa7939818f133e28e339cda
```

Tests:

```bash
python -m pytest tests/test_signer.py -q
# 10 passed
```

## 8. Live evidence

A live probe using this construction (not part of the default test suite)
observed:

- `/api/audio/prepare` accepted the signed request, and the returned
  `requestId` was usable for upload/merge;
- `/api/audio/upload` (including the `+240` second `curtime` and signature over
  that value) and `/api/audio/merge` accepted their signatures;
- the ASR WebSocket connected and accepted the signed query, then returned
  recognition results;
- translation `AUTH` returned `code 0` when the salt was taken from the
  server's `CONN_ESTABLISHED` frame and the signed `timestamp` was the local
  `currentTimeMillis` millisecond value; a following `TRANSLATE` returned
  `data.translate.tran`.

The endpoints are unofficial and may change, but the recovered signing
construction is the one the servers accepted during live testing.
