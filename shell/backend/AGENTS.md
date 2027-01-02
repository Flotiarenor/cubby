# shell/backend

格子铺的 Python 后端：Flask 应用（`create_app()`）与插件契约。
根 [AGENTS.md](../../AGENTS.md) 的全局约定仍然适用。

## 模块地图

按"一次请求从壳到插件再回来"的顺序：

| 模块 | 职责 | 关键符号 |
| --- | --- | --- |
| `paths.py` | 用户数据 / 配置 / 插件搜索目录的唯一解析处 | `is_frozen` `is_portable` `get_user_data_dir` `default_user_data_dir` `get_config_dir` `get_plugin_search_dirs` `resolve_data_root` `get_install_dir` |
| `plugin_manager.py` | 发现并加载插件，收集受保护路径 | `PluginManager` `collect_protected_paths` |
| `plugin_base.py` | 插件基类与设置模式下的密钥处理 | `PluginBase` `secret_keys` `admin_only_keys` `mask_secrets` |
| `plugin_utils.py` | 插件同目录分片模块的加载 | `load_sibling` |
| `file_server.py` | Flask 路由、静态资源、状态页 | `create_app` `guard_admin_methods` `serve_shell_assets` `_status_response` |
| `media_catalog.py` | 统一媒体目录浏览契约（路径安全、面包屑、扩展名分类、目录扫描原语） | `is_safe_path` `resolve_safe_path` `classify_file` `list_directory` `list_system_roots` `scan_directory` `natural_sort_key` `is_hidden_name` `ScanResult` |
| `json_cache.py` | 插件共享的 JSON 落盘：原子写 + 版本/指纹校验的缓存读取 | `read_json` `write_json` `read_cached_json` `write_cached_json` `CACHE_VERSION_KEY` |
| `atomic_write.py` | `image-viewer` 旧散文件缩略图、Pixiv GIF/ugoira 成图与漫画 JPEG 共用的原子字节写：同目录随机唯一临时文件 `os.open(..., 0o666)`（遵 umask）+ `os.replace`，已存在目标保留原权限位；失败清理临时文件，避免 `mkstemp` 的 0600 权限与固定 `.tmp` 并发冲突 | `atomic_write_bytes` |
| `dirs.py` | 目录事实的唯一持有者：核对只 `stat` 目录、展开只扫变化目录并交回文件指纹；跨插件共享，插件不构造它 | `DirIndex` `Snapshot` `VerifyReport` `ExpandReport` `DEFAULT_MAX_STAT` `DIR_INDEX_VERSION` |
| `ports.py` | 插件组件与宿主的最小能力契约（Protocol，`PluginBase` 结构化满足） | `SettingsPort` `PersistPort` |
| `freshness.py` | 同步 / 校验引擎：插件声明规格，壳侧驱动；**持有 `DirIndex` 并暴露 `snapshot` / `mark_stale` / `invalidate` 三个委托**，把一趟处理拆成核对 / 展开 / 收集三段；版本章按目录推进，落后目录重算时 `derive` 条目带 `restamp` 标记，校验完成才给出可作破坏性判断的键集合；键格式迁移（`key_layout`）、目录索引 schema 版本、默认前缀去重、不可达根、`track_entries` 各有独立语义；目录集合变化与远端新鲜期各有独立信号；`rebuild` 占单飞且不预写 meta 章 | `FreshnessSpec` `FreshnessStore` `FreshnessEngine` `FsSource` `DirIndex` `engine_for` `verified_keys` `on_dirs_changed` `fresh_until` `start_verify` `rebuild` `track_entries` `restamp` `unreachable_roots` |
| `thumb_cache.py` | 缩略图缓存与维护；`generation` 列（默认 0）承接解析来源 / 解码器切换造成的封面字节变化，`render_version` 列（当前 2）让默认生成器升级后的旧缩略图行自动失效；默认生成只走 Rust（进程内 `image_native` 可用时优先，否则桌面 sidecar `image_thumbnail`），失败只记结构化日志与计数、返回 None 不写缓存，**无 Pillow 回退**；`fallback_stats` 为兼容保留旧键但 `fallback_*` 恒空/0 | `ThumbCache` `THUMBNAIL_RENDER_VERSION` `fallback_stats` `cache_stats` `clear_all_caches` |
| `native_platform.py` | 平台键与仓库内内核及进程内图像库相对路径的唯一实现（纯标准库；两者同目录） | `PlatformKeyError` `platform_key` `kernel_relative_path` `image_library_relative_path` |
| `image_native.py` | 进程内 Rust 图像库 ABI v1 的共享 ctypes 适配层（纯标准库）：六类操作 + 尺寸/dHash，统一 `NativeImage`/`NativeImageError`/`NativeImageUnavailable`/`Cancel`；库定位支持 `CUBBY_IMAGE_LIBRARY`/`CUBBY_IMAGE_LIB`（完整文件路径或 `off`）、Android native library 目录环境变量、冻结/开发安装位置；输出复制后在 finally 调用 `cubby_image_buffer_free`，取消句柄调用返回后才允许 `close`；运行时不导入 Pillow | `NativeImage` `NativeImageError` `NativeImageUnavailable` `Cancel` `thumbnail` `dimensions` `dhash` `gif_to_webp` `ugoira_to_webp` `reorder_strips` `available` `status` `reload` `ensure_loadable` |
| `native_kernel.py` | 原生内核 sidecar 的进程管理：定位 / 启动 / 协议收发 / 超时取消 / 重启冷却 / 状态 / 关闭；唯一持有内核进程与管道；后台批量方法（`image_thumbnail`）限额占用通用并发槽，给交互请求预留容量 | `KernelError` `KernelRequestError` `KernelTimeout` `KernelUnavailableError` `KernelProtocolError` `KernelProcess` `get_kernel` `shutdown_kernel` `kernel_status` `reset_kernel_for_tests` |
| `media_kernel.py` | 插件与壳诊断可见的领域门面：线协议结果映射为 `KernelOutcome` 四态；不含旧路径回退；`image_thumbnail` 支持方形 `max_size` 与协议 1.2 的 `max_width`/`max_height` 包围盒 | `KernelOutcome` `status` `capabilities` `parse_audio` `probe_video` `extract_audio_cover` `extract_frame` `image_thumbnail` |
| `tasks.py` | 后台任务 | `BackgroundTask` |
| `settings_store.py` | 每插件一个 JSON 的设置存储 | `SettingsStore` |
| `shell_prefs.py` `shell_info.py` | 壳的外观偏好与运行期信息 | `ShellPrefs` `ShellInfo` |
| `network_locations.py` | 本地目录到网络位置来源（团体 / 用户 / 共享目录 / 下级目录）的壳级登记，供共享目录组件在保存设置或重启后恢复「网络位置」行 | `NetworkLocationStore` `normalize_locations` `normalize_local_path` |
| `update_check.py` | 应用内检查更新：查 GitHub 最新发布、版本比较、安装形态判定、下载安装包并校验摘要；下载进度与取消走 `BackgroundTask`，落点 `<数据根>/updates/`，重定向逐跳校验 | `UpdateService` `api_methods` `get_updates_dir` `install_form` |
| `auth.py` `principal.py` | 访问令牌与主体权限 | `get_or_create_token` `PrincipalStore` `require_admin` `PrincipalScope` |
| `protected_paths.py` | 受保护路径的归一化与匹配 | `normalize` `matches` `is_protected` |
| `app_logging.py` | 日志与轮转 | `SafeRotatingFileHandler` `setup_logging` |
| `window_state.py` | 窗口状态（全屏等） | `get_state` `set_fullscreen` |
| `file_dialog.py` | 原生文件 / 目录选择 | `pick_path` |

入口 `main.py` 在仓库根目录，负责启动与装配，不在本目录。

## 规则

- **动态导入必须登记**：插件后端由运行时 `importlib` 加载，它 import 的每个 `shell.backend.*` 与第三方模块都要写进 `docs/Releases/spec_common.py` 的 `HIDDEN_IMPORTS`，第三方包同时写进 `requirements.txt`。判定与门禁见 [docs/Releases/AGENTS.md](../../docs/Releases/AGENTS.md)。
- **共享原生内核只经 `native_kernel` 持有进程**：只有它能启动、持有、停止内核并读写其 stdin/stdout/stderr；`media_kernel` 只把内核结果映射为 `KernelOutcome` 四态，不含旧路径回退；插件组件用完整点分路径 `from shell.backend.media_kernel import ...`（不用 `from shell.backend import media_kernel`），包在 `try/except ImportError` 中，导入失败按旧路径回退。`shutdown_kernel()` 只由壳的退出路径调用（`main.py` 在现有 `atexit` 注册段之前注册一次幂等兜底）。插件只 import `media_kernel` 是约定而非安全边界，文档不宣称强制隔离；内核不是 `docs/core-direction.md` 的插件 runtime，不走 manifest 的独立运行环境声明 / venv 发现，不经 `PluginBase.adapter_*`。`CUBBY_NATIVE_KERNEL` 只接受完整可执行文件路径或 `off`，仅作诊断与测试覆盖。
- **插件组件只 import 这里**：插件后端组件不是包、目录不在 `sys.path` 上，组件之间不能互相 import（门禁 `tools/check_plugin_layering.py` 的 R3 会拦）。无状态工具与跨组件契约因此放在本目录，由组件直接 `from shell.backend...` 引入；形态与迁移步骤见 [docs/plugin-backend-layout.md](../../docs/plugin-backend-layout.md)。这里给出的端口（`ports.py`）与工具（`json_cache.py`、`media_catalog.py`）因此成为插件后端的公开契约：改它们的签名等于改插件契约，`pyright main.py shell tools plugins` 会在插件侧把破坏点报出来。
- **用户数据只写在用户数据根**（由 `paths.py` 的 `get_user_data_dir()` 决定）：安装目录放只读资源，运行时不得往安装目录写文件 —— 否则覆盖升级会踩到旧版本留下的文件。便携模式由 exe 旁的 `PORTABLE_MARKER` 显式声明，不由"目录可写"推断。
- **设置存储只走原子写入**：`SettingsStore` 用 `tempfile` + `fsync` + `os.replace`，不要改回 `open(w)` 直接覆写。
- **静态资源的解析顺序属前端**：见 [shell/frontend/AGENTS.md](../frontend/AGENTS.md)。

## 先读

改某个模块前，先读它顶部的 docstring：它为什么存在写在代码里，不是写在文档里。
