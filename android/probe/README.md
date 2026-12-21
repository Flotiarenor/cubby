# Cubby Android 探测宿主

这是 Android 端的首批验证代码，不是正式客户端，也不实现完整重载或保活。当前已验证共享存储规则、Kotlin 原生壳，以及从手机共享存储加载现有 Python 后端。APK 内嵌 CPython 与 Flask，机器上不需要再运行电脑后端或 `adb reverse`。

## 当前结构

- **Vue 仍是状态核心**：路由、插件列表、keepAlive iframe、`cubby:chrome` 协议、动作、搜索、设置和 native 面板都留在网页侧。
- **Kotlin 绘制可见壳**：原生抽屉负责一级插件和全局设置；原生顶栏负责插件图标、名称、副标题、设置和“更多”；原生 `TabLayout` 负责插件内导航。
- **网页只显示内容区**：原生启动时给主页面加标记，Vue 在 `native-shell` 模式隐藏自己的侧栏和顶栏。设置弹窗与 native 面板作为内容区覆盖层显示。
- **状态由网页到原生**：`core/native-shell.ts` 把当前路由、插件标识、导航、动作和启动偏好发到 `cubbyNative` 消息对象。
- **意图由原生到网页**：Kotlin 用页面自定义事件发送 `selectRoute`、`selectView`、`runAction`，Vue 校验来源和类型后调用现有路由与动作函数。

这层原生代码只熟悉标准化字段，不认识具体插件的业务。未知插件图标回退为通用包装图标。

## 文件

- `app/src/main/java/dev/cubby/probe/ProbeActivity.kt`：Kotlin 壳与 WebView 宿主。包含抽屉、顶栏、底部插件栏、动态“更多”、安全区、输入法避让和原生启动失败页。
- `app/src/main/java/dev/cubby/probe/StorageScope.kt` 与 `StorageProbeScreen.kt`：共享存储目录边界原型，可通过 `--es screen storage` 单独打开。
- `app/src/main/res/`：原生图标、暗色 Material 主题和紧凑尺寸。
- `fixtures/sample.txt`：共享存储读写试验样本。
- `app/src/main/python/cubby_bootstrap.py`：APK 内置引导器。可输出解释器环境、启动最小 Flask 探测服务，或设置 `CUBBY_HOME` 与工作区后从共享存储执行现有 `main.py --web-only`。
- Gradle wrapper 与模块构建文件：标准 Android Gradle 工程，可直接用 Android Studio 打开。

## 构建

在 PowerShell 设置 SDK 位置后构建：

```powershell
$env:ANDROID_HOME = 'C:\Users\Administrator\AppData\Local\Android\Sdk'
cd android\probe
.\gradlew.bat :app:assembleDebug --no-daemon
```

产物在 `app\build\outputs\apk\debug\app-debug.apk`。仓库路径含中文，项目级 `gradle.properties` 打开了 AGP 的路径检查覆盖；改为纯 ASCII 的 `cubby` 目录后可以删除这一项。

Chaquopy 在构建期需要 Python 3.15 命令。默认使用 PATH 上的 `python`，也可传 `-PcubbyBuildPython=<解释器路径>`。当前 APK 声明 `arm64-v8a` 与 `x86_64`，运行时只安装 Flask 与 requests；含两个 ABI 的 Rust 图像库时 debug APK 约 62 MB。

图像库先由 `native/image-ffi/build_android.py` 生成到 `native/bin/android/<abi>/libcubby_image.so`，Gradle 直接从该目录收集。Python ctypes 需要真实文件路径，因此探测 APK 使用 `packaging.jniLibs.useLegacyPackaging = true` 让安装时解压原生库；`native/bin/` 不入库，干净检出后需先运行构建脚本。

## 运行验证

探测阶段不要把请求转发到用户正在使用的桌面实例。隔离后端单独用 18081，并把设备回环端口转发到它：

```powershell
$env:CUBBY_HOME = '<仓库>\.build\android-probe\home'
.\venv\Scripts\python.exe main.py --web-only

$adb = 'C:\Users\Administrator\AppData\Local\Android\Sdk\platform-tools\adb.exe'
$serial = '<设备序列号>'
& $adb -s $serial install --user 0 -r .\android\probe\app\build\outputs\apk\debug\app-debug.apk
& $adb -s $serial reverse tcp:18081 tcp:18081
& $adb -s $serial shell am start -W -n dev.cubby.probe/.ProbeActivity `
    --es url 'http://127.0.0.1:18081/'
```

首次运行后端时，在它的隔离 `app.json` 中把 `server.port` 设为 `18081`。默认地址仍是 `http://127.0.0.1:18080/`，但应显式提供隔离端口，避免碰到正在运行的桌面 Cubby。

`ProbeActivity` 只加载回环 HTTP 地址，其他链接交给系统。文件选择回调、离线重试和 WebView 渲染进程退出提示都在探测宿主里。

### 手机内运行现有后端

把运行所需的工作区放到手机的 `/sdcard/Documents/Cubby`，之后从桌面图标正常打开即可。默认在第一帧启动流程里拉起 APK 内的 Python 后端；下面的命令只是显式传递同一组默认值，不需要 `adb reverse`：

```powershell
& $adb -s $serial shell am start -W -n dev.cubby.probe/.ProbeActivity `
    --es url 'http://127.0.0.1:18083/' `
    --es backend embedded `
    --es workspace '/sdcard/Documents/Cubby'
```

工作区至少要有 `main.py`、`shell/backend`、`shell/groupmesh`、`shell/frontend/dist`、`plugins` 和运行时使用的 `res/icons`。`CUBBY_HOME` 使用应用私有目录 `files/cubby-home`，引导器首次运行会在其中生成监听 `127.0.0.1:18083` 的初始配置。原生后台线程调用引导器，Flask 健康检查通过后，WebView 才加载手机本地地址。只有显式传入回环 `url` 且不指定 backend 时，才进入原来的电脑后端探测模式。

## 已验证

记录日期：2026-12-19。

| 环境 | 系统 | WebView | 屏幕 |
| --- | --- | --- | --- |
| 真机 MEIZU 22，arm64-v8a | Android 16 / API 36 | Google WebView 158.0.8127.92 | 1200×2670，密度 520 |
| Android Studio AVD `CubbyProbeAPI34`，x86_64 | Android 14 / API 34 | Google WebView 113.0.5672.136 | 1080×2400，密度 420 |

### 目录边界

真机与模拟器授予所有文件访问权限后：

- 应用 UID 能读写 `/storage/emulated/0/Documents/CubbyProbe/` 与自身私有目录。
- `/sdcard` 和带 `..` 的等价路径会规范化到同一个公共路径。
- 规则允许挂载的公共存储卷与自身私有目录，拒绝 `/`、`/data`、公共存储中的 `Android/data` 和其他目录。
- 从正式应用 UID 直接观察，`/`、`/data`、`/data/data` 的 `canRead` 与目录枚举为 false，`/sdcard` 为 true。

当前这是 Kotlin 原型，还没有接入 Python 文件接口。

### 内嵌 Python 与现有后端

Chaquopy 17.2.0、CPython 3.15.0、Flask 3.1.3 和 requests 2.34.2 已打进探测 APK。真机日志显示：

- 解释器为 CPython 3.15.0，架构 `aarch64`。
- `HOME` 是 `/data/user/0/dev.cubby.probe/files`。
- `sys.executable` 是应用的 `app_process64`，不是桌面 Python 可执行文件。
- 从 `/storage/emulated/0/Documents/Cubby` 导入 `main.py` 与插件；入口的 `pywebview` 已改为按需加载，`--web-only` 不再导入桌面窗口库。
- 引导器等待手机本地 `http://127.0.0.1:18083/health` 返回成功后，原生 WebView 直接加载该地址；`adb reverse --list` 中没有 18083。
- 插件搜索目录解析到手机共享存储的 `/storage/emulated/0/Documents/Cubby/plugins`，插件设置目录位于应用私有 `files/cubby-home/.config/plugins`。
- 文档阅读、漫画中心、媒体播放器、图片相册、图片清理、Pixiv 同步和网易云后端加载成功；团体组网加载失败，日志为 `No module named 'Crypto'`。
- WebView 已实际请求手机本地 Flask 的壳页面、插件页面和 `/api` 接口，页面不再依赖电脑。

当前只安装了核心 Web 框架与 HTTP 客户端，不能据此认为所有媒体与文档功能可用。实际依赖核对时发现：

- Chaquopy 的 Python 3.15 包仓库没有可用 Pillow，切换到 Python 3.13 后只列出 Pillow 11.0.0，而开发依赖声明为 13.0.0；没有采用降级组合，APK 不包含 Pillow（它只保留在 `requirements-dev.txt` 供桌面测试夹具/对拍）。
- PyCryptodome 在仓库中只有 3.21.0，桌面依赖声明为 4.8.0；没有强装，团体组网因此缺少 `Crypto`。
- 加密、编码探测、Markdown 等其他依赖还没有纳入 Android 运行清单。Pillow 不属于 Android 运行清单，图像路径已改由下面的 Rust 库承担。

### 进程内 Rust 图像库

`native/bin/android` 的两个 `libcubby_image.so` 已打进 APK；Kotlin 把 `applicationInfo.nativeLibraryDir` 下的绝对路径交给引导器，`shell/backend/image_native.py` 用 ctypes 加载。运行时只传 `CUBBY_IMAGE_LIBRARY` 和包内适配器，不启动桌面 sidecar，`CUBBY_NATIVE_KERNEL` 仍为 `off`。

真机日志确认 `libcubby_image.so` 位于应用的 `lib/arm64/`，ABI 为 1，默认使用移动端预算。不安装 Pillow 的 APK 中直接调用六类操作全部成功：

- 320×200 JPEG 读取尺寸为 320×200；生成 128×80 JPEG 缩略图 1681 字节；dHash 为 `1c5b535353535b1c`。
- 同一 JPEG 条带重排得到可解码的 320×200 JPEG。
- 96×64、3 帧 GIF 转出 3 帧 WebP，GIF 的循环次数保留。
- 3 帧 64×48 ugoira PNG 序列转出 3 帧 WebP，帧时长按传入的 100/120/140 ms 编码。
- 直接调用返回的缓冲都由适配层复制后调用 `cubby_image_buffer_free` 释放。

Python 调用点已全部接入共享 ctypes 适配层 `shell/backend/image_native.py`，桌面与 Android 运行时均不再导入或回退 Pillow（桌面随包分发 `cubby_image_ffi.dll` / `libcubby_image_ffi.so`，sidecar `image_thumbnail` 协议保留）：

- `ThumbCache` 默认生成走 Rust（进程内库优先，否则桌面 sidecar `image_thumbnail`）；失败只记结构化日志/计数并返回 None，不写缓存，无 Pillow 回退；`THUMBNAIL_RENDER_VERSION=2`。
- 相册图片尺寸与旧散文件缩略图走 `dimensions` / `thumbnail`。
- 图片清理器 dHash 走 Rust，缓存版本从 2 经中间 3 升到 4，正式旧版 v2 与中间 Pillow/Rust 可能混用的 v3 缓存全部失效重算。
- Pixiv GIF 与 ugoira 转换使用 Rust；ugoira 的 C ABI 按帧路径输入，因此先把 ZIP 帧落到应用临时目录再编码。
- 漫画条带重排走 `reorder_strips`，不再先解码成 Pillow 图像；`save_image` 只把原始字节交给适配层并原子写 JPEG，GIF 仍原样写。
- Linux 窗口图标直接使用 `res/brand/png/cubby-blue-256.png`（冻结时在 `_MEIPASS` 下），不再运行时转码；pixiv 清理脚本改为纯标准库读文件头。

真机通过手机本地 Flask 的相册接口重新读取测试目录：5 张图片的尺寸均由 Rust 返回，`get_image_info` 返回 320×200，按需生成 GIF/PNG 缩略图成功，图片清理器 `similar_scan` 扫描 5 张且没有触发 Pillow 导入错误。完整的 Pixiv 下载、ugoira 网络流程和禁漫下载 E2E 尚未在手机上执行。

### 原生壳

在真机上验证过以下操作：

- 首次进入时一级抽屉展开一次；之后默认收起。抽屉列出文档阅读、团体组网、漫画中心、媒体播放器、图片相册和全局设置。
- 点击“文档阅读”后，Vue 路由切换到对应页面，原生顶栏标题、图标和底部标签随之切换。原生到网页的意图已从未送达的 `postWebMessage` 改为自定义事件。
- 点击“最近阅读”后，Vue 的当前视图实际变为 `recent`。
- 右上角齿轮向 Vue 发送 `runAction(settings)`，现有插件设置弹窗打开；“文档阅读”的设置弹窗可在原生顶栏与底栏之间的内容区操作。
- 一级抽屉底部的全局设置进入 `/settings`。原生壳隐藏底部插件栏，标题变为“设置”；设置分类在 WebView 内改为顶部横向滑动。
- “启动与窗口”显示 Android 专用的“启动时展开插件抽屉”。打开后系统偏好 `startup.openDrawerOnLaunch` 保存为 true；重启原生 Activity 后会展开抽屉。第一轮未保存是端口 18080 上旧后端进程未加载新字段，改用隔离端口后验证通过。

### 紧凑尺寸

初始原生壳沿用 Material 默认尺寸，在 369dp 宽手机上显得偏大。已调整：

- 顶栏 56dp → 52dp，标题 22sp → 18sp，副标题 11sp。
- 底部插件栏 50dp → 44dp，标签改为 13sp 自定义文字视图。
- 一级抽屉宽度 304dp → 288dp，标题 21sp。
- 这一轮先只缩小原生壳，网页内容尚未缩放；内容区缩放见下一段。

随后真机反馈只缩小原生壳仍不够：内容区在 369dp 宽时，小说、漫画和相册的卡片网格受共享 `160px` 最小列宽与页面内边距影响，实际可用宽度约 331px，只能排一列。现在 WebView 内容默认按 **85%** 显示，布局视口随之扩到约 434 CSS 像素，卡片网格实测从一列变成两列；原生壳仍保持独立的紧凑尺寸。缩放常量在 `ProbeActivity.CONTENT_SCALE`，壳高度乘以倒数补回被 `zoom` 缩掉的物理高度。这个缩放是整页视觉缩放，不是修改系统 DPI，也没有改变插件 CSS。

整页缩放还会让插件 iframe 内的 `100vh` 保持缩放前的高度：第一版内容框只占可用区域的 85%，底部出现一条原生背景。现在每个内容 iframe 加载后都会按同一倒数注入 `html, body, #app` 的高度补偿，滚动区域铺到原生底栏上沿；真机复测空状态背景与内容区一直延伸到导航栏，没有空隙。

### 系统返回

- 原生抽屉打开时，返回先关闭抽屉。
- 其余情况原生不直接退出，而是向 Vue 发送 `back` 意图并等待 `backResult`。
- Vue 依次处理：关闭插件设置弹窗、关闭 native 面板、执行当前插件可见的 `back` 动作、向内容文档派发可取消的 Escape（共享弹窗、灯箱、漫画阅读器按现有约定处理）、调用 Vue Router 返回上一条路由。
- 只有 Vue 报告未处理时原生才结束 Activity。

真机上已验证：打开文档阅读设置后按系统返回只关闭弹窗；从图片相册切到文档阅读后按系统返回回到图片相册，进程保持同一 PID；抽屉打开时按返回收起抽屉。

## 尚未完成

- 顶栏目前只把可见工具栏动作收进原生“更多”弹出菜单；主操作尚未按优先级直接排到顶栏，搜索还没有原生化，统一刷新（校验）仍待放入“更多”覆盖层。
- 底部栏只显示插件 `nav` 分组；图片相册的 Pixiv 扩展入口、播放器迷你 EQ 和扩展状态尚未接入原生。
- 插件设置和 native 面板仍是 WebView 内的覆盖层，不会盖住原生顶栏与底栏。返回已能关闭壳级设置和识别插件约定的 Esc；后续新插件应沿用可取消事件或明确上报返回是否已处理。
- 原生壳目前固定暗色紧凑样式，尚未跟随网页主题/强调色。
- Android 专用依赖尚未补齐：加密、编码探测等包仍缺失，团体组网不可用；真实 Android 本地媒体播放和后台播放还未验证。Rust 图像库已覆盖 Python 运行时图像路径，下载类 E2E 与多设备兼容性仍需后续验收。
