# 格子铺（Cubby）Android 端方向：壳式运行与移动端适配

> 版本：**v0.2（方向草案）**
> 日期：2026-12-17
> 状态：**原型验证中（见 [android/probe/README.md](../android/probe/README.md)；不纳入 2.0 发行产物）**
> 关联文档：[开发文档](./development.md)、[主程序方向](./core-direction.md)

---

## 1. 目标

让格子铺（Cubby）在 Android 手机上可用，达到三个目标：

1. **一键启动**：点开应用即进入 WebView 使用，不需要先在终端里起服务。
2. **代码可改**：后端与插件前端保留在手机可写目录，纯 Python 与静态前端修改后重启应用或点重载
   即可生效，不重新打包；依赖或原生层变更仍需重打包 APK。
3. **不做分发**：定位自用与个别设备，不进入应用商店。

明确不做：用 Kotlin 重写后端；把应用提交到 Play 等分发渠道。

---

## 2. 现状

- 当前代码是 Python 后端（Flask）+ Vue 3 壳前端（`shell/frontend`）+ 8 个内置插件（`plugins/`）。
  `python main.py --web-only` 提供浏览器访问，`/api`、`/file`、`/files`、`/thumbs` 受访问令牌保护：
  同源页面由 Cookie 自动携带，外部请求用 `X-Cubby-Token` 头。
- 用户数据根由 `shell/backend/paths.py` 的 `get_user_data_dir()` 一处解析，按顺序命中：
  `CUBBY_HOME` → 开发模式（项目根）→ 可执行文件旁的 `portable.txt` → 平台默认目录。
  `--user-data-dir` 会在 `main()` 开头写入 `CUBBY_HOME`；Android 启动器宜在启动 Python 前直接
  设置该变量，因为值在首次读取后缓存。内嵌解释器下 `is_frozen()` 为假，默认把 `.config/` 与
  `data/` 写在代码目录，Android 侧需在启动前用 `CUBBY_HOME` 指定目录。
- 桌面侧专用依赖不适用于 Android：`pywebview` 需要桌面窗口，`pythonnet` 仅 Windows。
  `requirements.txt` 目前无条件列出两者，Android 需要单独的依赖清单。`main.py` 已通过
  `_LazyWebView` 延迟导入 `pywebview`，`--web-only` 入口不再在加载时触发桌面窗口库导入。
- 已在 [android/probe/](../android/probe/README.md) 落地实验性原型并完成真机（MEIZU 22，Android 16 /
  arm64-v8a）与 AVD（Android 14 / x86_64）验证：Chaquopy 17.2.0 + CPython 3.15.0 + Flask +
  requests 与 Rust 图像库（`libcubby_image.so`，经 `shell/backend/image_native.py` ctypes 调用）
  打进 APK，从手机共享存储 `/sdcard/Documents/Cubby` 加载现有 `main.py` 与 `plugins/`，
  8 个内置插件中 7 个已在真机加载通过（仅 `group-mesh` 缺 `pycryptodome` 未加载）。该原型目前仅用于
  可行性验证与迭代，**不纳入 2.0 发行产物**。

结论：**路线 C 的核心链路（Kotlin 混合原生壳 + Chaquopy 内嵌 CPython 3.15 + 外置业务代码 + Rust
进程内图像库）已在真机跑通**，后续工作集中在补齐剩余原生扩展依赖、前台保活与重载、原生壳交互完善。

---

## 3. 路线对比

| 路线 | 后端位置 | 改代码后的成本 | 体验 | 主要代价 | 取舍 |
| --- | --- | --- | --- | --- | --- |
| A 浏览器 / PWA | 外部 Linux 环境 | 无需重打包 | 有浏览器地址栏等外壳 | 低 | 过渡可用 |
| B Kotlin WebView 壳，后端在外 | 外部 Linux 环境 | 无需重打包 | 接近应用，依赖外部进程常驻 | 中 | 备用 |
| C Kotlin 壳 + 内嵌 Python 运行时，代码外置 | APK 内嵌运行时，业务代码在手机目录 | 改代码重启即生效，依赖变更才重打包 | 接近应用，可做保活 | 一次性搭建 | **推荐** |
| D 内嵌完整运行时分发 | APK 内 | 每次重打包 | 独立应用 | 高 | 暂不做 |

路线 A 与 B 的差别只在窗口形态：B 省掉浏览器外壳，但后端仍要由外部环境拉起，应用离开
外部环境后只剩空白窗口。路线 C 把 Python 运行时随 APK 带上，业务代码留在手机上，
兼顾「一键启动」与「改代码不重打包」。路线 D 是发布级做法，与当前目标不符。

---

## 4. 推荐方案：壳式 APK（路线 C）

### 4.1 组成

- **混合原生壳**：Kotlin 宿主（`android/probe/app/src/main/java/dev/cubby/probe/ProbeActivity.kt`）
  绘制一级抽屉、顶栏、底部 `TabLayout` 插件栏并处理系统返回与 WebView 内容区；网页侧由
  `shell/frontend/src/core/native-shell.ts` 在 `native-shell` 模式下隐藏自身侧栏与顶栏，通过
  `cubbyNative` 与页面自定义事件双向同步路由、视图、动作与返回意图。后续再补前台服务保活与重载。
- **Python 运行时**：Chaquopy 把 CPython 3.15 与核心依赖打进 APK，并随 APK 打包进程内 Rust 图像库
  `libcubby_image.so`（由 `native/image-ffi/build_android.py` 构建）。应用启动时经
  `cubby_bootstrap.py` 把手机共享存储上的项目目录加入 `sys.path`，设置 `CUBBY_HOME` 为应用私有目录
  `files/cubby-home`，以 `main.py --web-only` 启动 Flask；入口的 `pywebview` 已通过 `_LazyWebView`
  延迟导入，桌面建窗分支不参与。真机已验证 7/8 个内置插件加载通过（`group-mesh` 待补 `pycryptodome`）。
- **代码目录**：项目源码与 `plugins/` 放在手机共享存储（如 `/sdcard/Documents/Cubby`），
  不进 APK。数据根按第 2 节处理：启动前把 `CUBBY_HOME` 设为应用私有目录（如
  `Context.getFilesDir()` 下的 `cubby-home`）；不设置时按开发模式落在代码目录，`.config/` 与
  `data/` 会和源码同处。`portable.txt` 只对冻结产物生效，Android 内嵌解释器形态不能用它决定数据落点。

### 4.2 迭代流程

1. 修改 `main.py`、`shell/backend/**`、`plugins/*/backend/**`：重启应用或点重载
   （只适用于纯 Python 代码；含原生扩展的依赖改动走第 3 步）。
2. 修改 `plugins/*/frontend/**`：重启或重载内容页即可；修改 `shell/frontend/**`（Vue 壳）：
   重新构建 `shell/frontend/dist`，再重载。
3. 修改 `requirements.txt`、升级 Python、调整原生层或加入含原生扩展的依赖：重新构建 APK。

日常只走 1、2 两步，APK 不参与。

### 4.3 为什么不做 Kotlin 重写

后端包含插件加载、媒体索引、缩略图、朗读、组网等大量 Python 逻辑，重写成本远高于收益；
前端本身是 Web 技术，WebView 已能承载。Kotlin 只补 WebView 缺的原生能力。

---

## 5. 约束与风险

| 项 | 影响 | 处理 |
| --- | --- | --- |
| 保活 | Android 会回收后台进程 | 前台服务 + 常驻通知 + 电池优化白名单 + 异常重启；不承诺永不退出 |
| 外部存储 | 代码放在共享存储需要「所有文件访问权限」；可写目录加载代码或原生扩展的限制需验证 | 自用可接受；优先应用私有目录，分发场景受限 |
| 依赖适配 | Chaquopy 无法提供 `pythonnet`、`pywebview`；`main.py` 的 `import webview` 已延迟导入 | `Pillow` 已移出 `requirements.txt`，仅保留在 `requirements-dev.txt` 作开发/测试 oracle；桌面与 Android 运行时图像统一经 `shell/backend/image_native.py` 调用 Rust C ABI（Android 加载 APK 内 `libcubby_image.so`，桌面加载随包 `cubby_image_ffi.dll`/`libcubby_image_ffi.so`，并保留桌面 sidecar `image_thumbnail`）。其余含原生扩展的包（如 `cryptography`、`keyring`）按 Android 专用清单逐个确认；见[原生内核 README](../native/README.md) 的「原生后端定位与图像能力方向」 |
| 数据目录 | 开发模式下数据根默认是代码目录，`.config/` 与 `data/` 会与源码混在一起 | 启动前把 `CUBBY_HOME` 设到应用私有目录；`portable.txt` 不适用 |
| 启动耗时 | 内嵌运行时首次启动偏慢 | 接受；后续可评估延迟加载插件 |
| APK 体积 | 含 Python 运行时与依赖 | 预计百 MB 量级（待实测），自用可接受 |
| 许可证 | Chaquopy 的许可条款影响使用条件 | 动手前核对；本项目为 Apache-2.0 |
| 构建位置 | Chaquopy 构建依赖 Android SDK 与 Python 运行时下载 | 在桌面完成构建；手机只承担代码修改与重载 |
| 目录选择 | 现有后端目录浏览接口在手机上操作偏繁琐 | 先沿用；后续可在 Kotlin 侧接 SAF 选择目录再传给后端 |

---

## 6. 里程碑

- **M1 最小壳**：已验证（`ProbeActivity.kt` + `shell/frontend/src/core/native-shell.ts` 混合原生壳，回环访问与令牌机制、系统返回、紧凑缩放均已真机通过）。
- **M2 内嵌运行时**：原型已验证（Chaquopy 17.2.0 + CPython 3.15 + Rust `libcubby_image.so` 启动外置代码，`main.py` 已用 `_LazyWebView` 延迟导入，7/8 插件真机加载通过；剩余 `group-mesh` 缺 `pycryptodome`）。
- **M3 保活与重载**：前台服务、重载按钮、启动失败提示（启动失败页已做，保活与重载待做）。
- **M4 移动端前端适配**：壳前端的响应式断点、触控尺寸与竖屏布局，以及原生壳跟随主题、原生搜索与扩展入口补齐。
- **M5 可选**：PWA 与壳并存；文件选择接 SAF。

---

## 7. 待确认

- Chaquopy 许可条款与本项目 Apache-2.0 的兼容性核对（Chaquopy 17.2.0 + CPython 3.15 技术路径已验证）。
- Android 专用依赖补齐：`pycryptodome`（解除 `group-mesh` 加载阻塞）、`cryptography`、编码探测、Markdown 等含原生扩展或未装包的可用性与版本对齐。
- 数据目录位置：应用私有目录与共享存储的取舍，涉及缩略图缓存与插件数据备份。
- 目录选择统一改为 SAF 后，现有桌面式目录浏览接口的保留方式。
- 前台服务保活、本地媒体播放/后台播放，以及下载类 E2E 在多设备上的兼容性验收。
