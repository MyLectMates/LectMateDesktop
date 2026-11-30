# 05 文件转写：准备、上传、合并、轮询、取结果

本文件描述“导入音频文件 → 得到句子列表”的完整 HTTP 流水线。实时录音不走这条链路（除非启动恢复）。

## 1. 触发场景

| 场景 | 任务列表 |
|---|---|
| 文件导入 | `prepare → upload(all slices) → merge → get_progress(loop) → get_result` |
| App 启动恢复 | `get_progress → get_result` |
| 实时录音结束 | 不执行；仅当 App 重启后由恢复逻辑补拉 |

## 2. 导入前置步骤

### 2.1 复制文件

```text
目标目录: <externalFilesDir>/audio/
文件名:   <System.currentTimeMillis()>.<ext>
ext:      MIME 推断；缺省 mp3
```

复制方式：`byte[10 MiB]` 循环读写，追加到目标文件。复制完成后：

```text
c.source        = 1
c.audio_status  = 500
c.language      = 用户选择
c.audio_duration= MediaMetadataRetriever 读到的毫秒
c.p             = []
```

### 2.2 时长限制

在进入流水线前由 UI 校验：

| 语言 | 上限 |
|---|---|
| `zh-CHS` | 4 小时 |
| `en` | 3 小时 |
| `ja` / `ko` / `es` | 1 小时 |

超限直接弹提示，不创建任务。

## 3. 任务状态机

`yj1` 持有任务列表（`ArrayList<Function2>`），循环取第一个执行：

```text
while (tasks.isNotEmpty()) {
    task = tasks.remove(0)
    result = task(entity)

    when (task) {
        prepare, upload, merge ->
            if (result != true) { callback(300); return }
        progress -> {
            status = result as Int
            when (status) {
                6, 12 -> { callback(300); return }
                else  -> { tasks.add(progress); delay(entity.retryCount * 30s) }
            }
        }
        result -> {
            if (result is List) { callback(400); return }
            else { tasks.add(result); /* 继续 */ }
        }
    }
}
```

补充：

- `progress` 的异常/失败返回 100（无网或 `UnknownHostException`）或 3（其他），都会进入重排队，延迟 `retryCount * 30s`。
- 每次执行 `progress` 都会把 `entity.retryCount`（`c.u`）加 1（无论返回 9/100 还是异常），因此轮询间隔按 30s、60s、90s… 线性增长。
- 任务去重：恢复路径用 `HashSet<requestId>`，同一个首个 requestId 只跑一次。
- prepare/upload/merge 失败或 progress 返回 6/12 → 回调 `300`。
- result 返回列表 → 回调 `400`。
- result 返回 `null` 时只把 `audio_status` 置 300，**不回调**，状态机把 result 任务重新入队并立即再试（没有延迟）。复刻时应改为失败结束或加退避，避免空转。

## 4. 公共签名参数

音频 API 基址：`https://openapi-sg.youdao.com`。

| 参数 | 值 |
|---|---|
| `appKey` | `79b70890a9425aa9` |
| `salt` | 每次请求新 UUID |
| `curtime` | 秒级服务器校正时间；**upload 额外 +240 秒** |
| `sign` | `signZhiyun(curtime, appKey, salt)` |
| `signType` | `v4` |

时间校正：`curtime = (System.currentTimeMillis() + offset) / 1000`。

## 5. `POST /api/audio/prepare`

**编码**：`application/x-www-form-urlencoded`
**请求头**：`api: prepare`

| 字段 | 类型 | 说明 |
|---|---|---|
| `salt` | String | UUID |
| `type` | Int | 固定 `1` |
| `appKey` | String | 固定 |
| `sliceNum` | Int | `ceil(fileSize / 10485760)` |
| `name` | String | 文件名去掉最后一个扩展名 |
| `fileSize` | Long | 字节数 |
| `curtime` | Long | 秒 |
| `langType` | String | `en` → `en-PURE`；其他原样 |
| `sign` | String | 签名 |
| `signType` | String | `v4` |
| `format` | String | 扩展名（`wav`/`mp3`/...） |

另外会被通用拦截器追加 `keyfrom/product/model/imei`（见 08）。

响应：

```json
{ "status": 0, "code": 0, "data": "b3c1..." }
```

处理：

- `code == 0`：`data` 即 requestId，写入 `c.b`。
- `code == 206`：同步服务器时间，`retry - 1` 后重试。
- 其他非 0：同样 `retry - 1` 后重试。
- 初始重试次数 `2`，重试次数小于 0 返回失败。
- 成功后客户端把 `audio_pick_used` 加 1（历史计数，与链路无关）。

## 6. `POST /api/audio/upload`

**编码**：`multipart/form-data`
**请求头**：`api: upload`

分片规则：

```text
sliceSize = 10485760
sliceNum  = ceil(fileSize / sliceSize)
sliceId   = 1 ... sliceNum
```

每次请求一个分片，字段：

| Part | 类型 | 说明 |
|---|---|---|
| `q` | text | prepare 返回的 requestId |
| `appKey` | text | 固定 |
| `salt` | text | 新 UUID |
| `curtime` | text | `serverNowSeconds + 240` |
| `sign` | text | `signZhiyun(curtime, appKey, salt)`，**用加过 240 的值** |
| `signType` | text | `v4` |
| `sliceId` | text | 从 1 开始 |
| `sliceNum` | text | 总分片数 |
| `type` | text | `1` |
| `file` | file | 当前分片字节；filename 为完整音频文件名 |
| `retryCount` | text | 仅当 > 0 时出现，值为当前尝试序号 |

重试：

- 每片最多 3 次（尝试序号 0、1、2）。
- `code == 0`：该片成功，累计已上传字节，继续下一片。
- `code == 206`：同步时间后重试本片。
- 其他失败/异常：重试本片；3 次后整条任务失败。
- 已上传字节写入 MMKV：
  - `MMKV[requestId] = uploadedBytes`
  - `MMKV["target_" + requestId] = totalBytes`
- 首页进度条读取这两个键；`target_` 在 merge 成功后初始化。

## 7. `POST /api/audio/merge`

**编码**：`application/x-www-form-urlencoded`
**请求头**：`api: merge`

| 字段 | 类型 |
|---|---|
| `q` | String requestId |
| `appKey` | String |
| `salt` | String |
| `curtime` | Long 秒 |
| `sign` | String |
| `signType` | String `v4` |

响应：`BaseModel<String>`，`code == 0` 成功。

成功后（首次导入）：

- 把实体插入 Room，得到自增 `id`。
- 标题：`"Note " + (id - 1)`。
- `create_time/update_time = now`。
- 初始化进度：`MMKV["target_"+requestId] = 80 + (durationMs % 10)`。
- `audio_status = 200`。
- 回调 UI `200`（显示上传进度、禁止进入详情）。

`code == 206` 同步时间后重试；其他失败重试。

成功后不会立刻轮询：先等待

```text
duration < 10 分钟 或 文件 < 10 MiB  → 15 秒
其他                              → 30 秒
```

然后才执行 `get_progress`。

## 8. `POST /api/audio/get_progress`

**编码**：`application/x-www-form-urlencoded`
**请求头**：`api: get_progress`

参数同 merge：`q/appKey/salt/curtime/sign/signType`。

响应：

```json
{
  "status": 0,
  "data": [
    {
      "sentence": "",
      "translate": "",
      "status": 2,
      "taskId": "...",
      "vad_id": 0,
      "word_timestamps": [],
      "word_timestamps_eds": [],
      "words": [],
      "partial": false
    }
  ]
}
```

客户端只取 `data[0].status`；`data` 为空或 `status` 缺失时返回默认值 `3`。

状态处理（服务端 `status`）：

| 值 | 客户端行为 |
|---|---|
| `6` | 失败，回调 300，终止 |
| `12` | 失败，回调 300，终止 |
| `9` | 继续轮询 |
| `100` | 继续轮询 |
| 其他（含 3） | 继续轮询 |

每次重排队延迟：

```text
delay = c.retryCount * 30_000 ms
```

注意：不是所有非零值都失败；只有 6 和 12 是失败。

## 9. `POST /api/audio/get_result`

**编码**：`application/x-www-form-urlencoded`
**请求头**：`api: get_result`

参数同 merge。

响应：`BaseModel<List<TransResult>>`。

`TransResult`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `sentence` | String | 原句 |
| `translate` | String | 译文，可为空 |
| `status` | Int | 状态 |
| `taskId` | String | 任务 ID |
| `vad_id` | Int | VAD 段 ID |
| `word_timestamps` | Int[] | 词起始时间（毫秒） |
| `word_timestamps_eds` | Int[] | 词结束时间（毫秒） |
| `words` | String[] | 词列表 |
| `partial` | Boolean | 是否部分结果 |

映射：

```text
bg = word_timestamps.firstOrNull() ?: 0
ed = word_timestamps_eds.lastOrNull() ?: 0
ar4(sentence, type = 0, bg, ed, translate = null)
```

注意：服务端返回的 `translate` 字段被丢弃，导入结果不写入译文；只有实时录音的翻译 WebSocket 会写 `translate`。

写入：

```text
c.p = List<ar4>
c.o = 非空 sentence 列表
c.audio_status = 400
MMKV["target_" + requestId] = 100
```

处理：

- `code == 0` 且返回列表 → 回调 400，任务结束。
- `206` → 同步时间后重试。
- 其他失败 → 重试；重试耗尽返回 `null`，此时 `audio_status` 被置 300，但状态机不会回调 300，而是把任务重新入队立即再试（见 §3）。

## 10. 回调与状态

`bo` 回调：

| code | 行为 |
|---|---|
| `200` | 保存实体；派发刷新（66） |
| `300` | 保存实体；派发失败（10） |
| `400` | 保存实体；派发完成（18）；刷新列表；触发评分提示；异步执行关键词 + ASR 上报 |

首页表现：

- `200`：显示进度条，不可进入。
- `400`：进度条 100%，延迟 0–3 秒刷新列表。
- `300`：列表显示失败状态。

## 11. 启动恢复

`TransViewModel` 初始化时，若网络可用：

```text
for (c in DAO.selectAll()) {
    ll5(c)   // 任务列表 [get_progress, get_result]
}
```

- `ll5` 用 `c.c()`（第一个 requestId）去重。
- 没有 requestId 的记录直接跳过。
- 恢复不会重新上传分片，只尝试查询进度/结果。
- 结果通过同一回调写回 Room 并刷新首页。

## 12. 异常与边界

| 场景 | 行为 |
|---|---|
| App 被杀 | `audio_status=200/500` 保留；下次启动恢复查询 |
| 上传中断 | 已上传分片不落本地断点；重新导入会从 prepare 开始 |
| 网络断开 | 上传重试耗尽 → 回调 300；轮询异常 → 重排队；本地音频保留 |
| 服务端时间漂移 | `206` → 同步时间 → 重试 |
| 文件过大 | 按 10 MiB 分片；导入页另有语言时长限制 |
| 轮询长期不结束 | 每次 `retryCount*30s`；`retryCount` 无上限（当前实现） |
| 数据为空 | `get_progress` 默认 3，继续轮询；`get_result` 返回 null 时置 300 并立即重排队 |

## 13. 复刻检查表

1. prepare 的 `name/format/fileSize/sliceNum` 必须与文件一致。
2. upload 的 `curtime` 与 `sign` 都用 `serverNow + 240`。
3. 分片从 1 开始；`type=1`；`retryCount` 只在重试时出现。
4. merge 成功后再插库并置 200（不要提前插）。
5. progress 只把 6/12 当失败。
6. result 的 `bg/ed` 取首尾词时间戳，缺失填 0。
7. 所有 `206` 都要先同步时间再重试。
8. 恢复只跑 progress/result，不重传。
