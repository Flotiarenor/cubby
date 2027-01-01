# CI、打包与发布

本文说明格子铺（Cubby）的质量门禁、打包链路与发布流程，以及"下一步该怎么收紧"。
配套改动见同批提交；命令都在本机 Windows + venv 环境实测过。

---

## 1. 门禁一览

| 门禁 | 命令 | 现状 |
| --- | --- | --- |
| 静态检查（全量） | `python -m ruff check .` | **0 错误**（硬门禁） |
| 插件规范 | `python tools/check_plugins.py` | **exit 0**（硬门禁） |
| 插件后端分层 | `python tools/check_plugin_layering.py` | **exit 0**（硬门禁；禁 Mixin 切分 R1、文件行数上限 R2、只有 manifest 声明的入口可加载兄弟模块 R3。豁免机制按插件生效：`--allowlist-dir` 指向的目录里放 `<插件名>.txt` 即该插件不被拦，删掉才正式受约束，豁免文件过期本身是错误。8 个插件已全部完成组件化，当前没有豁免文件。形态与迁移步骤见 [plugin-backend-layout.md](plugin-backend-layout.md)） |
| 打包规则（spec/收集） | `python tools/check_packaging.py` | **exit 0**（硬门禁） |
| 第三方许可聚合一致性 | `python tools/build_licenses.py --check` | **OK**（硬门禁；`licenses/THIRD_PARTY_LICENSES.txt` 必须与 `licenses/{python,rust,wintun}/` 原始许可一致） |
| 原生内核构建（条件门禁） | `python tools/build_native.py` / `python tools/build_native.py --check` | 构建工具 / 条件门禁：日常提交前清单不含它；改 `native/**`、`tools/build_native.py`、`shell/backend/native_platform.py`、`licenses/**`、`LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md` 或打包流水线 / 需要验证 Rust 产物时调用。`--check` 校验产物存在且 `--version` 的协议主版本为 1 |
| 版本一致性 | `python tools/check_version.py` | **exit 0**（硬门禁） |
| 测试文件可运行性 | `python tools/check_tests.py` | **exit 0**（硬门禁；`tests/test_*.py` 必须能被 unittest 收集到用例，手工脚本统一放 `tools/debug/`） |
| 文档引用一致性 | `python tools/check_docs.py` | **exit 0**（硬门禁；每个 `AGENTS.md` 反引号里的名字/路径、围栏命令里的路径、Markdown 链接都必须还存在。插件界面文档只查后两类，理由见脚本头部） |
| 本地隐私门禁 | `python tools/check_private_paths.py` | **开发机硬门禁，不进入 CI**：runner 没有本地配置，必然 SKIP。见 §1.1 |
| 类型检查（内核 + 插件） | `python -m pyright main.py shell tools plugins` | **0 错误**（硬门禁；覆盖内核与全部插件的后端） |
| 类型检查（测试） | `python -m pyright tests` | **本地按需**；仍是基线，不进 CI（见 §6） |
| 单元测试 | `python tools/plugin_ci.py --core` + `--plugin <name>` | **failures=0 / errors=0**（硬门禁；CI 按插件矩阵拆分，见 §2；本地仍可跑全量 `unittest discover`） |
| 浏览器冒烟（壳交互） | `python tools/shell_e2e_smoke.py` | **14 条用例通过 / 0 跳过**（硬门禁；CI 的 `shell-e2e` job 跑同一条：真实壳 + 无头 Chrome，跑壳整体链路（导航渲染 / iframe 挂载 / 生命周期通知 / 控制台错误）与分隔条（侧栏拖动逐帧跟随 / 落盘 / 把手占位）两条用例。缺 selenium / Chrome / 已构建的 `shell/frontend/dist`、有用例被跳过、用例数少于预期，一律以非 0 退出 —— 跳过不算通过。其余 7 个 `*_e2e.py` 不进 CI） |
| 原生内核真实解码（`kernel-e2e`） | `python tools/debug/kernel_session.py --bin native/bin/<platform-key>/cubby-kernel[.exe] --samples <真实样本目录> --no-generate --expect-frame`（无解码器平台用合成样本 + `--expect-no-decoder`） | CI 的 `kernel-e2e` 三条 matrix：Windows 用 `choco install ffmpeg` + 真实 H.264 样本 `--expect-frame`；Linux with-gstreamer 装 `ffmpeg` 与 GStreamer 运行时插件后 `--expect-frame`；Linux no-gstreamer 在 `python:3.15-slim-trixie` 干净容器内先断言 `ldconfig -p`/`dpkg -l` 无 GStreamer，再以 `DISPLAY=` 跑 `--expect-no-decoder`。ffmpeg 这里仅用于生成真实测试样本（测试夹具），不进入产品运行时。合成 `sample.mp4` 不能验证解码，旧 `--expect-no-decoder` 在 Windows 不再适用；断言失败即 job 失败，不使用跳过 |
| 运行时禁止 print | `python -m unittest tests.test_no_print_in_runtime` | 通过（硬门禁） |
| 前端转义一致性 | `node tools/check_frontend_escape.cjs` | **OK**（硬门禁） |
| 前端依赖漏洞 | `python tools/check_npm_audit.py` | **OK**（硬门禁；脚本内固定官方 registry，见下） |
| 前端类型+构建 | `npm --prefix shell/frontend run build` | 通过（硬门禁） |
| 图标 sprite 一致性 | `python tools/build_icons.py --check` | **OK**（硬门禁；校验 `res/icons/icons.svg` 与 `res/icons/icon_data.json` 同步，且模板/manifest 引用的图标全部已冻结） |
| 图标与安装器图一致性 | 本地 `python tools/build_brand.py --check`（图标比像素、向导图比字节）；CI lint 跑 `--check-icons`（逐像素）与 `--check-banners`（形态：存在 / 可解码 / 尺寸） | **OK**（硬门禁；`res/brand/` 主图标与 `docs/Releases/installer-*.png` 都要与 `tools/build_brand.py` 及 `res/brand/source/` 母版对得上。为什么图标比像素不比字节：PNG 由 zlib 压缩，同一份 pillow 在不同发行版里链的 zlib 版本不同，压缩流就不同而解码像素完全一致 —— 逐字节会在 runner 上整批误报。为什么 CI 不比对向导图内容：向导图里的中文用 `C:/Windows/Fonts` 的系统字体渲染，runner 上没有那套字体、Windows Server 镜像的字体版本也与开发机不同，同一份脚本渲染出的像素会不同 —— 内容比对只在生成它们的机器上有意义，因此留在本地 `--check`；CI 的 `--check-banners` 只查存在/可解码/尺寸三档 DPI） |
| 打包冒烟 + 产物校验 | `python tools/check_build_tree.py <dist>/Cubby --expect-exe <Cubby.exe|Cubby|Cubby.bin>`；随后 `python tools/debug/kernel_session.py --bin <dist>/Cubby/native/bin/<platform-key>/cubby-kernel[.exe] --samples <临时目录>` 直跑内核 | 通过（硬门禁；CI 里只在 push main / 手动触发 / 打包路径变更时跑。所有打包入口都直跑产物内内核；`--app-url` 应用侧冒烟只加在已有壳启动步骤的入口：`release.yml` Windows 与 `release.yml`/`package-smoke.yml` 的 Linux `debian:13` web-only 步骤） |

> `unittest` 这一行里包含插件前端的脚本契约用例：`tests/test_*_js.py` 包装器调用
> `tests/js/*.mjs`（无 node 时自动 skip），覆盖 `image_viewer_app_split` /
> `media_player_app_split` / `plugin_asset_contract`（8 个插件前端的资源契约）/
> `shell_folder_picker` / `image_viewer_roots_list` / `image_viewer_extension_view` /
> `shell_settings_form` / `image_cleaner_scan`。
>
> 本机 Linux 实测 `skipped=70`，都属"环境不具备时条件跳过"，不是门禁失效：
> 其余 7 个浏览器 e2e（需 selenium + Chrome，见 `requirements-e2e.txt`）、
> Windows 专属（DPAPI、NTFS 大小写、`\\?\` 扩展前缀、netease-music 的 `.cmd` shim）、
> 无系统离线音色时的 TTS 用例。
>
> 例外是壳交互那两条：`tests/test_shell_browser_e2e.py`（壳整体链路）与
> `tests/test_splitter_browser_e2e.py`（分隔条 / 侧栏拖动）由 `tools/shell_e2e_smoke.py`
> 在 CI 的 `shell-e2e` job 里跑，且**被跳过即失败**。它们验的是"接口有数据、导航不渲染""拖动
> 全程宽度不动、松手才跳一次"这类只有真实浏览器能发现的回归（历史缺陷：接口返回
> 4 个插件，界面显示「暂无插件」，控制台无任何报错）。`unittest` 对这类用例的判定是
> `OK (skipped=7)`、退出码 0 —— 门禁看起来在跑，实际一条都没验证，所以入口只认
> "跑过、且 0 跳过"。

本地一次性跑全部（PowerShell）：

```powershell
$py = ".\venv\Scripts\python.exe"
& $py -m ruff check .
& $py tools/check_plugins.py
& $py tools/check_plugin_layering.py
& $py tools/build_icons.py --check
& $py tools/build_brand.py --check
& $py tools/build_licenses.py --check
& $py tools/check_packaging.py
& $py tools/check_version.py
& $py tools/check_tests.py
& $py tools/check_docs.py
& $py tools/check_npm_audit.py
& $py tools/check_private_paths.py
& $py -m pyright main.py shell tools plugins
& $py -m unittest discover -s tests
& $py tools/shell_e2e_smoke.py    # 真实浏览器冒烟：需 Chrome + requirements-e2e.txt，CI 的 shell-e2e job 跑同一条
node tools/check_frontend_escape.cjs
```

### 1.1 本地隐私门禁（`tools/check_private_paths.py`）

拦的是"把开发机上的东西提交上去"：本地运行期配置（`.config/plugins/*.json`、`.config/app.json`、
`.config/auth_token.txt`、`data/group-mesh/identity/*.json`）**不在 git 里**（`.gitignore` 覆盖），
但里面的真实路径与令牌很容易在写文档、注释、用例时被顺手复制进去，而这类改动其它门禁完全
看不见（ruff 不扫字符串，`check_plugins` 只看插件契约，打包规则只查数据收集）。

判定：从本机配置提取三类词条，再逐个在 `git ls-files` 的文本文件里找 ——

1. **绝对路径**（含各级父目录与后缀），比较前统一 `\`→`/`、去掉分隔符、小写化，
   因此 `D:\图库`、`D:/图库`、`D:\\图库` 命中同一条词条；回环地址/主机名这类通用值不算词条；
2. **密钥值**：键名匹配 `token|secret|password|api_key` 且长度 ≥ 6 的字符串值，以及
   `auth_token.txt` 的整份内容（按原文匹配）；占位符形状（`SECRET-TOKEN`、`<your-key>`）不算；
3. **用户名**：`%USERPROFILE%` 最后一段，只在路径上下文（`users/<名字>`）里算命中。

实测价值：实装当天用它扫出 8 处真机路径（本文档、一份插件设计文档、
`plugins/group-mesh/backend/shares.py` 的注释、以及 3 个用例文件），全部改成 `D:\…` 占位。
已知边界：按**行文本**比对，把路径拆成多段字符串拼接后检测不到（用例把这条边界固化了）。

> 它只在开发机运行，不再占用 CI：runner 上没有本地配置，必然打印 `SKIP` 并以 0 退出，
> 那个步骤永远不会失败。脚本本身仍由 `tests/test_check_private_paths.py` 和本地提交前
> 检查覆盖，语法/导入错误不会因为不进 CI 而漏掉。

> `check_npm_audit.py` 为什么不能用一句 `npm audit` 代替：本机 `npm config get registry`
> 指向 npmmirror，而它**不实现 audit 端点**，直接跑得到的是
> `[NOT_IMPLEMENTED] /-/npm/v1/security/* not implemented yet` —— 工具在跑、结论为空，
> 这个仓库因此从来没检查过前端依赖漏洞（实装当天查出 5 条）。脚本内部固定
> `--registry=https://registry.npmjs.org`，不依赖使用者配置；registry 不可达时跳过而非判失败。
> 例外机制登记在 `tools/check_npm_audit.py` 的 `ACCEPTED`（当前已清空为 `{}`，旧例外随 Vite 8 升级移除）；**登记项会自动过期**：上游修好后不删，
> 门禁会因为它"已不在报告里"而报错。

---

## 2. 工作流

### `ci.yml` —— 每次 push / PR 都启动；纯文档改动只跑 `changes` + `docs`

| job | runner | 内容 |
| --- | --- | --- |
| `changes` | ubuntu | 变更集判定：算出这次只动了文档、只动了 Android 探测工程（`android/**`）还是动了桌面代码，其余 job 靠它的输出决定跑不跑 |
| `plugins` | ubuntu | 从 `plugins/*/manifest.json` 读出插件名，输出 JSON 矩阵；不维护第二份插件清单 |
| `lint` | ubuntu | ruff + 插件规范 + 插件后端分层 + 打包规则 + 第三方许可聚合 + 版本一致性 + 图标 sprite + 应用图标一致性（`build_brand.py --check-icons`，逐像素、不读字体、不比字节）+ 安装器向导图形态（`--check-banners`：存在 / 可解码 / 尺寸）+ 测试文件可运行性 + 文档引用一致性 |
| `docs` | ubuntu | **只在变更集含 `.md` 时跑**：文档引用一致性（`tools/check_docs.py`） |
| `typecheck` | windows | pyright 内核 + 全部插件（零错误硬门禁） |
| `native` | windows + ubuntu | 内核 Rust 质量门禁：`cargo fmt --check`、`cargo clippy --all-targets -- -D warnings`、`cargo test --locked`；不装 GStreamer 开发包，构建通过即证明内核没有构建期 GStreamer 硬链接 |
| `test` | windows py3.15；ubuntu py3.15 | 共享测试（`tools/plugin_ci.py --core`，不含插件专属测试）；安装 `requirements-dev.txt`（含仅测试用的 Pillow 夹具），并运行 `test_no_pillow_runtime.py` 静态 AST + 屏蔽 PIL 导入的动态门禁 |
| `plugin` | windows + ubuntu，py3.15 | **每个插件一条 job**：`tools/plugin_ci.py --plugin <name>`；安装 `requirements-dev.txt` 供 Pillow 夹具/对拍使用（运行时不导入 Pillow）；失败直接落到插件名 |
| `frontend` | ubuntu | 转义门禁 + `npm ci` + `vue-tsc --noEmit` + `vite build` |
| `shell-e2e` | ubuntu | 真实浏览器冒烟：构建前端后跑 `tools/shell_e2e_smoke.py`（真实壳 + 无头 Chrome，壳整体链路 + 分隔条，共 14 条用例）；缺环境或有用例被跳过都判失败 |
| `kernel-e2e` | windows + ubuntu（3 条 matrix：windows / linux-with-gstreamer / linux-no-gstreamer） | 真实平台解码：按 `native/rust-toolchain.toml` 装固定 Rust、`tools/build_native.py` 构建内核（no-gstreamer 在 `python:3.15-slim-trixie` 干净容器内构建）；Windows `choco install ffmpeg`；with-gstreamer 装 `ffmpeg` 与 `gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav`（ffmpeg 仅用于生成真实测试样本）；先由 `kernel_session.py` 合成构造补齐 17 种样本，再把 `sample.mp4` 覆盖为 ffmpeg 生成的真实 H.264，Windows/with-gstreamer 跑 `--samples <目录> --no-generate --expect-frame`，no-gstreamer 先断言 `ldconfig -p`/`dpkg -l` 无 GStreamer 再以 `DISPLAY=` 跑 `--expect-no-decoder`；断言失败即 job 失败，不使用跳过。`package` 的 `needs` 不纳入本 job |
| `package` | windows + ubuntu | 真实跑「安装固定 Rust → `tools/build_native.py`（Linux 在 `python:3.15-slim-trixie` 容器内）→ PyInstaller → `check_build_tree.py` → `kernel_session.py --bin` 直跑」；**只在 push `main` / 手动触发时跑**（日常 push 由 `package-smoke` 按路径兜底，产物仅作 artifact；`ci.yml` 的 `--expect-exe` 为 `Cubby.exe` / `Cubby.bin`） |

**真实浏览器门禁的依赖从哪来**（`shell-e2e`）：

- 浏览器用 runner 自带的 Google Chrome；`tools/shell_e2e_smoke.py` 按 `chrome` /
  `google-chrome` / `chromium` 依次定位，Linux 上必要时把可执行文件以 `chrome` 的名字挂进
  `PATH`（`tests/harness/browser_binary.py` 的判据只认这个名字，Linux 的浏览器叫 `google-chrome`）。
- 驱动由 Selenium Manager 解析：优先本地与 `~/.cache/selenium`（job 用 `actions/cache` 缓存，
  镜像里的 Chrome 升级后缓存不匹配时 Manager 会自己重下），版本对得上就不联网。
- 拿不到浏览器或驱动时**不会跳过**：缺 selenium / Chrome / 前端产物以 `2` 退出，e2e 因驱动
  失败抛出的 `SkipTest` 以 `1` 退出并打印原因。外部下载失败因此只会是"带原因的红"，
  不是静默的绿。
- job 设 `timeout-minutes: 15`：浏览器卡死不会拖满默认的 6 小时。

**按变更集决定跑哪些 job，而不是在 `on:` 上过滤工作流**：

| 变更集 | 跑什么 |
| --- | --- |
| 只有 `.md` | `changes` + `docs`（约 10 秒） |
| `.md` + 代码 | 全跑 |
| 只有代码 | 除 `docs` 外全跑 |

判定规则区分三类输出（`changes` job）：`*.md` 算文档，`android/**` 单独归为 Android 探测工程改动（不触发桌面 `code` 门禁），**其余任何文件都算"动了桌面代码"**——
包括 `docs/Releases/**`（是 PyInstaller spec 与打包资源，属构建输入而非文档）、
`.github/workflows/**`（工作流自身改动必须验证，改坏一次会静默失去所有门禁）、
`tools/**` 与 `tests/**`。`LICENSE` / `.gitignore` / `.gitattributes` 这类少见改动因此
也会跑全量：宁可多跑一次，不要少跑一次。取不到变更集（强推、比对点缺失）时同样按
"动了代码"处理。

**为什么不在 `on:` 上用 `paths` / `paths-ignore`**：被路径过滤掉的工作流根本不启动，
也就不会创建 check run——一旦本工作流被设为必需检查，PR 会永远停在
*Expected — Waiting for status to be reported*（GitHub 没有"缺失的检查算通过"这个开关）。
改用 job 级 `if:` 之后，被跳过的 job 以 `Success` 上报，必需检查不会被卡住。

**纪律**：新增 job 必须同时写 `needs: changes` 与
`if: needs.changes.outputs.code == 'true'`（或 `...docs == 'true'`）——漏写就是
"每次全跑"或"永远不跑"。

「只改注释/格式」的代码改动**无法按路径识别**，只能照常跑全量——这是刻意接受的
代价：判定宁可多跑，不要少跑。

**日常 push 实际跑的 job**：`changes` + `plugins` + `lint` + `typecheck` + `test`×2（`windows/3.15`、`ubuntu/3.15`）+
`plugin`×（插件数 × 2 平台，当前 8 个插件 = 16）+ `frontend` + `shell-e2e` + `native`×2 +
`kernel-e2e`×3。`package`×2 被 `if:`
关在 push `main` / 手动触发上（被跳过的 job 仍会列在运行页面上显示 `skipped`，但不消耗
runner）；打包路径相关的回归由 `package-smoke.yml` 按路径触发兜底，两者跑的是同一套
spec + `check_build_tree.py` 产物校验。插件矩阵按插件拆分，失败日志只包含该插件的测试；
新增插件只要按 `test_<插件名下划线>_*` 命名测试文件，不需要改 `ci.yml`。

**从 CI 删除的“不可能发生”步骤**：

- `ruff format --check` 曾经带 `continue-on-error: true`，永远不会让 CI 失败；它只是
  输出差异，留在 CI 里会制造“已经检查过格式”的错觉。格式化检查仍在本地按需运行。
- `pyright plugins tests` 曾经带 `continue-on-error: true`，同样永远不会失败。现在这条
  改成**真门禁**：插件后端组件化之后错误清零，`pyright main.py shell tools plugins` 一条
  命令覆盖内核与全部插件；测试类型仍是本地按需基线（见 §6）。
- `check_private_paths.py` 只在开发机上读取 `.config/plugins/*.json`；runner 上这些
  文件不存在，步骤必然 SKIP。它保留在本地提交前检查，不再占用 CI job。

**插件测试如何归属**：`tools/plugin_ci.py` 从 `plugins/*/manifest.json` 读取插件清单，
按 `test_<插件名下划线>_*.py` 前缀划分；`test_reader_*` 是 document-reader 的历史
别名，只在脚本里登记这一条别名。`--core` 跑其余共享测试，`--plugin` 跑单个插件测试。
两份选择器互斥且覆盖全部 `tests/test_*.py`，由 `tests/test_plugin_ci.py` 断言。
插件测试所需 Pillow 只来自 `requirements-dev.txt`；`requirements.txt`、`HIDDEN_IMPORTS`、
`licenses/python/` 与最终安装包/APK 均不再包含 Pillow，`test_no_pillow_runtime.py` 与
`check_build_tree.py`（`PYZ_FORBIDDEN_MODULES = ('PIL',)` 与产物树扫描）共同阻断运行时回退。
**为什么必须有 `windows-latest`**：历史缺陷里有一批是 Windows 专属的——SQLite
临时目录被占用导致清理失败（`WinError 32`）、`PATH` 分隔符写死 `:`、文件锁定。
只跑 Linux runner 会把这些永久掩盖。

**反而要防"只在 Windows 成立"的测试**：`tests/test_netease_music_command.py`
里伪造 npm 布局的那 4 项依赖 `.cmd` shim（插件只支持 Windows），在 Linux 上
`@unittest.skipUnless(os.name == 'nt')` 整体 skip；同一文件里
`_reject_shell_meta` 的纯函数测试各平台都跑。文件路由测试里的越界载荷也用
`os.name` 选分隔符——POSIX 上反斜杠是合法文件名字符，写死 `..\..\x` 会得到
404 而非穿越，从而在 Linux 上假失败。

### `package-smoke.yml` —— 打包链路冒烟

只在真正的打包输入变动时触发 — `docs/Releases/` 下的 `*.iss` `*.isl` `installer-*.png`
`installer-notes.txt` 两份 spec `spec_common.py` `migrate-*` `build-release.*`，加上
`requirements*.txt`、`pyproject.toml`、`tools/check_packaging.py`、`tools/check_build_tree.py`、`tools/build_licenses.py`、
`tools/build_native.py`、`tools/debug/kernel_session.py`、`native/**`（含 `rust-toolchain.toml`
与 `Cargo.lock`）、`licenses/**`、`LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md`、
`shell/backend/native_platform.py`、`.github/actions/**` 与本文件 / `release.yml`。
改 `docs/Releases/AGENTS.md` 这类文档不触发（那是"每次改文档烧 20 分钟"的来源）。
目的是让"打包坏了"在 PR 阶段暴露，而不是等到打 tag。

两条判据与发版共用同一条内核构建 + PyInstaller + 产物校验路径，而且都在 PyInstaller 之前构建内核（Windows 宿主装固定 Rust；
Linux 在 `python:3.15-slim-trixie` 容器内装固定 Rust + `tools/build_native.py`，产物
`cubby-kernel` 补可执行位）：

- Windows 分支编译一次安装器并做静默安装/卸载冒烟（与 `release.yml` 共用
  `.github/actions/windows-installer`），并把产物里的 `Cubby-Web.cmd` 真跑一次
  （启动 → 轮询 `/health` → `taskkill /T /F`）；**不做** `--app-url` 应用冒烟，只跑
  `kernel_session.py --bin` 直跑产物内内核。
- Linux 分支在 `debian:13` 容器里运行已有壳启动步骤：经 `cubby-web.sh` 起服务、由容器内的
  `python3` 发一次 HTTP `GET /health` 等到 200（只连端口不算数：端口通但 `/health` 返回
  500 同样是坏的），随后在同一容器内（只读挂载仓库取脚本）跑
  `python3 /src/tools/debug/kernel_session.py --app-url http://127.0.0.1:18080` 断言
  `media_kernel_status.result.state == 'ready'`；服务由 trap 在应用冒烟结束后清理，不提前
  杀掉导致令牌/进程失效。`package` 与 `package-smoke` 都另跑 `kernel_session.py --bin`
  直跑冒烟。

### `release.yml` —— 半自动发布（自动构建，人工公开）

```
推 v* tag → 版本一致性 + 发布前门禁 → 双平台构建（Windows 另出安装器）→ 建【草稿】Release
                                                      │
                                你在 Releases 页面核对 → 点 Publish → 才对外可见
```

- **触发**：`push: tags: ['v*']`。打 tag 就是"我决定发这个版本"的声明；
  `workflow_dispatch` 保留作手动兜底（重跑某次发布、或只跑 `dry_run` 取产物）。
- **自动做完**：`verify` 在 Python 3.15 上跑完整发布前门禁——版本一致性校验（tag ↔ pyproject ↔ package.json ↔ package-lock.json）、ruff / pyright（`main.py shell tools plugins` 零错误）/ 插件规范与后端分层 /
  打包规则 / 第三方许可聚合一致性 / 图标 sprite 一致性 / 应用图标一致性（`build_brand.py --check-icons`）与向导图形态（`--check-banners`）/ 测试文件可运行性 / 文档引用一致性 /
  全量单测 / 前端转义门禁；双平台构建（Windows 宿主装固定 Rust、Linux 在
  `python:3.15-slim-trixie` 容器内装固定 Rust，均先 `tools/build_native.py` 再 PyInstaller）、
  `check_build_tree.py` 产物校验（含产物内 `native/bin/<platform-key>/cubby-kernel[.exe]`、
  同目录 `cubby_image_ffi.dll`/`libcubby_image_ffi.so` 与 `licenses/`）、`kernel_session.py --bin`
  直跑产物内内核、打 zip / tar.gz、
  Linux 产物在 `debian:13` + Xvfb 里开一次 GTK 窗口（`CUBBY_WINDOW_SMOKE_MS` 到时自动关窗，
  断言进程以 0 退出且日志出现 `[Cubby] 桌面窗口已创建`）、
  Linux 的 `/health` 冒烟经包内 `cubby-web.sh` 启动、并在同一 `debian:13` web-only 步骤内跑
  `kernel_session.py --app-url` 应用侧内核冒烟（HTTP 200 之后、进程清理之前）、
  Windows 产物里的 `Cubby-Web.cmd` 真跑一次（启动 → 轮询 `/health` →
  `kernel_session.py --app-url --token-file <令牌文件>` 应用侧内核冒烟 → `taskkill /T /F`）、
  Windows 用 Inno Setup 打 `Cubby-Setup-<版本>.exe` 并做一次静默安装/卸载冒烟、
  生成各产物的 `.sha256`、建**草稿** Release 并挂上产物。
  （向导图的比对不在发布链里：它要 Windows 系统字体，不同镜像渲染出的字节/像素不同；
  发布链靠 ISCC 编译 `.iss` 时校验向导图文件在位，逐字节留给本地 `--check`。图标则不同：
  它由母版缩放生成，不依赖系统字体，像素跨平台一致，但 PNG 压缩字节随 zlib 版本变，所以 CI 的
  `--check-icons` 比像素不比字节。）
- **留给人**：只有"公开"这一下。草稿不进 Releases 列表、不产生 `latest`、不发通知，
  只有对仓库有写权限的人能看到。核对后点 **Publish release**
  即可（或 `gh release edit <tag> --draft=false`）。
- **已发布的不会被静默覆盖**：重跑时若该 tag 的 Release 已发布，publish 直接报错退出；
  草稿状态则覆盖刷新产物与说明。
- **guard**：tag 指向的提交必须已经在 `main` 上，否则 `verify` 第一步就失败 ——
  避免给"还没进主干、没经过 CI"的提交发版。
- **构建源**：工作区会切到该 tag，不会拿分支的代码发 tag 的名。
- **`dry_run`**（仅手动触发时可用）：只构建 + 上传 artifact（7 天过期），
  连草稿都不建，适合先把 Linux 产物取下来自己验证。

> 首次使用需确认仓库 `Settings → Actions → General → Workflow permissions`
> 为 **Read and write permissions**（创建 Release 需要）。
> 工作流自身已经按最小权限声明：顶层 `contents: read`，只有 publish job 声明
> `contents: write`；`verify` 与 `build` 会跑 `pip install` / `npm ci` / PyInstaller，
> 不给它们能推送 contents 的 token。
> `workflow_dispatch` 的入口只在**默认分支**（`main`）上渲染，所以这个文件改完
> 要让 `main` 也带上，Actions 页面才看得到 Run workflow 按钮。

### Windows 自签名（CI）

Windows 产物用项目自签名代码签名证书签名，证书与私钥只存在仓库的 GitHub Actions
Secrets 里，不在仓库、构建产物或发布资产中：

- **Secrets**（仓库 `Settings → Secrets and variables → Actions`）：
  `CUBBY_SIGN_PFX_BASE64` 是 PFX 文件内容的 Base64，`CUBBY_SIGN_PFX_PASSWORD` 是 PFX 口令。
  只有官方仓库的 workflow 能读到；fork 发起的 PR 读不到。有写权限的协作者可以改 workflow
  读取 Secrets，因此写权限只给信任的人。
- **流程**：`release.yml` 的 Windows build 在 PyInstaller 之后、产物校验之前调用
  `.github/actions/windows-sign`（`required: 'true'`：缺 Secret 直接失败，不产出未签名包），
  签 `.build-dist/Cubby/Cubby.exe`、`native/bin/windows-x86_64/cubby-kernel.exe` 与
  `cubby_image_ffi.dll`；`windows-installer` 随后签 `Cubby-Setup-<版本>.exe`。`.sha256`
  在签名之后生成。`package-smoke.yml` 也在 Windows 构建里调用同一 action（`required: 'false'`，
  没有 Secret 时打印提示并跳过）。脚本是 `tools/sign-windows.ps1`：导入 PFX 到 runner 的
  临时证书库，`signtool sign /fd SHA256`，校验签名者指纹，最后删除临时证书与 PFX。
- **边界**：自签名只在信任这张证书的机器上显示有效；不要求用户安装证书，因此其它电脑上
  仍显示未知/不受信任的发布者，SmartScreen 仍可能拦、安全软件判断不变。要让陌生用户看到
  可信发布者，只能换公开 CA 的代码签名证书或云签名服务（不在 2.0 承诺）。本地
  `build-release.ps1` 与 fork 构建不签名。

---

## 3. 版本号唯一来源

- 唯一来源：`pyproject.toml` 的 `[project].version`。
- `shell/frontend/package.json` 的 `version` 必须与之相同；`shell/frontend/package-lock.json`
  里的两处副本（根 `version` 与 `packages[""].version`）同样必须相同（`check_version.py`
  校验）。`npm ci` 只校验依赖是否与锁文件一致，根 `version` 不在其中 —— 这两处副本没有
  别的守卫。
- tag 必须写成 `v<version>`；`release.yml` 会把 tag 与**它指向提交**里的
  pyproject 版本对齐检查，不一致时第一步就失败，**不会**产出名字与版本不符的安装包。
- 打 tag 会**触发构建**（发布前门禁 + 双平台产物 + 建草稿 Release），但**不会公开**：
  公开是另一下人工动作（点 Publish）。所以 tag 是"决定发版"，Publish 是"决定对外可见"。
- 取值给脚本用：`python tools/check_version.py --print`（只输出裸版本号）。

### 何时升哪一位

判断口径只有一句：**别人的代码需要改才能继续用，就是 major；别人一行都不用改、但能用到
新东西，就是 minor；其余是 patch。**

- **major（破坏兼容）**：老的 `.config/` / `shell.json` 读不出来、已装的插件加载失败、
  设置键改名后旧值丢失、插件契约里已有的字段或钩子被移除或改语义。升 major 时必须在
  [docs/Releases/AGENTS.md](Releases/AGENTS.md) 的规则里写清迁移动作（用户要做什么），
  不能只改数字。
- **minor（公开契约变化）**：插件契约（`manifest.json` 字段、`PluginBase` 的钩子、
  `plugin_manager` 暴露给插件的 API）、壳的路由与设置键、前端共享资源的契约
  （`public/shell/**` 的 DOM id、CSS 变量、`data-*` 属性）**新增**或改语义。
  单个插件自己的版本号跟它自己的契约走：插件的公开契约变了，插件 `manifest.json` 的
  `version` 升 minor（插件是独立分发单元，与壳的版本号无关）。
- **patch（不改变契约）**：只改实现、修缺陷、调整界面细节、改文档与注释。
- 拿不准时看**有没有第二方读它**：有别的插件或用户配置依赖这个形状，就按契约变更算；
  只在壳内部调用，按 patch 算。

---

## 4. 打包链路

```
前端构建 → PyInstaller（--onedir）→ 校验产物 → 压缩（zip / tar.gz）→ 上传
```

- **spec 只有一份收集规则**：`docs/Releases/spec_common.py`。
  `cubby.spec`（Windows）与 `cubby-linux.spec`（Linux）都从它导入
  `collect_data_files()` 与 `HIDDEN_IMPORTS`，避免两边规则漂移。
- **缺少前端产物必须硬失败**：以前 spec 里是 `if frontend_dist.exists():`，
  干净 clone 上打包会产出一个打开白屏的 exe，而构建日志全绿。现在
  `collect_data_files()` 直接抛 `SystemExit`。
- **不打缓存与用户数据**：跳过 `__pycache__` / `*.pyc` / `.git` / `node_modules`，
  以及 `data/`、`.config/`（后者含 `auth_token.txt`）。
- **`res/` 必须由 spec 单独收集**：`res/`（仓库级共享资源：图标 sprite 与应用图标）
  **不经过 Vite**，所以既不会被 `shell/frontend/dist` 的收集覆盖，
  也不会被 `publicDir` 复制。漏掉它的表现是：构建全绿、应用能开，但所有图标都不显示
  （`<use>` 指向的资源 404）。`REQUIRED_PAYLOAD`（静态）与 `check_build_tree.py` 的
  `REQUIRED`（产物）各有一条断言兜住。
- **内核、进程内图像库与许可随产物分发**：spec 通过 `spec_common.collect_data_files()` 收集当前平台的
  `native/bin/<platform-key>/cubby-kernel(.exe)` 与同目录的 `cubby_image_ffi.dll`/`libcubby_image_ffi.so`
  到产物同名目录，并把
  `THIRD_PARTY_NOTICES.md` 收到产物 `licenses/THIRD_PARTY_NOTICES.md`、仓库根 `LICENSE` 与
  `NOTICE` 收到产物 `licenses/LICENSE` 与 `licenses/NOTICE`、由 `tools/build_licenses.py` 从仓库
  `licenses/python/**`、`licenses/rust/**`、`licenses/wintun/**` 无损去重聚合的
  `licenses/THIRD_PARTY_LICENSES.txt` 收到产物 `licenses/THIRD_PARTY_LICENSES.txt`。发布包
  `licenses/` 只收集这 4 个文件，仓库原始许可目录保留供审计、零散文件不再进包。目标平台内核缺失或平台组合
  不受支持时 `collect_data_files` 硬失败；`check_build_tree.py` 按平台断言内核存在（Linux
  还要求可执行位）、图像库存在且非空、4 个许可文件齐全且非空、不残留零散许可目录，并禁止产物出现 Pillow 的 PYZ 模块/目录/C 扩展。
  Pillow 只在 `requirements-dev.txt`，不进运行时依赖。Linux 内核与图像库在 `python:3.15-slim-trixie` 容器内由
  `tools/build_native.py` 构建，PyInstaller 之后各入口再显式
  `chmod +x .build-dist/Cubby/native/bin/linux-x86_64/cubby-kernel`（不依赖 PyInstaller
  对数据文件权限的行为）。
- **打包入口的内核顺序**：所有打包入口都在 PyInstaller 之前安装固定 Rust 工具链
  （channel/components 只读 `native/rust-toolchain.toml`）并调用 `tools/build_native.py`
  （随后 `--check`）。Windows 宿主：`ci.yml` 的 `package`、`package-smoke.yml`、
  `release.yml`、`build-release.ps1`；Linux 容器：`ci.yml` 的 `package`、
  `package-smoke.yml`、`release.yml`、`build-release.sh`（容器内
  `apt-get` 装常用编译依赖 + Rust，`tools/build_native.py` 产出内核，再 PyInstaller）。
  本地 `build-release.sh` 只有内核在 trixie 容器内构建，PyInstaller 仍按宿主流程，
  因此 Docker 成为该脚本的新前置；`build-release.ps1` 在缺少 `rustup`/`cargo` 时以非 0
  退出并给出安装说明，不静默跳过。
- **产物冒烟矩阵**：**直跑冒烟**（`kernel_session.py --bin <产物内内核> --samples <临时目录>`，
  合成样本、不断言解码）覆盖全部打包入口：`ci.yml` 的 `package`（Windows/Linux）、
  `package-smoke.yml`（Windows/Linux）、`release.yml`（Windows/Linux）、
  `build-release.ps1`、`build-release.sh`。**应用冒烟**（
  `kernel_session.py --app-url <url> [--token-file <令牌文件>]`，断言
  `media_kernel_status.result.state == 'ready'`）只加在已有壳启动步骤的入口：
  `release.yml` Windows 的 `Cubby-Web.cmd` 步骤内（`/health` 200 之后、`taskkill` 之前，传
  `--token-file <CUBBY_HOME>/.config/auth_token.txt`）与 `release.yml` / `package-smoke.yml`
  的 Linux `debian:13` web-only 步骤内（只读挂载仓库取 `kernel_session.py`，`/health` 200
  之后、trap 清理壳进程之前，在容器内运行）。`ci.yml` 的 `package` 与
  `package-smoke.yml` Windows 不做应用冒烟。
- **产物校验**：`tools/check_build_tree.py` 断言必需文件存在、禁止内容不出现
  （含字节码、用户数据目录与 `FORBIDDEN_TOP_FILES`），并且会**解析产物 exe 里的 PYZ**，确认
  `HIDDEN_IMPORTS` 声明的纯 Python 模块真的打进去了 —— 插件是动态加载的，
  PyInstaller 找不到时只打一条 warning 就跳过，必须靠这道检查兜住；同时用
  `PYZ_FORBIDDEN_MODULES = ('PIL',)` 拒绝 PYZ 里的禁用模块，并由
  `check_forbidden_pillow_files()` 扫描产物树禁止出现 Pillow 包目录或 `_imaging*` C 扩展。
- **web-only 启动器也是产物**：`check_build_tree.py` 的 `WEB_ONLY_LAUNCHER` 断言产物根目录里
  有对应平台的启动器（Windows `Cubby-Web.cmd`、Linux `cubby-web.sh`），非 Windows 产物还要求
  `.sh` 带可执行位 —— 打包步骤漏了 `chmod +x` 时用户运行 `./cubby-web.sh` 会报
  `Permission denied`，CI 里的 `chmod` 不能替代对产物本身的断言。
- **Linux 产物在 `python:3.15-slim-trixie` 容器里构建**：PyInstaller 不打包 glibc，产物继承构建机的
  基线。2.0 已将 Linux 构建与运行基线整体迁移到 `python:3.15-slim-trixie` / `debian:13`
  （Python 3.15、glibc 2.41、`PyGObject==3.58.2`、`libgirepository-2.0-dev`），与 Windows 构建、
  本地开发和 CI 测试统一为 `requires-python = ">=3.15,<3.16"`（3.11 / 3.12 已停止支持）。
  `release.yml`、`package-smoke.yml` 与 `ci.yml` 的 `package` 的 Linux 分支都在
  `docker run ... python:3.15-slim-trixie` 里完成内核构建与 PyInstaller：容器内装固定 Rust
  （从 `native/rust-toolchain.toml` 读 channel/components）并运行 `tools/build_native.py`，
  前端由宿主机构建后经挂载点带进容器，产物基线因此是 glibc 2.41；
  打包后再给内核与启动器补可执行位（
  `chmod +x .build-dist/Cubby/native/bin/linux-x86_64/cubby-kernel` 与
  `.build-dist/Cubby/cubby-web.sh`，datas 拷贝不保留权限）。`/health` 冒烟
  通过发布包里的 `cubby-web.sh` 启动（`cd /srv/Cubby && ./cubby-web.sh --port 18080`），
  由容器内的 `python3` 发一次 HTTP `GET /health` 并等到 200：启动器本身也是产物，路径解析
  与参数透传坏了必须在这里暴露。只连端口不算判据：服务绑上了端口但 `/health` 返回 500
  同样是坏的（运行验证容器是 `debian:13`，没有 curl，探针先 `apt-get install python3`）；
  `release.yml` 与 `package-smoke.yml` 在该步骤内继续跑 `kernel_session.py --app-url`，
  壳进程保持到应用冒烟结束（trap 清理）。glibc 低于 2.41 的旧宿主（如 Debian 12 / NAS）应走
  容器镜像路径（见 [linux-distribution.md](linux-distribution.md)）。
- **Linux 产物只带窗口的 Python 绑定**：`docs/Releases/spec_common.py` 的
  `gi_hidden_imports()` 在构建环境装了 PyGObject 时才声明 `gi` / `gi.repository` /
  `gi.overrides`；`GI_REPOSITORY_EXCLUDES` 让 PyInstaller 的 gi 钩子没有触发点（否则
  它会按 typelib 把 GTK / WebKitGTK 连同整条依赖链收进产物），`filter_system_libraries()`
  与 `filter_system_data()` 再把 glib / girepository / GTK / WebKit 的共享库与 `gi_typelibs/`
  挡在产物外。产物里窗口相关的只有 `gi/_gi.cpython-315-x86_64-linux-gnu.so`：没有任何 typelib，
  也没有 libglib / libgirepository / GTK / WebKit 的库。GLib 在同一进程里只能有一份（两份同时在
  进程里时 GType 与信号注册表互不认识），这条边界是把它排除在产物外的原因。
- **构建容器里编 PyGObject**：`release.yml` 与 `package-smoke.yml` 的 Linux 打包步骤在
  `python:3.15-slim-trixie` 里装
  `build-essential ninja-build pkg-config libgirepository-2.0-dev libcairo2-dev` 与
  `gir1.2-gtk-3.0 gir1.2-webkit2-4.1`，再 `pip install "PyGObject==3.58.2"`。绑定必须与
  冻结进产物的 CPython 同一份（容器里的 Python 3.15）才有 ABI 一致性；trixie 提供 GLib 2.84
  与 `libgirepository-2.0-dev`，直接满足 PyGObject 3.58.2 对 Python 3.15 与 girepository-2.0 的要求。
- **Xvfb 里开一次真窗口**：`release.yml` 与 `package-smoke.yml` 的 Linux 分支都有
  「Linux 产物在 debian:13 里开得起 GTK 窗口」步骤，装
  `xvfb xauth dbus-x11 libwebkit2gtk-4.1-0 gir1.2-webkit2-4.1 gir1.2-gtk-3.0 libgirepository-2.0-0`，设
  `WEBKIT_DISABLE_DMABUF_RENDERER=1`（Xvfb 没有 GPU，WebKitGTK 2.42 起默认的 DMA-BUF
  渲染器会失败）、`LIBGL_ALWAYS_SOFTWARE=1` 与 `CUBBY_WINDOW_SMOKE_MS=8000`，用
  `xvfb-run` 运行产物。两条断言：退出码为 0；日志里出现 `[Cubby] 桌面窗口已创建`。
  缺 WebKitGTK 时进程会降级成 `--web-only` 一直服务，被 `timeout` 杀掉，两条断言都失败。
- **宿主机上的 `actions/setup-python` 只服务工具脚本**（`check_build_tree.py`、
  `sha256`、`pip freeze`、`kernel_session.py`），不用于构建：那份 libpython 与我们的 spec 不兼容，产物启动即报
  `Failed to load Python shared library .../libpython3.15.so.1.0`（它会让
  PyInstaller 把 `_struct`/`_zlib` 嵌进 exe，bootloader 于是按 onefile 去
  `/tmp/_MEIxxx` 找 libpython；即便找到，初始化 `struct` 也会报
  `Module object for struct is NULL!`）。`ci.yml` 的 `package` job 只做冒烟、不产出
  发布物：Windows 在宿主机上构建内核与 PyInstaller，Linux 则在 `python:3.15-slim-trixie`
  容器内完成内核构建与 PyInstaller（保留 `Cubby.bin` 产物名，用
  `--expect-exe Cubby.bin` 校验）。

本地发布构建（沿用原脚本，已加严格模式）：

```powershell
# Windows（需要 rustup/cargo：脚本会读 native/rust-toolchain.toml 安装固定工具链并构建内核）
powershell -ExecutionPolicy Bypass -File docs/Releases/build-release.ps1
# Linux（需要 Docker：内核在 python:3.15-slim-trixie 容器内构建，PyInstaller 在宿主）
bash docs/Releases/build-release.sh
```

两个脚本在 PyInstaller 之后都会跑 `tools/check_build_tree.py` 与
`venv/.../python tools/debug/kernel_session.py --bin <产物内内核> --samples <临时目录>`
直跑冒烟；不做 `--app-url` 应用冒烟。`build-release.ps1` 在检测不到 `rustup`/`cargo` 时
以非 0 退出并给出安装说明，`build-release.sh` 通过 `tools/build_native.py` 在 trixie
容器内构建内核（不会使用宿主 glibc 构建出的二进制），启动器与产物内核由脚本自己补可执行位
并检查存在（`cubby-web.sh` / `native/bin/linux-x86_64/cubby-kernel` / 同目录
`libcubby_image_ffi.so` 不在产物里会直接报错），
不需要手工 `chmod`。Linux 本地构建还会固定安装 `PyGObject==3.58.2` 并检查 `import gi`（缺编译
依赖时脚本按报错提示先装系统包）；它与 CI 用同一版本。

- **`requirements.lock.txt` 的落点**：本地 `build-release.ps1` / `build-release.sh` 写仓库根
  `requirements.lock.txt`；CI 的 Linux 容器（`ci.yml` 的 `package`、`package-smoke.yml`、
  `release.yml`）写 `.build-dist/requirements.lock.txt`，`release.yml` 的 Windows 快照也写
  `.build-dist/`。它由 `pip freeze` 生成、被 `.gitignore` 忽略，是构建环境全量 freeze
  （允许含 `requirements-dev.txt` 中的构建/开发依赖），不手工编辑、不随包分发。

### 产物目录里绝不能有你自己的用户数据

判据没有变：产物目录的根层不许出现 `data` 与 `.config`（日志在 `.config/logs`，一并
被拦），也不许出现 `__pycache__` / `.pyc`。`tools/check_build_tree.py` 的
`FORBIDDEN_RELATIVE` 与 `build-release.*` 的压缩前检查查的都是这一条。

变的只是**风险从哪来**。1.x 把可写数据（`.config`、`data`、日志）放在可执行文件旁边，
因此在产物目录里跑过一次程序做测试，那个目录里就是本机的状态：

- `.config/plugins/*.json`：各插件设置，含媒体目录路径（`D:\图库`、`D:\音频\音乐`…）
  和 `pixiv-sync` 的 `refresh_token`、代理地址
- `.config/auth_token.txt`：本机访问令牌
- `.config/webview/`：WebView2 的 profile 与 HTTP 缓存
- `data/`：缩略图缓存、下载状态等（体积还不小）
- `plugins/**/__pycache__`：跑测试留下的字节码

2.0 起"跑过就带本机状态"不再成立：运行时把用户数据写到独立的数据根，安装目录只放
只读资源（解析顺序见 [install-and-update.md](install-and-update.md)）。新的构建在产物
目录里跑再压缩**不会**引入本机状态。检查之所以保留，是因为还有两个入口能把数据带回
产物目录：

1. **旧版本产物残留**。目录里若是 1.x 的构建，跑过就可能有上面那些东西；
2. **便携模式**。exe 旁放了 `portable.txt` 时数据根就是程序目录，这是唯一允许的形态，
   也意味着"便携目录跑过之后不能直接分发"。

以前 `build-release.*` 会把这些原样压进 7z/zip/tar.gz（用 `-SkipPyInstaller`
在测过之后重新压缩时最容易中招），用户装完打开设置页看到的就是开发机的路径。
两个脚本因此在压缩前都会把关：

1. 发现 `.config` / `data` / `logs` 残留就**直接中止**，并提示删掉或改用
   `-CleanUserData` / `--clean-user-data` 让脚本自动清理；
2. 跑一遍 `tools/check_build_tree.py`（同时拦 `__pycache__` / `.pyc` 与缺文件）。

**安装器与 zip 的分工**：两者打的是同一棵产物树，都从 `check_build_tree.py` 校验过的
`Cubby/` 目录出包，不各打一份。Windows 安装器（Inno Setup，见 §9）把这棵树装进
`%LOCALAPPDATA%\Programs\Cubby`；zip 便携版仍是"用户自己解压"，数据位置由
`portable.txt` 决定。因此产物目录的判据对两者同时成立。

CI 侧本来就有这道闸：`ci.yml` 的 `package`、`package-smoke.yml`、`release.yml`
都会跑 `check_build_tree.py`，这也是 CI 产物一直干净的原因。想验证一个现成压缩包：

```bash
unzip -l Cubby-windows-x64.zip | grep -E '\.config|/data/|auth_token'   # 应为空
tar -tzf Cubby-linux-x64.tar.gz | grep -E '^Cubby/(\.config|data)'    # 应为空
```

### 在 Windows 上能构建出 Linux 产物吗？

**不能直接构建。** PyInstaller 官方写明它不是交叉编译器——它必须在构建时运行
*目标平台*的 Python 环境（Linux 产物就得在 Linux 上跑 PyInstaller）。
在 Windows 上执行 `build-release.sh` 只会得到一个 Windows 可执行文件。
参见 [PyInstaller: Building Cross Platform](https://pyinstaller.org/en/stable/building-for-other-platforms.html)（该页也直接把
"虚拟化 / CI"列为官方推荐做法）。

拿到 Linux 产物的三条路，按省事程度排序：

1. **人工触发本仓库 workflow（推荐）**：`release.yml` 勾 `dry_run`，或在
   `package-smoke` 上手动触发 → ubuntu runner 构建 → 下载 artifact。
   不占本地环境，且产物出自干净的 Linux 环境。
2. **WSL2**（Windows 自带）：`wsl --install -d Ubuntu`，在发行版里
   `bash docs/Releases/build-release.sh`（需要 Python 3.15、`python3-venv`、`node`/`npm`、`binutils` 与 Docker；
   脚本在 `python:3.15-slim-trixie` 容器内构建内核）。
3. **Docker Desktop（与 CI 同一条路）**：`bash docs/Releases/build-release.sh` 会做完整链路；
   手工在 `python:3.15-slim-trixie` 里跑时，前端先在宿主机构建，并在同一容器里先装 Rust
   （`native/rust-toolchain.toml` 的 channel/components）与 `curl`/`ca-certificates`/`build-essential`、运行
   `python tools/build_native.py`，再做 PyInstaller（否则 spec 会因缺内核硬失败）；容器里还要装
   PyGObject 的编译依赖与 GTK/WebKitGTK 的 typelib，否则产物里没有 `gi`/`_gi`、
   开不了窗（`gi_hidden_imports()` 在构建环境没有 PyGObject 时返回空列表）：
   ```bash
   docker run --rm -v "$PWD:/src" -w /src python:3.15-slim-trixie bash -lc '
     export DEBIAN_FRONTEND=noninteractive
     apt-get update -qq && apt-get install -y -qq binutils \
       build-essential ninja-build pkg-config \
       libgirepository-2.0-dev libcairo2-dev gir1.2-gtk-3.0 gir1.2-webkit2-4.1
     python -m venv /tmp/venv && /tmp/venv/bin/pip install -q -r requirements-dev.txt
     /tmp/venv/bin/pip install -q "PyGObject==3.58.2"
     /tmp/venv/bin/python -m PyInstaller --workpath .build-work --distpath .build-dist \
       --noconfirm --log-level WARN docs/Releases/cubby-linux.spec
     mv -f .build-dist/Cubby/Cubby.bin .build-dist/Cubby/Cubby
     chmod +x .build-dist/Cubby/Cubby .build-dist/Cubby/cubby-web.sh'
   ```
   产物在 `debian:13`（glibc 2.41）里正常启动并通过 `/health`，开窗冒烟在 CI 的 `release.yml` 与
   `package-smoke.yml` 里都跑，本机要验窗口就按上面的 Xvfb 步骤自己起一次。

**glibc 基线**：PyInstaller **不**打包 glibc，产物只对新版 glibc 前向兼容，所以要在
"你想支持的最旧发行版"上构建。2.0 发布用的 Linux 产物统一在
`python:3.15-slim-trixie` 容器里构建（Python 3.15、glibc 2.41、`PyGObject==3.58.2`、
`libgirepository-2.0-dev`），覆盖 Debian 13+ 等现代发行版；glibc 低于 2.41 的旧宿主
（如 Debian 12 / Synology DSM 7 / TrueNAS SCALE / Ubuntu 22.04）应使用容器镜像路径。
Windows 构建、CI 与本地开发统一使用 Python 3.15（`requires-python = ">=3.15,<3.16"`），
3.11 与 3.12 已停止支持。

---

## 5. 静态检查配置的两个要点

1. **`include`/`exclude` 必须显式声明**。默认会把 `docs/Releases/Cubby/`
   （PyInstaller 产物，同一份代码的副本）与 `venv/` 一起分析，产生大量与源码
   无关的重复报错（实测：171 → 96 errors）。
2. **`venvPath`/`venv` 必须声明**。否则独立跑 pyright 会报
   `Import "flask"/"webview" could not be resolved` 等，把真实错误淹没。

ruff 规则集只开"能抓到真问题"的：`E4/E7/E9/F`（语法、未定义名字、未使用导入）
+ `I`（导入顺序）+ `B/SIM/RET/PIE/FURB/RUF` + `PLW1510`。刻意未开启：

| 规则 | 处数 | 为什么先不开 |
| --- | --- | --- |
| `BLE001` blind-except | ~179 | 需要逐处判断是"该收窄"还是"必须兜底"，属专项清理 |
| `S110` try-except-pass | ~48 | 同上；其中不少是"缓存未命中"的有意忽略 |
| `UP`（注解现代化） | ~562 | 纯风格，`from typing` → 内建泛型，一次专项提交更清楚 |
| `SIM105` | 29 | 语义等价的风格改写 |
| `SIM108` | 2 | 剩余两处都带"为什么这样写"的注释，压成三元表达式会丢注释 |

### 关于 `# noqa: BLE001` 标注的去留

原仓库在 pixiv-sync 等文件里写了 10 处 `except Exception as e:  # noqa: BLE001`，
用来标注"这里宽泛捕获是有意的"。由于本项目 `select` 里**没有** `BLE001`，
RUF100（未使用的 noqa）会把这些标注判为冗余并删除——它们表达的是意图，不是
冗余，但保留下来又会被 RUF100 继续报错。

本次的处理是**不保留**这些标注，并在上表把它记为待办。推荐的收敛方式（二选一）：

1. **开启 BLE001 + 逐处 noqa**：把 `BLE001` 加进 `select`，然后为确实有意的位置
   写 `# noqa: BLE001`，其余收窄异常类型。这样"宽泛捕获"从默认改成需要理由。
   代价是当前约 179 处都要过一遍。
2. **只对特定子系统开启**：在该子目录放一份 `ruff.toml`（`extend` 根配置 +
   `extend-select = ["BLE001"]`）。注意 `per-file-ignores` 只能"关闭"规则，
   不能"开启"，所以必须用嵌套配置而不是 pyproject 里的 per-file-ignores。

无论选哪种，都应先做一次独立的专项提交，便于 review 与回滚。

---

## 6. 收紧路线（不进入 CI）

- **插件后端的类型检查已经进门禁，且没有附加机制**：各插件按
  [plugin-backend-layout.md](plugin-backend-layout.md) 完成组件化后，`pyright plugins`
  从 664 条错误降到 0 —— 消失的 603 条全是 mixin 分片造成的
  `Cannot access attribute "... " for class "XxxMixin*"` 伪影，剩下的 10 条是
  image-cleaner 与 manga-library 的 10 条既有类型错误，也已逐条修掉（只改类型、不改行为）。
  现在就是一条命令覆盖内核与全部插件，没有豁免清单、没有类型基线；参考实现的组件布局与
  每步验收命令见 [plugin-backend-layout.md](plugin-backend-layout.md)。
- **测试类型仍是基线，不进 CI**：`pyright tests` 剩下的错误主要是测试假对象缺属性与
  `reportOptionalMemberAccess`，与产品代码正确性无关。要在测试上也收紧，可照分层门禁的
  做法按文件豁免、修一删一，但目前没有排期。
- **`ruff format` 不进入门禁**：仓库从未按 ruff format 排版，直接开启会重排 173 个文件。
  如果要做，单独一个“纯格式化”提交，避免与逻辑改动混在同一个 diff 里。
- **`ruff` 的 `BLE001` / `S110` / `UP`** 仍按专项提交逐类开启，便于 review 与回滚。
- **Actions 版本**目前用 `@v4` / `@v5` 主版本标签；若要更强的供应链防护，可改为
  固定 commit SHA（Dependabot 可代为升级）。
- `.gitattributes` 已固定“入库 LF、工作区按平台”，`.ps1` 检出为 CRLF；
  历史提交若仍混有 CRLF，可跑一次 `git add --renormalize .` 收敛。

---

## 7. 本批次修掉的缺陷（与审查对应）

安全 / 数据安全：

| 缺陷 | 位置 | 后果 |
| --- | --- | --- |
| 读取失败的图片被算成"空内容摘要"，两个坏文件被判为"完全重复" | `plugins/image-cleaner/backend/main.py` | 点一次"删除重复"会永久删掉本不重复的真实照片（下一步就是 `unlink`）。现改为返回 `None` 并在分组时跳过 |
| `album_id` 未校验直接拼下载目录 | `plugins/manga-library/backend/{main,downloader}.py` | `os.path.join(root, "../../..")` 折叠越界 + `makedirs` 在漫画根目录外建目录写文件。现在要求纯数字，并在下载器再做一次 realpath 越界校验 |
| 设置文件名由 `plugin_name` 直接拼接 | `shell/backend/settings_store.py` | 可越出配置目录写 JSON（如 Linux `~/.config/autostart/`）。现在强制"裸文件名"，拒绝分隔符与 `..` |
| 缩略图属性未转义 | `plugins/manga-library/frontend/js/app.js` | 该文件唯一漏转义的插值，且落在 `src="${...}"` 属性里 → 注入 `onerror=`，插件与宿主同源且带令牌 Cookie |
| 假 mpv 脚本写在全局可写的 temp 根目录、固定文件名 | `plugins/netease-music/backend/fake_mpv.py` | 本地其它用户可预占/替换该脚本（它会被本进程执行）。现在落在私有子目录并 `chmod 0700` |
| `PATH` 用 `:` 拼接 | 同上 | Windows 上整个 PATH 被当成一个路径，假 mpv 永远找不到 → 取 URL 静默退化为 403 外链 |

数据丢失 / 正确性：

| 缺陷 | 位置 | 后果 |
| --- | --- | --- |
| 保存设置用整文件覆盖 | `shell/backend/plugin_base.py` | 插件写在同一个 JSON 里的运行期状态（`refresh_token`、`folders`、`media_set_config`）被用户在设置面板点一次保存就静默抹掉 |
| `finally: del cls._resolved_config` | `shell/backend/plugin_manager.py` | 类上没有该属性时抛 `AttributeError`，把插件真正的加载失败原因顶掉（`/status` 只显示"No attribute"）；也会删除子类同名类属性 |
| `_failed` 在锁外写、`status()` 在锁内读 | `shell/backend/tasks.py` | 能读到 `state=done` 但 `_failed` 仍为 `False`，把失败任务报成 `success: true` |
| `shutdown(wait=False)` 后立刻关连接 | `shell/backend/thumb_cache.py` | 函数在连接关闭后即返回，池线程仍在解码；与紧随其后的 `clear()`（checkpoint + VACUUM）抢同一份 DB |
| `atexit` 在 `load_all()` 之后注册 | `main.py` | 插件在 `on_load` 里 `sys.exit()` / Ctrl+C 打断启动时，已加载插件永远收不到 `on_unload`（SQLite/WAL 与后台线程泄漏） |
| `get_api_methods()` 返回活字典 | `shell/backend/plugin_manager.py` | 卸载/加载与请求线程并发时 `dictionary changed size during iteration`（关闭瞬间 500） |
| `/thumbs` 解包插件返回值不校验形状 | `shell/backend/file_server.py` | 返回非二元组时 `ValueError` → 500 |

卫生与规范：

- 6 个内核文件把"许可证块 + 模块 docstring"写成两段顶层字符串字面量 →
  `__doc__` 是许可证文本、真正的说明被丢弃，并让其后所有 import 被判为
  "在代码之后"（E402 共 62 处误报）。已合并为一段。
- `main.py` 的裸 `except:` 会吞掉 `KeyboardInterrupt`；已收窄为
  `requests.RequestException`。
- `image-cleaner` 同族缺陷：`_file_quick_hash` 同样返回"空摘要"；一并改为 `None`。

新增回归测试（`tests/`）：

- `test_image_cleaner_hash.py`（新）：坏文件必须返回 `None`、不可信摘要不得成组、
  读取期间文件变化要判定不可信。
- `test_settings_store.py`：越界插件名一律拒绝（含 Windows 分隔符、绝对路径、
  非字符串）；`update()` 返回合并后状态。
- `test_plugin_lifecycle.py`：保存设置不得抹掉运行期状态。

---

## 8. 尚未处理（已在审查中确认，按优先级排列）

这些是**已确认但未在本次修改**的项，留作后续提交：

1. `plugins/image-cleaner` / `image-viewer` 等插件的状态文件仍是 `open(w)` 直写
   （`download_state.json`、`document_progress`、`media_set_config` 等），崩溃即丢文件。
   仓库里已有原子写实现（`tasks.py`），应抽成公共工具后统一替换。
2. `pixiv-sync` 的 `collect_bookmarks_pending` / `fetch_artist` 两处分页循环没有
   页数上限（`_fetch_follow_stream` 有 `MAX_FOLLOW_PAGES=40`）；且每页都重写整张
   `works` 表（O(页数 × 条目数)）。
3. `pixiv_purge_non_original.py` 把"长边 == 1200px"当作缩放副本的证据，会删掉
   恰好 1200px 的原图，并造成"删除→重新下载"循环；建议增加 URL 含 `master1200`
   的条件。
4. `document-reader` 每章都整文件重读并重解码（内容缓存只有 3 条且非 LRU）；
   可用已持久化的 offset 做 `seek/read` 切片。
5. `media-player` 的 `eq-presets` 写在插件目录内，frozen 后位于 `_MEIPASS`
   （只读或被更新覆盖），应迁到 `get_data_root()`。
6. `image-viewer` 的 `ensure_thumbnail` 回退逻辑会把原图复制成"缩略图"；
   该路径当前是死代码。
7. 插件设置文件未 `chmod 0600`（Linux 上权限取决于 umask），而令牌文件是显式
   `0600`；密钥类设置应统一收紧。

> 注：前端工具链已升级到 Vite 8.4.4 + `@vitejs/plugin-vue` 6.1.1 + `vue-tsc` 3.3.14 +
> TypeScript 5.9.3，Node 统一到 24；旧 `tools/check_npm_audit.py` 例外表已清空。
> Vite 8 的默认 `build.target` 已抬到 Chrome 111+ / Safari 16.4，本地构建与无头 Chrome
> 的 e2e 可通过；Windows WebView2 与 Linux WebKitGTK 的实际渲染仍需各自启动/安装包
> 冒烟确认（Windows 本地无法复现 Linux WebKitGTK）。`vue` / `vue-router` / `pinia`
> 本次未升级，避免把风险混进同一次变更。
---

## 9. 发布清单（半自动流程）

1. 把 `pyproject.toml` 与 `shell/frontend/package.json` 的版本号改成同一个值，
   提交并推到 `main`（这一步只是普通 push，走 `ci.yml` 日常门禁）。
2. **打 tag 并推送**：
   ```bash
   git tag v<版本> && git push origin v<版本>
   ```
   触发 `release.yml`：版本一致性 + 发布前门禁 + 双平台构建 + 产物校验 + 建**草稿** Release。
   校验版本没对上、或 tag 不在 `main` 上，这一步就会失败，什么都不会产出。
3. 等运行结束，去 **Releases** 页面找到那份 **Draft**。核对这几样：
   - **三类产物齐全**：`Cubby-Setup-<版本>.exe`、`Cubby-windows-x64.zip`、
     `Cubby-linux-x64.tar.gz`，并且每个都有各自的 `.sha256`。安装器与 zip 出自同一棵
     `check_build_tree.py` 校验过的产物树（见 §4）。
   - **迁移脚本在**：`migrate-to-2.0.cmd` 与 `migrate-to-2.0.ps1` 由 publish job 在
     建/刷新草稿之后单独上传（不在 `dist/*` 里），确认它们挂在同一份 Release 上。
   - **安装器冒烟在 Windows build job 里跑过**：`release.yml` 的 Windows 分支会用
     `/VERYSILENT` 装到一个临时目录（`/DIR` 覆盖默认位置）、确认 `Cubby.exe` 与
     `unins000.exe` 就位、再静默卸载并等目录消失。冒烟失败会让构建 job 直接失败，
     安装器与草稿 Release 都不会产出 —— 不需要再到本机验证"装得上、卸得掉"。
     编译用的 Inno Setup 版本固定在 `.github/actions/windows-installer` 里
     （`choco install innosetup --version=…`），不取"最新"，否则安装器行为会随上游漂移。
   - **Linux 建窗冒烟在 build job 里跑过**：`release.yml` 的 Linux 分支在 `debian:13` 容器里
     装 Xvfb 与系统 WebKitGTK，用 `xvfb-run` 起一次真实窗口，`CUBBY_WINDOW_SMOKE_MS=8000`
     让窗口到时自动关掉；任意一条失败（退出码非 0、日志里没有 `[Cubby] 桌面窗口已创建`）
     都让 job 直接红。手工验证见 §4 的 Docker 命令。
   - **web-only 启动器冒烟在 build job 里跑过**：Linux 的 `/health` 冒烟是经包内
     `cubby-web.sh` 起的（启动器路径解析与参数透传坏了会直接失败），Windows 的
     `Cubby-Web.cmd` 会被真跑一次（`--port 18090` 启动 → 轮询 `/health` →
     `taskkill /T /F`）；`check_build_tree.py` 另外断言它在产物根目录、`.sh` 带可执行位。
   - **想先在自己机器上验证**，就从该次运行页面下载 artifact（Windows `zip` /
     `tar.gz` / `Setup.exe`，7 天内有效）。Windows 本机造不出 Linux 产物，见 §4。
   - 只想构建不想建草稿的场景，用手动触发 + 勾 `dry_run`。
4. 核对产物与说明无误后点 **Publish release** —— 这一刻才对外可见。
5. 发布后如需修正：重新构建用 `release.yml` 重跑（草稿状态会覆盖刷新；
   已发布状态会拒绝覆盖），要换产物就先 `gh release delete <tag>`。

回滚：`gh release delete <tag>`（可加 `--cleanup-tag` 一并删 tag）。
