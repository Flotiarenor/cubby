# OmniBox Android 端方向：壳式运行与移动端适配

> 版本：**v0.1（方向草案）**
> 日期：2026-12-12
> 状态：**设计阶段**
> 关联文档：[开发文档](./development.md)、[主程序方向](./core-direction.md)

---

## 1. 目标

让 OmniBox 在 Android 手机上可用，达到三个目标：

1. **一键启动**：点开应用即进入 WebView 使用，不需要先在终端里起服务。
2. **代码可改**：后端与插件前端保留在手机可写目录，修改后重启应用或点重载即可生效，不重新打包。
3. **不做分发**：定位自用与个别设备，不进入应用商店。

明确不做：用 Kotlin 重写后端；把应用提交到 Play 等分发渠道。

---

## 2. 现状

- 现有形态是 Python 后端（Flask）+ Vue 3 壳前端（`shell/frontend`）+ 插件（`plugins/`）。
  `python main.py --web-only` 提供浏览器访问，`/api`、`/file`、`/thumbs` 由访问令牌保护。
- 已在 Android 的 Linux 环境（proot，免 Root）中验证：安装 `requirements.txt`、构建
  `shell/frontend/dist`、以 `--web-only` 启动后，手机浏览器访问 `127.0.0.1:18080`，
  8 个内置插件全部加载，页面与插件接口可用。
- 已确认 arm64 上可用的构建条件：JDK、Kotlin 编译器、`aapt2`、`apksigner`、`zipalign`；
  `android.jar`、R8（`d8`）可获取；Gradle 与 Android Gradle Plugin 的依赖源可达。
- 桌面侧专用依赖不适用于 Android：`pywebview` 需要桌面窗口，`pythonnet` 仅 Windows。

结论：**后端在手机上跑已经成立**，缺口只在「启动方式」和「窗口形态」。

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
  加入 `sys.path`，以 `main.py --web-only` 的方式启动 Flask；桌面式启动分支（`pywebview`
  建窗）不参与。
- **代码目录**：项目源码与 `plugins/` 放在手机可写目录（例如 `Documents/Projects/cubby`），
  不进 APK。`.config/` 与 `data/` 沿用现有规则，落在代码目录旁或应用数据目录。

### 4.2 迭代流程

1. 修改 `main.py`、`shell/backend/**`、`plugins/*/frontend/**`：重启应用或点重载。
2. 修改 `shell/frontend/**`（Vue 壳）：重新构建 `shell/frontend/dist`，再重载。
3. 修改 `requirements.txt`、升级 Python 或调整原生层：重新构建 APK。

日常只走 1、2 两步，APK 不参与。

### 4.3 为什么不做 Kotlin 重写

后端包含插件加载、媒体索引、缩略图、朗读、组网等大量 Python 逻辑，重写成本远高于收益；
前端本身是 Web 技术，WebView 已能承载。Kotlin 只补 WebView 缺的原生能力。

---

## 5. 约束与风险

| 项 | 影响 | 处理 |
| --- | --- | --- |
| 保活 | Android 会回收后台进程 | 前台服务 + 常驻通知 + 电池优化白名单 + 异常重启；不承诺永不退出 |
| 外部存储 | 代码放在共享存储需要「所有文件访问权限」 | 自用可接受；分发场景受限 |
| 依赖适配 | Chaquopy 无法提供 `pythonnet`、`pywebview` | 从 Android 依赖清单移除；其余包逐个确认可用性 |
| 启动耗时 | 内嵌运行时首次启动偏慢 | 接受；后续可评估延迟加载插件 |
| APK 体积 | 含 Python 运行时与依赖 | 约百 MB 量级，自用可接受 |
| 许可证 | Chaquopy 的许可条款影响使用条件 | 动手前核对，项目为 Apache-2.0 |
| 构建位置 | Chaquopy 构建依赖 Android SDK 与 Python 运行时下载 | 在桌面完成构建；手机只承担代码修改与重载 |
| 目录选择 | 现有后端目录浏览接口在手机上操作偏繁琐 | 先沿用；后续可在 Kotlin 侧接 SAF 选择目录再传给后端 |

---

## 6. 里程碑

- **M1 最小壳**：WebView 加载外部后端，验证 `127.0.0.1` 访问与令牌机制。
- **M2 内嵌运行时**：Chaquopy 启动外置项目代码，`plugins/` 全部加载。
- **M3 保活与重载**：前台服务、重载按钮、启动失败提示。
- **M4 移动端前端适配**：壳前端的响应式断点、触控尺寸与竖屏布局，在 Web 层完成，不依赖 Kotlin。
- **M5 可选**：PWA 与壳并存；文件选择接 SAF。

---

## 7. 待确认

- Chaquopy 当前版本与 Python 版本的支持范围，以及许可条款。
- `requirements.txt` 中的依赖在 Chaquopy 包索引里的可用性。
- 数据目录位置：应用私有目录与共享存储的取舍，涉及缩略图缓存与插件数据。
- 目录选择统一改为 SAF 后，现有桌面式目录浏览接口的保留方式。
