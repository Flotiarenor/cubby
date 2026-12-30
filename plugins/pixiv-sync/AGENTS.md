> pixiv-sync ｜ manifest: plugins/pixiv-sync/manifest.json

## 定位与形态

- 职责：拉取 Pixiv 关注画师的全部作品与当前用户的公开收藏，把作品按画师目录下载进下载根，并把作品 id 记入去重集合，供宿主相册直接显示。
- 形态：内嵌 companion 插件；宿主插件是 `image-viewer`（`manifest.json` 的 `dependencies` 声明依赖，`PixivSyncPlugin._get_host` 通过 `get_dependency` 取得实例）。入口来自 `PixivSyncPlugin.get_extensions`：新壳读 `native` 声明，在宿主页内容槽渲染 `replace` 型原生面板，逻辑页是 `frontend/native.html`（只提交 schema blocks 并处理动作）；不认 `native` 的旧壳回落 `embedUrl` → `frontend/index.html` 的完整页面。
- `manifest.json` 关键字段：`name` = `pixiv-sync`；`backend.entry` = `backend/main.py`；`backend.class` = `PixivSyncPlugin`；`frontend.entry` = `frontend/index.html`；`frontend.route` = `/pixiv-sync`；`permissions` = `filesystem:read`、`filesystem:write`、`network`；`dependencies` = `["image-viewer"]`；`libs` = `["backend/libs", "backend"]`；`icon` = `icon:palette`；`hidden` = `true`。
- 旧内嵌页的宿主容器：`HostChannel.mountToolbar` 的 `container` 取 `host-toolbar`，`selector` 取 `#psync-global-actions`，宿主把它解析到 `image-viewer` 的 `#extension-view-actions`。原生面板不再使用宿主工具栏。
- 设置归属：原生面板顶栏的「设置」发 `open-settings`，由壳拦截并用 `PluginSettingsModal` 打开本插件的 `settings_schema`；保存成功后壳向逻辑页回发 `settings-saved`，逻辑页重读状态。面板不再自绘设置页，`refresh_token` 的清除由弹窗的显式清除能力承担；原生面板仍保留「清除 Token」内容动作作为账号级快捷入口。旧 `index.html` 的设置仍走 `HostChannel.requestSettings` / `openSettingsModal`。

## 文件地图

| 文件 | 职责 | 关键符号 |
| --- | --- | --- |
| `plugins/pixiv-sync/manifest.json` | 插件清单：入口、依赖、权限、图标 | `name`、`displayName`、`icon`、`dependencies`、`permissions`、`libs`、`backend.entry`、`backend.class`、`frontend.entry`、`frontend.route`、`hidden` |
| `plugins/pixiv-sync/backend/main.py` | 入口：设置 schema 引用、API 表、壳按名调用的钩子、装配（入口守卫与 store 都在这里建）以及既有模块与用例按实例取用的短委派 | `PixivSyncPlugin`、`settings_schema`、`register_api`、`get_extensions`、`get_cache_dir`、`freshness_spec`、`on_load`、`on_unload`、`on_settings_changed`、`start_oauth`、`finish_oauth`、`guard`、`recheck_store`、`_get_host`、`_invalidate_host_derived`、`_host_data_root`、`_root`、`_ids_file`、`_tasks_file`、`_artists_file`、`_client`、`_db`、`_load_ids`、`_load_selected_artists`、`_scan_existing_ids`、`_max_download`、`_max_requests`、`_workers`、`_scan_workers`、`_pixiv_client`、`_rate_limiter`、`_thread`、`_cancel_flag`、`_cancel_event` |
| `plugins/pixiv-sync/backend/pixiv_sync/operations.py` | 入口守卫：串行化「检查 → 启动后台任务」、前台操作互斥与四类维护任务的忙检查 | `OperationGuard`、`guard_start`、`guard_foreground`、`other_busy`、`foreground_busy` |
| `plugins/pixiv-sync/backend/pixiv_sync/labels.py` | 作者目录显示名映射：`artists.json` 的 uid → 目录名，配 `authors.name`（优先）/`works.user_name`（回退）→ 作者当前名；经宿主 `apply_directory_labels` 整份写入并转交改名对；不扫描图片、不读宿主相册配置 | `DirectoryLabels`、`mapping`、`sync` |
| `plugins/pixiv-sync/backend/pixiv_sync/const.py` | 纯数据：设置项 schema、扩展入口声明、缓存子目录、刷新基建的扩展名 | `CACHE_SUBDIR`、`FRESHNESS_INCLUDE`、`SETTINGS_SCHEMA`、`extensions` |
| `plugins/pixiv-sync/backend/pixiv_sync/paths.py` | 下载根与派生路径；任务运行期间固定根（`begin_task`/`finish_task` 深度计数） | `CachePaths`、`root`、`begin_task`、`finish_task`、`active_depth`、`reset`、`pixiv_root`、`cache_dir`、`ids_file`、`failed_file`、`tasks_file`、`artists_file`、`works_file`、`selected_file` |
| `plugins/pixiv-sync/backend/pixiv_sync/session.py` | Pixiv 客户端、认证与令牌轮换回写、全局限速与 429 冷却；任务级独立 client（`task_scope`）与认证锁，共享缓存只给无任务上下文的调用方 | `PixivSession`、`client`、`new_client`、`task_scope`、`cached_client`、`reset_client`、`authenticate`、`note_rate_limited`、`cooldown_seconds`、`apply_rate_setting` |
| `plugins/pixiv-sync/backend/pixiv_sync/records.py` | 去重集合与永久跳过集合的内存态与落盘时机 | `IdRecords`、`downloaded`、`save_downloaded`、`failed`、`save_failed`、`clear_failed`、`reset` |
| `plugins/pixiv-sync/backend/pixiv_sync/limits.py` | 设置项里的数量上限与并发数 | `SettingsLimits`、`max_download`、`max_requests`、`scan_workers`、`workers` |
| `plugins/pixiv-sync/backend/pixiv_sync/workspace.py` | 清单 SQLite 连接、任务状态文件、下载根的固定 | `TaskWorkspace`、`db`、`close_db`、`tasks_file`、`load_task`、`persist_task`、`begin`、`finish`、`pinned` |
| `plugins/pixiv-sync/backend/pixiv_sync/library.py` | 本地图片树 → 已下载作品集合（统一刷新基建的钩子与按清单对账，含清单 done 同步）；`state()` 投影带 `version_stale` / `stale_dirs` | `LocalLibrary`、`cache_dir`、`engine`、`spec`、`state`、`derive`、`prune`、`audit`、`pass_end`、`rebuild`、`engine_keys`、`local_pages`、`sync_ids_from_keys`、`scan_existing_ids` |
| `plugins/pixiv-sync/backend/pixiv_sync/selection.py` | 画师名单读取（带 mtime 缓存）与模板重写 | `ArtistSelection`、`selected`、`reset`、`open_config`、`read_text_robust` |
| `plugins/pixiv-sync/backend/pixiv_sync/runner.py` | 同步/刷新任务线程、取消、重试与任务级 client 的使用；全量重建自动多轮（每轮请求预算 150、轮间 90 秒，429 等冷却后继续）；任务收尾只在 `downloaded > 0` 时通知宿主；根固定解除后的延迟重置委托 `RuntimeSettings` | `SyncRunner`、`rebuild_following`、`REBUILD_PAUSE_SECONDS`、`invalidate_host`、`_run_sync`、`_run_refresh`、`sync_following`、`sync_bookmarks`、`refresh_following_lists`、`refresh_bookmarks_lists`、`cancel_task`、`cancel_event`、`task_snapshot`、`is_running`、`is_active`、`after_external_task`、`reset_root_state`、`apply_settings_changed`、`shutdown` |
| `plugins/pixiv-sync/backend/pixiv_sync/refresh.py` | 只刷新名单后台任务的执行体（从 runner 抽出以控制行数） | `run_refresh_task` |
| `plugins/pixiv-sync/backend/pixiv_sync/runtime.py` | 任务运行期的根固定延迟重置与换根缓存重置：延迟标记、换根后重载任务与清理缓存 | `RuntimeSettings`、`finish_task`、`after_external_task`、`reset_root_state`、`apply_settings_changed` |
| `plugins/pixiv-sync/backend/pixiv_sync/maintenance.py` | 显式维护动作：刷新已下载记录、校验本地内容、停止校验；同步任务或来源重校验运行中时拒绝执行 | `Maintenance`、`refresh_downloaded`、`verify_downloaded`、`cancel_verify` |
| `plugins/pixiv-sync/backend/pixiv_sync/manual.py` | 单张作品下载/覆盖：接受作品 ID 或链接；任务级 client 与根固定；普通作品按页下载/覆盖，多页旧的根文件先规范化进 `{id}/{id}_p0`，补页只补缺页；已转换页按 `{id}.webp`/`{id}.gif` 互认跳过；ugoira 重下为 WebP；覆盖先写临时文件再替换，失败保留旧文件；成功后清理旧 ugoira GIF，并把来源写入 works.db（已有分支保留、缺失行写 manual） | `SingleDownload`、`parse_work_input`、`incomplete_manual_ids`、`task_scope` |
| `plugins/pixiv-sync/backend/pixiv_sync/local_pages.py` | 本地页文件辅助：扩展名识别、页文件查找、同内容判定、旧根页规范化、旧 GIF 清理 | `IMAGE_EXTS`、`as_int`、`safe_ext`、`page_files`、`has_page`、`same_content`、`normalize_root_pages`、`remove_legacy_gif` |
| `plugins/pixiv-sync/backend/pixiv_sync/manual_fill.py` | 补齐 manual/available/done=0 的缺页：逐作品调用单张下载内部入口；任务级 client、根固定、失败项加锁；重试前按当前缺页集合过滤失效项；后台任务带进度、取消、结构化失败项 | `ManualFill`、`start`、`cancel`、`retry_failed`、`retry_one`、`failures`、`state` |
| `plugins/pixiv-sync/backend/pixiv_sync/gif_batch.py` | GIF 批量转换/回退：从 `works.urls` 重新下载原始 GIF，转无损 WebP 或恢复 GIF；跳过 lost/无来源与 ugoira；保留结构化失败项（作品、页码、URL、原因、方向）并支持单条/失败项重试；致命失败不吞、批末通知宿主一次 | `GifBatch`、`start`、`cancel`、`retry_failed`、`retry_one`、`failures`、`state` |
| `plugins/pixiv-sync/backend/pixiv_sync/info_fill.py` | 信息待补：按 ID 查询 Pixiv 详情补全 available 作品的 title/user/tags/urls（保留 kind/done/本地文件），404 或无可用 URL 按来源规则归为 lost；任务级 client、根固定；`incomplete` 按合并后字段判定 | `InfoFill`、`start_batch`、`start_one`、`cancel`、`unknown_to_local`、`pending_summary`、`unknown_summary`、`state` |
| `plugins/pixiv-sync/backend/pixiv_sync/info_store.py` | 信息待补的 SQLite 读写（按当前 workspace 取库）：待补元数据、unknown 列表、保留 kind/done 的元数据更新、来源归 lost、空名保护与 unknown 转仅本地；`fill_metadata` 返回合并后的 state/missing | `InfoStore`、`metadata_pending`、`list_unknown`、`fill_metadata`、`mark_lost`、`set_author`、`unknown_to_local` |
| `plugins/pixiv-sync/backend/pixiv_sync/status.py` | `get_status` 聚合：任务、清单统计（含 manual 分支）、账号、本地校验、来源重校验、信息待补与失败项进度；任务 `state()` 异常按缺失处理 | `StatusReport`、`report` |
| `plugins/pixiv-sync/backend/pixiv_sync/recheck.py` | 来源重校验：本地盘点、在线补录来源/标签/作者、本地确认（404）、占位图清理、unknown、旧 ugoira 重新入队；进度/取消/续跑；来源可查时按 `authors.name` 优先校正目录；`incomplete` 只计本轮导入后仍缺页的手动作品 | `Recheck`、`start`、`cancel`、`state`、`_is_placeholder` |
| `plugins/pixiv-sync/backend/pixiv_sync/recheck_scan.py` | 重校验的本地扫描辅助：占位图字节判定、图片扫描（跳过 0 字节）、`artists.json` 反查、目录作者多数决与一级目录解析 | `PLACEHOLDER_SIZE`、`PLACEHOLDER_SHA256`、`is_placeholder`、`scan_local`、`artists_by_name`、`dir_authors`、`top_dir` |
| `plugins/pixiv-sync/backend/pixiv_sync/recheck_folders.py` | 重校验后的画师目录校正：本地 `available` 来源按当前作者名改目录并更新 `artists.json`（`authors.name` 优先、`works.user_name` 回退）；仅目录归属唯一、目标不存在、名字非空时改；冲突/空名/归属不明跳过；回调与缓存保存失败只记 warning，不打断其余目录 | `reconcile_available_folders` |
| `plugins/pixiv-sync/backend/pixiv_sync/recheck_store.py` | 重校验与单张来源的 SQLite 写入器：按当前 workspace 取库，构造不写库；`repair_placeholder_sources()` 显式、幂等、失败只记 warning；`get_work` 按 id 单行读取；`source_state`、作者/别名/归档、unavailable、unknown | `RecheckStore`、`list_works`、`get_work`、`upsert_work`、`delete_work`、`add_unavailable`、`add_unknown`、`set_author`、`set_alias`、`author_aliases`、`authors`、`repair_placeholder_sources`、`manual_counts` |
| `plugins/pixiv-sync/backend/pixiv_sync/source_repair.py` | 来源 URL 规范化：识别 `limit_unknown_360` 占位地址、归一非列表输入并判断是否还有可用来源 | `is_placeholder_url`、`has_usable_urls`、`normalize_urls` |
| `plugins/pixiv-sync/backend/pixiv_sync/limiter.py` | 全局请求限速、限流异常、每轮请求预算与任务请求计数 | `RateLimitError`、`RateLimiter`、`RateLimiter.set_rate`、`RateLimiter.wait`、`RateLimiter.calls`、`RequestBudget`、`RequestBudgetExceeded`、`RequestMetrics`、`RequestMetrics.apply` |
| `plugins/pixiv-sync/backend/pixiv_sync/tasks.py` | 任务状态机：创建、原子落盘、重启恢复 | `new_task`、`persist_task`、`load_task` |
| `plugins/pixiv-sync/backend/pixiv_sync/store.py` | 去重与失败跳过记录的读写、本地图片扫描、应有页数判据 | `ID_NAME_RE`、`expected_pages`、`load_ids`、`save_ids`、`load_failed_ids`、`save_failed_ids`、`scan_local`、`_parse_ids`、`_raw_ids` |
| `plugins/pixiv-sync/backend/pixiv_sync/db.py` | 待下载清单 SQLite（`works` / `tags` / `work_tags` / `meta` / `authors` / `author_aliases` / `unavailable` / `unknown_works` 表）与完整性判据；`works.source_state` 标记来源可用/丢失；写路径统一按「无可用 URL → lost + urls=[]」归类；`replace_artist(..., scan=None)` 不写断点；清单更新时用作品里的作者名更新 `authors` / `works.user_name` | `WorksDB`、`conn`、`close`、`save_pending`、`save_pending_preserve`、`replace_artist`、`begin_backfill`、`load_pending`、`counts`、`mark_done`、`mark_done_ids`、`reset_done_ids`、`work_page_counts`、`incomplete_ids`、`importable_ids`、`_insert_work_row`、`_remember_authors`、`_work_to_item`、`_item_to_work_value`、`_save_scan` |
| `plugins/pixiv-sync/backend/pixiv_sync/db_schema.py` | 清单库建表、旧库补列与索引 | `ensure_schema` |
| `plugins/pixiv-sync/backend/pixiv_sync/artist.py` | 画师目录解析：名字清洗（路径分隔符忽略、其余非法字符换下划线）、id→名字缓存、改名迁移与同名消歧 | `sanitize`、`load_cache`、`save_cache`、`artist_dir`、`_disambiguate`、`_other_dir_names`、`_WINDOWS_RESERVED` |
| `plugins/pixiv-sync/backend/pixiv_sync/scan.py` | 关注清单状态机：画师级断点（`done_uids` + 完整同步下界 `synced_at`）、聚合增量与逐画师兜底编排、`scan_following.backfill` 一次性全量回补（合并保留现有行）、全量扫描按 `max_requests` 逐画师翻页请求预算截断（未翻完的画师不记 done）、结果合并 | `fetch_following`、`collect_following_pending`、`_scan_artist_window` |
| `plugins/pixiv-sync/backend/pixiv_sync/follow.py` | 关注画师抓取：逐画师 `illust` 与 `manga` 的增量尾巴/全量、`illust_follow` 聚合流（停止条件要求整页已入库且回到下界）；全量回补按合并路径，不把本轮已收 id 当兜底尾巴；全量翻页逐次占用 `RequestBudget` | `MAX_FOLLOW_PAGES`、`_created_ts`、`_known_floor`、`fetch_artist`、`_fetch_follow_stream` |
| `plugins/pixiv-sync/backend/pixiv_sync/scan_items.py` | 清单条目构造：列表响应 → 待下载 item（关注与收藏共用） | `safe_int`、`extract_all_urls`、`build_item`、`uid_of`、`flatten_items`、`group_items` |
| `plugins/pixiv-sync/backend/pixiv_sync/bookmarks.py` | 收藏清单：`next_qs` 翻页断点与增量尾巴 | `collect_bookmarks_pending` |
| `plugins/pixiv-sync/backend/pixiv_sync/gif_convert.py` | GIF → 无损 WebP：经 `shell.backend.image_native.gif_to_webp`（Rust 流式、保留 loop/时长；多帧为动画容器、单帧为静态 VP8L）；目标经 `shell.backend.atomic_write.atomic_write_bytes`（同目录唯一临时文件 + `os.replace`）落盘，库不可用/unsupported/too_large/写盘失败清理临时并返回 False、保留原 GIF；下载时成功才删原 GIF；运行时不导入 Pillow | `convert_gif_to_webp`、`convert_downloaded_gif` |
| `plugins/pixiv-sync/backend/pixiv_sync/download.py` | 按清单并行下载、404 永久跳过、ugoira 分流、下载后按设置把 GIF 转成无损 WebP、画师目录归属、清单 `done` 随每批下载写回（面板统计读这一列） | `download_pending`、`process_illust`、`process_ugoira`、`all_image_urls`、`_work_id`、`_safe_int`、`_safe_ext` |
| `plugins/pixiv-sync/backend/pixiv_sync/ugoira.py` | ugoira zip 帧序列 → 动画 WebP：保留 zip 解析/帧数/单帧体积/延时校验与通过 Rust 文件头尺寸的累计像素校验；按原帧顺序把每帧写到系统临时目录（扩展名白名单，否则 `.png`），调用 `image_native.ugoira_to_webp`（q90、loop=0、Rust 丢 alpha 保留 RGB、流式、独立输出上限）；成功字节写目标同目录临时文件再 `os.replace`，任何失败抛 `PixivError`（含内核错误码）并清理临时目录/临时输出、不写半截目标 | `parse_metadata`、`convert`、`_frame_suffix`、`DEFAULT_DELAY_MS`、`WEBP_QUALITY`、`MAX_FRAMES`、`MAX_FILE_BYTES`、`MAX_TOTAL_PIXELS` |
| `plugins/pixiv-sync/backend/pixiv_sync/oauth.py` | 内置 OAuth PKCE 向导：生成登录地址与用授权码换 token | `start`、`finish` |
| `plugins/pixiv-sync/tool/pixiv_purge_non_original.py` | 伴侣命令行工具（随包分发）：纯标准库读 PNG/JPEG/GIF/BMP/WebP 文件头尺寸（不导入 Pillow），删除 1200px 缩放图并清除记录以便重下原图 | `THRESHOLD`、`ID_NAME_RE`、`CACHE_SUBDIR`、`image_size`、`scan_works`、`classify`、`prune_empty_dirs`、`main` |
| `plugins/pixiv-sync/tool/pixiv_unmark_recent.py` | 伴侣命令行工具：把已下载记录改回未下载（只改记录） | `ID_NAME_RE`、`CACHE_SUBDIR`、`collect_ids_in_window`、`collect_missing_ids`、`main` |
| `plugins/pixiv-sync/tool/pixiv_backfill_following.py` | 伴侣命令行工具：确认后把 `scan_following` 的 `backfill` 标记置真，触发一次全量合并回补；可重复运行不重置进度 | `CACHE_SUBDIR`、`load_scan_meta`、`mark_backfill`、`main` |
| `plugins/pixiv-sync/tool/cli_support.py` | 三个工具共用：下载根定位、原子改 JSON 记录、重置清单 done | `is_tty`、`data_root_from_json`、`data_root_from_yaml`、`resolve_root`、`strip_ids`、`reset_done_in_db`、`write_json` |
| `plugins/pixiv-sync/backend/libs/pixiv_mini.py` | 精简的 Pixiv 客户端（vendored 依赖，移植自 pixivpy 3.13.0，The Unlicense）：refresh_token 认证、关注新作、关注列表、用户作品、收藏、下载与翻页 | `PixivClient`、`PixivError`、`PixivCancelled`、`JsonDict`、`stop_event`、`set_stop_event`、`generate_pkce`、`login_url`、`auth`、`auth_with_code`、`set_auth`、`illust_follow`、`user_following`、`user_illusts`、`user_bookmarks_illust`、`illust_detail`、`ugoira_metadata`、`download`、`parse_qs` |
| `plugins/pixiv-sync/frontend/native.html` | 原生逻辑页骨架：无样式、无 chrome，只装载统一客户端与业务脚本；带刷新控件的隐藏挂载点 | `/shell/native-client.js`、`js/native.js`、`#pixiv-freshness` |
| `plugins/pixiv-sync/frontend/js/native.js` | 原生面板逻辑：拉状态、按文档式版式编译 schema blocks 与顶栏 toolbar、处理动作（含单张草稿 `manual-draft`）、按任务状态轮询；打开面板时挂载刷新控件并发起一次被动同步 | `state`、`STATUS_IDLE_MS`、`STATUS_RUNNING_MS`、`STATUS_COOLDOWN_MS`、`ACTIVE_STATES`、`TASK_STATES`、`TASK_KINDS`、`MISSING_FIELDS`、`GIF_DIRECTIONS`、`UNKNOWN_REASONS`、`client`、`freshness`、`render`、`buildBlocks`、`buildToolbar`、`signature`、`text`、`collect`、`metaText`、`statsBlock`、`alertBlocks`、`taskSection`、`gifBlocks`、`fillBlocks`、`infoPendingBlock`、`infoFillSummary`、`missingText`、`unknownReason`、`gifDirectionLabel`、`actionsSection`、`accountSection`、`librarySection`、`verifySummary`、`verifyLibrary`、`cancelVerify`、`recheckSummary`、`recheckSources`、`cancelRecheck`、`mainBlocks`、`failureBanner`、`pendingBlock`、`confirmBlock`、`oauthBlocks`、`manualInlineForm`、`singleDownload`、`loadStatus`、`mountFreshness`、`syncFreshness`、`reloadAfterSync`、`schedulePoll`、`restartPoll`、`tick`、`sentNotice`、`dispose`、`init`、`startTask`、`refreshNow`、`cancelTask`、`retryFailed`、`startOauth`、`finishOauth`、`clearToken`、`openConfig`、`askRetryFailed`、`askRebuild`、`askLogout`、`payloadId`、`startMetadataTask`、`fillMetadata`、`fillMetadataOne`、`cancelMetadataFill`、`askUnknownToLocal`、`unknownToLocal`、`retryGifFailures`、`retryGifOne`、`retryFillFailures`、`retryFillOne`、`manual-draft`、`taskBusy`、`libraryBusy`、`taskOutcomeBlocks`、`manualRow`、`gifRow`、`recheckBlocks`、`saveGifDefault`、`startGifBatch`、`cancelGifBatch`、`fillMissing`、`cancelManualFill`、`handleAction`、`open-settings`、`settings-saved` |
| `plugins/pixiv-sync/frontend/index.html` | 旧壳回落页：内联 `<style>` 与内联 IIFE 脚本，承载状态栏、操作按钮、进度条、OAuth 弹窗 | 见「前端结构」一节 |

**落盘产物**：作品图片写在 `<root>/pixiv/` 下（多图入 `{作品id}/` 子文件夹，无画师信息的作品入 `未分类`），目录由 `artist.artist_dir` 解析、由 `download.download_pending` 落盘；缓存写在 `<root>/.cache/pixiv-sync/`（`CACHE_SUBDIR`）：`downloaded_ids.json`（`store.load_ids` / `store.save_ids`）、`failed_ids.json`（`store.load_failed_ids` / `store.save_failed_ids`）、`artists.json`（`artist.load_cache` / `artist.save_cache`）、`tasks.json`（`tasks.load_task` / `tasks.persist_task`）、`works.db`（`WorksDB`）、`selected_artists.txt`（`ArtistSelection.selected` / `ArtistSelection.open_config`）；壳的指纹库 `freshness.db` 由 `PluginBase.get_cache_dir` 指向同一目录。JSON 落盘统一走 `shell.backend.json_cache.write_json`（临时文件 + fsync + `os.replace`）。三个伴侣工具（`plugins/pixiv-sync/tool/`）直接改这些文件：共用的 `cli_support.strip_ids` / `cli_support.reset_done_in_db`；回补工具把 `works.db` 的 `meta.scan_following` 加上 `backfill` 标记。

## 后端 API 契约

`register_api` 暴露的方法如下表。

| 方法 | 入参 | 返回 | 用途 |
| --- | --- | --- | --- |
| `get_status` | 无 | `{task, root_dir, token_configured, gif_to_webp, downloaded_total, running, selected_artists, selected_file, following_total, following_done, pending_following, bookmarks_total, bookmarks_done, pending_bookmarks, manual_total, manual_done, manual_incomplete, manual_available_total, manual_available_done, manual_available_incomplete, manual_lost_total, other_done, failed_skipped, rate_limit_cooldown, library, recheck, manual_fill, gif_batch, info_fill, metadata_pending, unknown_works}` | 状态轮询与界面刷新；`library` 是本地内容索引的投影（`busy` / `task` / `entries` / `dirs` / `last_verify_at` / `version_stale` / `stale_dirs`）；`recheck`/`manual_fill`/`gif_batch`/`info_fill` 是重校验、补页、GIF 批量与信息补齐的进度投影（`available` / `busy` / `task` / `last_report`；`gif_batch` 与 `manual_fill` 另带 `failures` / `failure_count` 结构化失败项）；`metadata_pending` 是 available 且缺 title/user_name/tags 的待补作品（`count` / `items`，条目含作品 ID、标题、缺失字段）；`unknown_works` 是 unknown 条目（`count` / `items`，含作品 ID、原因、发现时间）；`gif_to_webp` 是下载时默认转 WebP 的当前开关；`manual_*` 是 manual 分支的旧总数/完成数；新的 `manual_available_*` 与 `manual_lost_total` 拆出来源可用/失效两格；`metadata_pending` / `unknown_works` 带 `truncated`；`recheck` / `info_fill` 的 `task` 是 BackgroundTask 投影（含 `success` / `errors` / `state`） |
| `sync_following` | 无 | `{ok, data: {kind}}`，占用中返回 `{ok: false, error}` | 启动「同步画师」任务，内部先刷新关注清单再下载 |
| `rebuild_following` | 无 | `{ok, data: {kind}}`，占用中返回 `{ok: false, error}` | 启动「全量重建」：置位 `scan_following.backfill`（已有进度保留），自动多轮执行关注同步；每轮翻页预算 150 次、轮间 90 秒，429 停一轮等冷却后继续；取消或失败保留进度；不删除本地文件，不自动跑本地校验/来源重校验 |
| `sync_bookmarks` | 无 | `{ok, data: {kind}}`，占用中返回 `{ok: false, error}` | 启动「同步喜欢」任务，内部先刷新收藏清单再下载 |
| `refresh_following_lists` | 无 | `{ok}`，占用中返回 `{ok: false, error}` | 只刷新关注清单、不下载 |
| `refresh_bookmarks_lists` | 无 | `{ok}`，占用中返回 `{ok: false, error}` | 只刷新收藏清单、不下载 |
| `refresh_downloaded` | 无 | `{ok, total, imported, stale_removed, zero_removed, failed_cleared, incomplete, incomplete_skipped}` | 只导入：把手动放入的作品并入已下载记录（不重置 `done`）；面板不单独提供按钮，由 `verify_downloaded` 覆盖 |
| `verify_downloaded` | 无 | `{ok, started, running}`，占用中返回 `{ok: false, error}` | **启动**本地内容校验（后台任务，立即返回）：导入、移除失效、清 0 字节与失败记录，并把缺页作品的 `done` 重置以便下次同步补齐。进度经 `get_status.library` 回传；旧壳无刷新基建时同步走盘并返回 `{finished: true, ...}`；同步、其他维护任务或前台操作进行中拒绝执行 |
| `cancel_verify` | 无 | `{ok, cancelled}`，同步占用时 `{ok: false, error}` | 停止正在跑的本地内容校验；没有校验任务时幂等返回 `cancelled: false`，被动同步阶段返回可读的占用原因 |
| `recheck_sources` | 无 | `{ok, started, running}`，占用中返回 `{ok: false, error}` | **启动**来源重校验（后台任务，立即返回）：本地盘点、在线补录来源可查作品（缺页作品仍补入但 `done=0`，报告 `incomplete` 只计本轮导入后仍缺页的手动作品，`imported` 按实际落为 available 计）、404 本地真图按作者别名记 `lost`、占位图清理并写 `unavailable`、旧 ugoira 重新入队（含无 works 行的本地旧 GIF）；来源可查且目录归属唯一的画师目录按当前作者名校正（`authors.name` 优先、`works.user_name` 回退），并向宿主发 `invalidate_derived`，其余不移动。在线只查本地无来源真图与占位图，不扫描已有 DB 的全量 404；进度经 `get_status.recheck` 回传 |
| `cancel_recheck` | 无 | `{ok}`，无任务返回 `{ok: false, error}` | 停止正在跑的来源重校验 |
| `fill_missing_pages` | 无 | `{ok, started, running}`，占用中返回 `{ok: false, error}` | **启动**补齐手动缺页（后台任务，立即返回）：只遍历 manual/available/done=0，按缺失页补齐，不覆盖已有页；失败项保留在 `get_status.manual_fill.failures`（作品 ID + 原因）；进度/取消经 `get_status.manual_fill` 回传；不重下 137 中已完整的 128 条 |
| `cancel_manual_fill` | 无 | `{ok}`，无任务返回 `{ok: false, error}` | 停止正在跑的补齐缺页 |
| `retry_fill_failures` | 无 | `{ok, started, running}`，占用中返回 `{ok: false, error}` | 重试当前记录的补齐缺页失败项（同一互斥/进度/取消机制） |
| `retry_fill_failure` | `target: str` | `{ok, started, running}`，失败返回 `{ok: false, error}` | 单条重试一条补齐缺页失败项 |
| `gif_to_webp_all` | 无 | `{ok, started, running}`，占用中返回 `{ok: false, error}` | **启动**图库 GIF 全部转 WebP（后台任务）：从来源重下原始 GIF 再转无损 WebP，失败保留原 GIF 与结构化失败项；进度/取消经 `get_status.gif_batch` 回传 |
| `restore_gifs` | 无 | `{ok, started, running}`，占用中返回 `{ok: false, error}` | **启动**图库原 GIF 回退（后台任务）：从来源重下原始 GIF 并替换对应 WebP，不做反向转码；忽略下载时默认开关 |
| `cancel_gif_batch` | 无 | `{ok}`，无任务返回 `{ok: false, error}` | 停止正在跑的 GIF 批量任务 |
| `retry_gif_failures` | 无 | `{ok, started, running}`，占用中返回 `{ok: false, error}` | 重试当前记录的 GIF 失败项（同一互斥/进度/取消机制） |
| `retry_gif_failure` | `work_id: str/int`、`page: int`、`direction: str` | `{ok, started, running}`，失败返回 `{ok: false, error}` | 单条重试一条 GIF 失败项（作品、页码、方向定位） |
| `fill_metadata` | 无 | `{ok, started, running}`，占用中返回 `{ok: false, error}` | **启动**批量元数据补齐（后台任务）：只按待补作品 ID 请求 Pixiv 详情，补 title/user/tags/urls；保留原 kind/done/本地图片；404 或无可用 URL 按来源规则归为 lost；进度/取消经 `get_status.info_fill` 回传 |
| `fill_metadata_one` | `target: str/int` | `{ok, started, running}`，失败返回 `{ok: false, error}` | 单条补齐一件待补作品的元数据（同一互斥/进度/取消机制） |
| `cancel_metadata_fill` | 无 | `{ok}`，无任务返回 `{ok: false, error}` | 停止正在跑的元数据补齐 |
| `unknown_to_local` | `target: str/int` | `{ok, id, kind, source_state}`，失败返回 `{ok: false, error}` | 人工确认后把 unknown 条目转为 manual/仅本地（lost）记录：不删除本地图片、不伪造来源；已有作品行保留原 kind/done 等字段 |
| `download_work` | `target: str`、`overwrite: bool` | `{ok, id, type, title, downloaded, overwritten, skipped, legacy_gif_removed, message}`，失败返回 `{ok: false, error}` | 单张作品下载/覆盖：接受作品 ID 或链接；同步、本地校验、任一维护任务或前台操作进行中拒绝执行；覆盖先写临时文件，失败保留旧文件；成功后并入已下载记录、清失败记录、写清单 `done`，并按作品是否已有清单行走原分支或 `manual` 写入来源；ugoira 成功后删除旧 GIF |
| `retry_failed` | 无 | `{ok, cleared, kind}`，占用中返回 `{ok: false, error}` | 清空 `failed_ids.json` 并按最近任务来源重新同步 |
| `cancel_task` | 无 | `{ok}` | 立刻取消：任务当场定稿为 `cancelled` 并落盘，不等后台线程；线程的写回随后被取消令牌挡住 |
| `open_config` | 无 | `{ok, file}`，失败返回 `{ok: false, error}` | 重写画师名单模板并打开其所在文件夹 |
| `start_oauth` | 无 | `{ok, url, challenge}`，失败返回 `{ok: false, error}` | OAuth 第一步：生成 PKCE 挑战并打开登录页 |
| `finish_oauth` | `code: str` | `{ok, user_id}`，失败返回 `{ok: false, error}` | OAuth 第二步：用授权码换 token 并回写 `refresh_token` |
| `get_settings` | 无 | `dict`，凭据类键返回掩码 | 继承 `PluginBase`，供壳设置弹窗回填 |
| `save_settings` | `settings: dict` | `{success, error}` | 继承 `PluginBase`，写入后触发 `on_settings_changed`；`refresh_token` 传空字符串即清除凭据 |

入口守卫：启动类 API 经 `OperationGuard` 串行化「检查 → 启动后台任务」；前台操作（`refresh_downloaded`、`download_work`、`unknown_to_local`）占用前台标志并固定下载根，与后台任务互斥；任务级 client（`PixivSession.task_scope`）让取消后立刻开始的新任务与旧收尾线程各用各的取消令牌，认证在会话锁内串行；设置变更在有任务或前台操作存活时延迟到根固定全部解除后重置。

任务对象字段（`tasks.new_task`）：`kind`、`state`、`done`、`total`、`downloaded`、`skipped`、`failed`、`current`、`started_at`、`phase_started_at`、`finished_at`、`error`；同步/刷新任务收尾还会写入 `api_requests`（本次经过限速器的 API 请求数，回补扫描阶段基本等于翻页请求数）；`state` 取值为 `queued` / `running` / `done` / `failed` / `cancelled`，`tasks.load_task` 把残留的 `queued` / `running` 归一成 `paused`。`current` 是阶段文案（"正在登录 Pixiv…" / "正在更新关注作品清单…" / "已扫描画师 a/b 位"），由 `SyncRunner._set_phase` 写入并记日志（含上一阶段耗时）；线程一起来就置 `running`，`queued` 只覆盖线程启动前的瞬间。**同步任务不再做本地核对**（每次全盘遍历要几秒），手动放入的作品由 `verify_downloaded` 显式导入，缺页作品的 `done` 也由它重置。取消是"立刻"的：`SyncRunner.cancel_task` 当场把任务定稿为 `cancelled`、置位本次任务的取消令牌并落盘，`is_running` 随即变为 false；后台线程可能还卡在 socket 上，但它拿到令牌后的全部写回都被丢弃，等它自行退出即可（不需要杀进程）。每次任务一个新令牌，所以取消后可以立刻开始下一次同步，旧线程不会污染新任务。

壳与宿主按名调用的成员如下表。

| 成员 | 入参 | 返回 | 用途 |
| --- | --- | --- | --- |
| `settings_schema` | 无 | `List[Dict[str, Any]]` | 设置字段唯一来源；键为 `refresh_token`（`secret`）、`proxy`、`download_dir`（`directory`、`admin_only`）、`gif_to_webp`（switch，默认开）、`workers`、`max_download`、`max_requests`、`rate_limit`、`scan_workers` |
| `register_api` | 无 | `Dict[str, Callable]` | 壳把返回的每一项登记进 `PluginManager._api_methods`，键为插件名加 `__` 加方法名 |
| `get_extensions` | 无 | `List[dict]` | 宿主左栏扩展入口；字段 `host`、`id`、`label`、`icon`、`description`、`section`、`native`（`url`、`title`）、`embedUrl`、`placement`、`scope` |
| `freshness_spec` | 无 | `dict` | 声明统一刷新的受管根与钩子；键为 `roots`、`include`、`derive`、`prune`、`on_verified`、`on_pass_end`、`rebuild`、`content_version`、`unit`、`min_sync_interval` |
| `get_cache_dir` | 无 | `Path` | 返回 `<root>/.cache/pixiv-sync`；壳的 `freshness.db` 落在其下 |
| `on_unload` | 无 | `None` | 停任务线程、落盘 `tasks.json`、关闭 `WorksDB` 连接 |
| `on_load` | 无 | `None` | 插件加载后把已有作者名 / 画师目录映射推给宿主 image-viewer（`labels.sync()`；宿主未加载或旧宿主时跳过），并调用 `recheck_store.repair_placeholder_sources()` 一次性修理占位来源（失败只记 warning） |
| `on_settings_changed` | `changed_keys: set` | `None` | 按 `refresh_token`、`proxy`、`download_dir`、`rate_limit` 重置客户端、下载根与限速；有同步线程、维护任务或前台操作存活时延迟到下载根固定全部解除后重置 |
| `update_setting` | `key: str`、`value: Any` | `bool` | 插件回写 Pixiv 轮换后的 `refresh_token` |
| `get_settings_schema` | 无 | `List[dict]` | 壳的 `PluginManager` 生成，供 `HostChannel.requestSettings` 读取字段清单 |
| `get_data_root` | 无 | `Path` | 宿主 `image-viewer` 的成员，`CachePaths.root` 在未配置 `download_dir` 时取它的返回值 |
| `LocalLibrary.derive` | `items` | `{count}` | 壳引擎经 `freshness_spec` 的 `derive` 调用，累计本趟本地变化数 |
| `LocalLibrary.prune` | `keys` | `int` | 壳引擎经 `prune` 调用，累计被清理的键 |
| `LocalLibrary.audit` | `keys` | `{ok, total, imported, stale_removed, incomplete, incomplete_skipped, failed_cleared, zero_removed}` | 壳引擎经 `on_verified` 调用，按有效键集合重建记录 |
| `LocalLibrary.pass_end` | `report`、`verified: bool` | 同上，跳过时返回 `{skipped: 'incomplete'}` 或 `{skipped: 'unchanged'}` | 壳引擎经 `on_pass_end` 调用，整趟结束时重算 ids |
| `LocalLibrary.rebuild` | `kind: str` | 同上 | 壳引擎经 `rebuild` 调用，按磁盘重算记录 |

## 作者名与目录

- 清单更新（`WorksDB.save_pending` / `replace_artist`）调用 `_remember_authors`，用本批作品携带的 `user` 更新 `authors` 与 `works.user_name`；只处理这批出现的 uid，不另扫作者详情。已归档状态保留，空名字不覆盖已有记录。
- 下载时 `artist_dir` 继续用当前作者名检查目录并迁移；`sanitize` 忽略 `/` 和 `\`，其余非法字符换成 `_`。因此 `トプ/topu` 对应 `トプtopu`，不需要为了目录名另做一次作者扫描。成功迁移时把 `(旧目录名, 新目录名)` 追加到可选 `renames` 列表。
- 来源重校验对本地 `available` 来源且**目录归属唯一**（只按 uid 判，同一 uid 不同 `user_name` 不算歧义）的作品校正目录：当前作者名取 `authors.name` 优先、`works.user_name` 回退；更新目录名与 `artists.json` 后调用宿主 `invalidate_derived('pixiv-sync:recheck-rename')`；改名对经 `on_rename` 收集后随 `sync_labels` 交给宿主。回调或缓存保存失败只记 warning，不打断其余目录；目录含义不明确、目标已存在、名字为空时不移动；来源丢失的作品保持原目录。
- 目录显示名映射：`labels.DirectoryLabels` 用 `artists.json`（uid → 物理目录名）和 `works.db`（`authors.name` 优先、`works.user_name` 回退）算出 `{宿主虚拟路径: 作者当前名}`，经宿主 `apply_directory_labels(labels, renames)` 整份写入 image-viewer；显示名与目录名相同时不写条目（让显示名回退目录名并清掉旧映射）。插件加载（`on_load`）、同步 / 只刷新名单收尾、来源重校验收尾、单张下载收尾与信息补齐收尾都会调用 `sync_labels`，只在映射或改名真的变化时写宿主。宿主不可用、旧宿主没有标签 API、宿主根不在图库根内或作者名读不到时跳过，不清空已有映射。
- 目录改名联动：重校验校正目录把 `(旧, 新)` 传给宿主后，image-viewer 的相册折叠 / 提升 / 展开 / 保留可见四份配置与显示名标签键一起迁到新路径，旧路径不残留；物理目录仍保留原名（只是被 pixiv-sync 自己改名迁移），缩略图键按相对路径随新路径重建、旧键由后续同步清理，图片文件不删除。

## 前端结构

原生逻辑页（`frontend/native.html`）不产生可见界面：

- `<body>` 只装载 `/shell/native-client.js` 与 `js/native.js`；除刷新控件的隐藏挂载点 `#pixiv-freshness` 外不建 DOM，不引入自有样式表。壳的 `NativePanel` 负责可见界面，`SchemaRenderer` 渲染 blocks。
- 统一刷新控件挂载在隐藏节点上：`init` 先 `mountFreshness()`（容器是 `#pixiv-freshness`，缺节点时创建一个 `hidden` 的 div 挂到 `document.body`），`loadStatus` 与首帧 `render` 之后调 `syncFreshness()` 发起一次被动同步；`onChange`（报告有变化）走 `reloadAfterSync()` 重读 `get_status` 并只在状态签名变化时重绘；`onDispose` 调控件 `destroy()` 并停轮询。控件只借状态投影与 `autoSync`，不占面板版面（逻辑页本身是隐藏 iframe）。
- 消息与生命周期：逻辑页装载 `/shell/native-client.js`，用 `NativeExtension.create({ onInit, onAction, onDispose })`；客户端统一处理 `cubby:native-ready`（含重试）、`cubby:native-init`、`cubby:native-action`、`cubby:schema` 与 pagehide / beforeunload 清理，本页只实现 `init`、`handleAction` 与 blocks 构造。
- 提交的 blocks 类型：`stats`（已下载 / 关注·收藏待下 `待下/待下`，hint `共 总数/总数`；来源可用显示 137，hint `完整 128 · 缺页 9`；仅本地显示 199，hint `标签不可得`；`failed_skipped > 0` 时追加失败计数）、`section`（同步任务 / 信息待补 / 本地内容 / 操作 / 账号，可嵌套）、`banner`（限流冷却、状态失败与可重来的就地确认）、`confirm`（清除 Token 的阻断确认，壳画成面板内模态层）、`code`（OAuth 登录地址，带复制）、`text`（状态行带 `dot` 语义点与说明，tone 取 `default` / `muted` / `danger`）、`empty`（错误态与未配置 Token 的空态，带 `icon`）、`progress`（同步任务、本地校验、补齐缺页、来源重校验、信息补齐与 GIF 批量的进度，总数未知时 `indeterminate`，带取消/停止动作）、`list`（信息待补的待补元数据与 unknown 条目、GIF/补齐缺页的结构化失败明细，条目可带单条动作与 payload）、`row`（操作区横向行，`label` + 子 `form`/`actions`；单张、GIF、维护三行都使用它）、`actions`（同步/重试；维护行 actions 放「全量重建」「补齐缺页」「校验本地内容」「重校验来源」；GIF 行 actions 放「回退原 GIF」；信息待补的 actions 放「全部补齐」与失败项「重试失败项」，失败明细条目内放单条「重试」；账号区仅「清除 Token」）、`form`（OAuth 授权码；单张行 inline form：作品 ID/链接 + `switch` 覆盖已有 + 小号「下载」；GIF 行 inline form：`switch` 下载时默认转 WebP + submit「全部转 WebP」）。本地校验的进度来自 `get_status.library`（只有 `library.task` 处于 `queued` / `running` 才画校验进度与「停止校验」；被动同步阶段即 `library.busy` 且无活动校验任务时显示 `library-sync` 文本「正在同步本地索引…」，不给停止动作）；补齐缺页来自 `get_status.manual_fill`；来源重校验来自 `get_status.recheck`；GIF 批量来自 `get_status.gif_batch`；信息待补来自 `get_status.metadata_pending` / `get_status.unknown_works` / `get_status.info_fill`；GIF 与补齐缺页的失败明细来自 `get_status.gif_batch.failures` / `get_status.manual_fill.failures`；完成摘要和进度放在操作区内，信息待补单独成块。反馈分三档：成功与中性结果走消息级 `toast`（`render` 的第三个参数），失败与持续状态走常驻 `banner`（失败横幅带 `notice-dismiss`「知道了」），不可逆的「清除 Token」用 `confirm` 块。失败绝不走 Toast：它自己会消失，错误信息留不下来。提示与确认都不在逻辑页里画：它是隐藏 iframe，用户看不见。
- 交互与状态：`form` 的可编辑字段（文本/数字/文本域/下拉/范围/复选/开关/目录）配置了 `change` 时都会发 `{values: {[key]: 原值}}`；单张行的 `work`/`overwrite` 用 `manual-draft`，草稿只写 `state.manual`、不 render、不进 `signature()`，blocks 字段值取 `state.manual`，提交成功清空、失败保留（壳侧 `SchemaRenderer` 对用户编辑过的字段做 dirty 保留，避免两次输入之间的 blocks 重发冲回旧草稿）。GIF/补齐/信息补齐任务在非运行态展示终态（`success === false`、`task.errors`、`state === 'cancelled'`）；待补与 unknown 超过 100 条时显示只展示前 N 条的提示（`truncated`）；校验完成的「共 N 张」取 `library.entries`（文件数），被动同步收尾不弹校验完成提示；进行中动作用计数而不是单个布尔，并发动作不会提前放行。
- 版式：`render(blocks, toolbar, { layout: 'document' })` 声明文档式，壳据此把正文收窄到 960px 居中、组间 24px。页面结构固定为「状态行 → 指标 →（运行中或上次失败时）同步任务 →（有待补或上次结果时）信息待补 → 操作 →（有索引、上次校验结果、待更新或校验在跑时）本地内容 → 账号 → 说明」；操作区的单张、GIF、维护行统一用 `row` 提供标签，子块保持 `form`/`actions` 各自职责；上次任务正常结束时任务区整块不出现，结束时间只留在状态行里。补齐缺页、校验本地内容、来源重校验与 GIF 批量都在操作区触发；进度/取消/上次摘要画在操作区内。
- 两个同步方向同权：`同步关注作品` 与 `同步收藏作品` 都是 `accent` 档，不设页面主按钮；「只更新名单不下载」的独立入口已移除，名单刷新由同步任务内置完成。
- 动作标识：`reload`、`refresh-status`、`sync-following`、`sync-bookmarks`、`rebuild-all`、`rebuild-start`、`cancel-task`、`retry-failed`、`retry-failed-confirm`、`pending-cancel`、`notice-dismiss`、`verify-library`、`cancel-verify`、`recheck-sources`、`cancel-recheck`、`oauth-start`、`oauth-restart`、`oauth-finish`、`oauth-close`、`logout`、`logout-confirm`、`confirm-cancel`、`open-settings`、`settings-saved`、`open-config`、`single-download`、`manual-draft`、`fill-missing`、`cancel-manual-fill`、`gif-default-change`、`gif-all-webp`、`gif-restore`、`cancel-gif-batch`、`fill-metadata-all`、`fill-metadata-one`、`cancel-metadata-fill`、`unknown-to-local`、`unknown-to-local-confirm`、`gif-retry-failed`、`gif-retry-one`、`fill-retry-failed`、`fill-retry-one`。
- 数据来源：`Bridge.call` 的 `get_status`、`sync_following`、`sync_bookmarks`、`rebuild_following`、`retry_failed`、`cancel_task`、`open_config`、`start_oauth`、`finish_oauth`、`download_work`、`verify_downloaded`、`cancel_verify`、`recheck_sources`、`cancel_recheck`、`fill_missing_pages`、`cancel_manual_fill`、`retry_fill_failures`、`retry_fill_failure`、`gif_to_webp_all`、`restore_gifs`、`cancel_gif_batch`、`retry_gif_failures`、`retry_gif_failure`、`fill_metadata`、`fill_metadata_one`、`cancel_metadata_fill`、`unknown_to_local`、`save_settings`（清除 Token 与切换 `gif_to_webp`）。设置读写由壳的 `PluginSettingsModal` 直接调用后端的 `get_settings_schema` / `get_settings` / `save_settings`；只刷新名单的 `refresh_following_lists` / `refresh_bookmarks_lists` 仍由 API 提供，但面板不再直接调用（名单刷新由同步任务内置完成）。
- 设置：面板不再自绘设置表单；顶栏「设置」发 `open-settings`，壳用 `PluginSettingsModal` 按后端 `settings_schema` 渲染，保存成功后向本页发 `settings-saved`，本页重读 `get_status`（凭据、下载根目录与计数可能变化）。`download_dir` 是 `type: "directory"` 且 `admin_only`；`refresh_token` 是 `secret`，清除由弹窗的显式清除能力承担（提交空串），本页仍保留「清除 Token」两步确认作为账号级快捷入口。
- 轮询幂等：同一时刻只有一个 `setTimeout`（`schedulePoll` 在已有定时器时直接返回），任务排队/运行时 1.5s、限流冷却时 1 s、空闲 8 s；主视图只在状态签名变化时重发 blocks，OAuth 视图在轮询中不重发，避免重建授权码表单值。两步确认（清除失败跳过记录、清除 Token）只改变本地状态，第二次点击才调后端。

旧壳回落页（`frontend/index.html`）结构如下，供不认 `native` 的壳继续使用。

- `#app.view-body.psync-main`
  - `div.view-toolbar`
    - `div.toolbar-group` → `span.psync-title`、`svg.obx-icon`（`use[href="#palette"]`）
    - `div.toolbar-group` → `#btn-cancel.btn.btn-sm`（内联 `display:none`）
  - `div.view-content.obx-scroll`
    - `div.psync-status` → `#st-token.dot.idle`、`#st-root`、`#st-total`、`#st-last`
    - `div.psync-status` → `#st-ft`、`#st-pf`、`#st-fd`、`#st-bt`、`#st-pb`、`#st-bd`、`#st-od`、`#st-failed`
    - `div.psync-btns` → `#btn-following.btn`（`use[href="#download"]`）、`#btn-bookmarks.btn`（`use[href="#heart"]`）
    - `div.psync-btns` → `#btn-refresh-following.btn.btn-sm`、`#btn-refresh-bookmarks.btn.btn-sm`（`use[href="#refresh-cw"]`）
    - `div.psync-btns` → `#psync-freshness`（`Freshness.mount` 的挂载点）、`#btn-retry-failed.btn.btn-sm.btn-danger`（`use[href="#trash-2"]`）
    - `div.psync-progress#progress-box` → `div.psync-bar > div#bar`、`div.meta` → `#p-meta`、`#p-pct`
    - `#p-current.psync-current`
    - `div.psync-options` → `h4`、`div.psync-tip`（固定行为说明文字）
    - `div.psync-status` → `#st-selected.field-help`、`div#psync-global-actions` → `#btn-oauth.btn.btn-sm.obx-toolbar-btn`（`use[href="#key-round"]`）、`#btn-open-config.btn.btn-sm.obx-toolbar-btn`（`use[href="#folder-open"]`）、`#btn-settings.btn.btn-sm.obx-toolbar-btn`（`use[href="#settings"]`）
    - `div.psync-tip`、`#psync-cooldown.psync-tip.psync-danger`
- `#oauth-modal.modal`（与 `#app` 平级）
  - `div.modal-box.psync-oauth-box` → `h3`、`div.modal-body`（`p.psync-note.psync-danger`、`ol.psync-oauth-steps`、`#oauth-url.psync-oauth-url`、`div.psync-modal-row` → `#btn-copy-url.btn.btn-sm`、`ol.psync-oauth-steps`、`#oauth-code.psync-oauth-input`）、`div.modal-footer` → `#btn-oauth-finish.btn.btn-sm.btn-primary`、`#btn-oauth-close.btn.btn-sm`

旧内嵌页的脚本装载顺序：`index.html` 的 `<head>` 内联脚本读 `location.search` 的 `embed` 参数，命中时给 `document.documentElement` 加 `is-embedded`；`</body>` 前的内联 IIFE 在 `DOMContentLoaded` 里依次执行 `mountFreshness`（挂载后立即 `syncFreshness`）、各按钮的 `addEventListener`、`HostChannel.mountToolbar`、`refreshStatus`、`bindLifecycle`；`PluginLifecycle.onShow` 再调一次 `syncFreshness`。壳注入的引导资源（`</head>` 之前，清单与顺序的唯一真源是 `shell/backend/file_server.py` 的 `_PLUGIN_BOOTSTRAP_SCRIPT`）：样式表先于脚本；共享运行时 9 段同作用域脚本按「`base.js` → `dialogs.js` → `settings.js` → `host-channel.js` → `tree.js` / `lightbox.js` / `pagination.js` / `context-menu.js` → `chrome-client.js`」的顺序执行，顺序即依赖顺序；随后是 `folder-picker` / `freshness` / `motion` / `splitter` / `content-ui` / `icons` 与 `Bridge.setPrefix('pixiv-sync')`。旧内嵌页的内联 `<style>` 排在壳样式之前；原生逻辑页没有自有样式表，只装载 `/shell/native-client.js` 与 `js/native.js`——壳注入的 `/shell/*.css` / `/shell/*.js` 仍会进它的文档（`Bridge.setPrefix` 与隐藏节点上的 `Freshness.mount` 需要），除刷新控件外本页不使用共享 UI 组件。

旧内嵌页动态渲染的短类：`dot ok` / `dot bad`、`active`（`#oauth-modal`）、`is-embedded`（`document.documentElement`）；`#psync-freshness` 内部节点由 `shell/frontend/public/shell/freshness.js` 拼出。

## 与壳的契约

- 原生内容：`shell/frontend/src/components/NativePanel.vue` 在宿主 `PluginChrome` 内容槽承载隐藏的逻辑 iframe（`cubby:native-ready` / `cubby:native-init` / `cubby:native-action` / `cubby:native-error`），`shell/frontend/src/components/SchemaRenderer.vue` 渲染 `cubby:schema` 的 blocks；schema 类型见 `shell/frontend/src/core/plugin-content.ts`。`form` 的 `directory` 字段由 `SchemaRenderer` 调壳内 `FolderPicker`（`/shell/folder-picker.js`）选择，按字段的 `local_only` 决定是否提供「网络位置」入口（在壳文档里执行）；`form` 的 `layout: 'inline'`、`row` block、字段 `disabled` 与字段 `change`（文本、开关等可编辑字段都会发 `{values: {[key]: value}}`）是操作区紧凑表单的通用能力；`switch` 字段由 `ShellSwitch` 渲染。面板打开期间宿主侧栏/顶栏保留，内容 iframe 用 `v-show` 隐藏；标题与页面级动作由宿主顶栏负责，退出走导航或再次点击入口。
- 扩展声明：`get_extensions` 同时给 `native` 与 `embedUrl`；扩展入口现在由壳的 `PluginExtensions` 从 `system_get_plugin_extensions` 拉取并渲染。壳侧 `App.vue` 仍接收旧内嵌页发来的 `cubby:open-native` 并挂载 `NativePanel`（同源 + 已挂载 iframe 来源、插件名形状与 URL 前缀三层校验），但共享运行时已不再提供发起它的入口（`renderExtensions` 已删除）。
- 设置归属：native toolbar 的 `open-settings` 由壳拦截（不下发到隐藏逻辑页），壳用 `nativePanel.host` + `nativePanel.plugin` 打开 `PluginSettingsModal`；弹窗按本插件 `settings_schema` 调 `get_settings_schema` / `get_settings` / `save_settings`。保存成功后壳关闭弹窗并向逻辑页发 `settings-saved`。`secret` 的清除由弹窗显式提交空串；`download_dir` 的目录字段由弹窗的 `FolderPicker` 目录行选择（`SettingsDirectoryField`），不再走系统对话框。
- 不读宿主：原生逻辑页不访问 `parent.imageViewer`、不读写宿主 DOM；后端只经 `Bridge.call` 调用，宿主能力不参与面板渲染。
- 壳类：`PluginBase`（`shell/backend/plugin_base.py`）。本插件覆写 `register_api`、`settings_schema`、`get_cache_dir`、`freshness_spec`、`get_extensions`、`on_load`、`on_unload`、`on_settings_changed`，使用继承的 `setting`、`update_setting`、`get_settings`、`save_settings`、`get_dependency`。
- 统一刷新基建：`engine_for`（`shell/backend/freshness.py`）返回的 `FreshnessEngine`，本插件经 `Maintenance` 调用其 `sync`、`verify`、`state`、`valid_keys`、`reset_throttle`，并经 `freshness_spec`（`LocalLibrary.spec`）交出 `LocalLibrary.derive`、`LocalLibrary.prune`、`LocalLibrary.audit`、`LocalLibrary.pass_end`、`LocalLibrary.rebuild`。两个前端入口都自己挂控件并发起被动同步（控件只渲染状态、自己不扫盘）：原生逻辑页把 `Freshness.mount` 挂在隐藏节点 `#pixiv-freshness` 上，`syncFreshness()` 在打开面板时调一次；旧回落页的 `mountFreshness` 保存句柄后立刻 `syncFreshness()` 一次，`PluginLifecycle.onShow` 时再触发一次。同步任务收尾只在 `task.downloaded > 0` 时调 `_invalidate_host_derived`：未配 token 的失败、清单为空或全部已下的零下载空跑都没改过宿主图片根，不通知；判据只看 `downloaded`，失败/取消前已写出的文件同样要刷新。
- 共享前端组件（旧回落页使用；原生逻辑页只用壳注入的 `Bridge` 与隐藏节点上的 `Freshness.mount`）：`Bridge.call`、`Bridge.callSystem`、`Freshness.mount`、`HostChannel.requestSettings`、`HostChannel.onCallback`、`HostChannel.mountToolbar`、`PluginLifecycle.onShow` / `onHide` / `onDispose`、`openSettingsModal`、`Icons.html`、`Utils.escapeHtml`、`Toast.success` / `error` / `warning` / `info`。原生逻辑页不挂可见的共享 UI 组件，只用 `Bridge.call`、`postMessage` 与刷新控件的 `state` / `autoSync` / `destroy`。
- 壳 CSS 变量（`shell/frontend/public/shell/variables.css`）：`--text-primary`、`--text-secondary`、`--text-soft`（辅助文字，正文级对比度）、`--text-muted`、`--bg-hover`、`--bg-surface`、`--border`、`--accent`、`--danger`、`--success`、`--radius`、`--radius-sm`；原生面板不写 CSS，视觉全部由壳渲染。
- 共享样式类（旧回落页使用）：`.btn`、`.btn-sm`、`.btn-primary`、`.btn-danger`、`.field-help`、`.obx-icon`、`.obx-toolbar-btn`、`.view-body`、`.view-toolbar`、`.toolbar-group`、`.view-content`、`.obx-scroll`、`.modal`、`.modal-box`、`.modal-body`、`.modal-footer`。
- 宿主 `image-viewer` 的容器（旧回落页）：`#extension-frame` 承载内嵌页，`#extension-view-actions` 是 `HostChannel` 的 `host-toolbar` 容器；原生面板覆盖宿主内容槽，不再使用这些容器。
- 详见 `docs/plugin-ui-guide.md`。
