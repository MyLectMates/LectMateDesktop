# 11 Live endpoint validation (2026-11-30)

This document records **observed** behavior of every endpoint used by the desktop client.
It is not a restatement of the reverse-engineered app; it is the result of calling the live
services with the recovered signer.

- Date: **2026-11-30**
- Workstation: Windows 10.0.26300, Python 3.12.8, `requests` 2.34.2, `websockets` 17.4
- Server clock offset measured at validation time: **-24 ms**
- Signer: `sign_zhiyun(ts_sec, salt, app_key="79b70890a9425aa9")` and
  `sign_translate(ts_ms, salt, key_id=19)` (SHA-256 constructions; verified accepted live)
- Common injected values for non-JSON POSTs: `keyfrom=classtranslate.2.4.2.android`,
  `product=classtranslate`, `model=Desktop`, one random UUID `imei`.
- Audio used for the file pipeline: a 2.0 s, 16 kHz, mono, PCM16 WAV (64,044 bytes) generated
  from Windows SAPI speech ("Linear algebra is important."), resampled/truncated to 16 kHz.
- ASR WebSocket audio: synthetic silence (44-byte WAV header + 3 × 6,400-byte PCM frames,
  approximately 200 ms each).
- Signs, salts and imei are not reproduced here. Request IDs/process IDs shown are public task
  identifiers returned by the services. Endpoint calls used fresh salts per request.

Exact commands:

```powershell
cd D:/AWS/LectMate/LectMateDesktop
D:/AWS/LectMate/LectMateDesktop/.venv/Scripts/python.exe scripts/live_probe.py
```

The script is self-contained (`scripts/live_probe.py`), prints a JSON summary, deletes its
temporary WAV files, and exits after all endpoints have been exercised. The final evidence run
took 131 s (mostly a deliberate 90 s `get_progress` timeout); it did not hang.

---

## 1. Time

**Request**

```http
GET https://interflow.youdao.com/api/time/now
api: time-now
```

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| `GET /api/time/now` | **200** | `{"data":{"timestamp":1796035063755},"status":0}` | Valid, unauthenticated. `data.timestamp` is milliseconds. Measured offset **-24 ms** against local time. | Use this endpoint for the shared clock. `curtime` for signed requests is `(now_ms + offset) / 1000`; ASR/translation use the same corrected clock. No `keyfrom`/`imei` injection is needed on GET. |

---

## 2. File transcription pipeline

### 2.1 prepare

**Request** (`application/x-www-form-urlencoded`, header `api: prepare`)

```text
salt=<uuid>&type=1&appKey=79b70890a9425aa9&sliceNum=1&name=probe_2s
&fileSize=64044&curtime=<server_sec>&langType=en-PURE
&sign=<signZhiyun>&signType=v4&format=wav
&keyfrom=classtranslate.2.4.2.android&product=classtranslate&model=Desktop&imei=<uuid>
```

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| `POST /api/audio/prepare` | **200** | `{"errorCode":"0","msg":null,"result":"FC87A336B20C40A2B47C29FD0C5C49BB"}` | **Valid.** Success is `errorCode == "0"`; the request id is in `result`, **not** `data`, and there is no `status` field. | Parse `result` as the request id. Do not treat HTTP 200 as success — check `errorCode`. `langType` for English was `en-PURE`. |

### 2.2 upload

**Request** (`multipart/form-data`, header `api: upload`)

Parts: `q=<requestId>`, `appKey`, `salt`, `curtime=<server_sec + 240>`, `sign` (over the +240 value),
`signType=v4`, `sliceId=1`, `sliceNum=1`, `type=1`, `file=probe_2s.wav`; plus injected fields.
`retryCount` was omitted on the first attempt.

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| `POST /api/audio/upload` | **200** | `{"errorCode":"0","msg":null,"result":null}` | **Valid.** Uses the same `errorCode`/`result` envelope. No data payload. | Sign `curtime + 240` seconds, not the plain server time. Treat `errorCode == "0"` as success, ignore `result:null`. |

### 2.3 merge

**Request** (`application/x-www-form-urlencoded`, header `api: merge`)

`q`, `appKey`, `salt`, `curtime`, `sign`, `signType=v4`, plus injected fields.

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| `POST /api/audio/merge` | **200** | `{"errorCode":"0","msg":null,"result":null}` | **Valid.** Same envelope. | Check `errorCode`; then wait before polling. Do not expect a payload. |

### 2.4 get_progress

**Request** (`application/x-www-form-urlencoded`, header `api: get_progress`)

`q`, `appKey`, `salt`, `curtime`, `sign`, `signType=v4`, plus injected fields.

Observed sequence after merge (first poll delayed 5 s; 4 s between polls):

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| `POST /api/audio/get_progress` (first) | **200** | `{"errorCode":"0","msg":null,"result":[{"taskId":"FC87…9BB","status":"3"}]}` | Valid. `status` is a **string**, not an int. Data is in `result`, not `data`. | Read `result[0].status` and accept both string and integer values. |
| `POST /api/audio/get_progress` (polls 2–21) | **200** each | `{"errorCode":"0","result":[{"taskId":"FC87…9BB","status":"9"}]}` | Stuck at `"9"` for the full **90 s** timeout. No `sentence` field appeared. `6`/`12` (failure) and success values were **not** observed. | **Do not make progress the only completion signal.** In this run `get_result` already returned a completed sentence while progress still said `"9"`. Poll progress with a bound, then call `get_result` as the success fallback. |

### 2.5 get_result

**Request** (`application/x-www-form-urlencoded`, header `api: get_result`), same fields as merge.

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| `POST /api/audio/get_result` | **200** | `{"errorCode":"0","msg":null,"result":[{"sentence":"Linear algebra is important.","encoutput":"","vad_id":0,"word_timestamps":[0,400,840,1060],"word_timestamps_eds":[400,840,1060,1280],"encoutput_shape":"","words":["Linear","algebra","is","important."],"partial":false}]}` | **Valid, one sentence.** Data is in `result`. The item has **no `status` field** and no top-level `translate`; it adds `encoutput` and `encoutput_shape`. Timestamps and words arrays are present. | Parse `result` as the sentence list. Do not require `status` or `translate`; compute `bg = word_timestamps.first`, `ed = word_timestamps_eds.last`. This result was ready although progress reported `"9"`. |

---

## 3. Realtime ASR WebSocket

**Request** (query parameters, sign over server-corrected seconds)

```text
wss://openapi-sg.youdao.com/stream_asropenapi
?appKey=79b70890a9425aa9&salt=<uuid>&curtime=<server_sec>&sign=<signZhiyun>
&signType=v4&langType=en-class&version=v1&channel=1&format=wav&rate=16000
```

Client frames, timed from connection establishment:

| Request / frame | WS status | Observed frame / timing | Interpretation | Client implication |
|---|---|---|---|---|
| Connect | open | connected at **203 ms** | Valid signature/query. | Keep all query fields; `langType=en-class` was accepted for English. |
| 44-byte WAV header | sent | 44 bytes at **203 ms** | Accepted as a standalone binary frame. | Send the header separately, before PCM. |
| 3 × 6,400-byte PCM16 silence | sent | at **422/625/828 ms** | ~200 ms per frame. | Silence is a valid stream, but no recognition is guaranteed. |
| `{"end":"true"}` | sent | 15 bytes at **1031 ms** | Accepted after the audio frames. | Send once; do not send audio after end. |
| Server `started` | **started** | at **1031 ms**: `{"action":"started","requestId":"3d492755-05e0-476c-ae0b-5a248ee1bac3","errorCode":"0","result":[]}` | Valid ASR start. Note the extra `result: []`, absent from the doc example. | Capture `requestId` from `started`; use it for `/interasr/api/log`. |
| `recognition` / `error` | none within **13 s** | No further frames | Synthetic silence produced no recognition and no error. The connection was closed by the client after the read window. | Treat "started + silence" as a valid but empty session; do not interpret silence as an auth failure. Use real speech to exercise recognition in manual tests. |

---

## 4. Translation WebSocket

**Request**

```text
wss://inter.youdao.com/interds/ws/translate
```

AUTH used the **server-provided salt** from `CONN_ESTABLISHED` and local millisecond time;
`sign = signTranslate(timestamp_ms, keyId=19, salt)`.

| Request / frame | WS status | Observed frame / timing | Interpretation | Client implication |
|---|---|---|---|---|
| Connect | open | connected at **375 ms** | Valid. | — |
| Server `CONN_ESTABLISHED` | received | at **375 ms**: `{"messageAction":"CONN_ESTABLISHED","code":0,"msg":"OK","data":{"salt":"<redacted>"},"sequenceId":"NONE","timestamp":…}` | Server salt is required for AUTH. | Use `data.salt`; do not generate your own AUTH salt. |
| Client `AUTH` | sent | at **375 ms**, `keyId:19`, local `timestamp_ms` | Accepted. | Sign with the same millisecond timestamp you send. |
| Server AUTH ack | **AUTH** | at **500 ms**: `{"messageAction":"AUTH","code":0,"msg":"OK","data":null,"sequenceId":"0"}` | AUTH success is an application frame, not an HTTP status. | Wait for `messageAction == "AUTH"` with `code == 0` before sending text. This ack shape is not in references/04. |
| Client `TRANSLATE` | sent | at **500 ms**: `{"data":{"q":"去上海。","from":"zh-CN","to":"en"},"action":"TRANSLATE","sequenceId":"12"}` | Valid. | `sequenceId` is the target sentence index in the final list. |
| Server `TRANSLATE` | **TRANSLATE** | at **625 ms**: `{"messageAction":"TRANSLATE","code":0,"sequenceId":"12","data":{"translate":{"from":"zh-CN","to":"en","source":"YOUDAO_NMT_CN","tran":"Go to Shanghai.","tran-roman":""},"search-info":{…}}}` | **Valid translation.** Result text is `data.translate.tran`. | Read `data.translate.tran` by `sequenceId`; ignore the extra `search-info` object. |

---

## 5. Summary

### 5.1 process

**Request** (`multipart/form-data`, header `api: summarize`)

`imei` (one part), `keyfrom` (one part), `text`, `targetLanguage=en`, `summarizeContent=SENTENCE`,
`retry=true`, `product`, `model`. The `text` field contained three real sentences.

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| `POST /intertranscribe/api/summarize/process` | **201** | `{"code":0,"msg":"OK","data":{"processId":"BEDU…K44=","processStatus":"GENERATING","createdAt":1796035175607,"estimatedCompleteAt":1796035193663,"summarizeContent":"SENTENCE","targetLanguage":"en","userId":"ed2a…3fa1"}}` | **Accepted with HTTP 201**, not 200. Returns `GENERATING` immediately, no `summarizeDestMap`. `userId` equals the single imei. | Accept 201 as success. Store `processId`; do not expect summary text yet. |

### 5.2 status

**Request**

```http
GET https://web.itranscribe.co/intertranscribe/api/summarize/status/{processId}?detail=true&imei=<uuid>
api: summarize-status
```

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| 1st status | **200** | `{"code":0,"data":{"processStatus":"GENERATING","summarizeDestMap":{},"processId":"BEDU…K44=",…}}` | Poll accepted. | Poll is a normal GET; no signed query parameters were needed. |
| 2nd status (≈5.9 s) | **200** | `{"processStatus":"GENERATING","summarizeDestMap":{}}` | Still generating. | Keep polling with a bound. |
| 3rd status (≈9.6 s) | **200** | `{"processStatus":"SUCCESS","summarizeDestMap":{"default":{"summarizedText":"{\"conclusion\":…,\"keyPoints\":[…],\"title\":…}","destKey":"default","createdAt":1796035181667,"processId":"BEDU…K44=","AIGC":{…}}}}` | **Terminal `SUCCESS` in under 10 s.** The transition was `GENERATING → GENERATING → SUCCESS`, all HTTP 200. | Stop on `SUCCESS`/`FAILURE`/`TIMEOUT`; `summarizeDestMap` appears only when done. |

Observed nested summary shape (after parsing `summarizedText`):

```text
summarizeDestMap.default.summarizedText  -> JSON string (double-encoded)
  title        : string
  keyPoints    : [ { keyPoint: string, subKeyPoints: [ { subKeyPoint: string|null,
                                                         detailedAnalysis: string } ] } ]
  conclusion   : string
```

- `summarizedText` was a **string containing JSON**, confirming references/06 §8.5.
- `keyPoints` contained 3 items, each with exactly `keyPoint` and `subKeyPoints`.
- One observed `subKeyPoint` value was `null` (second sub-point of the first key point), so the
  client must tolerate null strings.
- The response also included an undocumented `AIGC` object under `default`; ignore it.

### 5.3 Divergence: duplicate `imei` parts break status

A separate controlled comparison was run while diagnosing an initial 403:

- Submitting `summarize/process` with **two `imei` parts** (the documented interceptor behavior)
  produced `"userId":"<uuid>,<uuid>"` and every status GET returned **HTTP 403** `{"code":403}`.
- Re-submitting with a **single `imei` part** produced `"userId":"<uuid>"` and status GET returned
  **200** with the normal `GENERATING`/`SUCCESS` payload.

Client implication: send `imei` and `keyfrom` **once** each for summary process. Do not blindly
append the generic injected fields if the caller already supplied them. This is a divergence from
references/08 §4, which describes duplicate parts as harmless.

---

## 6. Keywords / short summary (`/interds/summarize`)

**Request** (`application/x-www-form-urlencoded`, header `api: summarize`)

`texts[]` = three real sentences joined by `", "`, `language`, plus `keyfrom`, `product`, `model`,
`imei`.

| Variant | Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|---|
| English | `language=en` | **200** | `{"data":{"summarizedTexts":["linear algebra studies vector spaces","nonzero determinants","matrix multiplication","invertible matrices","matrices"]},"code":0,"status":0,"msg":"success"}` | **Supported.** `data.summarizedTexts` is a JSON list of strings. | Parse `data.summarizedTexts` as `list[str]`. `texts[]` is one field; send up to 20 joined sentences. |
| Chinese | `language=zh` | **400** | `{"code":1,"status":1,"msg":"Unsupported language","timestamp":…}` | **Unsupported server-side**, not just a client-side gate. | Never call for `zh`; skip keywords for languages outside `en/es/pt/de`. |
| Missing `keyfrom` | `language=en`, no `keyfrom` | **400** | `{"code":1,"status":1,"msg":"Required parameter 'keyfrom' is not present."}` | `keyfrom` is mandatory on the wire. | Always include `keyfrom`; a missing injected field is rejected before business logic. |

---

## 7. ASR telemetry (`/interasr/api/log`)

**Request** (`application/x-www-form-urlencoded`, header `api: interasr_api_log`)

```text
requestId=3d492755-05e0-476c-ae0b-5a248ee1bac3
asrResult=[{"sentence":"Linear algebra is important."},{"sentence":"Matrix multiplication requires matching inner dimensions."}]
type=REALTIME&language=en&deviceLanguage=en&devicePlatform=Desktop
&appLanguage=en&localCode=UNDEF&isVip=false&userType=NOT_VIP&duration=1200
&keyfrom=classtranslate.2.4.2.android&product=classtranslate&model=Desktop&imei=<uuid>
```

| Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|
| `POST /interasr/api/log` | **200** | `{"code":0,"msg":"OK"}` | **Valid.** `code == 0`; no `data`/`status`. | Use the real request id from the ASR `started` frame (as done here). Treat non-0/HTTP errors as non-fatal telemetry failures. `devicePlatform=Desktop` and `localCode=UNDEF` were accepted. |

---

## 8. prepare / model quirks

These were the only two extra calls beyond the main pipeline. All returned HTTP 200;
the error is in the JSON body.

| Variant | Request | HTTP status | Response excerpt | Interpretation | Client implication |
|---|---|---|---|---|---|
| Normal file, `model=Desktop` | `fileSize=64044`, valid WAV | **200** | `{"errorCode":"0","msg":null,"result":"FC87A3…49BB"}` | **Valid.** Model value accepted. | Use the same field set as the main pipeline. |
| Tiny 44-byte file | `fileSize=44`, WAV header only, `model=Desktop` | **200** | `{"errorCode":"4000007","msg":"Error Code: 4000007","result":null}` | **Rejected** with error code `4000007`. HTTP is still 200. | Validate file size/content before prepare. Error handling must branch on `errorCode`, not HTTP status. |
| Normal file, empty `model` | `fileSize=64044`, `model=""` | **200** | `{"errorCode":"0","msg":null,"result":"3EB55A…8BBF"}` | **Accepted.** Empty model did not cause rejection in this call. | An empty model is tolerated by prepare; it is not a required non-empty value, though the app normally sends `Build.MODEL`. |

---

## 9. Divergences from the reference spec (summary)

1. **Audio API envelope is `errorCode`/`result`, not `status`/`data`.** Observed for prepare,
   upload, merge, get_progress and get_result. HTTP remains 200 even for business errors
   (`4000007`). Always check `errorCode == "0"`.
2. **`get_progress.status` is a string** (`"3"`, `"9"`), matching the "int or string" warning.
   No terminal/success value was observed; it stayed `"9"` while `get_result` was already complete.
   Client must use a bounded progress poll plus a `get_result` success fallback.
3. **`get_result` items have no `status` field** and include `encoutput` / `encoutput_shape`.
   references/08 §12 showed `status`; do not require it.
4. **Summary process returns HTTP 201**, `processStatus=GENERATING`, and no
   `summarizeDestMap`; status GET returns HTTP 200 and adds the map on `SUCCESS`
   (~9.6 s here). `summarizedText` is a JSON string. `subKeyPoint` may be `null`.
5. **Duplicate summary `imei` parts are fatal for status.** Duplicate `imei` yields a duplicated
   `userId` and status GET 403; a single `imei` returns 200. Send one `imei`/`keyfrom`.
6. **Keyword language gate is enforced server-side.** `zh` returned HTTP 400
   `"Unsupported language"`. Missing `keyfrom` returned HTTP 400
   `"Required parameter 'keyfrom' is not present."`.
7. **ASR `started` includes `result: []`**, not shown in references/04. Synthetic silence
   produced no `recognition`/`error` frames, which is valid but empty.
8. **Translation AUTH has an explicit ack frame** (`messageAction:"AUTH"`, `code:0`,
   `sequenceId:"0"`), and `CONN_ESTABLISHED`/`TRANSLATE` carry extra fields (`timestamp`,
   `errorData`, `search-info`). AUTH uses the server-provided salt and local millisecond time.
9. **prepare accepts `model=""`** and only rejects a 44-byte file with `4000007`; both responses
   are HTTP 200.

## 10. Endpoint support verdicts

| Endpoint | Verdict | Evidence |
|---|---|---|
| `GET /api/time/now` | **supported** | 200, `status:0`, timestamp ms |
| `POST /api/audio/prepare` | **supported** | 200, `errorCode:"0"`, request id in `result` |
| `POST /api/audio/upload` | **supported** | 200, `errorCode:"0"` |
| `POST /api/audio/merge` | **supported** | 200, `errorCode:"0"` |
| `POST /api/audio/get_progress` | **supported, weak signal** | 200, status `"3"`→`"9"`, no terminal value within 90 s |
| `POST /api/audio/get_result` | **supported** | 200, one sentence with words/timestamps |
| `wss …/stream_asropenapi` | **supported (auth/started)** | `started` frame, `errorCode:"0"`, requestId |
| `wss …/interds/ws/translate` | **supported** | CONN_ESTABLISHED, AUTH ack, `tran:"Go to Shanghai."` |
| `POST /intertranscribe/api/summarize/process` | **supported** | HTTP 201, processId, GENERATING |
| `GET /intertranscribe/api/summarize/status/{id}` | **supported** | 200, GENERATING→SUCCESS, nested summary |
| `POST /interds/summarize` (`en`) | **supported** | 200, `summarizedTexts` list |
| `POST /interds/summarize` (`zh`) | **unsupported** | HTTP 400, `"Unsupported language"` |
| `POST /interds/summarize` (no `keyfrom`) | **rejected** | HTTP 400, required parameter missing |
| `POST /interasr/api/log` | **supported** | 200, `{"code":0,"msg":"OK"}` |

All endpoints listed above were actually called on 2026-11-30. No other endpoints were exercised.
