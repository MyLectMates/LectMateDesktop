# 01 应用外壳与界面框架

## 1. 构建与运行参数

| 项 | 值 |
|---|---|
| 包名 | `com.talentme.classtranslate` |
| 应用名 | `LectMate` |
| 版本 | `2.4.2` / `2026092101` |
| minSdk / targetSdk / compileSdk | 32 / 36 / 36 |
| Application | `free.talent.lect_mate.LectMate`（父类 `com.talent.record.a`） |
| 启动 Activity | `com.talent.record.guide.GuideActivity`（LAUNCHER） |
| 主 Activity | `com.talent.record.home.MainActivity`（`singleTask`，支持 PiP） |
| 前台服务 | `com.talent.record.audio.AudioService`（`foregroundServiceType=microphone`） |
| UI 技术 | AppCompat + Material，自定义 `ViewGroup` 代码布局 |
| 网络 | OkHttp + Retrofit 风格接口；Gson |
| 数据库 | Room `audio_history.db` |
| 键值 | MMKV |
| 原生库 | `libnative_signer.so`（请求签名）、`libmmkv.so` |

业务页面不使用 XML 布局；XML 主要提供字符串、颜色、drawable、菜单和少量库布局。

## 2. 启动链

```mermaid
flowchart TD
  A[GuideActivity] --> B{MMKV new_user_guide?}
  B -- 否 --> C[7 页引导]
  C --> D[写 new_user_guide=true]
  D --> E[MainActivity]
  B -- 是 --> E
  E --> F[ViewContainer + MainLayout]
  F --> G[LectHomeLayout 首页]
```

### 2.1 Application 初始化（与核心链路相关的部分）

`LectMate.onCreate()` 设置产品模式；父类 `a.onCreate()` 依次完成：

1. 读取资源 `zhiyun_app_id` → 静态字段 `a.D`（`79b70890a9425aa9`）。
2. 读取资源 `translate_key_id` → 静态字段 `a.E`（`19`）。
3. 初始化 MMKV。
4. 同步系统语言与 App 语言。
5. 计算是否需要展示新手引导。
6. 读取/写入 `install_time`。
7. 注册 `ActivityLifecycleCallbacks`。

网络层、Room、录音相关对象都按需初始化，不依赖登录态。

### 2.2 产品模式

`LectMate` 固定：

```java
keyfromPrefix = "classtranslate";
productMode   = 3;
```

`gk2` 是共用壳的产品开关：

| 字段 | 条件 | 当前值 |
|---|---|---|
| `gk2.a` | `mode == 3`（录音 + 文件） | `true` |
| `gk2.a()` | `mode == 1 || 3` | `true` |
| `gk2.b` / `gk2.c` | 其他产品 | `false` |

与 UI 相关的直接结果：

- 首页是“录音 + 导入”双入口。
- `MainLayout` 不加底部导航，使用顶部图标导航。
- 页面类名来自字符串资源（如 `home_layout`、`record_layout`）。

## 3. 页面容器与导航

### 3.1 单 Activity + 视图栈

`MainActivity` 持有一个 `ViewContainer`：

| 方法 | 行为 |
|---|---|
| `d(View)` | 设为根页面并清空栈 |
| `f(String className)` | 按类名反射创建 `(Context)` 构造的 View，并缓存 |
| `MainActivity.j(Class, data)` | 从缓存取/创建页面，设置 `LifecycleViewGroup.data`，压栈 |
| 返回键 | `OnBackPressedDispatcher` → `ViewContainer.c()` 弹栈 |

缓存键是类，因此同一页面二次进入会复用实例（滚动位置等由内部 View 保留），但 `onAttachedToWindow` 会重新订阅并刷新。

### 3.2 页面导航图

```mermaid
flowchart LR
  Home[LectHomeLayout] -->|Record| Rec[LectRecordingLayout]
  Home -->|File| Pick[系统文件选择器]
  Home -->|Search| Search[SearchLayout]
  Home -->|More| More[MoreLayout]
  Home -->|点击记录| Play[AudioPlayLayout]
  Rec -->|完成| Home
  Rec -->|悬浮字幕| Float[RecordFloatLayout PiP]
  Play --> Summary[SummaryLayout 内嵌]
  More --> ALang[AudioLanguageLayout]
  More --> DLang[DisplayLanguageActivity]
  More --> Privacy[PrivacyLayout]
  More --> About[AboutLayout]
```

关键类名资源：

```text
home_layout   = free.talent.lect_mate.LectHomeLayout
record_layout = free.talent.lect_mate.record.LectRecordingLayout
more_layout   = com.talent.record.more.ui.MoreLayout
```

`record_layout` 的基类是 `com.talent.record.audio.view.RecordingLayout`，产品皮肤只覆盖视觉差异。

## 4. 自定义 UI 框架

### 4.1 LifecycleViewGroup

所有业务页面继承 `com.talent.record.widget.LifecycleViewGroup`：

- 同时是 `ViewGroup`、`LifecycleOwner`、`DefaultLifecycleObserver`。
- 构造时绑定 Activity 的 Lifecycle。
- 通过 `onWindowVisibilityChanged` 手动派发 `ON_START/ON_RESUME/ON_PAUSE/ON_STOP`。
- 页面通过 `zb3.e(this, observer)` 订阅状态；销毁时自动解绑。

典型页面骨架：

```kotlin
class XxxLayout(context: Context) : LifecycleViewGroup(context) {
    init {
        // new TextView(...).also { addView(it) }
        // setLayoutParams(...)
    }
    override fun onMeasure(w: Int, h: Int) { /* 手写测量 */ }
    override fun onLayout(changed: Boolean, l: Int, t: Int, r: Int, b: Int) { /* 手写定位 */ }
}
```

### 4.2 状态容器 zb3

`defpackage.zb3` 是 `MutableLiveData` 子类：

- `d()` 读当前值。
- `i(value)` / `j(value)` 主线程派发（`j` 用于集合类刷新）。
- `e(owner, observer)` 生命周期感知订阅；不可见时停止回调，重新可见时补发当前值。

因此返回首页会自动刷新列表，但 RecyclerView 自身保留滚动位置。

### 4.3 构建辅助

| 类 | 作用 |
|---|---|
| `e26` | `newTextView/newImageView/newRecyclerView` 构建器，自动设置 LayoutParams 并 `addView` |
| `ep2` | dp/sp 转换、Margin/Padding、字体 |
| `eo2` | 颜色/字符串/drawable、定位、主题、页面跳转 |
| `co2` | 点击扩展、协程、生命周期 |
| `gb6` | 文件、分享、协程调度、MaterialButton |

## 5. 主题与视觉

`Theme.Recorder` 继承 `Theme.Material3.DayNight.NoActionBar`。

| Token | 值/含义 |
|---|---|
| `brand` | `#295dff` 主按钮、选中态、搜索高亮 |
| `brand_2` | `#0124e1` |
| `text_headline` | `#102848` 标题 |
| `text_headline_1` | `#222c34` 正文 |
| `text_headline_2` | `#3f5b79` 辅助 |
| `text_headline_3` | `#6d6d72` 弱提示 |
| `text_error` | `#eb4d3d` |
| `background_home` | `#f6fcff` |
| `background_float` | `#f4f5f7` 卡片/浮层 |
| `recording_bg` | `#102848` 录音条深色底 |
| `real_time_ticker_bg` | `#fff5e6` |

尺寸约定：

- 设计基准约 375dp 宽，数值多为 `ep2.n(dp)` 硬编码。
- 顶部图标 43×43dp。
- 录音功能条固定高 118dp；播放条固定高 118dp。
- 底部弹层用 `BottomSheetDialog`，顶部圆角 18–24dp。
- 首页标题 26sp；列表标题 16sp；正文 14–16sp。

支持横屏：引导页、录音页、播放页在 `onConfigurationChanged` 中重算边距。

## 6. 线程与生命周期模型

| 组件 | 线程/调度 | 说明 |
|---|---|---|
| View/UI 回调 | 主线程 | `zb3` 最终切主线程 |
| `AudioRecord.read` 循环 | 协程（IO 调度） | 见 03 |
| ASR/翻译 WebSocket | OkHttp 线程 | 回调里先改实体，再切主线程刷 UI |
| HTTP 上传/轮询 | 协程 | 见 05 |
| Room | Room 执行器 | 同步 DAO 包装 |
| 文件复制 | 协程 IO | 10 MiB 分块 |
| 计时/振幅 | 主线程 Handler | 160 ms tick |

页面生命周期要点：

- `RecordingLayout` 在 `onAttachedToWindow` 中同步服务器时间并连接 ASR；`onDetachedFromWindow` 中停止保留屏幕常亮、清空当前句子展示。
- 录音页 `setKeepScreenOn(true)`，离开页面时 `false`。
- PiP 模式由 `MainActivity.onPictureInPictureModeChanged` 切换根 View 为 `RecordFloatLayout`，退出时恢复 `ViewContainer`。

## 7. 共用壳遗留（理解代码需要，不影响复刻）

- 包名是 `classtranslate`，但大量类名带 `record`/`irecord`。
- `R.bool.isRecord` 当前为 `false`，控制底部导航等分支。
- 代码中存在其他产品的类与资源，但当前模式 3 不启用。

复刻时只需实现本目录描述的 LectMate 路径。
