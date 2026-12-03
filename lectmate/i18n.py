"""English-source translations for the desktop UI.

The application is authored in English and translated at construction time.
``tr`` looks up the exact English source string in the active language
catalogue and falls back to the source text.  The module is deliberately
Qt-free so it can be imported (and the language selected) before a
``QApplication`` exists.
"""

from __future__ import annotations

__all__ = [
    "LANGUAGE_CHOICES",
    "DEFAULT_LANGUAGE",
    "get_language",
    "set_language",
    "tr",
    "tr_for",
]

DEFAULT_LANGUAGE = "en"

LANGUAGE_CHOICES: dict[str, str] = {
    "en": "English",
    "zh_CN": "简体中文",
}

_LANGUAGES = frozenset(LANGUAGE_CHOICES)

_language = DEFAULT_LANGUAGE

# Simplified Chinese catalogue keyed by the English source string.
_ZH_CN: dict[str, str] = {
    # -- shell / navigation ------------------------------------------------
    "LectMate Desktop": "LectMate 桌面版",
    "Desktop transcription": "桌面转写",
    "Live": "实时",
    "Files": "文件",
    "Summary": "摘要",
    "Settings": "设置",
    "Log": "日志",
    "Ready": "就绪",
    "Local sessions are saved under\nDocuments/LectMateDesktop/sessions.": (
        "本地会话保存在\nDocuments/LectMateDesktop/sessions。"
    ),
    "Server {host}": "服务器 {host}",
    "Server —": "服务器 —",
    "Audio —": "音频 —",
    "Audio live": "音频录制中",
    "ASR —": "ASR —",
    "Clock offset {sign}{offset} ms": "时钟偏移 {sign}{offset} 毫秒",
    "Requests: —": "请求：—",
    "Requests: {ids}": "请求：{ids}",
    "Settings applied": "设置已应用",
    # -- status bar / ASR states ------------------------------------------
    "ASR connected": "ASR 已连接",
    "ASR recording": "ASR 录制中",
    "ASR connecting": "ASR 连接中",
    "ASR paused": "ASR 已暂停",
    "ASR stopped": "ASR 已停止",
    "ASR idle": "ASR 空闲",
    "ASR no network": "ASR 无网络",
    "ASR clock error": "ASR 时钟错误",
    "ASR error": "ASR 错误",
    "ASR connection error": "ASR 连接错误",
    "ASR {state}": "ASR {state}",
    # -- language / scene labels ------------------------------------------
    "Chinese (Simplified)": "简体中文",
    "English": "英语",
    "Japanese": "日语",
    "Korean": "韩语",
    "Spanish": "西班牙语",
    "French": "法语",
    "German": "德语",
    "Portuguese": "葡萄牙语",
    "Russian": "俄语",
    "Arabic": "阿拉伯语",
    "Unknown": "未知",
    "Voice Memo": "语音备忘",
    "Great Hall": "大礼堂",
    "Group Discussion": "小组讨论",
    "Conference Call": "电话会议",
    "Face-to-Face Interview": "面对面访谈",
    "Podcast": "播客",
    # -- live page ---------------------------------------------------------
    "Live transcription": "实时转写",
    "Record from a microphone or system audio and watch sentences arrive in real time.": (
        "使用麦克风或系统音频录音，实时查看转写句子。"
    ),
    "Idle": "空闲",
    "Recording": "录制中",
    "Paused": "已暂停",
    "Stopping…": "正在停止…",
    "Saved": "已保存",
    "Error": "错误",
    "Connected": "已连接",
    "Connecting": "连接中",
    "No network": "无网络",
    "Clock out of sync": "时钟不同步",
    "Connection failed": "连接失败",
    "Language": "语言",
    "Scene": "场景",
    "Audio source": "音频来源",
    "Microphone device": "麦克风设备",
    "System audio device": "系统音频设备",
    "Microphone": "麦克风",
    "System audio": "系统音频",
    "Microphone + system audio": "麦克风 + 系统音频",
    "Default microphone": "默认麦克风",
    "Default speakers": "默认扬声器",
    "Saved device (unavailable)": "已保存的设备（不可用）",
    "Translation": "翻译",
    "Translate": "翻译",
    "Input level": "输入电平",
    "No active session": "无活动会话",
    "Transcript": "转写",
    "Time": "时间",
    "Record": "录制",
    "Pause": "暂停",
    "Resume": "继续",
    "Stop": "停止",
    "Clear": "清空",
    "Export": "导出",
    "Summarize session": "总结本次会话",
    "Audio source unavailable: {error}": "音频源不可用：{error}",
    "Could not start recording: {error}": "无法开始录制：{error}",
    "Recording started — saving to {path}": "录制已开始 — 正在保存到 {path}",
    "Pause failed: {error}": "暂停失败：{error}",
    "Recording paused": "录制已暂停",
    "Resume failed: {error}": "继续失败：{error}",
    "Recording resumed": "录制已继续",
    "Transcript saved, but the original audio could not be copied: {error}": (
        "转写已保存，但原始音频复制失败：{error}"
    ),
    "Could not save this session to history: {error}": "无法将此会话保存到历史：{error}",
    "Could not pause the audio source: {error}": "无法暂停音频源：{error}",
    "Could not resume the audio source: {error}": "无法继续音频源：{error}",
    "Could not save audio settings: {error}": "无法保存音频设置：{error}",
    "Audio capture stopped: {error}": "音频采集已停止：{error}",
    "Saved {name}": "已保存 {name}",
    "Session saved to {path}": "会话已保存到 {path}",
    "Session stopped": "会话已停止",
    "Transcript cleared": "转写已清空",
    "Could not save transcript: {error}": "无法保存转写：{error}",
    "ASR state: {state}": "ASR 状态：{state}",
    "The server clock rejected this connection. Use Settings → Resync time and try again.": (
        "服务器时钟拒绝了此连接。请在“设置 → 重新同步时间”中重试。"
    ),
    "No network connection. The local WAV keeps recording, but transcription is offline.": (
        "无网络连接。本地 WAV 仍会继续录制，但在线转写已离线。"
    ),
    "ASR error: {message}": "ASR 错误：{message}",
    "Export transcript": "导出转写",
    "JSON (*.json);;Text (*.txt)": "JSON (*.json);;文本 (*.txt)",
    "Export failed: {error}": "导出失败：{error}",
    "Exported transcript to {path}": "转写已导出到 {path}",
    "Export complete": "导出完成",
    "Saved transcript to:\n{path}": "转写已保存到：\n{path}",
    # -- files page --------------------------------------------------------
    "Transcribe files": "转写文件",
    "Import audio, choose its language, and follow each stage to the result.": (
        "导入音频、选择语言，并跟踪每个处理阶段直至完成。"
    ),
    "Choose files": "选择文件",
    "Drop audio files here": "将音频文件拖放到此处",
    "WAV, MP3, M4A, AAC, FLAC, OGG — duration limits: zh 4 h, en 3 h, ja/ko/es 1 h.": (
        "WAV、MP3、M4A、AAC、FLAC、OGG — 时长限制：中文 4 小时，英文 3 小时，"
        "日/韩/西 1 小时。"
    ),
    "Queue": "队列",
    "No files yet. Choose or drop audio to start a transcription.": (
        "尚无文件。选择或拖放音频以开始转写。"
    ),
    "Not a file: {path}": "不是文件：{path}",
    "{name} is {hours:.1f} h long; the limit for {language} is {limit} h.": (
        "{name} 时长为 {hours:.1f} 小时；{language} 的限制为 {limit} 小时。"
    ),
    "Cannot add file": "无法添加文件",
    "File is {hours:.1f} h long; the limit for {language} is {limit} h.": (
        "文件时长为 {hours:.1f} 小时；{language} 的限制为 {limit} 小时。"
    ),
    "Transcribing {name}": "正在转写 {name}",
    "Finished {name}: {count} sentences": "已完成 {name}：{count} 句",
    "Failed {name}: {message}": "失败 {name}：{message}",
    "Skipped {name}: duration limit": "已跳过 {name}：超出时长限制",
    "{done} done · {running} running · {waiting} waiting": (
        "已完成 {done} · 进行中 {running} · 等待中 {waiting}"
    ),
    "Choose audio files": "选择音频文件",
    "Audio (*.wav *.mp3 *.m4a *.aac *.flac *.ogg *.opus *.wma);;All files (*.*)": (
        "音频 (*.wav *.mp3 *.m4a *.aac *.flac *.ogg *.opus *.wma);;所有文件 (*.*)"
    ),
    "Preparing…": "准备中…",
    "Uploading…": "上传中…",
    "Merging…": "合并中…",
    "Transcribing…": "转写中…",
    "Fetching result…": "获取结果…",
    "Queued": "排队中",
    "Running": "进行中",
    "Done": "已完成",
    "Failed": "失败",
    "Processing": "处理中",
    "Cancelled": "已取消",
    "Remove": "移除",
    "Waiting in queue": "等待队列",
    "Retry": "重试",
    "Show sentences": "显示句子",
    "Hide sentences": "隐藏句子",
    "Summarize": "总结",
    "History: {title}": "历史：{title}",
    "History item loaded into summary source ({count} sentences)": (
        "历史记录已载入总结来源（{count} 句）"
    ),
    "Could not save the summary to history: {error}": "无法将总结保存到历史：{error}",
    "Summary saved to history": "总结已保存到历史",
    "Starting…": "开始中…",
    "{count} sentences": "{count} 句",
    "Transcription failed": "转写失败",
    "Working…": "处理中…",
    # -- summary page ------------------------------------------------------
    "AI summary": "AI 摘要",
    "Generate a structured summary from a live session, a file, or pasted text.": (
        "从实时会话、文件或粘贴文本生成结构化摘要。"
    ),
    "Source": "来源",
    "Input": "输入",
    "Target language": "目标语言",
    "Mode": "模式",
    "Sentence": "句子",
    "Generate summary": "生成摘要",
    "Cancel": "取消",
    "Paste transcript text, one sentence per line.": "粘贴转写文本，每行一句。",
    "Result": "结果",
    "Copy Markdown": "复制 Markdown",
    "Copy JSON": "复制 JSON",
    "Keywords": "关键词",
    "Extract keywords": "提取关键词",
    "Extracting…": "提取中…",
    "Click to copy": "点击复制",
    "Live session loaded into summary source ({count} sentences)": (
        "已将实时会话载入摘要来源（{count} 句）"
    ),
    "Active live session": "当前实时会话",
    "File: {label} ({count})": "文件：{label}（{count}）",
    "Pasted text": "粘贴文本",
    "There are no sentences in this source.": "此来源中没有句子。",
    "Submitting summary…": "正在提交摘要…",
    "Cancelling…": "正在取消…",
    "Generating summary…": "正在生成摘要…",
    "Summary generation failed ({status}).": "摘要生成失败（{status}）。",
    "Summary finished without content.": "摘要已完成，但没有内容。",
    "Summary status: {status}": "摘要状态：{status}",
    "Summary ready ({status})": "摘要已就绪（{status}）",
    "AI summary generated": "AI 摘要已生成",
    "Summary failed: {message}": "摘要失败：{message}",
    "Summary failed": "摘要生成失败",
    "SUCCESS": "成功",
    "FAILURE": "失败",
    "TIMEOUT": "超时",
    "GENERATING": "生成中",
    "Key Points": "要点",
    "Conclusion": "结论",
    "The summary is empty.": "摘要为空。",
    "## Key Points": "## 要点",
    "## Conclusion": "## 结论",
    "Summary copied as Markdown": "摘要已复制为 Markdown",
    "Summary copied as JSON": "摘要已复制为 JSON",
    "Keyword extraction needs a language; use a live session or file source instead of pasted text.": (
        "关键词提取需要语言信息；请使用实时会话或文件来源，而不是粘贴文本。"
    ),
    "Keywords are only supported for English, Spanish, Portuguese and German "
    "(source language: {language}).": (
        "关键词提取仅支持英语、西班牙语、葡萄牙语和德语（来源语言：{language}）。"
    ),
    "No keywords were returned for this transcript.": "此转写未返回关键词。",
    "Extracted {count} keywords": "已提取 {count} 个关键词",
    "Keyword extraction failed: {message}": "关键词提取失败：{message}",
    "Copied keyword: {word}": "已复制关键词：{word}",
    # -- settings page -----------------------------------------------------
    "Endpoints, transcription defaults, signing identity and runtime options.": (
        "接口地址、转写默认值、签名身份和运行时选项。"
    ),
    "Save settings": "保存设置",
    "Service endpoints": "服务接口",
    "Main API": "主 API",
    "Audio API": "音频 API",
    "ASR WebSocket": "ASR WebSocket",
    "Translation WebSocket": "翻译 WebSocket",
    "Time service": "时间服务",
    "Defaults": "默认值",
    "Audio language": "音频语言",
    "Translation target": "翻译目标语言",
    "Recording scene": "录制场景",
    "Start live sessions with translation enabled": "启动实时会话时启用翻译",
    "Interface language": "界面语言",
    "Signing identity": "签名身份",
    "Generate": "生成",
    "Runtime": "运行时",
    "Request timeout": "请求超时",
    "Summary poll interval": "摘要轮询间隔",
    "Report ASR telemetry to /interasr/api/log": "上报 ASR 遥测到 /interasr/api/log",
    "Clock offset": "时钟偏移",
    "Resync time": "重新同步时间",
    "Resyncing…": "正在同步…",
    "Storage": "存储",
    "Open config folder": "打开配置文件夹",
    "Open sessions folder": "打开会话文件夹",
    "Opened {path}": "已打开 {path}",
    "All endpoint URLs are required.": "所有接口 URL 均为必填项。",
    "Main API must be an http(s) URL.": "主 API 必须是 http(s) URL。",
    "Audio API must be an http(s) URL.": "音频 API 必须是 http(s) URL。",
    "Time service must be an http(s) URL.": "时间服务必须是 http(s) URL。",
    "ASR endpoint must be a ws(s) URL.": "ASR 接口必须是 ws(s) URL。",
    "Translation endpoint must be a ws(s) URL.": "翻译接口必须是 ws(s) URL。",
    "keyfrom and model cannot be empty.": "keyfrom 和 model 不能为空。",
    "imei cannot be empty; use Generate to create one.": "imei 不能为空；请使用“生成”创建。",
    "Could not save configuration: {error}": "无法保存配置：{error}",
    "Saved to {path}": "已保存到 {path}",
    "Settings saved to {path}": "设置已保存到 {path}",
    "Clock offset updated but could not be saved: {error}": (
        "时钟偏移已更新，但无法保存：{error}"
    ),
    "Clock offset updated: {offset} ms": "时钟偏移已更新：{offset} 毫秒",
    "Time resynced; offset {offset} ms": "时间已重新同步；偏移 {offset} 毫秒",
    "Time resync failed: {message}": "时间重新同步失败：{message}",
    "Language changed": "语言已更改",
    "The interface language will change after restarting LectMate Desktop.": (
        "界面语言将在重启 LectMate 桌面版后生效。"
    ),
    "{sign}{offset} ms": "{sign}{offset} 毫秒",
    " s": " 秒",
    "unknown": "未知",
    # -- log page ----------------------------------------------------------
    "Request and WebSocket activity; signatures and salts are redacted.": (
        "请求与 WebSocket 活动；签名和盐值已脱敏。"
    ),
    "Level": "级别",
    "ALL": "全部",
    "DEBUG": "调试",
    "INFO": "信息",
    "WARN": "警告",
    "ERROR": "错误",
    "Copy": "复制",
    "0 entries": "0 条",
    "{shown} shown · {total} total": "显示 {shown} 条 · 共 {total} 条",
    # -- history page ------------------------------------------------------
    "History": "历史",
    "Browse past recordings and imported files.": "浏览过往录制与导入的文件。",
    "Import": "导入",
    "Refresh": "刷新",
    "Search title or transcript": "搜索标题或转写内容",
    "No recordings yet. Record or import audio to get started.": (
        "暂无录制记录。开始录制或导入音频即可查看。"
    ),
    "No recordings match your search.": "没有匹配搜索条件的录制记录。",
    "Play": "播放",
    "Rename": "重命名",
    "Open folder": "打开文件夹",
    "Delete": "删除",
    "Rename recording": "重命名录制",
    "Title": "标题",
    "Delete recording": "删除录制",
    "Delete “{title}”? This removes the audio and transcript.": (
        "删除“{title}”？音频和转写内容将一并移除。"
    ),
    "Live recording": "实时录制",
    "Imported file": "导入文件",
    # -- playback dialog ---------------------------------------------------
    "Playback": "播放",
    "The audio file for this recording is missing.": "此录制的音频文件已丢失。",
    "Back 5 seconds": "后退 5 秒",
    "Forward 5 seconds": "前进 5 秒",
    "Playback speed": "播放速度",
    "Custom speed": "自定义倍速",
    "Close": "关闭",
}

_CATALOGUES: dict[str, dict[str, str]] = {"zh_CN": _ZH_CN}


def get_language() -> str:
    """Return the active UI language code."""
    return _language


def set_language(language: str) -> None:
    """Select the UI language; invalid codes raise :class:`ValueError`."""
    if language not in _LANGUAGES:
        raise ValueError(f"unsupported language: {language!r}")
    global _language
    _language = language


def tr_for(language: str, text: str, **kwargs) -> str:
    """Translate ``text`` into ``language`` without changing the active one."""
    template = _CATALOGUES.get(language, {}).get(text, text)
    return _format(template, kwargs)


def tr(text: str, **kwargs) -> str:
    """Translate an English source string into the active language."""
    template = _CATALOGUES.get(_language, {}).get(text, text)
    return _format(template, kwargs)


def _format(template: str, kwargs: dict) -> str:
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return template
