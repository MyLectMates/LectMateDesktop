# 04 实时 ASR WebSocket

## 1. 连接地址

正式环境固定：

```text
wss://openapi-sg.youdao.com/stream_asropenapi
  ?appKey=79b70890a9425aa9
  &salt=<UUID v4>
  &curtime=<秒级 Unix 时间>
  &sign=<NativeSigner.signZhiyun(curtime, appKey, salt)>
  &signType=v4
  &langType=<归一化后的语言>
  &version=v1
  &channel=1
  &format=wav
  &rate=16000
```

- `curtime` 使用**服务器校正后**的秒级时间：`System.currentTimeMillis() + offset`，再 `/1000` 取整。
- `offset` 初始为 0；只有收到 `206` 或 `INVALID_TIME` 重连路径时才会请求 `/api/time/now` 并更新。首次连接**不会**强制同步时间。
- 每次建连生成新的 `salt`，签名随之变化。
- 没有测试环境切换；测试开关不影响 ASR。
- OkHttp：`retryOnConnectionFailure=false`，connect/read/write 均 30 秒，无 ping。

签名：

```java
long sec = (System.currentTimeMillis() + dy1.offset) / 1000;
String salt = UUID.randomUUID().toString();
String sign = NativeSigner.signZhiyun(sec, "79b70890a9425aa9", salt);
```

`signZhiyun` 在 `libnative_signer.so` 中实现；Java 层只暴露签名函数。

## 2. 语言归一化（langType）

当前音频语言来自 `c.d`，由 `AudioLanguageLayout` 写入。建连前按以下顺序转换（`startsWith`）：

| 输入前缀/值 | 发送的 `langType` |
|---|---|
| `zh-CHS`、`zh-HK` | `zh-PURE8` |
| `ar-` | `ar` |
| `en`（含 `en-*`） | `en-class` |
| `es-` | `es` |
| `fr-` | `fr` |
| `pt-` | `pt` |
| `fa` | `fa-IR` |
| `tr`（精确） | `s-tr` |
| `sv`（精确） | `s-sv` |
| `ru`（精确） | `s-ru` |
| `pl`（精确） | `s-pl` |
| `nl`（精确） | `s-nl` |
| `it`（精确） | `s-it` |
| `id`（精确） | `s-id` |
| `fi`（精确） | `s-fi` |
| `ca`（精确） | `s-ca` |
| 其他 | 原样发送 |

注意：

- `zh-CHS` 不是发送 `zh-CHS`，而是 `zh-PURE8`；繁体/香港走同一分支。
- `en` 发送 `en-class`，不是 `en`。
- 俄语/日语等部分语言带 `s-` 前缀，不要按 ISO 码直发。

## 3. 帧协议

客户端 → 服务端：

| 顺序 | 类型 | 内容 |
|---|---|---|
| 1 | 二进制 | 44 字节 WAV 头（占位长度，见 03） |
| 2..N | 二进制 | PCM16 小端字节，16 kHz/mono |
| 结束 | 文本 | `{"end": "true"}` |

要点：

- WAV 头是**独立的一帧**，不是与首块 PCM 拼在一起。
- 结束帧只发一次；发送后 `g46.b = true`，之后的音频帧不再发送。
- 服务端不会主动要求分片；帧大小等于 `AudioRecord.read` 的返回字节数。
- 每发一帧更新“最后发送时间”，用于 5 秒静默结束。

## 4. 服务端消息

### 4.1 认证/开始

```json
{
  "action": "started",
  "requestId": "c1199b53-...",
  "errorCode": "0"
}
```

客户端处理：

1. 标记已认证。
2. 记录本次连接对应的录音偏移：`offset = 录音累计时长(ms)`。
3. 把 `requestId` 追加到 `c.b`（去重：仅当不是列表最后一个）。
4. 若该连接仍是当前连接：状态置 `CONNECTED`，安装帧发送器。
5. 启动 **5 秒静默看门狗**。
6. 启动 **100 秒无结果看门狗**。

### 4.2 识别结果

```json
{
  "action": "recognition",
  "requestId": "c1199b53-...",
  "errorCode": "0",
  "result": [
    {
      "seg_id": 0,
      "st": {
        "sentence": "去上海。",
        "type": 0,
        "bg": 15472,
        "ed": 16132
      }
    }
  ]
}
```

字段模型：

```text
al      { result: bl[], requestId: String, errorCode: String, action: String, closeCode: String? }
bl      { seg_id: Int, st: cl? }
cl      { sentence: String, type: Int, bg: Int, ed: Int }
```

客户端处理（只取 `result[0]`）：

```text
sentence = st.sentence.trim()
bg = st.bg + offset
ed = st.ed + offset
item = ar4(sentence, type, bg, ed, translate=null)

if (type != 1) c.o.add(sentence)          // 只把最终句写入纯文本列表

last = c.p.lastOrNull()
if (last != null && last.type == 1) {
    c.p.removeLast()                      // 上一句是部分结果，先删除
}
c.p.add(item)                             // 再追加当前结果
```

- `type == 0`：最终句。
- `type == 1`：中间/部分结果。
- `type` 其他值：按非 1 处理，会写入 `c.o`；当前服务端只观察到 0/1。
- 列表里的部分结果在下一帧到达时被替换，因此 UI 看到的是“逐字更新”的最后一句。
- 每收到一帧：
  - 更新 100 秒看门狗的最后消息时间。
  - 若翻译开启且 `type == 0`：用 `c.p` 的最后一个下标作为 `sequenceId` 发送翻译请求。
  - `c.j = 当前录音累计时长(ms)`。
  - `Room.update(c)`。
  - 若当前实体是全局 `dy1.b`，派发 `c.p` 给录音页刷新。

### 4.3 错误

```json
{
  "action": "error",
  "errorCode": "206",
  "requestId": "...",
  "closeCode": "1000"
}
```

- `errorCode == "206"` → 状态 `INVALID_TIME`（提示检查系统时间）。
- 其他 → 状态 `ZHIYUN_ERROR`。
- 只有当前连接的错误才更新 UI 状态。
- 页面会针对 `INVALID_TIME` / `ZHIYUN_ERROR` 做**有限自动重连**，见 4.4。

### 4.4 有限重连

录音页持有一个重试预算，初始为 `2`：

| 状态 | 重试预算 > 0 | 重试预算 == 0 |
|---|---|---|
| `INVALID_TIME` | 先同步服务器时间，再新建连接；预算 -1 | `lo.c = false`，停止录音 |
| `ZHIYUN_ERROR` | 直接新建连接；预算 -1 | `lo.c = false`，停止录音 |
| `NO_NETWORK` / `SSL_ERROR` / `OTHER_ERROR` | 不重连 | 不重连 |

要点：

- 预算只在页面实例创建时初始化为 2，成功连接**不会**重置。
- `INVALID_TIME` 的重连路径包含一次 `/api/time/now`。
- `ZHIYUN_ERROR` 包含 100 秒无结果看门狗触发的场景。
- 预算耗尽后不是“重连失败提示”，而是直接把录音状态置 false（停止采集并结束流）。

### 4.5 服务端关闭

服务端主动 close 时：关闭码 1000，清理当前连接引用，状态回 `NORMAL`。

## 5. 超时与看门狗

| 机制 | 参数 | 行为 |
|---|---|---|
| OkHttp 超时 | connect/read/write 30 s | 连接失败映射状态 |
| 5 秒静默 | 5000 ms | 距最后一帧发送超过 5 s 且未发过 end → 发送 `{"end": "true"}` |
| 100 秒无结果 | 100050 ms | 距最后一条 recognition 超过约 100 s → 置 `ZHIYUN_ERROR`，停止录音 |
| 结束帧 | 永久 | `end` 只发一次；发送后不再发音频帧 |

5 秒看门狗在 `started` 后启动，每次发送音频帧刷新最后发送时间；到期后重排到“最后发送 + 5 s”。暂停时不再发帧，因此 5 秒后自动 end，服务端可提前结算。

## 6. 客户端状态机

`f46.a` 枚举：

| 状态 | 含义 | UI 表现 |
|---|---|---|
| `NORMAL` | 未连接/已关闭 | 无提示 |
| `CONNECTED` | 收到 `started` | 正常出字 |
| `NO_NETWORK` | `UnknownHostException` | 提示网络 |
| `INVALID_TIME` | 服务端 206 | 提示检查系统时间 |
| `OTHER_ERROR` | 其他异常 | 通用错误 |
| `ZHIYUN_ERROR` | 服务端业务错误 / 100 s 无结果 | 停止录音 |
| `SSL_ERROR` | `SSLException` / `ConnectException` | 通用错误 |

只有“当前连接”的回调会改状态；旧连接关闭不会覆盖新连接状态。

## 7. requestId 与多段录音

- 每次 `started` 返回一个 `requestId`。
- 暂停/继续会重建连接，因此 `c.b` 可能包含多个 ID。
- 数据库列 `request_id` 存 JSON 数组字符串，例如：

```json
["c1199b53-...","8a7d2f10-..."]
```

- 启动恢复只使用第一个 ID（见 05/07）。
- ASR 上报时把所有 ID 用逗号拼接（见 06）。

## 8. 翻译 WebSocket（可选）

### 8.1 连接

```text
正式: wss://inter.youdao.com/interds/ws/translate
测试: wss://inter-test.youdao.com/interds/ws/translate
```

- 仅在录音中打开翻译开关时建立；关闭开关或暂停时发送 close 1000。
- OkHttp：ping interval 10 s，connect/read/write 30 s。

### 8.2 消息流

服务端：

```json
{ "messageAction": "CONN_ESTABLISHED", "data": { "salt": "..." } }
```

客户端 AUTH：

```json
{
  "data": {
    "keyId": 19,
    "salt": "...",
    "sign": "<signTranslate(timestampMs, 19, salt)>",
    "timestamp": 1710000000000
  },
  "action": "AUTH",
  "sequenceId": "0"
}
```

每句最终结果：

```json
{
  "data": {
    "q": "去上海。",
    "from": "zh-CN",
    "to": "en"
  },
  "action": "TRANSLATE",
  "sequenceId": "12"
}
```

服务端：

```json
{
  "messageAction": "TRANSLATE",
  "sequenceId": "12",
  "data": { "translate": { "tran": "Go to Shanghai." } }
}
```

客户端按 `sequenceId` 找到 `c.p[index]`，写入 `translate`，派发刷新。

### 8.3 语言映射

- `from` = 当前音频语言：
  - `zh-CHS` → `zh-CN`
  - `zh-TWN` → `zh-TW`
  - 其他先经基础归一化（`zh-*` → `zh-CHS`、`ar-*` → `ar`、`en-*` → `en`、`es-*` → `es`、`fr-*` → `fr`、`pt-*` → `pt`）。
- `to` = 用户选择的目标语言；未选择时 `"en"`。
- 目标语言列表约 110 种，来自 `translate_language_*` / `translate_language_abbr_*` 资源。

## 9. 复刻检查表

1. 用校正时间签名；`salt` 每次随机。
2. URL 参数一个不能少，尤其 `channel=1&format=wav&rate=16000`。
3. 首帧必须是 44 字节 WAV 头。
4. 只把 `type == 0` 写纯文本；部分结果替换上一句。
5. `bg/ed` 必须加本次连接开始时的录音时长偏移。
6. 5 秒静默发 end；100 秒无结果报错。
7. 暂停/继续要重建连接，并追加新的 `requestId`。
8. 翻译的 `sequenceId` 是句子在最终列表中的下标，必须在追加之后计算。
