# tools

仓库自己的门禁与构建期工具，不是产品代码。`python -m pyright main.py shell tools plugins` 把它们与全部插件一起算作零错误硬门禁，因此**这里的脚本也要保持零类型错误**。

## 门禁脚本

| 脚本 | 检查什么 | 何时必须跑 |
| --- | --- | --- |
| `check_version.py` | `pyproject.toml` / `shell/frontend/package.json` / `package-lock.json`（根 `version` 与 `packages[""].version`）/ git tag 同源（`--print` 打印当前版本） | 改版本号、打 tag |
| `check_plugins.py` | manifest 可解析、`name` 与目录名一致、前端/后端声明完整、每个字段都有读取方或已登记为无效果 | 改任何插件 |
| `check_plugin_layering.py` | 插件后端的分层棘轮：禁 Mixin 切分（R1）、单文件/入口行数上限（R2）、只有 manifest 声明的入口可以加载兄弟模块（R3）。豁免机制按插件生效：`--allowlist-dir` 指向的目录里放 `<插件名>.txt` 即该插件不被拦，删掉豁免文件才正式受它约束，豁免文件过期本身是错误。8 个插件已全部迁移，当前没有豁免文件（目录因此不入库） | 改插件后端结构、迁移完一个插件 |
| `check_packaging.py` | PyInstaller spec 的数据收集规则（不需要真跑 PyInstaller） | 改 spec、收集规则或依赖 |
| `check_build_tree.py` | 真正跑完 PyInstaller 之后，产物目录里有没有该有的东西 | 真跑过构建之后 |
| `build_icons.py` | 由 `res/icons/icon_data.json` 生成 sprite 与注入函数，`--check` 校验一致性 | 改图标或图标相关代码 |
| `build_licenses.py` | 扫描仓库 `licenses/python/**`、`licenses/rust/**`、`licenses/wintun/**`（排除各级 `README.md`），按规范化正文 SHA-256 无损去重，生成确定性的单文件 `licenses/THIRD_PARTY_LICENSES.txt`（组件索引 + 去重后的许可原文，每份唯一正文只出现一次）；仓库原始许可目录保留供审计。`--check` 在内存中重新生成并逐字节比对，缺失或不一致以非 0 退出 | 改 `licenses/**`、新增或升级依赖、修改许可文本后；发布包打包前 |
| `build_brand.py` | 由 `res/brand/source/` 母版生成主应用图标（`res/brand/cubby-blue.ico` 与 `png/cubby-blue-*.png`）与安装器向导图（`docs/Releases/installer-*.png`，各 3 档 DPI）。`--check-icons` 逐像素校验图标（平台无关；PNG 压缩字节随 zlib 版本变，所以不比字节）；`--check-banners` 校验向导图存在、可解码且尺寸正确（不读字体）；`--check` 图标比像素、向导图比字节，后者需要 Windows 系统字体，只在本地提交前跑 | 改品牌母版、改 `.iss` 的向导图/图标 |
| `check_tests.py` | `tests/test_*.py` 必须真的产出 `unittest` 用例 | 新增测试文件 |
| `check_docs.py` | 每个 `AGENTS.md` 里引用的名字、路径与 Markdown 链接都还存在（插件界面文档只查链接与命令里的路径，理由见脚本头部） | 改任何 `AGENTS.md`、函数改名、文件挪位置 |
| `check_private_paths.py` | 从**未跟踪**的本地配置提取真实路径与令牌，扫被跟踪文件里有没有被复制进去 | 开发机上每次提交前 |
| `check_npm_audit.py` | 前端依赖漏洞（脚本内部固定官方源） | 改前端依赖 |
| `check_frontend_escape.cjs` | 前端属性注入的转义一致性（用 node 运行） | 改前端脚本或样式 |
| `plugin_ci.py` | 按插件拆分 CI 测试：`--list` 从 manifest 生成矩阵，`--core` 跑共享测试，`--plugin <name>` 跑单插件测试；测试归属按 `test_<插件名下划线>_*` 前缀 | CI 的 `test` 与 `plugin` job；改测试归属规则时 |
| `shell_e2e_smoke.py` | 真实浏览器冒烟门禁：用 `unittest` 跑 `tests/test_shell_browser_e2e.py`（壳整体链路：导航渲染 / iframe 挂载 / 生命周期通知 / 控制台零错误）与 `tests/test_splitter_browser_e2e.py`（侧栏拖动逐帧跟随 / 落盘 / 把手占位），共 14 条、真实壳 + 无头 Chrome；并把"用例被跳过""用例数少于预期"判为失败。退出码 `0` 通过、`1` 有用例失败或被跳过、`2` 缺 selenium / Chrome / 已构建的 `shell/frontend/dist` | 改壳前端交互、改这条门禁本身；CI 的 shell-e2e job |
| `build_native.py` | 在 `native/` 下跑 `cargo build --release --locked --workspace`，并在 `native/net/` 下跑 `cargo build --release --locked --bin cubby-netd --bin cubby-mesh-agent`；把 cubby-kernel、进程内图像库 `cubby_image_ffi.dll`/`libcubby_image_ffi.so`、`cubby-mesh-agent(.exe)` 与 `cubby-netd(.exe)` 一起复制到 `native/bin/<platform-key>/`；`--check` 校验这些产物存在，内核 `--version` 协议主版本为 1，图像库可经 ctypes 加载且 ABI 为 1，两个网络二进制 `--version` 退出码为 0，Windows 还要求 `wintun.dll` 存在且非空 | 构建工具 / 条件门禁：日常提交前清单不含它；改 `native/**`、`tools/build_native.py`、`shell/backend/native_platform.py`，或打包流水线（`ci.yml` 的 `package`、`package-smoke.yml`、`release.yml`、本地 `build-release.*`）与需要验证 Rust 产物时调用；Linux 打包入口都在 `python:3.15-slim-trixie` 容器内构建 |
| `debug/kernel_session.py` | 用真实内核二进制跑协议会话与样本断言（hello → capabilities → parse_audio / probe_video / extract_cover / extract_frame → 并发 → cancel → shutdown）；`--samples` 缺失或缺少同名样本时生成 17 种合成样本（10 种音频 + 7 种视频，已有同名文件直接使用），`--no-generate` 只用已有样本（17 个都在时按真实/外部样本只校验字段形状）；合成 `sample.mp4` 不是可解码 H.264：Windows 与 Linux with-gstreamer 用 ffmpeg 生成真实 H.264 `sample.mp4` 后跑 `--no-generate --expect-frame`（ffmpeg 仅作测试样本生成器，不进产品运行时），Linux no-gstreamer 在无 GStreamer 的干净容器里跑 `--expect-no-decoder`（Windows 上会被明确拒绝）；`--app-url` 可单独使用（省略 `--bin`）等 /health 后调用 media_kernel_status，断言 state=ready 与 parsers.audio 非空，`--app-expect-no-video-decoder` 另断言 decoders.video_frame 为空（Linux debian:13 容器）；产物冒烟用 `--bin <产物内内核> --samples <临时目录>` | 构建 / 验收工具（不是手工调试脚本）：不进日常 lint 清单；CI 的 kernel-e2e（Windows / Linux with-gstreamer / Linux no-gstreamer 三条）与全部打包入口的产物直跑冒烟、以及 `release.yml` Windows 与 `release.yml`/`package-smoke.yml` Linux `debian:13` 的应用侧 `--app-url` 冒烟调用 |
| `debug/kernel_parity.py` | 逐文件对拍 media-player 的内核适配路径与文件名基线：`MetadataReader.read` 字段、由 `_audio_album_key` 推导的 `album_key`、`MediaAlbum.artist`、`has_cover` 与视频时长；音频旧基线是 `_read_by_filename`、视频无旧时长、内嵌封面只看目录封面；预期差异（视频/音频时长精度、内核按规范读到文件名基线缺失的标签、封面选择顺序、`too_large` 超大封面、S5 格式级原生帧回退）走白名单，意外差异使退出码为 1；只读，不写索引与媒体文件；`--selfcheck` 在临时目录用合成最小容器验证字段形状 | 构建 / 验收工具（不是手工调试脚本）：S4 记录解析基线、S8 收口复跑；不进日常 lint 清单，也不进 CI 门禁；样本目录用 CLI 参数传（示例 `D:\媒体库\样本`） |
| `debug/kernel_bench.py` | 原生内核解析 / 抽帧基准：样本目录由调用方准备（目录不存在或没有支持的媒体时退出码 2），测量每个音频的解析耗时（内核适配 vs 文件名降级基线）与来源、每个视频的时长 / 内核抽帧耗时成功率解码器 / `scanner.cover_generator` 回退链、内核冷启动与启动后/负载后内存（Windows WorkingSet / Linux /proc；读不到为空）；Markdown（默认）或 `--json` 输出，只读，`--rounds` / `--kernel-bin` 可调 | 构建 / 验收工具（不是手工调试脚本）：S8 基准并写入 `native/BENCHMARKS.md`；需要真实样本与内核二进制（样本可外部用 ffmpeg 生成，ffmpeg 仅作生成测试样本的夹具，不进产品运行时），不进日常 lint 清单，也不进 CI 门禁；样本目录用 CLI 参数传（示例 `D:\媒体库\样本`） |

`check_private_paths.py` 读 `.config/plugins/*.json`、`.config/app.json`、`.config/app.yaml`、`.config/auth_token.txt`、`.config/principals.json`、`data/group-mesh/identity/*.json`（均未跟踪）。CI runner 上不存在这些配置，因此它不再是 CI 步骤，只在开发机提交前运行；在本地没有配置时会打印 SKIP 并以 0 退出。

→ 因此：注释、文档、用例里的示例路径一律写成 `D:\…` 占位，不要使用开发机真实路径。

## 一次性 / 手工工具

| 脚本 | 用途 |
| --- | --- |
| `new_plugin.py` | 插件脚手架，从 `tools/examples/hello-world` 生成可运行的新插件 |
| `sign-windows.ps1` | 给调用方指定的 Windows 产物签名：`-Path` 是待签文件，`-PfxPath` 是调用方提供的 PFX，口令来自 `-PfxPassword` 或 `CUBBY_SIGN_PFX_PASSWORD`；导入当前用户证书库、`signtool sign /fd SHA256`、校验签名者指纹后删除临时导入的证书。脚本不生成证书、不把证书装进受信任证书库、不把证书或私钥写进仓库；`.github/actions/windows-sign` 在 CI 里凭仓库 Secrets 调用它，本地构建不调用 |
| `plugin_ui_audit.py` | 插件页面骨架的浏览器验收：起真实壳（或 `--base-url` 复用实例）逐插件检查壳 chrome、内容 iframe 无 `.view-sub-sidebar` / `.view-toolbar` 等标记、导航与标题同步、分隔条 hover、`freshness` 挂载与控制台错误；另起隔离实例检查设置弹窗保存往返、搜索回填/清空与 mini EQ（`--base-url` 时跳过这三项）。用法：`venv/Scripts/python.exe tools/plugin_ui_audit.py [--plugin <name>] [--base-url <url>] [--json <path>]`。退出码 `0` 全部**检查项** PASS、`1` 有 FAIL、`2` 环境或参数错误（缺已构建的 `shell/frontend/dist`、Chrome 或 selenium）、`3` 没有 FAIL 但存在 SKIP（未验证项单独计数，SKIP 不算通过）；需要 `requirements-e2e.txt` 的 selenium，不进 CI |
| `fetch_lucide_icons.py` | 把 Lucide 图标冻结进仓库（构建期联网，运行时不联网） |
| `shoot_readme.py` `shoot_readme_setup.py` | README 配图抓取（隔离实例 + 有头 Chrome，截视口后转 WebP） |
| `test_fake_mpv.py` | 验证"假 mpv 截获 ncm-cli 播放 URL"的方案 |

`examples/` 是插件模板，`scenes/` 与 `readme_scenes.json` 是配图场景表。

## tools/debug/

手工调试脚本（带 `__main__`，不是测试）。它们原先放在 `tests/`，与 `unittest` 收集的用例混在一起：
一个文件是不是"测试"只靠文件名判断，混放的结果是"被收集但什么都不测"与"现场观察用的小工具"
共用同一个目录。现在统一放这里，`tests/` 只留被收集的用例、e2e 与 `harness/`。

- 直接运行：`venv/Scripts/python.exe tools/debug/<脚本名>.py`。脚本用
  `Path(__file__).resolve().parents[2]` 定位仓库根，因此在任意工作目录下都能跑。
- `kernel_session.py` 是构建 / 验收工具（见上表），不是手工调试脚本：用真实二进制跑
  协议会话与样本断言，不进日常 lint 清单，由 kernel-e2e（Windows / Linux with-gstreamer /
  Linux no-gstreamer）、打包流水线的产物直跑（`--bin`）与 `release.yml` Windows、
  `release.yml`/`package-smoke.yml` Linux `debian:13` 的应用侧冒烟（`--app-url`）调用。
`kernel_parity.py` 与 `kernel_bench.py` 同样是构建 / 验收工具：前者对拍内核解析与
文件名基线，后者测量解析 / 抽帧 / 内存 / 冷启动并输出基准；两者都不进日常 lint 与
  CI 门禁，样本目录由 CLI 传入。
- **都要过 `pyright main.py shell tools plugins`（零错误）与 ruff**：`tools/` 在两者的范围里，
  这是它们与 `tests/`（类型仍是基线）唯一的差别。selenium 按需导入并标注
  `# pyright: ignore[reportMissingImports]`——CI 的 typecheck 不装它；先 `sys.path` 注入再
  import 仓库模块的行按 `# noqa: E402` 逐行标注（`tests/**` 曾整体豁免这条规则）。
- 浏览器类脚本需要 `requirements-e2e.txt` 与 Chrome（定位逻辑在
  `tests/harness/browser_binary.py`）；纯进程内的探针（如 `debug_media_player_state_race.py`）
  只用运行时依赖。
- 新增手工脚本放这里，不要放回 `tests/`：`tools/check_tests.py` 要求 `tests/test_*.py`
  真的产出用例，没有用例的文件留在那里等于"绿着什么都没测"。
- **相册目录索引的基准**是 `tools/debug/bench_dir_index.py`（取代已删除的 bench_gallery.py，旧名字不要再引用）：
  它按项跑，默认从本地 `.config/plugins/image-viewer.json` 的 `root_dir` 取图库，只读——拦截插件与
  指纹库的写回，并比对缓存文件的 size/mtime。两道校准前置决定这次测量算不算数：机器忙或磁盘忙时
  以退出码 `4` 判本次作废；`--allow-busy` 会照常出数，但首行标注这些数字不得当门槛。发布前的门槛
  口径写在该脚本的说明里。

```bash
venv/Scripts/python.exe tools/debug/bench_dir_index.py --only stat,albums-warm,albums-entries --root D:\图库
```

## 约定

- **新增门禁要同时接进 `.github/workflows/ci.yml` 和根 [AGENTS.md](../AGENTS.md) 的提交前清单**，否则没有人会跑到它。
- **设计理由写在脚本自身**：每个脚本顶部写清"为什么需要它"，不要只写在文档里。
