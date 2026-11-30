# 07 数据模型、持久化与导出

## 1. Room 数据库

| 项 | 值 |
|---|---|
| 路径 | `/data/data/com.talentme.classtranslate/databases/audio_history.db` |
| 版本 | `2` |
| identity hash | `b6bf3bdc5a89f157228c00c686cdaebe` |
| 表 | `audio_history` |
| 打开方式 | Room，WAL 默认开启 |

建表 SQL：

```sql
CREATE TABLE IF NOT EXISTS `audio_history` (
  `id` INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
  `request_id` TEXT,
  `source` INTEGER,
  `language` TEXT,
  `title` TEXT,
  `audio_path` TEXT,
  `audio_type` TEXT,
  `audio_duration` INTEGER NOT NULL,
  `marks` TEXT,
  `create_time` INTEGER,
  `update_time` INTEGER,
  `audio_status` INTEGER NOT NULL,
  `sentence` TEXT,
  `json` TEXT,
  `keywords` TEXT,
  `scene` TEXT,
  `summary` TEXT,
  `trans_language` TEXT
);
```

列表查询：

```sql
select * from audio_history order by id desc;
```

## 2. 列与内存字段映射

实体类 `com.talent.record.audio.dao.c`：

| 内存字段 | 列 | 类型 | 说明 |
|---|---|---|---|
| `a` | `id` | Long | 自增主键 |
| `b` | `request_id` | List<String> ↔ JSON | 一次录音/上传的 requestId 列表 |
| `c` | `source` | Int? | 0 录音，1 导入 |
| `d` | `language` | String | `zh-CHS`、`en`、`ru` 等 |
| `e` | `title` | String | 用户标题或 `Note N` |
| `f` | `audio_path` | String | 绝对路径 |
| `i` | `audio_type` | String | 扩展名，如 `wav` |
| `j` | `audio_duration` | Long | 毫秒 |
| `k` | `marks` | List<Int> ↔ JSON | 标记时间点（毫秒） |
| `l` | `create_time` | Long | 毫秒 |
| `m` | `update_time` | Long | 毫秒 |
| `n` | `audio_status` | Int | 状态码 |
| `o` | `sentence` | List<String> ↔ JSON | 纯句子 |
| `p` | `json` | List<ar4> ↔ JSON | 带时间/译文的结构 |
| `q` | `keywords` | List<String> ↔ JSON | `/interds/summarize` 结果 |
| `r` | `scene` | String? | 场景枚举名 |
| `s` | `summary` | String? | `b85` 的 JSON |
| `v` | `trans_language` | String? | 翻译目标语言 |

仅内存、不落库：

| 字段 | 说明 |
|---|---|
| `g` | `File` 对象，由 `audio_path` 构造 |
| `h` | 文件大小（MB）缓存 |
| `t` | 是否已重命名 |
| `u` | 上传/轮询重试计数 |
| `w/x/y` | 常量哨兵对象 |

`ar4` JSON 形状（与真实数据库一致）：

```json
{
  "sentence": "Давайте.",
  "b": 0,
  "bg": 320,
  "ed": 4569,
  "translate": "来吧。"
}
```

字段说明：

| JSON 键 | 内存字段 | 说明 |
|---|---|---|
| `sentence` | `sentence` | 原文 |
| `b` | `type` | 0 最终句，1 部分结果 |
| `bg` | `bg` | 开始毫秒 |
| `ed` | `ed` | 结束毫秒 |
| `translate` | `translate` | 译文，可为空 |

`type` 没有注解，Gson 用字段名 `b` 输出；读取时同名恢复。

## 3. `audio_status` 状态

| 值 | 含义 | UI |
|---|---|---|
| `0` | 正常/完成 | 可进入播放 |
| `1` | 正常（录音中/示例） | 可进入播放 |
| `2` | 示例/旧状态 | 作为真实记录展示 |
| `200` | 上传/处理中 | 进度条，禁止进入 |
| `300` | 转写失败 | 可重试/查看 |
| `400` | 转写完成，待刷新 | 进度 100%，延迟刷新后进入 |
| `500` | 导入已落盘，待上传 | 处理中 |

状态不是严格线性：录音会先插入记录，WS 结果可能先于任何 HTTP 状态写入。

## 4. 迁移与种子数据

### 4.1 1 → 2

```sql
ALTER TABLE audio_history ADD COLUMN scene TEXT;
ALTER TABLE audio_history ADD COLUMN summary TEXT;
ALTER TABLE audio_history ADD COLUMN trans_language TEXT;
```

同时把旧 `marks` 的逗号分隔文本转换为 JSON 数组。

### 4.2 种子行

数据库首次创建时插入一条示例：

```text
source        = 0
language      = en
title         = Example
audio_path    = ""
audio_type    = mp3
audio_duration= 126000
audio_status  = 2
sentence/json = 一段英文演讲
create/update = install_time
```

- `id` 从 1 开始，所以示例行 `id == 1`。
- 导出音频时从 `res/raw/example.mp3` 复制。
- 列表菜单对 `id == 1` 特殊放行。

## 5. MMKV

文件：`/data/data/com.talentme.classtranslate/files/mmkv/mmkv.default`

与核心链路相关的键：

| Key | 类型 | 作用 |
|---|---|---|
| `imei` | String | 随机 UUID，作为请求的 `imei` |
| `install_time` | Long | 首次安装时间 |
| `new_user_guide` | Boolean | 是否完成引导 |
| `audio_language` | String | 当前音频语言 |
| `audio_language_recent` | String | 最近 6 个音频语言，逗号分隔 |
| `translate_language` | String | 翻译目标语言 |
| `translate_language_recent` | String | 最近翻译语言 |
| `trans_language_index` | Int | 导入语言弹窗的默认索引 |
| `full_text_size_progress` | Int | 全屏字幕字号 |
| `audio_permission_requested` | Boolean | 是否请求过录音权限 |
| `KEY_ENABLE_TEST` | Boolean | 主业务 API 测试环境开关 |
| `<requestId>` | Int | 该任务已上传字节数 |
| `target_<requestId>` | Int | 该任务总字节/100 进度目标 |
| `time_<requestId>` | Long | 任务开始时间 |

> `imei` 是首次生成的 UUID，不是系统 IMEI；卸载重装会重置。

## 6. 文件布局

### 6.1 音频

| 路径 | 用途 |
|---|---|
| `externalFilesDir("audio")/` | 当前主要路径，录音与导入 |
| `files/audio/` | 旧版本/部分场景 |
| `cache/` | 临时文件 |

命名：

```text
<System.currentTimeMillis()>.<ext>
```

例：`1774597640127.wav`。

### 6.2 FileProvider

`res/xml/provider_paths.xml`：

```xml
<external-files-path name="audio" path="audio/"/>
<cache-path name="cache" path="."/>
```

### 6.3 其他

| 文件 | 用途 |
|---|---|
| `databases/audio_history.db`（+`-wal`/`-shm`） | 转写数据 |
| `files/mmkv/mmkv.default` | 偏好/进度 |
| `shared_prefs/com.talentme.classtranslate.xml` | 统计设备 ID |
| `databases/com_youdao_logstats.db` | 日志队列 |

## 7. 数据生命周期

```mermaid
flowchart TD
  Start[录音/导入] --> Create[创建实体 + 音频文件]
  Create --> Live[录音: WS 写句子/标记]
  Create --> Upload[导入: prepare/upload/merge]
  Live --> Save[更新 c.p/c.o/c.j + Room]
  Upload --> Result[get_result -> c.p/c.o -> 400]
  Result --> Save
  Save --> Play[播放页]
  Play --> Summary[摘要 -> c.s]
  Play --> Keywords[关键词 -> c.q]
  Play --> Export[导出 txt/srt/audio]
  Play --> Delete[删除 DB + 文件]
```

删除：

- 列表菜单/播放页菜单调用 Repository 删除行。
- 删除 `new File(c.f)`。
- 无软删除、无回收站；文件删除失败不回滚数据库。

## 8. 启动恢复

`TransViewModel` 初始化（网络可用时）：

```text
for (record in DAO.selectAll()) {
    if (record.requestIds == null || empty) continue
    if (seen.contains(record.requestIds[0])) continue
    seen.add(record.requestIds[0])
    start [get_progress, get_result]
}
```

- 只取 `c.b[0]` 作为去重键与请求 ID。
- 不会重新上传。
- 结果通过 `bo` 回调写回并刷新列表。
- `audio_status=500` 且从未 prepare 的记录没有 requestId，不会被恢复。

## 9. 导出格式

### 9.1 TXT

`c.d(hideTimestamps, mergeSegments)`：

- `hideTimestamps=true`：只输出句子 + 译文。
- `mergeSegments=true`：所有句子用空格连接。
- 默认：

```text
[mm:ss]
原文
译文

[mm:ss]
原文
译文
```

`ExportTxtLayout` 可追加：

- Summary Keywords（`c.q`）
- Key Points（摘要）
- Conclusion

### 9.2 SRT

```text
1
00:00:00,000 --> 00:00:12,340
句子

2
...
```

时间来自 `ar4.bg/ed`（毫秒）。

### 9.3 音频

通过 FileProvider 分享原始 WAV/MP3；示例数据复制 `res/raw/example.mp3`。

## 10. 一致性风险

| 风险 | 说明 |
|---|---|
| WAL 未 checkpoint | 直接复制主库可能缺最新数据 |
| 删除不校验文件 | DB 已删、文件残留或相反 |
| 状态与 UI 耦合 | `audio_status` 直接决定可点击性/进度条 |
| 示例数据 | `id=1` 会被当作真实记录 |
| 多 requestId | 播放/摘要/恢复只使用第一个 |
| 摘要/关键词为空 | `summary`/`keywords` 可能为 `null` 或空数组 |
| 场景无服务端语义 | 只存字符串，换端/换版本不影响转写 |
| 时长来源不一 | 录音用计时器；导入用 MediaMetadataRetriever |

## 11. 复刻检查表

1. 保持列名与类型；`audio_duration` 毫秒。
2. `request_id`、`marks`、`sentence`、`json`、`keywords` 都是 JSON 文本。
3. 导入先落 500，merge 后 200，result 后 400。
4. 录音开始就插入记录，结束时更新时长与句子。
5. 恢复只用第一个 requestId，且只查进度/结果。
6. 删除同时清理文件。
7. 摘要/关键词写入后立即 `update`。
