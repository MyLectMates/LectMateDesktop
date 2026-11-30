# 03 录音、麦克风调度与 WAV 封装

本文件描述“按下录音到拿到可播放 WAV”为止的全部客户端行为。

## 1. 入口与权限

### 1.1 进入录音页

`MainActivity.l()`：

```text
无网络 → Toast（不阻断）
未授权 RECORD_AUDIO → MainActivity.m(true)
   首次：先压入录音页，再 requestPermissions(RECORD_AUDIO)
   之后：直接 requestPermissions
已授权 → q() 启动/绑定 AudioService，压入录音页
```

`m(true)` 用 `MMKV["audio_permission_requested"]` 判断是否第一次，第一次才先把录音页放进栈，避免授权后仍停留在首页。

### 1.2 前台服务

`AudioService` 只负责让进程保持前台，不持有 `AudioRecord`：

- 通知渠道：id `1001`，name `channel_name`，importance `2`。
- 布局：`R.layout.audio_notification_view`，图标 `ic_notification`。
- 通知文本：录音中显示 `Recording`。
- 点击内容：打开 `MainActivity`。
- 两个广播动作（遗留）：`irecord.record.finish`，`record_status` 1/2。
- `onStartCommand`：API 30+ 调 `startForeground(1001, notification, 128)`（`microphone` 类型）。
- 完成录音时 `MainViewModel.c()` 调用 `cancel(null, 1001)` 移除通知。

录音期间不请求 `AudioManager` 音频焦点，也不修改音频路由；直接使用 `MediaRecorder.AudioSource.MIC`。

## 2. AudioRecord 参数

`f64` + `lo`：

| 参数 | 值 | 备注 |
|---|---|---|
| `audioSource` | `MediaRecorder.AudioSource.MIC`（1） | |
| `sampleRateInHz` | `16000` | 构造 `f64` 后由 `lo` 覆盖默认 44100 |
| `channelConfig` | `CHANNEL_IN_MONO`（16） | |
| `audioFormat` | `ENCODING_PCM_16BIT`（2） | |
| `bufferSizeInBytes` | `AudioRecord.getMinBufferSize(44100, 16, 2)` | 按 44.1 kHz 计算后复用 |
| 读缓冲 | `byte[bufferSizeInBytes]` | 与上同 |

注意：缓冲区是按 44.1 kHz 计算的最小值，但实际以 16 kHz 采集。不会改变 WAV 头声明，只是缓冲区偏大。复刻时可改为 `getMinBufferSize(16000, 16, 2)`。

## 3. 采集循环与全局单例

录音状态集中在 `m36` / `io`：

```kotlin
object io {
    var audioRecord: AudioRecord? = null
    var config: f64? = null
    var buffer: ByteArray? = null
    var frameCallback: ((ByteArray, Int) -> Unit)? = null
    val handler = Handler(Looper.getMainLooper(), ...)
    var startElapsed: Long = 0      // 本次开始采集的 elapsedRealtime
    var durationMs: Long = 0        // 累计时长
    @Volatile var running = false   // 采集协程是否在跑
    @Volatile var enabled = true
}
```

启动采集：

```text
if (!running) {
    running = true
    if (audioRecord == null) {
        create AudioRecord(source=1, rate=16000, mono, PCM16, bufferSize)
        if (state != RECORDSTATE_RECORDING && state != 1) audioRecord = null
    }
    audioRecord.startRecording()
    handler.sendEmptyMessage(1)   // 开始计时
    handler.sendEmptyMessage(5)   // 启动 160ms tick
    while (running) {
        n = audioRecord.read(buffer, 0, buffer.size)
        if (n > 0) frameCallback(buffer, n)
    }
    handler.sendEmptyMessage(if (audioRecord == null) 4 else 2)
}
```

停止采集（暂停/完成）：

```text
running = false
handler.sendEmptyMessage(2)
audioRecord.stop()        // 注意：不是 release
```

完成录音时才 `release()` 并置空：

```text
running = false
audioRecord.release()
audioRecord = null
startElapsed = 0
durationMs = 0
handler.sendEmptyMessage(4)
```

`frameCallback` 在每次开始采集时重新赋值，指向 `l36`。`AudioRecord` 是进程级单例，因此同一时刻只有一个录音会话；播放页播放时会断言 `lo.c == false`（不在录音中）。

## 4. 帧回调：WAV 头 + PCM

`l36` 对每帧做三件事：

1. **首帧前生成 44 字节 WAV 头**（`m36.e == null` 时），作为独立二进制帧发给 ASR。
2. 把当前 PCM 帧发给 ASR。
3. 把当前 PCM 帧追加写入本地文件。

> 头只发给 WebSocket，不写入本地文件。完成录音时才在文件偏移 0 处写入头，因此会覆盖前 44 字节 PCM（约 1.4 ms）。复刻建议：创建文件时先写占位头，再追加 PCM，完成时回写长度，避免覆盖。

### 4.1 WAV 头字节布局

`q36.a(config, riffSize, dataSize)` 生成 44 字节：

| 偏移 | 长度 | 值 |
|---|---|---|
| 0 | 4 | `"RIFF"` |
| 4 | 4 | `riffSize`，小端 uint32 |
| 8 | 4 | `"WAVE"` |
| 12 | 4 | `"fmt "` |
| 16 | 4 | `16`（PCM fmt 块长度） |
| 20 | 2 | `1`（PCM） |
| 22 | 2 | 声道数：mono=1，stereo=2 |
| 24 | 4 | 采样率：`sampleRate` |
| 28 | 4 | `sampleRate * channels * bits / 8` |
| 32 | 2 | `channels * bits / 8`（block align） |
| 34 | 2 | `bits`（PCM16 → 16） |
| 36 | 4 | `"data"` |
| 40 | 4 | `dataSize`，小端 uint32 |

首帧调用：

```text
q36.a(config, 2147483639, 2147483603)   // 0x7FFFFFF7, 0x7FFFFFD3
```

即 `INT_MAX - 8` 与 `INT_MAX - 44`，表示“流式、长度未知”。

完成时：

```java
int size = (int) file.length();
raf.seek(0);
raf.write(q36.a(config, size - 8, size - 44));
```

由于本地文件此前只存 PCM，`size` 不含头；写头后文件总长仍为 `size`，`dataSize = size - 44` 比实际 PCM 少 44 字节，播放器按此长度播放，末尾 44 字节（约 1.4 ms）被忽略。

### 4.2 本地文件

`dn.a(c)`：

```text
<Context.getExternalFilesDir("audio")>/<System.currentTimeMillis()>.<ext>
```

- 录音：`wav`。
- 导入：MIME 推断的扩展名，缺省 `mp3`。
- 文件在进入录音页时创建，`DataOutputStream` 以追加模式写入。

## 5. 计时与振幅

### 5.1 计时

主线程 `Handler` 每 160 ms 执行一次 tick：

```text
// 每次开始采集（首次或继续）
anchor = SystemClock.elapsedRealtime() - durationMs

// 每 160 ms
now      = SystemClock.elapsedRealtime()
durationMs = now - anchor
delta    = durationMs - lastDurationMs
lastDurationMs = durationMs
callback(anchor, delta)
```

- `durationMs` 是 `c.j` 与时长的来源。
- 每 tick 通过 `lo.d` 派发 `yo(1, seconds, remaining, ...)`；UI 只使用秒数。
- 暂停时 `handler` 会移除 tick 消息，计时冻结；继续时重新发送 tick，起点按已累计时长对齐，因此多次暂停不会丢失已有时长。
- 完成时读取当前 `durationMs` 写入 `c.j`。

### 5.2 振幅

`DecibelAmplitudeView`：

- 采集回调中按帧计算振幅并绘制；暂停时停止动画、颜色变为 `paused_bg`。
- 不参与转写或上传。

## 6. 暂停 / 继续 / 完成

### 6.1 暂停

点击录音条的暂停按钮：

1. 若当前处于“限额用尽”状态，先恢复计时（与本链路无关）。
2. 翻转 `lo.c`（true → false）。
3. `RecordFunctionBar` 的观察者停止采集：`m36.a()`。
4. `RecordingLayout` 的观察者收到 `false`，向 ASR 发送 `{"end": "true"}`。
5. UI：暂停图标变录音图标，显示 `Paused`。

WAV 文件不关闭、不重建；继续时向后追加 PCM。

### 6.2 继续

1. 翻转 `lo.c`（false → true）。
2. `RecordFunctionBar` 的观察者启动新采集协程，重新 `AudioRecord.startRecording()`。
3. `RecordingLayout` 的观察者调用 `f46.a()` **重建 ASR WebSocket**。
4. 新连接会收到新的 `requestId`，追加到 `c.b` 列表。
5. 新连接的 `started` 时刻会把当前录音时长作为 `bg/ed` 的偏移基准（见 04）。
6. UI：图标变暂停，`Paused` 隐藏。

因此一次录音可能有多个 `requestId`；`c.b` 是 JSON 数组。

### 6.3 完成

点击完成 → 重命名对话框（空名不提交）→ 确认后：

```text
1. 取消前台通知
2. 记录 durationMs
3. running = false; audioRecord.release(); audioRecord = null
4. 清空 startElapsed/durationMs
5. handler.sendEmptyMessage(4)
6. m36.e = null
7. 关闭 DataOutputStream
8. 用 duration = file.length() 回写 WAV 头
9. lo.c = false（结束 ASR 流）
10. 清空当前实体、全局 dy1.b
11. c.j = durationMs；Room.update(c)
12. 若 c.p 非空 → 异步关键词 + ASR 上报（06）
```

第 9 步的观察者会发送 end 帧；第 3 步之后不会再发送音频帧。

## 7. 麦克风调度要点

| 场景 | 行为 |
|---|---|
| 首次进入 | 创建 `AudioRecord`，之后复用同一实例直到 release |
| 暂停 | `stop()`，不 release；ASR 发 end |
| 继续 | 重新 `startRecording()`；ASR 新建连接 |
| 完成 | `release()` + 置空，下一次录音重新创建 |
| 录音页离开 | 采集与 ASR 不停止，页面只解除订阅；回到页面通过全局状态恢复展示 |
| 播放音频 | 断言 `lo.c == false`；播放页开始播放时会主动把 `lo.c` 置 false。若此时仍在录音，观察者会停止采集并结束 ASR |
| 进程被杀 | 音频文件保留已写入 PCM；数据库保留实体与 requestId；下次启动恢复见 05/07 |

没有音频焦点请求、没有 `setSpeakerphoneOn`、没有蓝牙路由切换逻辑；外接麦克风由系统默认路由决定。

## 8. 屏幕常亮与 PiP

- `RecordingLayout.onAttachedToWindow`：`setKeepScreenOn(true)`。
- `onDetachedFromWindow`：`setKeepScreenOn(false)`，清空句子展示。
- PiP：`enterPictureInPictureMode(new PictureInPictureParams.Builder().setAspectRatio(new Rational(16, 9)).build())`；需要系统支持且 AppOps 允许。
- PiP 中只保留 `RecordFloatLayout` 的句子列表；录音/ASR 继续。

## 9. 异常与边界

| 场景 | 现状 |
|---|---|
| `AudioRecord` 初始化失败（state != 1） | 采集协程不进入循环，UI 仍显示录音页；无显式错误提示 |
| 权限被拒 | 不进入录音页；Toast + 设置入口 |
| 无网络 | 仍可录音并写本地 WAV；ASR 连接失败，状态切 `NO_NETWORK` |
| 采集被系统打断 | 循环退出；不会自动重启 |
| 暂停超过 5 秒 | 客户端已发送 end；继续时重建连接，因此可继续转写 |
| 完成时文件为空 | 仍写 44 字节头；播放页会因长度不足跳过修复 |
| 进程在录音中被杀 | 本地文件只有 PCM，没有有效 RIFF 头；播放页的修复逻辑会补头并覆盖首 44 字节 |
| 多次暂停 | 每次继续都会新增 `requestId`，句子列表连续追加 |

## 10. 复刻检查表

1. 16 kHz / mono / PCM16，单例 `AudioRecord`。
2. 首帧前发 44 字节 WAV 头，之后发 PCM；结束发 `{"end": "true"}`。
3. 暂停只 stop 采集 + 结束 ASR；继续重新 start + 新建 ASR。
4. 本地文件建议先写占位头再追加 PCM，完成时回写 `RIFF`/`data` 长度。
5. 计时用 `elapsedRealtime`，160 ms tick；时长单位毫秒。
6. 完成时先取时长，再 release，再落库。
7. 录音页常亮；PiP 只保留句子列表。
8. 场景只写 `c.r`，不要臆造服务端参数。
