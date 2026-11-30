# 02 界面逻辑与页面流程

本文件描述核心链路相关页面：首页、录音页、播放/详情页、文件导入、搜索、更多、摘要。

## 1. 全局交互约定

- 页面均以代码构建，尺寸为 dp 硬编码；设计基准约 375dp。
- 所有图标按钮带 `contentDescription`。
- 底部弹层统一 `BottomSheetDialog`，圆角 18–24dp。
- 支持暗色主题，但部分颜色为浅色硬编码，暗色下对比度可能不足。
- 横屏时引导页/录音页/播放页重算边距。

状态刷新：页面通过 `LifecycleViewGroup` 订阅 `zb3`；不可见时停止回调，重新可见时读取当前值。因此返回首页列表会自动刷新。

## 2. 启动与引导

`GuideActivity` 是唯一 LAUNCHER：

- `MMKV["new_user_guide"] == true` → 直接启动 `MainActivity`。
- 否则展示 7 页引导：欢迎视频、录音介绍、文件介绍、评分、隐私、学科选择、学科效果。
- 完成时写 `new_user_guide=true`，启动 `MainActivity(IS_FIRST_START_KEY=true)`。

引导与转写参数无关；学科选择只改变高亮，不持久化、不上报。

## 3. 首页

### 3.1 结构

`LectHomeLayout`：

1. 顶部标题 `LectMate`，右侧 4 个 43×43 图标：
   - More → `MoreLayout`
   - Search → `SearchLayout`（data = `"clear"`，进入后清空输入）
   - File → 文件导入
   - Record → 开始录音
2. 中部 `RecyclerView` 历史列表（`e64` 适配器）。
3. 底部 `RecordingBanner`：录音中/暂停时显示，点击回到录音页。

列表为空显示 “No recording yet”。

### 3.2 列表项

`RecordItemView`：

| 元素 | 内容 |
|---|---|
| 标题 | `c.e`，超长省略 |
| 摘要行 | `c.q`（关键词）优先，否则 `c.o` 前 3 句拼接 |
| 时长 | `mm:ss`（`c.j` 毫秒） |
| 日期 | 本地化格式 |
| 类型标签 | `#Record & Transcribe` / `#Transcribe Files`（`source` 0/1） |
| 场景标签 | `#Great Hall` 等（`c.r` 非空） |
| 上传进度 | `UploadingProgressBar`，`audio_status=200` 时显示 |

点击规则：

- `audio_status` 为 `200`（处理中）或 `400`（刚完成待刷新）时不可进入。
- 其他状态：把实体写入全局 `dy1.b`，压入 `AudioPlayLayout`。

右上角更多：

- 仅 `audio_status == 0` 或示例数据（`id == 1`）显示菜单。
- 菜单项：`Export`、`Copy`、`Rename`、`Delete`。
- `Copy` 复制纯文本到剪贴板。
- `Rename` 打开 `RenameDialogLayout`，确认后更新 `c.e` 并落库。
- `Delete` 弹窗确认，删除数据库行和音频文件。

### 3.3 列表排序

DAO：`select * from audio_history order by id desc`。录音开始时立即插入一条记录，所以录音中也会出现在列表顶部。

## 4. 录音页

### 4.1 进入条件

`MainActivity.l()`：

1. 无网络：Toast 提示（但不阻断）。
2. 检查 `RECORD_AUDIO`：
   - 未授权：先压入录音页（仅首次），再请求权限。
   - 拒绝：Toast + 跳系统设置。
3. 已授权且前台进程：启动并绑定 `AudioService`，压入 `record_layout`。

录音页进入时（且当前没有未完成实体）立即创建实体与 WAV 文件（见 03），随后开始采集和 ASR；若已有当前实体（从播放页/后台返回），只恢复展示，不重复创建。

### 4.2 页面结构

```text
┌──────────────────────────────────────────┐
│ 返回   Transcription Language        ⋯  │
│        中文（简体）                       │
│                                          │
│         [ 实时句子列表 ]                  │
│         00:03  句子原文                   │
│                译文（可选）               │
│         ▁▂▃▅▆▇█ 分贝波形                 │
│  00:42        Paused                     │
│  [悬浮] [标记 +3] [翻译] [暂停] [完成]    │
└──────────────────────────────────────────┘
```

顶部：

- 返回：弹栈，录音继续（由 `lo` 全局状态维持）。
- 中间：`Transcription Language` + 当前音频语言；点击提示“录音结束后可在 More 页修改转写语言”。
- 右上 `RecordMenu`：
  - `Recording Scene` → 场景底部弹层。
  - `Accessibility` → `RecordingFullLayout` 全屏字幕 + 字号滑块。

中间：`RecyclerView` 显示 `RecordingSentenceView`：

- 左侧时间戳 `mm:ss`（`bg/1000`）。
- 原文。
- 译文（若开启翻译）。
- 新句子到达时自动滚动到底部。

底部 `RecordFunctionBar`（高 118dp）：

| 控件 | 行为 |
|---|---|
| 计时 | `lo.d` 的秒数，`mm:ss` |
| 分贝波形 | `DecibelAmplitudeView`，采集时动画 |
| 暂停/继续 | 切换 `lo.c`；停止/恢复采集；ASR 断开/重连 |
| 标记 | 立即把当前毫秒写入 `c.k` 并落库，显示 `+N`（>99 显示 `+99`） |
| 翻译 | 开关翻译 WebSocket；仅语言在支持列表时显示 |
| 悬浮字幕 | 进入 PiP（16:9） |
| 完成 | 打开重命名对话框，确认后停止并保存 |
| `Paused` | 暂停时显示 |

### 4.3 状态机

```mermaid
stateDiagram-v2
  [*] --> Preparing: 进入页面
  Preparing --> Recording: 已建实体 + 连上 ASR + 开始采集
  Recording --> Paused: 暂停 (lo.c=false)
  Paused --> Recording: 继续 (lo.c=true，重建 ASR)
  Recording --> Finishing: 完成
  Paused --> Finishing: 完成
  Finishing --> Saved: 停采集/关流/回写 WAV/落库
  Saved --> [*]
```

完成时的界面行为：

- 完成按钮先弹重命名框；空名不提交。
- 确认后：停止采集、释放 `AudioRecord`、关闭 WAV 流、回写头、保存 `c.j`、更新数据库。
- 若已有句子，异步执行关键词/ASR 上报（见 06），然后返回首页。
- 录音页不进入文件上传流水线。

### 4.4 场景切换

`SceneBottomSheetLayout`：

- 标题 `Recording environment selection`；副标题 `Recording Scene`。
- 6 个选项，每项显示名称和说明：

| 枚举 | 显示名 | 说明（摘要） |
|---|---|---|
| `VOICE_MEMO` | Voice Memo | 快速语音备忘 |
| `GREAT_HALL` | Great Hall | 远场演讲/礼堂 |
| `GROUP_DISCUSSION` | Group Discussion | 突出主说话人、抑制背景 |
| `CONFERENCE_CALL` | Conference Call Recording | 远程会议、抑制回声 |
| `FACE_TO_FACE` | Face-to-Face Interview | 开放环境采访 |
| `PODCAST` | Podcast | 多人播客 |

- 选中项写入 `MainViewModel.G`（索引），点击底部确认后：
  - 若 `dy1.b` 当前实体存在，写入 `c.r = 枚举名`。
  - 关闭弹层。
- 当前实现中**场景只作为本地元数据**：不进入 ASR URL、不进入 `prepare`、不进入摘要请求；仅用于首页/播放页标签展示。
- 确认时**不会立即写 Room**：下一次识别结果落库或完成录音时才持久化。
- 场景不保存为下次录音的默认值；完成录音时 `G` 重置为 0，新录音默认 `VOICE_MEMO`。
- 录音中、暂停中都可切换，不重启采集、不重连 ASR、不影响当前句子。
- 默认场景 `VOICE_MEMO`。

时间戳与分段的完整规则见 [09-timestamps-and-segmentation.md](09-timestamps-and-segmentation.md)。

### 4.5 语言与翻译

- 音频语言：`MMKV["audio_language"]`；首次按系统语言推断，无法匹配时中文→`zh-CHS`，否则 `en`。
- 录音页只展示语言，不提供切换；更多页 `AudioLanguageLayout` 修改。
- 翻译开关仅在以下语言显示（归一化后）：

```text
en, es, ar, ru, ja, ko, zh-CHS, de, fr, pt, th,
nl, it, tr, pl, ca, sv, id, fi, zh-TWN, fa
```

- 首次开启翻译会先弹目标语言选择 `TranslateLanguageLayout`，写入 `c.v` 与 `MMKV["translate_language"]`，默认 `en`。
- 关闭翻译时发送 close 帧；再次开启重建翻译 WebSocket。
- 翻译结果按 `sequenceId` 回填到 `c.p[sequenceId].translate`。

### 4.6 悬浮字幕 / PiP

- 检查 `android.software.picture_in_picture` 特性。
- 检查 AppOps `android:picture_in_picture == 0`；不满足提示 `no_floating_permission`。
- 进入 `enterPictureInPictureMode(16:9)`。
- PiP 中 `MainActivity` 根 View 换成 `RecordFloatLayout`，只保留实时句子列表。
- 退出 PiP 恢复原页面；采集与 ASR 不断。

## 5. 播放 / 详情页

### 5.1 结构

`AudioPlayLayout`：

1. 顶部返回、更多菜单（导出/复制/重命名/删除）。
2. `AudioPlayHeaderLayout`：
   - 标题（点击重命名），右侧编辑图标。
   - 日期 `E, M/d HH:mm`。
   - 摘要卡 `SummaryLayout`（无摘要时隐藏）。
3. 句子列表：
   - 时间戳、原文、译文。
   - 当前播放句高亮。
4. 底部 `AudioPlayBar`：
   - `MilestoneSeekBar`，带标记点。
   - 当前/总时长。
   - 后退 5 分钟、播放/暂停、前进 5 分钟。
   - 倍速按钮，循环 `1.0X → 1.5X → 2.0X → 0.5X → 0.8X`。

### 5.2 交互

- 点击句子：`MediaPlayer.seekTo(bg)`，列表滚动到当前句。
- 点击播放：若当前正在录音，会把全局录音状态 `lo.c` 置 false，从而停止采集并结束 ASR；播放本身不请求音频焦点。
- 拖动进度条：暂停 → seek → 松开后恢复。
- 倍速在暂停时暂存，恢复播放时应用。
- 返回或页面销毁：释放 `MediaPlayer`、移除监听、停止进度回调。
- 标题点击打开 `RenameDialogLayout`，确认后更新 `c.e`。
- 打开时若 WAV 头缺失/错误（文件不以 `RIFF` 开头），会用 44 字节头修复（要求文件在 `externalFilesDir/audio`、长度 > 44）。

### 5.3 导出

`menu_audio.xml`：

| 项 | 行为 |
|---|---|
| Export | 底部弹层 `ExportLayout` |
| Copy | 复制纯文本 |
| Rename | 重命名 |
| Delete | 确认删除 |

`ExportLayout`：

| 项 | 输出 |
|---|---|
| Audio | FileProvider 分享原始 WAV/MP3 |
| Text | 打开 `ExportTxtLayout` |
| SRT | 生成 `.srt` 并分享 |

`ExportTxtLayout` 选项：

- Hide Timestamps：只输出句子 + 译文。
- Merge Segments：所有句子用空格拼接。
- Contains AI Summary：仅存在摘要时显示，追加 Key Points / Conclusion。

默认 TXT 格式：

```text
[mm:ss]
原文
译文
```

SRT 格式由 `ar4.bg/ed` 生成，序号从 1 开始。

## 6. 文件导入

### 6.1 入口

- 首页 File 图标。
- 更多 → `Transcribe from Files`。
- 外部 App `ACTION_SEND` 音频 → `MainActivity.n(intent)`。
- 不支持长按/拖拽。

### 6.2 选择文件

```java
Intent(ACTION_OPEN_DOCUMENT)
  .addCategory(CATEGORY_OPENABLE)
  .setType("audio/*")
  .putExtra(EXTRA_MIME_TYPES, {
      "audio/x-wav", "audio/mpeg", "audio/aac-adts",
      "audio/x-aac", "audio/aac", "audio/mp4", "audio/quicktime"
  })
```

### 6.3 语言/时长弹窗

`LangSelectLayout` 固定 5 项：

| 显示 | code | 时长上限 |
|---|---|---|
| Chinese Simplified | `zh-CHS` | 4 小时 |
| English | `en` | 3 小时 |
| Japanese | `ja` | 1 小时 |
| Korean | `ko` | 1 小时 |
| Spanish | `es` | 1 小时 |

- 默认索引 `MMKV["trans_language_index"]`。
- 确认时：
  1. 写回索引。
  2. 用 `MediaMetadataRetriever.METADATA_KEY_DURATION` 读时长（毫秒）。
  3. 超过 `小时 * 3600000` → 关闭弹窗，弹 `AudioDurationLimitedLayout`，显示上限分钟数。
  4. 未超限且联网 → 打开进度条，复制文件并启动流水线。
  5. 无网 → Toast `internet_offline`。

### 6.4 复制与落库

- 扩展名由 MIME 推断，缺省 `mp3`。
- 目标：`<externalFilesDir>/audio/<System.currentTimeMillis()>.<ext>`。
- 10 MiB 分块复制。
- 实体：`source = 1`、`audio_status = 500`、`language = 所选 code`、`audio_duration = 读到的时长`。
- 随后进入 `prepare → upload → merge → get_progress → get_result`（见 05）。

## 7. 搜索

`SearchLayout`：

- 顶部搜索框自动聚焦并弹键盘；进入时清空。
- 数据源是 Room 全量记录 Flow，排除当前正在录音的记录（按 `id`）。
- 匹配规则：大小写不敏感的子串匹配
  - 任一句子 `c.o[i]` 包含关键字 → 结果行展示所有命中的句子；
  - 否则标题 `c.e` 包含关键字 → 展示首句。
- 结果行：标题、命中句子、日期；关键字高亮。
- 点击结果：设置当前实体并进入播放页，从 0 开始播放。

## 8. 更多 / 设置

`MoreLayout` 为 8 项菜单：

| 菜单 | 行为 |
|---|---|
| Transcription Language | `AudioLanguageLayout`：音频语言列表，含最近使用和字母索引 |
| Transcribe from Files | 文件导入 |
| Display Language | `DisplayLanguageActivity`：11 种界面语言 |
| Email Support | `mailto:` 预填版本/机型 |
| Rate It | Play Store 详情页 |
| Share with Friends | `ACTION_SEND` 分享 Play Store 链接 |
| Terms & Privacy | `PrivacyLayout` |
| About Us | `AboutLayout` |

界面语言（11）：`en/de/es/fr/in/ja/ko/pt/th/zh-CN/zh-TW`。切换后通过 `finish_after_language_change` 重建界面。

## 9. 摘要 UI

- 摘要卡位于播放页头部，数据来自 `c.s`（`b85` JSON）。
- 渲染：
  - `Key Points`：一级编号 `1.`、`2.`；二级 `a.`、`b.`（超过 26 个循环）。
  - `Conclusion`。
  - 底部按钮 `Regenerate AI Summary`。
- 无摘要时卡片隐藏，按钮同样在卡片内；点击重新提交摘要。
- 生成中显示 `SummaryProgressDialog`：
  - 进度条从 0 开始，每次轮询 `progress += (100 - progress) / 3`。
  - 轮询间隔 3–5 秒。
  - `SUCCESS` → 100%，刷新卡片。
  - `FAILURE/TIMEOUT` → 关闭进度框，Toast `summary_failed`。
- 已生成且服务端仍在处理时，播放页提示 “AI summary is being generated, please refresh and view again later”。
- 摘要标题 `m11.title` 会被解析，但当前 UI 不展示。

## 10. 关键 UX 决策

| 决策 | 原因/效果 |
|---|---|
| 录音页保持屏幕常亮 | 课堂/会议长时间录音 |
| 完成后才可改转写语言 | 降低开始录音的成本 |
| 导入只提供 5 种语言 | 与客户端时长上限匹配 |
| 处理中禁止进入详情 | 避免空数据/半成品 |
| PiP 只显示字幕 | 在其他 App 上方继续看实时转写 |
| 结果页优先展示摘要卡 | 长录音的信息密度优化 |
| 场景仅作标签 | 当前版本不下发到服务端，切换成本低 |
