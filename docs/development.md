# 格子铺（Cubby）开发文档

> 本文件面向**开发者与贡献者**：架构、运行与调试、插件机制、打包与 CI。
> 面向使用者的介绍、下载与截图见仓库根目录的 [readme.md](../readme.md)。
> 内容原为仓库根目录 `readme.md`，移入 `docs/` 时仅调整了相对链接与入口。

**格子铺** 是一个轻量级、可扩展的桌面应用框架。它本身不包含媒体、文档等业务功能，业务能力由可插拔的插件提供；壳自身提供窗口、设置、更新检查、数据根与文件服务安全等基础能力。你可以像安装浏览器扩展一样，自由添加、移除功能模块。

---

## 特性

- **极简核心**：主程序仅提供窗口容器、插件管理与文件服务的路径安全，体积小巧。
- **完全解耦**：插件与主程序独立开发、独立构建，技术栈自由（前端可用 Vue、React 或纯 HTML）。
- **即插即用（重启后生效）**：将插件文件夹放入 `plugins/` 目录即可启用，删除即卸载，重启后生效。
- **轻量信任模型**：插件运行在独立 iframe 中，后端 API 通过命名空间隔离互不干扰；`permissions` 仅作知情明示、不做运行时强制——本地工具信任来自源码可见与自行安装，真正的隔离留给独立 runtime 进程（见 [主程序方向文档](./core-direction.md)）。
- **易于分发**：主程序可打包为便携目录/压缩包，插件可离线安装。
- **跨平台**：支持 Windows、Linux，并提供 Web-only 模式，可通过浏览器直接访问。
- **统一外观**：内置浅色/深色主题切换，支持自定义 CSS 变量级颜色配置，全插件自动同步。
- **页面骨架统一**：manifest 声明 `frontend.chrome` 的插件由壳的 `PluginChrome` 渲染品牌、导航、顶栏、搜索、状态与分隔条；内容 iframe 只装内容（`?content=1`），不再各自实现侧栏与工具栏。
- **轻量插件依赖**：插件可通过 `backend/libs` 携带纯 Python 依赖，无需安装进主 venv，删除目录即可卸载。
- **Companion 插件体系**：支持扩展注册、宿主内嵌、跨插件调用，便于在宿主内部集成清理/打标等增强功能。

---

## 架构概览

```mermaid
graph TB
    subgraph Container["PyWebView 桌面容器"]
        subgraph Shell["前端壳 — Vue 3 应用壳 (Shell)"]
            Nav["导航栏"]
            Chrome["PluginChrome<br/>品牌 / 导航 / 顶栏 / 搜索 / 状态 / 分隔条"]
            Iframe["内容 iframe（?content=1）"]
            Settings["PluginSettingsModal"]
            Native["NativePanel"]
        end
        Bridge["PyWebView JS Bridge"]
        subgraph Backend["后端壳 — Python 后端壳"]
            PM["PluginManager"]
            Flask["Flask 服务器"]
        end
    end

    Nav --> Chrome
    Chrome --> Iframe
    Settings -. "settings-saved" .-> Iframe
    Native --> Iframe
    Bridge --> Shell
    Bridge --> Backend
    PM --> Flask
```

- **前端壳**：Vue 3 + Vue Router，动态加载插件清单并生成导航和 iframe 路由。插件页面按 manifest 的 `frontend.chrome` 由 `PluginChrome` 渲染骨架，内容 iframe 只装内容；附属插件（image-cleaner / pixiv-sync）的 native 面板由壳的 `NativePanel` + `SchemaRenderer` 渲染。插件 iframe 默认离开即卸载、回来重新加载；在 manifest 里声明 `"keepAlive": true` 的插件保持存活（播放/朗读不中断、状态持续上报、首屏加载贵的那几类），切换时不受影响。
- **后端壳**：Python 插件管理器，负责插件的发现、依赖解析、加载和 API 聚合。
- **通信**：所有页面同源（`http://127.0.0.1`），插件前端可直接调用 `parent.pywebview.api` 访问后端方法；Web-only 模式下自动使用 HTTP API 桥接。
- **Web-only 模式**：可通过 `python main.py --web-only` 启动，无需桌面窗口，适合 Linux 服务器 / NAS / 浏览器访问。
- **插件**：每个插件是一个独立文件夹，包含 `manifest.json`、`backend/`（Python 代码）和 `frontend/`（静态网页资源）。插件可通过 `backend/libs` 携带纯 Python 依赖。
- **配置**：主程序配置位于 `.config/app.json`，插件设置自动持久化到 `.config/plugins/<插件名>.json`（git 忽略）。设置变更由 `save_settings()` 触发 `on_settings_changed()` 即时应用，壳再向内容页发 `settings-saved` 让页面重读，无需重启应用。

### 插件页面骨架与内容

插件页面不再各自实现品牌块、侧栏、导航、顶栏、搜索与状态栏：

- **页面骨架归壳**：manifest 的 `frontend.chrome` 声明品牌、导航、顶栏、搜索、状态与扩展入口；
  壳的 `PluginChrome.vue` 渲染骨架并持有侧栏分隔条。壳加载内容页时追加 `?content=1`。
- **内容页只装内容**：内容 iframe 保留业务 DOM（相册、书架、阅读器、播放舞台等），不得出现
  `.view-sub-sidebar`、`.view-toolbar`、`.sub-sidebar-brand`、`.obx-nav-item`；这些类与
  `.plugin-page` / `.plugin-chrome-sidebar` / `.plugin-toolbar` 都只在壳文档里。
- **设置弹窗归壳**：group-mesh、document-reader、manga-library、media-player 的顶栏「设置」
  打开壳的 `PluginSettingsModal`（schema 来自插件后端，保存后内容页收到 `settings-saved`）；
  image-viewer 的设置按目录作用域读写，仍由内容页的 `openSettingsModal()` 渲染。
- **搜索框归壳**：壳持有输入框并经 `cubby:query` 下发；内容页用 `cubby:chrome` 的
  `search.value` / `search.clear` 回填或清空，group-mesh 没有搜索。
- **native 面板归壳**：附属插件在 `get_extensions()` 里声明 `native: {url, title}`，壳的
  `NativePanel` 在宿主内容槽渲染逻辑页提交的 schema blocks；旧壳回落 `embedUrl` 整页内嵌。
- **统一刷新与 mini EQ 归壳**：`freshness` 控件由 `PluginChrome` 挂载；`status.kind = eq-text`
  且内容页上报播放中时，壳渲染四柱 EQ。
- **契约可验收**：`tools/plugin_ui_audit.py` 起真实壳逐插件检查上述骨架、内容页 chrome 标记、
  导航与标题同步、分隔条 hover 和控制台错误。

主题、组件与消息细节见 [插件页面架构](./plugin-page-architecture.md) 与
[插件 UI 统一设计参考](./plugin-ui-guide.md)。

### 设置页

- 左侧分类 + 右侧面板：外观（主题/圆角/导航栏宽度/各插件内边栏宽度/动效/13 项 CSS 变量颜色）、背景（壁纸与玻璃效果）、启动与窗口（首屏页面、启动全屏）、数据与缓存（数据目录、缩略图缓存占用与清空、统一刷新状态）、诊断（日志级别与日志目录、插件加载失败清单）、插件（已加载插件清单）、关于（版本/许可/项目主页/检查更新）。
- 插件设置项在插件页面里通过工具栏的「设置」按钮打开：声明 `frontend.chrome` 的插件由壳的 `PluginSettingsModal` 按该插件的 `settings_schema` 渲染（目录字段用壳内共享 `FolderPicker` 浏览与选择本机目录，「网络位置」入口由 `local_only` 决定是否显示），保存成功后壳向内容页发 `settings-saved`，内容页重读设置；image-viewer 仍由内容页的 `openSettingsModal()` 渲染（按目录作用域）。`image-cleaner` / `pixiv-sync` 的 native 设置也由这个壳弹窗接管（入口是 native 顶栏的「设置」动作）。

### 外观主题

- 通过 `document.documentElement` 上的 `data-theme="dark"` / `data-theme="light"` 属性切换主题。
- 设置页的「外观」段（`icon:palette`）提供浅色/深色切换 + 13 项 CSS 变量颜色自定义（下拉框选择预设色）、界面圆角、导航栏宽度、各插件内边栏宽度与动效开关。
- 自定义颜色通过 `data-custom-colors` 属性 **自动同步到所有插件 iframe**，插件前端的 CSS 变量实时更新。

### 全屏联动

视频播放器等需要全屏的插件可通过设置 `parent.document.documentElement` 的 `data-video-fullscreen` 属性隐藏导航栏，Shell 端通过 MutationObserver 监听并自动处理。

---

## 快速开始

### 环境要求

- Python 3.15（`requires-python = ">=3.15,<3.16"`；3.11 / 3.12 已停止支持）
- Node.js 24+（Vite 8 要求至少 20.19 / 22.12；构建与 CI 统一使用 24）
- npm 10+
- Windows：PowerShell 5.1+；打包发布另需 Rust（`rustup` / `cargo`，按 `native/rust-toolchain.toml` 构建原生内核与图像库）
- Linux：bash / Python 3.15 venv；桌面窗口编译 PyGObject 需 `libgirepository-2.0-dev`；打包发布另需 Docker（在 `python:3.15-slim-trixie` 容器内构建内核与图像库）

### Windows 一键安装与运行

项目提供了 `deploy.ps1` 脚本，可自动完成虚拟环境创建、Python 依赖安装以及前端壳的构建。环境与依赖的统一入口为 `setup-venv.ps1`（`deploy.ps1` 及发布构建脚本都会复用该入口，不再各自内联依赖管理）。

```powershell
git clone https://github.com/Flotiarenor/Cubby.git
cd Cubby
.\deploy.ps1
```

如需单独准备 Python 环境（或使用交互式 pip 管理台）：

```powershell
.\setup-venv.ps1 -Install     # 非交互：确保 venv 并安装 requirements.txt（运行时依赖）
.\setup-venv.ps1 -Install -Dev # 再加装 requirements-dev.txt（ruff / pyright / pyinstaller）
.\setup-venv.ps1              # 交互式 pip 管理台
```

> 依赖分为两层：`requirements.txt` 是手写的**运行时**依赖声明，`requirements-dev.txt`
> 是开发/构建工具。发布脚本会把当前打包机的 `pip freeze` 快照写到
> `requirements.lock.txt`（仅供审计，不会覆盖依赖声明）。

### Linux 运行（桌面窗口 / Web-only）

```bash
git clone https://github.com/Flotiarenor/Cubby.git
cd Cubby

bash setup-venv.sh           # 统一环境入口：创建 venv + 安装依赖

# 桌面窗口：系统提供 GTK 3 与 WebKitGTK 的 typelib，venv 里要有 gi（PyGObject）。
# Debian/Ubuntu 一条装齐系统侧；编译 PyGObject 还要开发包与 ninja。
sudo apt install gir1.2-gtk-3.0 gir1.2-webkit2-4.1 \
  libgirepository-2.0-dev libcairo2-dev pkg-config python3-dev build-essential ninja-build
venv/bin/pip install "PyGObject==3.58.2"

cd shell/frontend
npm ci                       # 按 package-lock.json 安装（可复现）
npm run build
cd ../..

venv/bin/python main.py              # 桌面窗口（pywebview 的 GTK 后端）
venv/bin/python main.py --web-only   # 只起 HTTP 服务
```

Fedora / Arch 的 typelib 包名按启动日志里的提示（`gtk3 webkit2gtk4.1` / `webkit2gtk-4.1`），
PyGObject 同样先装好各发行版的开发包再 `pip install`。

窗口后端在启动时探测：`main.py` 的 `_probe_window_backend()` 找不到 `gi` 或 WebKit2
4.1/4.0 的 typelib 时判定不可用，`_resolve_startup_route()` 改走 `--web-only`，日志打印
`[Cubby] 桌面窗口不可用: <原因>；已退回 --web-only: http://<host>:<port>` 与上面那条安装
命令，浏览器打开同一个地址即可；显式加 `--web-only` 时不做探测，只是少了这条降级日志。
服务器、容器与 CI 没有显示会话，直接用 `--web-only`；要验证窗口真能建起来，用 `xvfb-run`
起一次并设 `CUBBY_WINDOW_SMOKE_MS`（窗口显示后自动关窗），以日志里的
`[Cubby] 桌面窗口已创建` 为准。

`--web-only` 模式下浏览器访问：

```text
http://127.0.0.1:18080
```

> **访问令牌**：`/api`、`/file`、`/thumbs` 等数据路由受令牌保护。令牌在首次启动时
> 自动生成并持久化到 `.config/auth_token.txt`（重启不变）。浏览器页面会自动种下
> HttpOnly Cookie，无需手动处理；外部脚本 / curl / nginx 注入请携带请求头：
>
> ```bash
> curl -H "X-Cubby-Token: $(cat .config/auth_token.txt)" \
>      -X POST http://127.0.0.1:18080/api/system_get_config
> ```
>
>
> 请勿将令牌文件与端口暴露到不受信任的网络；需要公网访问时务必经 nginx 等
> 反代并自行加一层 HTTPS + 访问控制。
>
> **错误处理与调试**：401/403/404 统一由壳内 `/status` 视图展示（错误卡片 + 重试，
> 浏览器直接访问错误 URL 也会自动跳转）；`/health` 返回 `200 {"status":"ok"}` 供探活。
> 以 `python main.py --web-only --status-debug` 启动后，`/status` 会显示状态调试面板
> （健康检查 / API 鉴权演示）；一键调试环境见 `python tools/debug/debug_status_pages.py`。

### 运行与数据目录

用户数据根由 `shell/backend/paths.py` 的 `get_user_data_dir()` 一处解析，命中即停：

| 情形 | 数据根 |
| --- | --- |
| 环境变量 `CUBBY_HOME`（`USER_DATA_DIR_ENV`）非空 | 该变量的值；启动参数 `--user-data-dir` 等价于设置它 |
| 从源码运行（开发模式，`is_frozen()` 为假） | 项目根目录：`.config/`、`data/` 就在仓库里（`.gitignore` 已忽略），调试时直接看得见 |
| 打包产物 + 可执行文件旁存在 `portable.txt`（`PORTABLE_MARKER`） | 可执行文件所在目录；目录不可写时退回默认根并记一条告警 |
| 其余打包产物（安装版） | Windows `%LOCALAPPDATA%\Cubby`；Linux `$XDG_DATA_HOME/cubby`，未设置时 `~/.local/share/cubby` |

要点：

- **安装目录只放只读资源**。打包后内置插件与前端产物从 `_MEIPASS` 读，用户数据写到
  数据根；因此升级只替换程序，不需要搬 `.config/` 与 `data/`。设计理由与取舍见
  [安装与更新](./install-and-update.md)。
- **数据根下的布局**：`.config/`（`app.json`、`shell.json`、`auth_token.txt`、
  `principals.json`、背景图库 `backgrounds/`、插件设置 `plugins/`、WebView 的 `webview/`、
  日志 `logs/`）、`data/`（`data_root` 指向的索引与缓存，默认 `./data`）、`updates/`
  （检查更新的下载临时区）、`plugins/`（用户自装插件，优先级高于内置插件）。
- **`CUBBY_HOME` 是进程级覆盖**：值在 `get_user_data_dir()` 首次调用时读入并缓存，
  之后改环境变量不生效；`main()` 把它放在最前面处理。多实例与浏览器用例都靠它隔离，
  见 `tests/harness/app_instance.py`。
- **便携是显式声明**：只有在冻结产物旁放了 `portable.txt` 才把数据放在程序目录，
  不由"目录是否可写"推断。

### 安装插件

1. 将插件文件夹放入项目根目录下的 `plugins/` 目录。
2. 重启应用，插件将自动出现在导航栏中。
3. 打包版把插件放进数据根下的 `plugins/`（跨版本保留）；便携模式下它就是可执行文件
   旁的 `plugins/`。

### 配置文件

主程序配置位于数据根下的 `.config/app.json`（缺键按默认值补齐，端口写成字符串也会被归一成整数）：

```json
{
  "server": {
    "host": "127.0.0.1",
    "port": 18080,
    "trusted_hosts": []
  },
  "directories": {
    "data_root": "./data"
  }
}
```

旧版本的 `.config/app.yaml`（以及更早的 `<用户数据目录>/config.yaml`）会在首次启动时自动
转存为 `app.json`，旧文件改名为 `<原文件名>.migrated` 保留；转存失败时保留旧文件、本次使用
默认值，下次启动再试。

插件设置自动保存到 `.config/plugins/` 目录，修改后无需重启应用即可生效。

## 插件开发

完整的插件开发指南请参阅 [插件开发文档](./plugin-guide.md)。
该文档包含插件结构、`manifest.json` 规范、后端与前端开发示例、调试技巧以及最佳实践。

快速起步：运行 `python tools/new_plugin.py my-tool` 一键生成插件骨架（模板见 `tools/examples/hello-world`）。

插件生态方向（Companion 插件 / 独立运行环境）见
[主程序方向文档](./core-direction.md)。

---

## 打包发布

### Windows

前置：Python 3.15、Node.js 24+、Rust（`rustup` / `cargo`，脚本按 `native/rust-toolchain.toml` 安装固定工具链并构建原生内核与图像库）。

```powershell
powershell -ExecutionPolicy Bypass -File docs/Releases/build-release.ps1
```

- 会自动构建前端与原生内核/图像库（`tools/build_native.py`）
- 自动通过 `setup-venv.ps1 -Install -Dev` 准备虚拟环境与依赖（含 PyInstaller），再用项目 venv 的 Python 执行 PyInstaller
- 输出到 `docs/Releases/`，并执行 `tools/check_build_tree.py` 与产物内内核直跑冒烟

### Linux

前置：Python 3.15、Node.js 24+、Docker（内核与图像库在 `python:3.15-slim-trixie` 容器内构建）、`libgirepository-2.0-dev` 等 PyGObject 编译依赖。

```bash
bash docs/Releases/build-release.sh
```

- 会自动构建前端，并在 `python:3.15-slim-trixie` 容器内构建原生内核与图像库
- 自动通过 `setup-venv.sh --dev` 准备虚拟环境与依赖（含 PyInstaller 与 `PyGObject==3.58.2`），再用项目 venv 的 Python 执行 PyInstaller
- 输出到 `docs/Releases/Cubby/`，并生成 `Cubby_日期.tar.gz`，随后执行 `tools/check_build_tree.py` 与产物内内核直跑冒烟

> 构建脚本与部署脚本共享统一环境入口（`setup-venv.ps1` / `setup-venv.sh`），依赖管理不再各自内联。

---

## 持续集成与发布

仓库已配置 GitHub Actions，推 tag 即可自动产出双平台安装包：

| 工作流 | 触发 | 作用 |
| --- | --- | --- |
| `ci.yml` | 每次 push / PR（纯文档改动只跑 `changes` + `docs`；`android/**` 与桌面 `code` 分离） | ruff、pyright（`main.py shell tools plugins` 零错误）、插件规范与后端分层、打包规则、版本一致性、图标与品牌资源校验（`build_icons.py` / `build_brand.py`）、`native`（Rust fmt/clippy/test）、核心单测（`test`×2，Windows + Linux Python 3.15）、插件矩阵测试（`plugin`）、前端转义门禁与构建、`shell-e2e`（无头 Chrome 冒烟）、`kernel-e2e`（三平台真实解码）；PyInstaller 打包冒烟只在 push `main` / 手动触发时跑 |
| `package-smoke.yml` | 打包相关文件变动 | 真实跑一遍 PyInstaller 并校验产物内容 |
| `release.yml` | 推送 `v*` tag（tag 指向提交须在 `main` 上） | 校验版本 → 双平台构建 → 创建**草稿** Release 并上传产物与 `.sha256`，人工 Publish 才公开 |

本地一键跑全部门禁：

```powershell
.\venv\Scripts\python.exe -m ruff check .
.\venv\Scripts\python.exe tools/check_version.py
.\venv\Scripts\python.exe tools/check_plugins.py
.\venv\Scripts\python.exe tools/check_plugin_layering.py
.\venv\Scripts\python.exe tools/build_icons.py --check
.\venv\Scripts\python.exe tools/build_brand.py --check
.\venv\Scripts\python.exe tools/check_packaging.py
.\venv\Scripts\python.exe tools/check_npm_audit.py
.\venv\Scripts\python.exe tools/check_private_paths.py
.\venv\Scripts\python.exe tools/check_tests.py
.\venv\Scripts\python.exe tools/check_docs.py
.\venv\Scripts\python.exe -m pyright main.py shell tools plugins
.\venv\Scripts\python.exe -m unittest discover -s tests
.\venv\Scripts\python.exe tools/shell_e2e_smoke.py
node tools/check_frontend_escape.cjs
```

版本号唯一来源是 `pyproject.toml` 的 `[project].version`，`shell/frontend/package.json` 与
`package-lock.json` 里的两处副本必须与之一致，tag 必须写成 `v<version>`（不一致时发布流程会在第一步失败）。

完整说明（门禁细节、打包链路、收紧路线、已知待办）见
[CI、打包与发布文档](./ci-and-release.md)。

---

## 许可证

本项目基于 **Apache License 2.0** 开源。许可全文见 [LICENSE](../LICENSE)，版权声明见 [NOTICE](../NOTICE)；
被包含进仓库源码的第三方作品及其许可见 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。
源码文件头的署名统一使用下面的样板：

```
Copyright 2026 Flotiarenor

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

 http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```

---

## 贡献

欢迎提交 Issue 和 Pull Request！请确保遵循项目的代码规范，并通过现有测试。

---

## 联系方式

- 项目主页：[https://github.com/Flotiarenor/Cubby](https://github.com/Flotiarenor/Cubby)
- 问题反馈：[Issues](https://github.com/Flotiarenor/Cubby/issues)
