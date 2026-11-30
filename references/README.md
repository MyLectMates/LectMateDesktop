# LectMate 核心链路文档

> 对象：Android 应用 **LectMate**（包名 `com.talentme.classtranslate`，versionName `2.4.2`，versionCode `2026092101`）。
>
> 声明：本文档是独立复刻说明，与网易有道（NetEase Youdao）及 LectMate 的发布方无任何关联，未获其授权或认可。
>
> 本目录覆盖 **录制 → 实时 ASR → 句子落库 → AI 摘要** 以及支撑这条链路的界面、麦克风调度、场景切换、文件导入转写、数据模型和接口值形态。
>
> 按本目录即可复刻核心链路。少数无法从代码直接确认的行为会在正文标注“未知/推断”。

## 1. 链路总览

```mermaid
flowchart LR
  A[首页 录音] --> B[录音页]
  B --> C[AudioRecord 16k/mono/PCM16]
  C --> D[WAV 本地文件]
  C --> E[ASR WebSocket]
  E --> F[句子 ar4 / 纯文本]
  F --> G[(Room audio_history)]
  F --> H[翻译 WebSocket 可选]
  G --> I[播放页]
  I --> J[AI 摘要 HTTP]
  J --> K[(summary 列)]
  B --> L[完成: 回写 WAV 头]
  L --> G
  M[首页 文件导入] --> N[prepare/upload/merge/progress/result]
  N --> G
  G --> J
```

两条入口共用同一份数据模型：

- **实时录音**：只走 ASR WebSocket，录音结束不重新上传音频；音频仅用于本地回放。
- **文件导入**：走有道长音频 HTTP 流水线，`prepare → upload → merge → get_progress → get_result`。

两条路径最后都得到 `c.p`（`ar4` 句子列表）与 `c.o`（纯句子文本），再进入摘要。

## 2. 端点速查

| 用途 | 方法 | 地址 | 编码 |
|---|---|---|---|
| 主业务 API | POST/GET | `https://web.itranscribe.co` | form / multipart / query |
| 音频转写 API | POST | `https://openapi-sg.youdao.com` | form / multipart |
| 服务器时间 | GET | `https://interflow.youdao.com/api/time/now` | query |
| 实时 ASR | WS | `wss://openapi-sg.youdao.com/stream_asropenapi` | 二进制帧 + 文本帧 |
| 实时翻译 | WS | `wss://inter.youdao.com/interds/ws/translate` | JSON 文本帧 |
| AI 摘要提交 | POST | `/intertranscribe/api/summarize/process` | multipart |
| AI 摘要查询 | GET | `/intertranscribe/api/summarize/status/{processId}` | query |
| 关键词/短摘要 | POST | `/interds/summarize` | form |
| ASR 结果上报 | POST | `/interasr/api/log` | form |
| 文件转写 prepare | POST | `/api/audio/prepare` | form |
| 文件转写 upload | POST | `/api/audio/upload` | multipart |
| 文件转写 merge | POST | `/api/audio/merge` | form |
| 文件转写 进度 | POST | `/api/audio/get_progress` | form |
| 文件转写 结果 | POST | `/api/audio/get_result` | form |

测试环境开关：MMKV 布尔键 `KEY_ENABLE_TEST`。为 `true` 时主业务 API 变为 `https://web-inner.itranscribe.co/`；音频 API 与 ASR 不变。

## 3. 关键常量

| 常量 | 值 | 说明 |
|---|---|---|
| `zhiyun_app_id` | `79b70890a9425aa9` | 音频 API / ASR 的 `appKey` |
| `translate_key_id` | `19` | 翻译 WebSocket `keyId` |
| `signType` | `v4` | 所有签名请求固定 |
| 产品名 | `classtranslate` | `product` 字段 |
| `keyfrom` | `classtranslate.<versionName>.android` | 例 `classtranslate.2.4.2.android` |
| 音频采样 | 16000 Hz / mono / PCM16 | 见 03 |
| 分片大小 | 10 MiB = `10485760` | 见 05 |
| 上传时钟偏移 | `+240` 秒 | 仅 upload 的 `curtime` |
| Room 版本 | `2` | `audio_history.db` |
| ASR 流静默结束 | 5 秒 | 见 04 |
| ASR 无结果判错 | 100 秒 | 见 04 |

## 4. 文档导航

| 文档 | 内容 |
|---|---|
| [01-app-shell-and-ui.md](01-app-shell-and-ui.md) | 应用启动、单 Activity 视图栈、自定义 View/状态订阅、导航图、主题与线程模型 |
| [02-ui-flows.md](02-ui-flows.md) | 首页、录音页、播放页、导入弹窗、搜索、更多、摘要 UI 的完整交互与状态 |
| [03-recording-and-audio.md](03-recording-and-audio.md) | 权限、前台服务、AudioRecord 参数、WAV 格式、采集循环、暂停/继续/完成、麦克风调度、PiP |
| [04-realtime-asr.md](04-realtime-asr.md) | ASR WebSocket 地址/签名、帧协议、消息 JSON、句子映射、看门狗、错误状态；翻译 WS 附录 |
| [05-file-transcription.md](05-file-transcription.md) | 导入准备、任务状态机、5 个 HTTP 接口的完整字段/形状、重试、状态码、启动恢复 |
| [06-summarize.md](06-summarize.md) | 摘要请求/轮询/解析/渲染、关键词接口、ASR 结果上报 |
| [07-data-model.md](07-data-model.md) | Room 表结构、`audio_status` 状态机、MMKV 键、文件布局、导出、恢复 |
| [08-endpoint-and-value-reference.md](08-endpoint-and-value-reference.md) | 端点总表、统一响应包、请求头注入、签名、时间同步、全部 JSON 值形态 |
| [09-timestamps-and-segmentation.md](09-timestamps-and-segmentation.md) | 录音时间轴、连接分段、句子分片、手动标记、导入时间戳、场景切换的真实语义 |
| [10-native-signing.md](10-native-signing.md) | `libnative_signer.so` 的 JNI 入口、TLV 密钥、XOR 解码、SHA-256 拼接、时间单位与 Unicorn 验证向量 |
| [11-live-endpoint-validation.md](11-live-endpoint-validation.md) | 2026-11-30 实测全部端点：状态码、响应形状、进度/结果/摘要/关键词/翻译的偏差 |
| [12-history-and-streaming.md](12-history-and-streaming.md) | 历史目录/meta、实时 WAV checkpoint、transcript 流式落盘、导入原音频保留、回放倍速/字幕高亮/句子跳转、摘要回写 |

## 5. 值类型约定

| 值 | 单位/形态 | 出现位置 |
|---|---|---|
| `bg` / `ed` | 毫秒，相对本次录音起点 | ASR 句子、SRT、句子跳转 |
| `audio_duration` / `c.j` | 毫秒 | Room、ASR 上报、播放 |
| `curtime` | 秒级 Unix 时间（上传 +240） | 有道签名接口 |
| `timestamp` | 毫秒 | `/api/time/now`、翻译 AUTH |
| `sliceNum` / `sliceId` | 整数，`sliceId` 从 1 开始 | 上传 |
| `processStatus` | 字符串枚举 `GENERATING/SUCCESS/FAILURE/TIMEOUT` | 摘要 |
| `audio_status` | 整数状态码 | 列表/详情可进入性 |

## 6. 复刻最小清单

1. 用 16 kHz/mono/PCM16 采集，首帧前写 44 字节 WAV 头；完成时回写真实长度（03）。
2. 按 04 的 URL 参数与签名连 ASR；发 WAV 头、PCM 帧，结束发 `{"end": "true"}`。
3. 只把 `type == 0` 的句子写入最终列表；`bg/ed` 加上本次连接起点偏移。
4. 句子、时长、requestId 列表、场景、翻译语言写入 Room（07）。
5. 摘要提交前把句子转成 `{"result":[{sentence, translate, word_timestamps, word_timestamps_eds}]}`，再轮询状态（06）。
6. 文件导入按 05 的 5 步流水线与字段实现，失败/超时映射到 `audio_status`。
