# 08 端点与值形态参考

本文件是接口与值形态的集中速查；流程细节见对应章节。

## 1. 主机与开关

| 实例 | Base URL | 用途 |
|---|---|---|
| 主业务 | `https://web.itranscribe.co` | 摘要、关键词、ASR 上报、时间 |
| 主业务（测试） | `https://web-inner.itranscribe.co/` | MMKV `KEY_ENABLE_TEST=true` 时 |
| 音频 API | `https://openapi-sg.youdao.com` | prepare/upload/merge/progress/result |
| 实时 ASR | `wss://openapi-sg.youdao.com/stream_asropenapi` | 录音 |
| 实时翻译 | `wss://inter.youdao.com/interds/ws/translate` | 翻译 |
| 时间 | `https://interflow.youdao.com/api/time/now` | 时间校正 |

测试开关只影响主业务实例；音频 API 与 ASR 不变。

## 2. 端点总表

| 方法 | 路径 | 编码 | `api` 头 | 章节 |
|---|---|---|---|---|
| POST | `/intertranscribe/api/summarize/process` | multipart | `summarize` | 06 |
| GET | `/intertranscribe/api/summarize/status/{processId}` | query | `summarize-status` | 06 |
| POST | `/interds/summarize` | form | `summarize` | 06 |
| POST | `/interasr/api/log` | form | `interasr_api_log` | 06 |
| POST | `/api/audio/prepare` | form | `prepare` | 05 |
| POST | `/api/audio/upload` | multipart | `upload` | 05 |
| POST | `/api/audio/merge` | form | `merge` | 05 |
| POST | `/api/audio/get_progress` | form | `get_progress` | 05 |
| POST | `/api/audio/get_result` | form | `get_result` | 05 |
| GET | `https://interflow.youdao.com/api/time/now` | query | `time-now` | 本文件 |

## 3. 统一响应包

```json
{
  "status": 0,
  "code": 0,
  "msg": "",
  "data": {}
}
```

解析规则：

- `status` 与 `code` 都存在；`code` 兼容别名 `errorCode`。
- `data` 兼容别名 `result`。
- 成功：`status == 0 || code == 0`。
- 默认值均为 `-1`。
- `msg` 可为空。

## 4. 通用请求字段注入

对**非 JSON 的 POST**，拦截器会自动附加：

| 字段 | 值 |
|---|---|
| `keyfrom` | `classtranslate.<versionName>.android` |
| `product` | `classtranslate` |
| `model` | `Build.MODEL` 清洗后的字符串 |
| `imei` | MMKV 中的随机 UUID |

规则：

- `Content-Type: application/json` 时跳过。
- URL 包含 `interocrrelay` 时跳过。
- form 请求：先复制调用方字段，再追加上述 4 个字段；同名时会出现重复键。
- multipart 请求：先追加调用方 part，再追加上述 4 个 part；摘要请求因此有重复的 `imei/keyfrom`。

GET 请求不注入。

## 5. 时间校正

`GET /api/time/now`：

```json
{ "status": 0, "data": { "timestamp": 1710000000000 } }
```

计算：

```text
offset = serverTimestamp - System.currentTimeMillis()
now()  = System.currentTimeMillis() + offset
```

- 所有签名接口用 `now()/1000` 的秒。
- upload 用 `now()/1000 + 240`。
- 翻译 AUTH 用 `now()` 的毫秒。
- 收到 `code == 206` 时重新同步并重试原请求。
- `offset` 初始为 0；首次请求前不强制同步。只有 `206` / ASR `INVALID_TIME` 重连才会更新它。

## 6. 签名

```java
NativeSigner.signZhiyun(long timestampSeconds, String appKey, String salt)
NativeSigner.signTranslate(long timestampMs, int keyId, String salt)
```

| 参数 | 值 |
|---|---|
| `appKey` | `79b70890a9425aa9` |
| `keyId` | `19` |
| `signType` | `v4` |

算法在 `libnative_signer.so`，Java 层不可见。

## 7. 超时

| 客户端 | 配置 |
|---|---|
| 主业务/音频 Retrofit | connect 5 s，read/write 300 s |
| ASR WebSocket | connect/read/write 30 s，无 ping |
| 翻译 WebSocket | ping 10 s，connect/read/write 30 s |

## 8. ASR WebSocket 值形态

### 8.1 连接参数

```text
appKey=79b70890a9425aa9
salt=<UUID>
curtime=<秒>
sign=<signZhiyun(curtime, appKey, salt)>
signType=v4
langType=<见 8.2>
version=v1
channel=1
format=wav
rate=16000
```

### 8.2 langType 映射

| 输入 | 输出 |
|---|---|
| `zh-CHS*`、`zh-HK*` | `zh-PURE8` |
| `ar-*` | `ar` |
| `en*` | `en-class` |
| `es-*` | `es` |
| `fr-*` | `fr` |
| `pt-*` | `pt` |
| `fa*` | `fa-IR` |
| `tr` | `s-tr` |
| `sv` | `s-sv` |
| `ru` | `s-ru` |
| `pl` | `s-pl` |
| `nl` | `s-nl` |
| `it` | `s-it` |
| `id` | `s-id` |
| `fi` | `s-fi` |
| `ca` | `s-ca` |
| 其他 | 原样 |

### 8.3 客户端消息

| 类型 | 内容 |
|---|---|
| binary | 44 字节 WAV 头 |
| binary | PCM16 帧 |
| text | `{"end": "true"}` |

### 8.4 服务端消息

```json
{ "action": "started", "requestId": "uuid", "errorCode": "0" }
```

```json
{
  "action": "recognition",
  "requestId": "uuid",
  "errorCode": "0",
  "result": [
    { "seg_id": 0, "st": { "sentence": "去上海。", "type": 0, "bg": 15472, "ed": 16132 } }
  ]
}
```

```json
{ "action": "error", "errorCode": "206", "requestId": "uuid", "closeCode": "1000" }
```

### 8.5 偏移

```text
item.bg = st.bg + 收到 started 时的录音毫秒
item.ed = st.ed + 收到 started 时的录音毫秒
```

## 9. 翻译 WebSocket 值形态

客户端 AUTH：

```json
{
  "data": { "keyId": 19, "salt": "...", "sign": "...", "timestamp": 1710000000000 },
  "action": "AUTH",
  "sequenceId": "0"
}
```

客户端翻译：

```json
{
  "data": { "q": "去上海。", "from": "zh-CN", "to": "en" },
  "action": "TRANSLATE",
  "sequenceId": "12"
}
```

服务端：

```json
{ "messageAction": "CONN_ESTABLISHED", "data": { "salt": "..." } }
```

```json
{
  "messageAction": "TRANSLATE",
  "sequenceId": "12",
  "data": { "translate": { "tran": "Go to Shanghai." } }
}
```

- `sequenceId` 是句子在 `c.p` 中的下标（字符串形式的整数）。
- `from`：`zh-CHS→zh-CN`、`zh-TWN→zh-TW`，其他按基础码。
- `to`：用户选择或 `en`。

## 10. prepare 值形态

请求（form）：

```text
salt=<UUID>
type=1
appKey=79b70890a9425aa9
sliceNum=1
name=1774597640127
fileSize=5530912
curtime=1710000000
langType=zh-CHS
sign=...
signType=v4
format=wav
keyfrom=classtranslate.2.4.2.android
product=classtranslate
model=Pixel_7
imei=6f0c...
```

响应：

```json
{ "status": 0, "code": 0, "data": "b3c1..." }
```

`data` 为 requestId 字符串。

## 11. upload 值形态

multipart：

```text
q=<requestId>
appKey=79b70890a9425aa9
salt=<UUID>
curtime=<serverSec + 240>
sign=<signZhiyun(curtime, appKey, salt)>
signType=v4
sliceId=1
sliceNum=3
type=1
file=<当前分片>; filename="1774597640127.wav"
retryCount=1        // 仅重试时
```

响应：`BaseModel<String>`，`code == 0` 视为成功。

## 12. merge / progress / result 值形态

共同请求字段：

```text
q=<requestId>
appKey=79b70890a9425aa9
salt=<UUID>
curtime=<秒>
sign=<signZhiyun(...)>
signType=v4
```

merge 响应：

```json
{ "status": 0, "code": 0, "data": "" }
```

progress 响应：

```json
{
  "status": 0,
  "data": [
    {
      "sentence": "",
      "translate": "",
      "status": 2,
      "taskId": "task",
      "vad_id": 0,
      "word_timestamps": [],
      "word_timestamps_eds": [],
      "words": [],
      "partial": false
    }
  ]
}
```

result 响应：

```json
{
  "status": 0,
  "data": [
    {
      "sentence": "去上海。",
      "translate": "Go to Shanghai.",
      "status": 0,
      "taskId": "task",
      "vad_id": 0,
      "word_timestamps": [0],
      "word_timestamps_eds": [1200],
      "words": ["去", "上海"],
      "partial": false
    }
  ]
}
```

## 13. 摘要与关键词值形态

process 请求 multipart：

```text
imei=<uuid>
keyfrom=classtranslate.2.4.2.android
text={"result":[{"sentence":"...","translate":"...","word_timestamps":[0],"word_timestamps_eds":[1200]}]}
targetLanguage=zh-CN
summarizeContent=TRANSLATE
retry=true
```

process/status 响应：

```json
{
  "status": 0,
  "data": {
    "processId": "6f2c",
    "processStatus": "SUCCESS",
    "summarizeDestMap": {
      "default": {
        "processId": "6f2c",
        "summarizedText": "{\"title\":\"\",\"keyPoints\":[],\"conclusion\":\"\"}",
        "createdAt": 1710000000000,
        "destKey": "default"
      }
    }
  }
}
```

关键词请求：

```text
texts[]=句1, 句2, 句3
language=en
```

关键词响应：

```json
{ "status": 0, "data": { "summarizedTexts": ["矩阵", "行列式"] } }
```

## 14. ASR 上报值形态

```text
requestId=uuid1,uuid2
asrResult=[{"sentence":"去上海。"},{"sentence":"需要多久？"}]
type=REALTIME
language=zh
deviceLanguage=zh
devicePlatform=Android
appLanguage=zh-CN
localCode=CN
isVip=false
userType=NOT_VIP
duration=42310
```

## 15. 枚举与状态汇总

### 15.1 `audio_status`

| 值 | 含义 |
|---|---|
| 0 | 正常/完成 |
| 1 | 正常（录音中/示例） |
| 2 | 示例/旧状态 |
| 200 | 上传/处理中 |
| 300 | 失败 |
| 400 | 完成待刷新 |
| 500 | 导入待上传 |

### 15.2 场景

```text
VOICE_MEMO / GREAT_HALL / GROUP_DISCUSSION /
CONFERENCE_CALL / FACE_TO_FACE / PODCAST
```

### 15.3 摘要状态

```text
GENERATING / SUCCESS / FAILURE / TIMEOUT
```

### 15.4 单位

| 字段 | 单位 |
|---|---|
| `bg`/`ed` | 毫秒 |
| `audio_duration`/`duration` | 毫秒 |
| `curtime` | 秒 |
| `timestamp` | 毫秒 |
| `createdAt` | 毫秒 |
| `sliceSize` | 10485760 字节 |

## 16. 错误与重试矩阵

| 场景 | 行为 |
|---|---|
| 任意接口 `code == 206` | 同步时间 → 重试 |
| prepare/merge/upload 非 0 | 重试（upload 每片最多 3 次） |
| progress `6/12` | 失败，状态 300 |
| progress `9/100/其他` | 重新排队，延迟 `retryCount*30s` |
| result 返回空 | 重新排队 |
| ASR 错误 206 | 状态 `INVALID_TIME` |
| ASR 其他错误 | 状态 `ZHIYUN_ERROR` |
| ASR 100 s 无结果 | 状态 `ZHIYUN_ERROR` |
| 摘要失败/超时 | 关闭进度框，Toast |
