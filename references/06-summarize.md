# 06 AI 摘要、关键词与 ASR 上报

本文件描述从“已有句子列表”到“摘要 JSON / 关键词可展示”的全部客户端行为。

## 1. 数据前提

播放页从 `c.p`（`ar4` 列表）与 `c.d`（音频语言）、`c.v`（翻译目标语言）生成请求。

```text
ar4 = { sentence: String?, type: Int, bg: Int(ms), ed: Int(ms), translate: String? }
```

`c.s` 保存摘要响应 `b85` 的完整 JSON；为空表示尚未生成。

## 2. 提交摘要

### 2.1 `POST /intertranscribe/api/summarize/process`

**Base**：`https://web.itranscribe.co`
**编码**：`multipart/form-data`
**请求头**：`api: summarize`

Part：

| Part | 类型 | 值 |
|---|---|---|
| `imei` | text | 随机 UUID（MMKV） |
| `keyfrom` | text | `classtranslate.<versionName>.android` |
| `text` | text | 句子数组 JSON 字符串 |
| `targetLanguage` | text | 目标语言 |
| `summarizeContent` | text | `TRANSLATE` 或 `SENTENCE` |
| `retry` | text | 固定 `"true"` |

> 通用拦截器还会再追加 `keyfrom/product/model/imei` 四个 part（见 08），因此实际 multipart 中 `imei/keyfrom` 会出现两次。服务端按哪个 part 取值未知；复刻时可只发一份。

### 2.2 `text` 的结构

```json
{
  "result": [
    {
      "sentence": "今天讲线性代数。",
      "translate": "Today we cover linear algebra.",
      "word_timestamps": [0],
      "word_timestamps_eds": [1200]
    }
  ]
}
```

生成规则：

```text
for (s in c.p) {
    TransResult(
        sentence = s.sentence,
        translate = s.translate,                 // null 时不输出该字段
        word_timestamps = [s.bg],
        word_timestamps_eds = [s.ed]
    )
}
```

- 包含 **全部句子**，不做 20 句截断。
- 若录音完成时最后一条仍是 `type == 1` 的部分结果，它也会被提交（见 09 §4.5）。
- Gson 默认忽略 null，因此无译文时 `translate` 字段缺失。
- 时间戳为录音内毫秒。

### 2.3 `targetLanguage` 与 `summarizeContent`

```text
if (c.v != null) {                 // 开启了翻译
    target = c.v
    mode   = "TRANSLATE"
} else {
    target = c.d                   // 音频语言
    mode   = "SENTENCE"
}
if (target == "zh-CHS") target = "zh-CN"
```

注意：若 `c.v` 为空字符串（而非 null），也会走 `TRANSLATE`。

### 2.4 响应

```json
{
  "status": 0,
  "code": 0,
  "msg": "",
  "data": {
    "processId": "6f2c...",
    "processStatus": "GENERATING",
    "summarizeDestMap": {
      "default": {
        "processId": "6f2c...",
        "summarizedText": "{\"title\":\"...\",\"keyPoints\":[...],\"conclusion\":\"...\"}",
        "createdAt": 1710000000000,
        "destKey": "default"
      }
    }
  }
}
```

`b85`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `processId` | String | 任务 ID |
| `processStatus` | String | `GENERATING` / `SUCCESS` / `FAILURE` / `TIMEOUT` |
| `summarizeDestMap` | Map<String, d85> | 通常只有 `"default"` |
| `d85.processId` | String | |
| `d85.summarizedText` | String | 摘要正文的 JSON 字符串 |
| `d85.createdAt` | Long | 毫秒 |
| `d85.destKey` | String | `"default"` |

客户端如果 `data == null` 或 `data.processId == null`，视为 `FAILURE`。

## 3. 查询摘要状态

### 3.1 `GET /intertranscribe/api/summarize/status/{processId}`

**Base**：`https://web.itranscribe.co`
**请求头**：`api: summarize-status`

| 参数 | 位置 | 类型 | 说明 |
|---|---|---|---|
| `processId` | path | String | 提交返回的 ID |
| `detail` | query | Boolean | 是否返回详细内容 |
| `imei` | query | String | UUID |

响应：同 `b85`。

调用时机：

- 首次打开播放页：若 `c.s` 的 `processStatus == GENERATING`，用 `detail=true` 继续查询。
- 进度弹窗：轮询时 `detail=true`；其他检查可用 `false`。
- 没有摘要时不会自动创建；由用户点击生成。

## 4. 摘要正文

`summarizedText` 反序列化为 `m11`：

```json
{
  "title": "线性代数复习",
  "keyPoints": [
    {
      "keyPoint": "矩阵乘法",
      "subKeyPoints": [
        { "subKeyPoint": "维度匹配", "detailedAnalysis": "..." }
      ]
    }
  ],
  "conclusion": "本次课重点是可逆矩阵。"
}
```

`m11`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `title` | String | 解析但 UI 不展示 |
| `keyPoints` | List<uj2> | 一级要点 |
| `conclusion` | String | 结论 |

`uj2`：

| 字段 | 类型 |
|---|---|
| `keyPoint` | String |
| `subKeyPoints` | List<x55> |

`x55`：

| 字段 | 类型 |
|---|---|
| `subKeyPoint` | String |
| `detailedAnalysis` | String |

## 5. 生成流程与 UI

### 5.1 提交

`MainViewModel.d(context)`：

```text
if (已有 b85 && b85.processStatus == "GENERATING") {
    显示 “AI summary is being generated, please refresh and view again later”
    return
}
提交 process
显示 SummaryProgressDialog
保存返回的 b85 到 MainViewModel.I（UI 状态）
```

### 5.2 轮询

`SummaryProgressDialog`：

```text
progress = 0
loop:
    status = GET status(processId, detail=true)
    when (status) {
        SUCCESS -> progress = 100; delay 500ms; 刷新卡片; 关闭
        GENERATING -> {
            progress = progress + (100 - progress) / 3
            delay random(3000..5000)
        }
        else -> 关闭; Toast "summary_failed"
    }
```

没有最大轮询次数；关闭弹窗/离开页面即停止。

### 5.3 保存

收到 `SUCCESS`：

```text
if (b85.summarizeDestMap != null && b85.c()?.keyPoints != null) {
    c.s = gson.toJson(b85)
    Room.update(c)
}
```

播放页下次打开直接用 `c.s` 渲染。

### 5.4 渲染

- `Key Points`：一级 `1.`、`2.`；二级 `a.`、`b.`，超过 26 个循环字母。
- `Conclusion`。
- 底部按钮 `Regenerate AI Summary`：再次提交。
- 无摘要时整个卡片隐藏。

## 6. 关键词/短摘要

### 6.1 触发条件

音频语言的基础码（`c.d.substringBefore("-")`）属于：

```text
en, es, pt, de
```

其他语言跳过。

### 6.2 `POST /interds/summarize`

**Base**：`https://web.itranscribe.co`
**编码**：`application/x-www-form-urlencoded`
**请求头**：`api: summarize`

| 字段 | 类型 | 值 |
|---|---|---|
| `texts[]` | String | 前 20 句纯文本，用 `", "` 连接 |
| `language` | String | 基础语言码 |

请求示例：

```http
texts[]=今天讲矩阵。%2C 先复习行列式。%2C ...
&language=zh
```

> `texts[]` 是单个字符串字段（不是重复数组字段）。

响应：

```json
{
  "status": 0,
  "data": {
    "summarizedTexts": ["矩阵", "行列式", "可逆"]
  }
}
```

客户端把 `summarizedTexts` 写入 `c.q` 并更新数据库；列表/播放页作为关键词展示，导出时可附加。

### 6.3 调用位置

- 录音完成：`zx2` 保存时长后，若 `c.p` 非空 → `us5.b(c)`。
- 文件转写完成（回调 400）：保存实体后 → `us5.b(c)`。

`us5.b(c)` 的顺序：

```text
1. base = c.d.substringBefore("-")
2. 若 base in {en,es,pt,de} → 调 /interds/summarize，写 c.q
3. Room.update(c)
4. /interasr/api/log 上报
```

## 7. ASR 结果上报

### 7.1 `POST /interasr/api/log`

**Base**：`https://web.itranscribe.co`
**编码**：`application/x-www-form-urlencoded`
**请求头**：`api: interasr_api_log`

| 字段 | 类型 | 值 |
|---|---|---|
| `requestId` | String | `c.b` 用逗号拼接 |
| `asrResult` | String | JSON 数组，前 20 句 `{"sentence": "..."}` |
| `type` | String | 见下 |
| `language` | String | `c.d` 的 `-` 前基础码 |
| `deviceLanguage` | String | 系统语言码（`iw→he`、`ji→yi`、`in→id`） |
| `devicePlatform` | String | 固定 `Android` |
| `appLanguage` | String | App 界面语言；中文带地区，如 `zh-CN` |
| `localCode` | String | 国家码；无法识别时 `UNDEF` |
| `isVip` | Boolean | 会员标志（协议字段） |
| `userType` | String | `VIP` / `NOT_VIP`（协议字段） |
| `duration` | Long | `c.j`，毫秒 |

> `isVip` / `userType` 是上报协议的一部分，取值由客户端状态决定；本文不展开会员逻辑。

`asrResult` 示例：

```json
[{"sentence":"去上海。"},{"sentence":"需要多久？"}]
```

`type` 判定：

```text
if (c.c != null && (c.c & 2) != 0) "LONG_AUDIO" else "REALTIME"
```

其中 `c.c` 是 `source` 列。当前导入把 `source` 设为 `1`，因此实际上会发送 `REALTIME`；只有 `source` 的 bit 1 被置位时才发送 `LONG_AUDIO`。复刻时如需按来源区分，建议直接用 `source == 1 → LONG_AUDIO`。

响应 `BaseModel<Object>`，客户端忽略 `data`。

## 8. 复刻检查表

1. 摘要请求的 `text` 必须包含全部句子，且时间戳是单元素数组。
2. `targetLanguage` 与 `summarizeContent` 必须成对：有译文用 `TRANSLATE`，否则 `SENTENCE`。
3. `zh-CHS` 要归一化为 `zh-CN`。
4. 轮询只认 `SUCCESS/FAILURE/TIMEOUT/GENERATING`；进度是渐近式，不是真实百分比。
5. `summarizedText` 是**字符串里再套 JSON**，需要二次解析。
6. 关键词只对 `en/es/pt/de` 触发；`texts[]` 是逗号连接的单字段。
7. 摘要与关键词都在 Room 中持久化：`summary`、`keywords`。
8. ASR 上报失败不影响主流程（当前实现忽略异常）。
