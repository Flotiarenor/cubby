# 格子铺（Cubby）Android 端方向：壳式运行与移动端适配

> 版本：**v0.2（方向草案）**
> 日期：2026-12-17
> 状态：**设计阶段**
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
  `requirements.txt` 目前无条件列出两者，Android 需要单独的依赖清单。
- `main.py` 在模块顶层 `import webview`，即使传 `--web-only` 也会在入口加载时导入；要移除
  `pywebview`，必须先把该导入推迟到建窗分支，否则 Android 上入口无法启动。
- 早先基于 dev 快照在 Android 的 Linux 环境（proot，免 Root）做过一次验证：安装
  `requirements.txt`、构建 `shell/frontend/dist`、以 `--web-only` 启动后，手机浏览器访问
  `127.0.0.1:18080`，8 个内置插件全部加载，页面与插件接口可用。这次验证早于 release/2.0 的
  改名、数据根与 Linux 窗口改动，**不能替代 release/2.0 上的重新验证**。
- 在 arm64 环境上确认可获取的构建条件：JDK、Kotlin 编译器、`aapt2`、`apksigner`、`zipalign`、
  `android.jar`、R8（`d8`），以及 Gradle 与 Android Gradle Plugin 的依赖源。

结论：**dev 快照上后端已能在手机上跑通**，release/2.0 需要按第 7 节重跑验证；缺口在
「启动方式」与「窗口形态」，以及 `pywebview` 的入口导入和 Android 依赖清单两处壳内调整。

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

- **Kotlin 壳**：单 Activity 承载 WebView，加载 `http://127.0.0.1:18080`；
  前台服务负责保活与异常重启；顶栏或设置里提供「重载」按钮，重载时停止后端线程、
  重新创建 WebView。
- **Python 运行时**：Chaquopy 把 CPython 与依赖打进 APK。应用启动时把手机上的项目目录
  加入 `sys.path`，以 `main.py --web-only` 的方式启动 Flask；入口的 `import webview` 改为
  延迟导入，桌面式启动分支（`pywebview` 建窗）不参与。Chaquopy 能否从 APK 外目录导入
  业务代码与插件见第 7 节待确认项。
- **代码目录**：项目源码与 `plugins/` 放在手机可写目录（例如 `Documents/Projects/Cubby`），
  不进 APK。数据根按第 2 节处理：启动前把 `CUBBY_HOME` 设为应用私有目录（如
  `Context.getFilesDir()`）；不设置时按开发模式落在代码目录，`.config/` 与 `data/` 会和源码同处。
  `portable.txt` 只对冻结产物生效，Android 内嵌解释器形态不能用它决定数据落点。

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

- **M1 最小壳**：WebView 加载外部后端，验证 `127.0.0.1` 访问与令牌机制。
- **M2 内嵌运行时**：Chaquopy 启动外置项目代码，处理入口的 `webview` 导入，`plugins/` 全部加载。
- **M3 保活与重载**：前台服务、重载按钮、启动失败提示。
- **M4 移动端前端适配**：壳前端的响应式断点、触控尺寸与竖屏布局，在 Web 层完成，不依赖 Kotlin。
- **M5 可选**：PWA 与壳并存；文件选择接 SAF。

---

## 7. 待确认

- Chaquopy 当前版本与 Python 版本的支持范围，以及 Chaquopy 的许可条款。
- `requirements.txt` 中的依赖在 Chaquopy 包索引里的可用性，尤其含原生扩展的包。
- Chaquopy 能否从 APK 外的可写目录导入业务代码与插件（含 `.pyc` 与原生扩展的限制），
  以及 Android 高版本对可写存储加载代码的限制；若不可行，代码外置的迭代方式需要调整。
- 在 release/2.0 上重跑 proot 验证：`--web-only` 启动、令牌机制、前端产物与 8 个内置插件的加载结果。
- 数据目录位置：应用私有目录与共享存储的取舍，涉及缩略图缓存与插件数据。
- 目录选择统一改为 SAF 后，现有桌面式目录浏览接口的保留方式。
