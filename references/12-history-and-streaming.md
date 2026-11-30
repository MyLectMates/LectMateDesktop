# 12 历史记录、流式落盘与回放

桌面客户端在 Android 原版“历史列表 + 播放页”的基础上，把录音、导入、转写、回放和摘要串成一条本地持久化链路。

## 1. 目录结构

根目录：`Documents/LectMateDesktop/sessions/`（也可在设置页直接打开）。

```text
sessions/<id>/
  meta.json          # 标题、来源、语言、场景、时长、状态、音频文件名、摘要
  transcript.json    # 句子列表（与实时录音同形）
  audio.wav          # 实时录音
  audio.<ext>        # 导入文件的原始副本
```

`meta.json` 关键字段：

```text
version, id, title, created_at, source(live|file), language, scene,
duration_ms, audio_file, request_ids, summary, status
```

`status`：`recording / processing / complete / failed`。旧版本只有
`transcript.json + audio.wav` 的目录仍会被识别为 `source=live`，首次重命名/更新时补写
`meta.json`。

## 2. 实时录音：音频与文本同时落盘

原版只在停止时统一保存，长录音崩溃会丢文本。桌面客户端改为：

### 音频

- `WavWriter` 创建文件时先写 44 字节占位头，PCM 持续追加。
- 后台线程每 **2 秒** 调用 `checkpoint()`，把当前 `RIFF/data` 长度写回头部；即使进程被杀，
  WAV 也是可播放的（最多丢失最后一次 checkpoint 后的几秒，PCM 本身已 flush）。
- 停止/暂停时立即 checkpoint；完成时 `close()` 写最终长度。

### 文本

- `LiveJournal` 在录音目录创建时立即写出 `transcript.json`（`status=recording`、空句子）。
- 每个 partial/final 句子到达时只更新引用并置脏，后台线程最多每秒原子替换一次
  `transcript.json`（临时文件 + `os.replace`）。
- `HistoryStore.begin_live` 同时写出 `meta.json(status=recording)`，所以录音中就能在历史页看到。
- 停止时 `finalize_live` 把最新句子/时长/requestId 写入，状态改为 `complete`；若启动失败则
  `failed`。

因此崩溃/断电后，历史页仍能列出该录音，播放已 checkpoint 的音频，并保留最近约 1 秒内的文本。

## 3. 导入文件：先保留原始音频

- 转写 worker（QThread）在调用 `prepare` 之前先 `begin_file_import`：
  - 新建历史目录；
  - `shutil.copy2` 原始文件到 `audio.<原扩展名>`；
  - 写空 transcript 与 `meta(status=processing)`；默认标题为文件名 stem。
- 转写成功：`finalize_file_import(..., status=complete)` 写入句子/时长/requestId。
- 转写失败：`finalize_file_import(..., status=failed)`，原始音频仍保留。
- 复制和网络都在 worker 线程，GUI 不冻结；源文件从不移动/删除。

## 4. 历史页

- 默认首页；列表按 `created_at` 倒序，支持标题/转写内容搜索。
- 卡片显示标题、日期、时长、句子数、来源（实时录音/导入文件）、场景、状态徽章、
  摘要或前 3 句摘录。
- 操作：
  - **播放**：打开回放对话框；
  - **总结**：把该条记录送入 Summary 页；
  - **重命名**：写 `meta.json` 的 `title`；
  - **打开文件夹**：打开该条目录；
  - **删除**：确认后删除整个目录（音频 + 文本 + 摘要）。
- 录音/转写完成后自动刷新；进入历史页时刷新。

## 5. 回放

`PlaybackDialog` 使用 QtMultimedia `QMediaPlayer + QAudioOutput`：

- 字幕表：时间 / 原文 / 译文；点击任意行 `seekTo(bg)`。
- `positionChanged` 只做高亮和滚动，不重建表格；当前句由 `[bg, ed)` 区间决定，
  句间空档保留上一句高亮。
- 控制：播放/暂停、进度条（拖动暂停，松开按原状态恢复）、当前/总时长、±5 秒。
- 倍速：按钮打开 flyout，提供 `0.5/0.75/0.8/1.0/1.25/1.5/1.75/2.0×` 预设和
  0.5–2.0× 自定义滑杆；播放中立即 `setPlaybackRate`，暂停时记住并在恢复播放时应用。
- 音频缺失时禁用控制并显示提示；关闭时断开信号、停止播放器、清理 source。

## 6. 摘要回写历史

- 历史卡片的“总结”把该条句子/语言载入 Summary 页，并记住 `history_item_id`。
- 摘要成功后把结构化结果拼成可读文本（标题、编号要点、子要点、结论），写入
  `HistoryStore.update_summary` 的 `meta.summary`。
- 历史页刷新后卡片摘要行显示该结果；回放对话框头部也会显示已保存摘要。

## 7. 默认语言

`AppConfig.ui_language` 默认 `zh_CN`（简体中文）；旧配置文件中的 `en`/`zh_CN` 保持不变。
设置页切换语言后提示重启生效。
