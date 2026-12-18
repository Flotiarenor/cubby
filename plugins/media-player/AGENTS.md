> media-player ｜ manifest: plugins/media-player/manifest.json

## 定位与形态

- 职责：统一音频与视频媒体库：扫描媒体文件夹建立单一索引，按专辑 / 目录聚合后以列表、专辑卡与详情页浏览，并在舞台 + 播放栏内播放，附带混编歌单、歌词沉浸页、均衡器与网易云在线视图。
- 形态：独立页插件，`frontend.route` = `/media-player`；`frontend.chrome` 声明页面骨架，壳加载内容页时追加 `?content=1`。
- `manifest.json` 关键字段：`name` = `media-player`；`backend.entry` = `backend/main.py`；`backend.class` = `MediaPlayerPlugin`；`frontend.entry` = `frontend/index.html`；`frontend.route` = `/media-player`；`keepAlive` = `true`；`permissions` = `filesystem:read`；`dependencies` = `[]`；`icon` = `icon:headphones`；`minShellVersion` = `1.2.0`。
- 页面 chrome：manifest 声明 `frontend.chrome`，品牌块、六项主导航、「我的歌单」动态组、顶栏动作、搜索框、状态栏与侧栏分隔条由壳的 `PluginChrome.vue` 渲染；iframe 内只剩内容（播放舞台、播放条、歌词沉浸页、队列与 EQ 浮层、列表 / 卡片与三个内容弹窗）。
- 网易云入口由壳的 `PluginExtensions.vue` 渲染（`system_get_plugin_extensions` 取 `netease-music` 注册的 sidebar 项）；点击后壳发 `cubby:view`（取值 `ncm-daily` / `ncm-playlists` / `ncm-liked` / `ncm-my-playlists` / `ncm-login`），内容页按 view id 打开对应视图。本插件不内嵌其他插件 iframe，也不再自建 `#mp-extensions`。
- 「新建歌单」的取舍：做成「我的歌单」组**组内条目**（id `playlist-new`，排在运行期歌单列表末尾），而不是顶栏动作 —— 入口与它作用的歌单列表在同一组里，空库时也始终可见；顶栏只留「刷新」（网易云视图）与「设置」。组内条目点击后发 `cubby:view: playlist-new`，内容页打开新建歌单弹窗。


## 文件地图

| 文件 | 职责 | 关键符号 |
| --- | --- | --- |
| `plugins/media-player/manifest.json` | 插件元信息与壳渲染的页面 chrome | `name`、`backend.entry`、`backend.class`、`frontend.entry`、`frontend.route`、`frontend.chrome`（`brand`、`sidebarOrder`、`nav`、`toolbar`、`search`、`status`、`freshness`、`extensions`）、`keepAlive`、`permissions` |
| `plugins/media-player/backend/main.py` | 入口（facade）：`settings_schema` 引用、`register_api` 绑定表、壳按名调用的钩子、装配（组件按职责拆到下列文件，入口只做一行委派；`kernel_adapter` 由入口 `load_sibling` 加载后注入 `metadata` / `video_meta`，`COVER_GENERATION` 注入 `CoverStore`） | `MediaPlayerPlugin`、`settings_schema`、`register_api`、`get_data_root`、`get_file_roots`、`get_thumb_data`、`_verified_keys`、`freshness_spec`、`on_settings_changed`、`on_unload` |
| `plugins/media-player/backend/const.py` | 纯数据：设置项 schema、播放队列持久化上限（只有入口加载） | `SETTINGS_SCHEMA`、`QUEUE_PERSIST_LIMIT` |
| `plugins/media-player/backend/paths.py` | 扫描根、索引 / 封面库 / 用户状态落点、根内相对目录与命名空间、旧任务文件清理 | `PathLayout`、`rebind`、`_configured_roots`、`_state_dir`、`file_roots`、`root_for`、`namespace_for`、`rel_dir_for`、`drop_stale_scan_task` |
| `plugins/media-player/backend/index.py` | 索引条目快照的发布与落盘（原子写 + 实例锁，`save` 与 `clear_file` 同锁）、结构版本校验、读回快照的核对状态、硬杀残留临时文件清理 | `MediaIndex`、`load`、`save`、`publish`、`mark_authoritative`、`touch`、`get`、`bind`、`clear_file`、`_clean_stale_temps`、`path_exists`、`items`、`dirty`、`loaded_at`、`loaded_version`、`restored`、`authoritative` |
| `plugins/media-player/backend/state.py` | 用户状态文件的落点、原子写（锁 + `mkstemp` + 改名重试）、硬杀残留临时文件清理、旧落点收养、旧插件迁移 | `UserStateStore`、`load`、`save`、`_clean_stale_temps`、`adopt_orphan`、`migrate_legacy`、`replace_attempts`、`replace_delay`、`recent_limit` |
| `plugins/media-player/backend/collections.py` | 歌单 / 喜欢 / 最近播放 / 播放参数与队列的业务规则；读-改-写在实例锁内串行（`state.save` 的锁只包落盘那一步） | `MediaCollections`、`_serialized`、`verified_keys_provider`、`playlist_list`、`playlist_get`、`playlist_save`、`playlist_delete`、`toggle_favorite`、`add_favorites`、`update_recent`、`save_playback`、`save_queue`、`get_items`、`get_playback`、`_playback_item_alive`、`get_state` |
| `plugins/media-player/backend/covers.py` | 封面库（`ThumbCache`）读写：`/thumbs` 取字节、前端抽帧回写、批量缺失判定、失效与对账、权威刷新后的后台预热（顺序并发 1、仅缺失视频、可取消、内核不可用跳过、失败不写缓存）；入口注入 `cover_generation` 并传给 `ThumbCache`（`rebind()` 沿用同一世代）；首次访问缓存前在锁内建库，避免并发首连撞 SQLite 的 WAL 切换锁 | `CoverStore`、`get_thumb_data`、`put`、`missing`、`warm_missing`、`delete`、`prune`、`clear`、`rebind`、`COVER_SIZE`、`_ensure_cache` |
| `plugins/media-player/backend/library.py` | 浏览查询：搜索、最近、全部音视频、专辑聚合、统计（只读投影，不持缓存） | `MediaLibrary`、`search`、`recent`、`all_audio`、`all_video`、`audio_albums`、`video_albums`、`album_items`、`get_item`、`stats` |
| `plugins/media-player/backend/report.py` | 缺失曲目清单导出与落点挑选 | `MissingReport`、`report_root`、`export`、`DEFAULT_TITLE` |
| `plugins/media-player/backend/lyrics.py` | 同目录 `.lrc` 读取与编码回退 | `LyricsReader`、`get`、`ENCODINGS` |
| `plugins/media-player/backend/presets.py` | 均衡器预设的列出与保存（文件名清洗） | `EqPresets`、`list_all`、`save` |
| `plugins/media-player/backend/diagnostics.py` | 标签解析诊断、原生内核状态与 ffmpeg 探测；`metadata` 模块按**调用时机**延迟获取；内核状态经 `media_kernel.status` 转发（不直接 import `native_kernel`） | `AudioDiagnostics`、`debug_meta`、`kernel_status`、`ffmpeg_status` |
| `plugins/media-player/backend/models.py` | 条目与专辑数据类（条目带封面版本 `cover_mtime`） | `MediaItem`、`MediaAlbum`、`to_dict`、`from_cache`、`count`、`total_duration` |
| `plugins/media-player/backend/scanner.py` | 条目构造、专辑键、封面路径与封面版本、封面字节生成器；视频封面顺序为 目录封面 → 内核平台抽帧 → ffmpeg → 前端兜底；扩展名与解析规则版本（依赖由入口注入），`INDEX_VERSION` 当前为 6；封面生成世代 `COVER_GENERATION` 独立于 `INDEX_VERSION`（S5 视频帧切到平台解码器后为 2）。封面名单不在这里：`cover_names` 构造时取自 `metadata.COVER_NAMES`，判定走 `metadata.find_folder_cover_path`；`build_item` 优先用内核路径的内部 `has_cover` | `MediaScanner`、`INDEX_VERSION`、`COVER_GENERATION`、`VIDEO_EXTS`、`item_id`、`find_cover`、`cover_mtime`、`cover_generator`、`has_embedded_cover`、`build_item`、`_kernel_video_frame`、`media_exts`、`cover_names`、`index_version` |
| `plugins/media-player/backend/kernel_adapter.py` | 原生内核适配（非入口组件，入口注入）：路径形态检查、能力表判定、音频 / 视频 / 封面结果映射与内核结论；S8 起不再有 mutagen 回退（内核不可用/未声明/失败时调用方走降级）；所有 `shell.backend.media_kernel` import 在函数内并包 `try/except ImportError` | `audio_parse`、`extract_cover`、`has_embedded_cover`、`video_probe`、`prepare_path`、`AUDIO_FIELDS`、`VIDEO_DURATION_FIELD` |
| `plugins/media-player/backend/metadata.py` | 音频标签读取、诊断与内嵌 / 目录封面字节提取（S8 起运行时不再依赖 mutagen：内核优先，失败/不可用降级文件名解析；内嵌封面只由内核提取，否则只接目录封面，不会读 mutagen 内嵌封面）；目录封面候选名单与"取哪个文件"的唯一实现；`debug_meta` 的 `parse_source`（只剩 `kernel` / `filename`）只描述本次诊断的重新解析，`mutagen_available` 是恒 False 的弃用兼容键 | `MetadataReader`、`configure`、`read`、`debug_meta`、`extract_cover_bytes`、`has_embedded_cover`、`_read_by_filename`、`_find_folder_cover`、`find_folder_cover_path`、`COVER_NAMES`、`_parse_track`、`detect_image_mime`、`SUPPORTED_EXTS` |
| `plugins/media-player/backend/video_meta.py` | 视频时长探测（仅原生内核：内核不可用、未声明或解析失败返回 None，无 mutagen 回退；路径形态检查先于任何内核调用） | `probe_duration`、`configure` |
| `plugins/media-player/backend/video_ffmpeg.py` | ffmpeg 定位与抽帧通道；`seek_positions` 为内核 / ffmpeg 共用的抽帧位置表（时长已知 10% 钳 [0.5,120]，未知 [10,3,1]） | `configure`、`find_ffmpeg`、`extract_frame`、`seek_positions`、`SEEK_DEFAULT`、`SEEK_MIN`、`SEEK_MAX`、`FRAME_TIMEOUT` |
| `plugins/media-player/backend/freshness.py` | 统一刷新基建的规格声明与钩子，以及兼容刷新入口与扫描状态投影；`pass_end` 只在全根、非 `partial`、无读取错误、无不可达根时宣布索引权威并在后台触发一次视频封面预热；`shutdown` 置预热停止事件并有界等待；封面文件变化时重算 `has_cover`/`cover_mtime` 并失效对应条目的封面缓存行 | `FreshnessProvider`、`spec`、`key`、`derive`、`prune`、`audit`、`pass_end`、`rebuild`、`scan`、`status`、`cancel`、`shutdown`、`_refresh_covers`、`_start_warm`、`COVER_KEY_PREFIX`、`WARM_STOP_WAIT` |
| `plugins/media-player/eq-presets/*.json` | 内置均衡器预设（`name`、`bands`） | `name`、`bands` |
| `plugins/media-player/tool/library_tool.py` | 库外维护脚本：专辑标签、重复文件、歌词对照；`albums` 的读标签 / 写标签在函数内按需导入可选依赖 mutagen，缺失时明确报错（不静默退化成文件名解析），运行时与打包产物不依赖它 | `main`、`cmd_albums`、`cmd_dups`、`cmd_lrc`、`selftest`、`resolve_library`、`load_cache`、`build_plan`、`write_tags`、`raw_tags`、`survey`、`verify`、`_mutagen_file`、`_read_audio_meta`、`find_dups`、`scan_lyrics`、`LRC_QUARANTINE` |
| `plugins/media-player/frontend/index.html` | 内容页骨架（无 chrome）与脚本装载顺序 | `#app`、`.view-body.mp-main`、`#mp-stage`、`#player-bar`、`#media-content`、`#lyrics-page`、`#queue-popup`、`#eq-panel`、`#modal-playlist`、`#modal-add-to-playlist`、`#modal-eq-name` |
| `plugins/media-player/frontend/media-player.css` | 全部样式与自有 CSS 变量 | `--mp-stage-vh`、`--mp-pb-height`、`--mp-accent-soft`、`--mp-accent-2`、`--mp-glass`、`--mp-glass-strong`、`--mp-gradient`、`--mp-shadow-1`、`--mp-shadow-2`、`--mp-radius`、`--mp-radius-sm`、`--mp-pop-bottom`、`--range-val`、`.mp-stage`、`.mp-playerbar`、`.mp-card`、`.mp-row`、`.mp-lyrics-page`、`.mp-modal`、`.mp-context-menu` |
| `plugins/media-player/frontend/js/utils.js` | 工具层：URL、封面降级、图标、格式化、弹窗开关、网易云 ↔ 本地匹配、音量映射；封面 URL 的版本号用毫秒（`Math.round(秒 * 1000)`） | `MPUtils`、`formatTime`、`debounce`、`escapeHtml`、`itemIcon`、`mediaUrl`、`coverUrl`、`coverVersion`、`coverSrc`、`coverImg`、`fallbackCover`、`heroBg`、`icon`、`timeAgo`、`fmtDuration`、`setRangePercent`、`openModal`、`closeModal`、`normNcmText`、`ncmArtistTokens`、`matchNeteaseToLocal`、`VolumeMapper`、`linearToActual`、`actualToLinear`、`MPCoverFail` |
| `plugins/media-player/frontend/js/frame-extractor.js` | 视频封面前端 canvas 抽帧队列 | `MediaFrameExtractor`、`request`、`pump`、`extractOne`、`extractOnce`、`pickSeekPositions`、`frameIsBlack`、`mainPlayerFor`、`isBlocked`、`settle` |
| `plugins/media-player/frontend/js/lyrics-parser.js` | LRC 解析与歌词沉浸页、canvas 频谱 | `LyricsParser`、`parse`、`MediaLyrics`、`applyStyleVars`、`applyBg`、`loadForItem`、`update`、`_findLineIndex`、`_render`、`_highlightLine`、`_startViz`、`_stopViz`、`_drawViz`、`show`、`hide`、`toggle`、`isVisible`、`suspend`、`resume` |
| `plugins/media-player/frontend/js/progress-store.js` | 播放进度的 localStorage 记忆 | `MediaProgressStore`、`STORAGE_KEY`、`get`、`save`、`clear` |
| `plugins/media-player/frontend/js/player-core.js` | 播放内核：队列、模式、音视频元素切换、进度保存、Web Audio EQ 链 | `MediaPlayerCore`、`setQueue`、`playIndex`、`playItem`、`_loadItem`、`next`、`prev`、`stop`、`seekTo`、`seekDelta`、`cyclePlayMode`、`togglePlay`、`toggleMute`、`setVideoMode`、`setResumeMode`、`_buildShuffleOrder`、`_stepShuffle`、`_syncShuffleCursor`、`_saveProgress`、`_startProgressSaver`、`_stopProgressSaver`、`saveQueueState`、`restorePlayback`、`ensureAudioGraph`、`getAnalyser`、`setEqBand`、`getEqBands`、`applyEqBands`、`resetEq`、`EQ_FREQS` |
| `plugins/media-player/frontend/js/playlist-manager.js` | 歌单 CRUD 与「我的歌单」导航组上报 | `MediaPlaylistManager`、`load`、`create`、`rename`、`delete`、`get`、`addItems`、`removeItem`、`updateItemIds`、`syncNav` |
| `plugins/media-player/frontend/js/app.js` | `MediaPlayerApp` 类骨架：构造、初始化、生命周期、与壳的 chrome 消息、设置重读、首建索引、网易云视图切换 | `MediaPlayerApp`、`init`、`_bindPluginLifecycle`、`_postHost`、`_pushChrome`、`_clearSearch`、`_chromeViewId`、`_navPatch`、`_updateActions`、`_bindHost`、`_applyHostView`、`_applyHostAction`、`_openSettings`、`_reloadSettings`、`_onQuery`、`_ensureIndex`、`_restorePlayback`、`_updateStats`、`openNeteaseView`、`MP_LIBRARY_VIEWS` |
| `plugins/media-player/frontend/js/app-ui-events.js` | UI 事件绑定、舞台/文档点击、视频封面预取观察 | `_bindUI`、`_onStageClick`、`_onDocumentClick`、`_isClickInside`、`_bindThumbPrefetch`、`_observeThumbImgs` |
| `plugins/media-player/frontend/js/app-views.js` | 视图切换、标题/副标题与歌单导航上报、网易云视图数据与缓存 | `_doScan`、`switchView`、`openAlbum`、`openPlaylist`、`_loadCurrentView`、`_ncmCacheGet`、`_ncmCacheSet`、`_isSameDay`、`_clearNeteaseCache`、`_prepareNeteaseItems`、`_findAlbumName`、`_findAlbumCover` |
| `plugins/media-player/frontend/js/app-render.js` | 加载 / 空态、专辑卡、媒体行列表、详情页、网易云列表渲染 | `_setLoading`、`_renderEmpty`、`_renderAlbums`、`_renderList`、`_buildEmpty`、`_rowHtml`、`_renderDetail`、`_renderNeteasePlaylists`、`_neteaseToMediaItem`、`_renderNeteaseCliMissing`、`_missingLines`、`_syncCollectedEnabled`、`_exportMissingEnabled`、`_bindContentDelegation`、`_refreshRowState`、`NCM_PLAYLIST_SONG_CAP` |
| `plugins/media-player/frontend/js/app-playback.js` | 播放状态回显、队列浮层、歌单弹窗与右键菜单 | `onTrackChange`、`onPlayStateChange`、`onTimeUpdate`、`updatePlayModeUI`、`updateVolumeUI`、`_updateStageCover`、`_updateStageBackdrop`、`_updatePlayerCover`、`_updateFavButton`、`_updateMiniEq`、`_highlightRows`、`_toggleQueue`、`_renderQueue`、`_clearQueue`、`_openPlaylistModal`、`_openAddToPlaylist`、`showPlaylistMenu`、`_closePlaylistMenu` |
| `plugins/media-player/frontend/js/app-stage.js` | 均衡器、歌词 / 视频 / 宽屏 / 全屏、控件自动隐藏、键盘快捷键 | `_toggleEQ`、`_positionPops`、`_hideEQ`、`_buildEQBands`、`_resetEQ`、`updateStageLyrics`、`_toggleWideMode`、`_toggleLyrics`、`_toggleVideoMode`、`_isVideoShowing`、`toggleFullscreen`、`_enterFullscreen`、`_exitFullscreen`、`_bindFsMove`、`_stopAutoHide`、`_scheduleAutoHide`、`_showControls`、`_hideControls`、`_bindKeyboard` |

落盘产物：壳数据根下 `.cache/media-player/media_state.json`（`UserStateStore.load` / `save`，另有 `media_state.corrupt-<stamp>.json` 备份与 `mkstemp` 生成的一次性 `.media_state.<随机>.tmp` 临时文件；`load` 会清掉硬杀残留的同前缀临时文件），媒体根下 `.cache/media_index.json`（`MediaIndex.load` / `save`，落点由 `PathLayout.rebind` 派生，`load` 同样清理 `.media_index.json.<随机>.tmp` 残留）、`.cache/thumbs.db`（`CoverStore` 持有的 `ThumbCache`）、`scan_task.json`（`PathLayout.drop_stale_scan_task` 清理的旧文件）；`MissingReport.report_root` 决定缺失清单 `网易云缺失曲目.txt` 的落点（`MissingReport.export`），入口注入的 `eq-presets` 目录决定 `EqPresets.save` 写出的 `<名称>.json`，`UserStateStore.migrate_legacy` 读取旧文件 `music_state.json`。

## 后端 API 契约

`register_api` 暴露的方法：

| 方法名 | 入参 | 返回 | 用途 |
| --- | --- | --- | --- |
| `media_scan` | `force` = `False` | `success`、`started`、`report` 或 `error` | 兼容入口：`False` 触发同步，`True` 触发全量校验 |
| `media_scan_status` | 无 | `state`（`none` / `done` / `running` / `cancelled`）、`processed`、`total`、`current`、`extra.audio`、`extra.video`、`extra.total` | 兼容入口：扫描状态投影；界面进度由壳挂载的刷新控件读 `system_freshness_state`，前端不调用该键 |
| `media_scan_cancel` | 无 | `success`、`error` | 请求取消在跑的校验 |
| `media_search` | `keyword` = `''` | 条目字典列表 | 在标题 / 艺术家 / 专辑上做不区分大小写的包含匹配 |
| `media_recent` | `limit` = `50` | 条目字典列表 | 按 `mtime` 倒序取最近条目（上限 200） |
| `media_stats` | 无 | `audio`、`video`、`total`、`audio_albums`、`video_albums`、`favorites`、`playlists` | 侧栏统计 |
| `media_audio_albums` | 无 | 专辑字典列表 | 音频专辑聚合 |
| `media_video_albums` | 无 | 专辑字典列表 | 视频专辑聚合 |
| `media_all_audio` | 无 | 条目字典列表 | 全部音频条目 |
| `media_all_video` | 无 | 条目字典列表 | 全部视频条目 |
| `media_album_items` | `album_key`、`kind` = `''` | 条目字典列表 | 按专辑键取条目，`kind` 非空时再按类型过滤 |
| `media_get_item` | `item_id` | 条目字典或 `{}` | 单条详情；索引来自落盘快照且文件已不在时返回 `{}` |
| `media_get_items` | `item_ids` | 条目字典列表 | 按传入顺序批量取条目（队列恢复），上限 `QUEUE_PERSIST_LIMIT` |
| `media_playlist_list` | 无 | 歌单字典列表（`id`、`name`、`item_ids`、`created_at`、`updated_at`） | 歌单列表 |
| `media_playlist_get` | `playlist_id` | 歌单字典加 `items`，未命中返回 `{}` | 歌单详情 |
| `media_playlist_save` | `name` = `''`、`playlist_id` = `''`、`item_ids` = `None` | `success`、`playlist` 或 `error` | 新建 / 重命名 / 覆盖曲目；未传 `item_ids` 时保留原曲目 |
| `media_playlist_delete` | `playlist_id` | `success` 或 `error` | 删除歌单 |
| `media_toggle_favorite` | `item_id` | `is_fav` | 切换喜欢 |
| `media_add_favorites` | `item_ids` = `None` | `success`、`added` | 批量加入喜欢，幂等，忽略索引外的 id |
| `media_update_recent` | `item_id` | `success` | 写入最近播放（上限 50） |
| `media_get_state` | 无 | `favorites`、`recent` | 收藏与最近播放的可解析条目，附带 `is_fav` / `played_at` |
| `media_save_playback` | `item_id`、`loop_mode`、`shuffle`、`volume`、`video_mode`、`queue_index` | `success` | 保存播放参数 |
| `media_save_queue` | `item_ids` = `None` | `success`、`count`、`truncated` | 保存队列 id 列表，超出 `QUEUE_PERSIST_LIMIT` 截断 |
| `media_get_playback` | 无 | `item_id`、`loop_mode`、`shuffle`、`volume`、`video_mode`、`queue_index`、`queue_ids`、`queue_truncated` | 读取播放参数；只有 `verified_keys()` 给出结论且条目确实不在其中时才清空并返回 `{}`（索引暂缺、未校验时保留） |
| `media_get_lyrics` | `item_id` | `lyrics`、`source`（`lrc` / `none`） | 读同目录 `.lrc`，依次尝试 `utf-8` / `gbk` / `gb2312` |
| `media_export_missing` | `lines` = `None`、`title` = `'网易云缺失曲目'` | `success`、`path`、`count` 或 `error` | 整体重写缺失曲目清单 |
| `media_put_thumb` | `item_id` = `''`、`data_url` = `''` | `success`、`error` | 前端抽帧结果回写 `ThumbCache`，仅接受 `data:image/` 前缀 |
| `media_thumb_missing` | `item_ids` = `None` | `missing` | 批量判定封面未缓存项（上限 200） |
| `media_debug_meta` | `item_id` = `''` | `file`、`mutagen_available`（兼容键，恒 `false`，已弃用，删除留给下一个 major）、`parsed`、`kernel_available`、`parse_source`（`kernel` / `filename`，只描述本次诊断重解析）、`kernel_outcome`、`kernel_error` 与内核解析明细（内核成功时来自内核结果）或 `error` | 标签解析诊断 |
| `media_ffmpeg_status` | 无 | `available`、`path`、`configured` | 重新探测 ffmpeg |
| `media_kernel_status` | `probe` = `False`（只接受 `True`/`False`/`"true"`/`"false"`，其他取值按 `False`） | `state`、`available`、`reason`、`binary`、`version`、`protocol`、`protocol_minor`、`platform`、`methods`、`features`、`capabilities`、`restarts`、`last_error` | 原生内核状态诊断（`diagnostics.kernel_status` 归一化 `probe` 后转发 `media_kernel.status`；`probe=True` 受冷却与 `closing` 约束；永不抛异常） |
| `media_list_eq_presets` | 无 | 预设字典列表（`name`、`bands`、`id`） | 列出预设 |
| `media_save_eq_preset` | `name` = `''`、`bands` = `None` | `success`、`id`、`name`、`bands` 或 `error` | 保存自定义预设 |
| `media_get_config` | `key`、`default` = `None` | 设置值 | 读取单项设置 |
| `media_set_config` | `key`、`value` | `success` | 写入单项设置 |
| `get_settings` | 无 | 设置字典（密钥掩码） | 插件设置读取 |
| `save_settings` | `values` | 保存结果 | 插件设置写入 |

壳按名调用的成员：

| 成员 | 入参 | 返回 | 用途 |
| --- | --- | --- | --- |
| `settings_schema` | 无 | 设置项字典列表 | 壳渲染设置面板；`media_roots` 声明 `type` = `directory`、`multi`、`admin_only`，由壳的 `PluginSettingsModal` 用「目录行 + 选择目录」渲染（`SettingsDirectoryField` → `/shell/folder-picker.js` 的 `FolderPicker.createList`）；字段未声明 `local_only` 时，目录行还提供「网络位置」入口（由 group-mesh 的 `network-location` 扩展提供） |
| `freshness_spec` | 无 | `roots`、`include`、`include_names`、`key_of`、`derive`、`prune`、`on_verified`、`on_pass_end`、`rebuild`、`content_version`、`unit`、`min_sync_interval`、`max_dirs_per_sync` | 统一刷新基建接管增量与校验 |
| `get_data_root` | 无 | `Path`（媒体根 `PathLayout.root_dir`） | `paths.cache_dir` 与 `paths.cache_file` 的基准，也是壳 `/file` 的第一根 |
| `get_file_roots` | 无 | `Path` 列表 | `/file` 路由的允许根 |
| `get_thumb_data` | `rel_path`（item id） | `(bytes, mime)` 或 `None` | `/thumbs` 路由按 id 取封面（`CoverStore.get_thumb_data`） |
| `get_settings` | 无 | 设置字典 | 设置面板初值 |
| `save_settings` | `values` | 保存结果 | 触发 `on_settings_changed` |
| `on_settings_changed` | `changed_keys` | 无 | 刷新 ffmpeg 通道、重建扫描根与索引 |
| `on_unload` | 无 | 无 | 取消在跑的校验并落盘索引 |

## 前端结构

壳渲染的 chrome（`manifest.json` 的 `frontend.chrome`，由 `PluginChrome.vue` 落 DOM）：

- 品牌块：`icon:headphones`、标题「媒体库」、副标题「Music · Video」、`accent` 为 `#8b5cf6`。
- 「媒体库」组（`library`）：`recent` 最近播放、`audio-albums` 音乐专辑、`all-audio` 全部音乐、`video-albums` 视频专辑、`all-video` 全部视频、`favorites` 我的喜欢。
- 「我的歌单」组（`playlists`）：manifest 只声明「新建歌单」（`playlist-new`）；运行期内容页经 `cubby:chrome` 的 `nav` 载荷把整组 items 替换为当前歌单（id `playlist:<歌单 id>`，徽标为曲目数）+ 末尾的 `playlist-new`。组内条目是动态的，manifest 不再声明 `dynamic`（该字段没有运行时消费方）。
- 顶栏动作：`netease-refresh`（刷新，初始 `visible:false`，只在网易云视图出现）、`settings`（设置）。
- 搜索框：占位「搜索媒体、专辑、艺术家…」；输入经 `cubby:query` 下发（壳侧 250ms 防抖）。
- 状态栏：`kind` 为 `eq-text`，文本为 `N 音乐 · M 视频 · P 歌单`，`state` 播放中为 `ok`、否则 `idle`；播放中由壳的 `PluginChrome` 渲染四柱迷你 EQ，暂停恢复状态点；统一刷新控件由壳挂载（`freshness.unit` 为「首」）。
- 扩展入口：`extensions.placement` 为 `sidebar`，标题「网易云音乐」；由壳的 `PluginExtensions.vue` 取 `netease-music` 注册的 sidebar 项渲染，本插件不再自建 `#mp-extensions`。`sidebarOrder` 把 `extensions` 放在 `nav:library` / `nav:playlists` 之前，网易云入口默认位于侧栏最上。

内容页 DOM（`plugins/media-player/frontend/index.html`，iframe 内只有内容）：

- `#app`
  - `.view-body.mp-main`
    - `section.mp-stage#mp-stage`：`data-obx-splitter` = `--mp-stage-vh`、`data-obx-splitter-axis` = `y`、`data-obx-splitter-offset`、`data-obx-splitter-min`
      - `.mp-stage-backdrop#mp-stage-backdrop`、`.mp-stage-scrim`
      - `.mp-stage-viewport`
        - `.mp-stage-art#mp-stage-art` › `.mp-stage-cover#mp-stage-cover`（`#mp-stage-cover-img`）、`.mp-stage-info`（`#mp-stage-kind`、`#mp-stage-title`、`#mp-stage-sub`、`#mp-stage-meta`）、`.mp-stage-lyrics#mp-stage-lyrics`
        - `.mp-stage-empty#mp-stage-empty` › `.mp-stage-empty-icon`、`.mp-stage-empty-text`
        - `video#video-player.mp-video`
        - `.mp-video-hint#mp-video-hint` › `.mp-video-hint-title#mp-video-hint-title`
        - `#btn-stage-play.mp-stage-big-btn`
      - `.mp-playerbar#player-bar`
        - `.mp-pb-left` › `.mp-pb-cover#player-cover`（`#player-cover-img`）、`.mp-pb-info`（`#player-title`、`#player-artist`）、`#btn-toggle-fav.mp-icon-btn`
        - `.mp-pb-center` › `.mp-controls`（`#btn-play-mode`、`#btn-prev`、`#btn-play-pause.mp-play-btn`、`#btn-next`、`#btn-stop`）、`.mp-progress-row`（`#time-current`、`#progress-bar.mp-range.mp-progress`、`#time-duration`）
        - `.mp-pb-right` › `#btn-queue`、`#btn-eq`、`.mp-volume`（`#btn-volume-icon`、`#volume-bar.mp-range.mp-volume-bar`）、`#btn-video-mode`、`#btn-wide`、`#btn-fullscreen`
    - `.view-content.mp-content.obx-scroll#media-content`
  - `.mp-lyrics-page#lyrics-page` ＞ `.mp-lyrics-bg#lyrics-page-bg`、`.mp-lyrics-aurora#lyrics-page-aurora`、`canvas#lyrics-viz-canvas.mp-lyrics-viz`、`.mp-lyrics-toolbar`（`#btn-lyrics-back`、`#lyrics-page-title.mp-lyrics-title`、`#btn-lyrics-settings`）、`.mp-lyrics-body` › `.mp-lyrics-content#lyrics-page-content`、`.mp-lyrics-progress`（`#lyrics-time-current`、`#lyrics-progress-bar`、`#lyrics-time-duration`）
  - `.mp-pop.mp-queue-pop#queue-popup` ＞ `.mp-pop-head`（`#queue-count`、`#btn-clear-queue`）、`.mp-pop-body.mp-queue-list.obx-scroll#queue-list`
  - `.mp-pop.mp-eq-pop#eq-panel` ＞ `.mp-pop-head`（`#eq-preset-select.mp-select`、`#btn-eq-reset`、`#btn-eq-save`、`#btn-eq-close`）、`.mp-pop-body.mp-eq-body.obx-scroll` › `.mp-eq-bands#eq-bands`
  - `.mp-modal#modal-playlist` ＞ `.mp-modal-box` › `.mp-modal-head`（`#playlist-modal-title`、`#btn-playlist-cancel`）、`.mp-modal-body`（`#input-playlist-name.mp-input`）、`.mp-modal-foot`（`#btn-playlist-cancel-2`、`#btn-playlist-confirm`）
  - `.mp-modal#modal-add-to-playlist` ＞ `.mp-modal-box` › `.mp-modal-head`（`#btn-add-pl-close`）、`.mp-modal-body`（`#add-pl-list.mp-add-pl-list`）、`.mp-modal-foot`（`#btn-add-pl-new`、`#btn-add-pl-confirm`）
  - `.mp-modal#modal-eq-name` ＞ `.mp-modal-box.mp-modal-sm` › `.mp-modal-head`（`#btn-eq-name-cancel`）、`.mp-modal-body`（`#input-eq-name.mp-input`）、`.mp-modal-foot`（`#btn-eq-name-cancel-2`、`#btn-eq-name-confirm`）

脚本装载顺序：`js/utils.js` → `js/frame-extractor.js` → `js/lyrics-parser.js` → `js/progress-store.js` → `js/player-core.js` → `js/playlist-manager.js` → `js/app.js` → `js/app-ui-events.js` → `js/app-views.js` → `js/app-render.js` → `js/app-playback.js` → `js/app-stage.js` → 内联脚本实例化 `MediaPlayerApp` 并调 `init`。

动态渲染的类名清单：

- 由 `Object.assign(MediaPlayerApp.prototype, {...})` 扩回原型的成员分布在 `js/app.js`、`js/app-ui-events.js`、`js/app-views.js`、`js/app-render.js`、`js/app-playback.js`、`js/app-stage.js`，成员见各文件的文件地图行。
- `js/app-render.js` 拼接：`.mp-loading`、`.mp-spinner`、`.empty-state`、`.empty-state--error`、`.empty-state-icon`、`.empty-state-text`、`.empty-state-hint`、`.mp-card-grid`、`.mp-card`、`.mp-card-cover`、`.mp-card-badge`、`.mp-card-body`、`.mp-card-title`、`.mp-card-sub`、`.mp-card-meta`、`.mp-card-play`、`.cover-fallback`、`.mp-list`、`.mp-list-group`、`.mp-row`、`.mp-row-index`、`.mp-row-cover`、`.mp-row-info`、`.mp-row-title`、`.mp-row-sub`、`.mp-row-tag`、`.mp-row-duration`、`.mp-row-actions`、`.mp-row-action`、`.mp-detail-hero`、`.mp-detail-cover`、`.mp-detail-info`、`.mp-detail-label`、`.mp-detail-title`、`.mp-detail-sub`、`.mp-detail-meta`、`.mp-detail-actions`、`.mp-hero-back`
- `js/app-playback.js` 拼接：`.mp-queue-item`、`.q-index`、`.q-title`、`.q-kind`、`.q-remove`、`.mp-add-pl-item`、`.mp-context-menu`、`.pl-count`
- `js/app-stage.js` 拼接：`.mp-eq-band`、`.mp-eq-value`、`.mp-eq-slider`、`.mp-eq-label`、`.mp-lyric-line`
- `js/lyrics-parser.js` 拼接：`.mp-lyric-line`、`.mp-stage-lyric`、`.mp-stage-lyric-empty`、`.mp-lyrics-empty`
- `js/playlist-manager.js` 不再拼侧栏 DOM：只调 `syncNav()` 把歌单列表作为导航组上报；`app-playback.js` 的「加入歌单」弹窗仍拼 `.mp-playlist-empty`（空态）
- 由脚本切换的状态类名：`active`、`hidden`、`show`、`playing`、`paused`、`glow`、`no-cover`、`img-broken`、`fav-active`、`wide-active`、`wide-mode`、`video-on`、`fs-on`、`controls-hidden`、`has-content`、`selected`、`mp-thumb-pending`、`spinning`
- 由脚本设置的内联 CSS 变量：`--i`、`--range-val`、`--hero-bg`、`--mp-pop-bottom`、`--lyrics-blur`、`--lyrics-brightness`、`--lyrics-font-color`、`--lyrics-font-color-active`、`--lyrics-font-color-hover`、`--lyrics-glow-color`
- 脚本使用的 `data-*` 钩子：`data-id`、`data-idx`、`data-key`、`data-kind`、`data-mp-action`、`data-mp-thumb-id`、`data-mp-busy`、`data-fallback`、`data-icon`、`data-hero-action`、`data-lyric-idx`、`data-lyric-time`、`data-eq-idx`、`data-eq-val`、`data-pl-id`、`data-queue-idx`、`data-remove-idx`、`data-menu-act`
- localStorage 键：`cubbyMediaProgress`、`cubbyMediaVolume`、`cubbyMediaEQ`、`ncmCache_`、`ncmSyncCollected`、`ncmExportMissing`

## 与壳的契约

- **chrome 消息**（只在壳与内容 iframe 之间，同源 `postMessage`）：
  - 壳 → 内容 `cubby:view`：左栏导航项 id 或扩展入口的 view。六个一级视图（`recent` / `audio-albums` / `all-audio` / `video-albums` / `all-video` / `favorites`）切视图；`playlist:<歌单 id>` 打开歌单详情；`playlist-new` 打开新建歌单弹窗；`ncm-*` 打开对应网易云视图（`ncm-daily` / `ncm-playlists` / `ncm-liked` / `ncm-my-playlists` / `ncm-login`）。
  - 壳 → 内容 `cubby:action`：`netease-refresh`（网易云视图的「刷新」，重拉在线数据；`scan` 作为旧 id 的别名一并接受）、`settings-saved`（壳内设置弹窗保存成功，内容页重读设置并重载当前视图）、`refresh` 在统一刷新（同步 / 校验）完成后重读统计与当前视图。设置弹窗由壳的 `PluginSettingsModal` 打开，不再发 `settings`。
  - 壳 → 内容 `cubby:query`：搜索输入（壳侧 250ms 防抖）。搜索词是全局的：一级视图里查本地媒体（`media_search`）或网易云（`search_song` / `search_playlist`），详情页忽略；标题变「搜索 “…”」。
  - 内容 → 壳 `cubby:ready`：握手。壳收到后补发当前视图；内容页在 `init` 里先声明监听再发一次。
  - 内容 → 壳 `cubby:chrome`：`title` / `subtitle` / `view` / `actions` / `nav` / `search` / `status`。
    - `view`：一级视图 id、`playlist:<id>` 或 `ncm-*`；专辑详情与网易云歌单详情发空串（二级页，壳取消导航高亮）。
    - `actions`：`netease-refresh` 的 `visible`（仅 `ncm-*` 视图）与 `disabled`（刷新进行中）。
    - `nav`：`playlists` 组整组 items（每个歌单 id `playlist:<id>`、`icon:list-music`、徽标为曲目数）+ 末尾 `playlist-new`；歌单增删改后由 `MediaPlaylistManager.syncNav()` 重报。
    - `search`：始终 `enabled: true`；`search.value` / `search.clear` 在切视图、进二级页时清空壳输入框。`status`：`N 音乐 · M 视频 · P 歌单`，播放中 `state` 为 `ok`（壳据此显示迷你 EQ）。
- **统一刷新**：`freshness` 由壳的 `PluginChrome` 挂载（`shell/frontend/public/shell/freshness.js` 的 `Freshness.mount`，`plugin` 为 `media-player`、`unit` 为「首」），壳在挂载后与 `activeView` 变化时调 `autoSync`（作用域为空串＝全根）；内容页不再挂 `#mp-freshness`，也没有控件句柄，`plugin-shown` 时用 `Freshness.sync('media-player', '')` 同步一次，收到 `cubby:freshness`（报告）或兼容的 `cubby:action: refresh`（带 `payload` 的是前一条的回声，跳过）后按 `currentView` 就地重载：专辑/歌单详情重取条目，不退回一级页；`netease-refresh` 先让壳侧引擎同步 `netease-music` 再清本地缓存重拉。首次使用（索引为空）时内容页调一次兼容入口 `media_scan`（`force=False` 即同步）建索引。`MediaIndex.publish` 只换内存快照、**不清** `restored`；只有 `on_pass_end` 收到全根、非 `partial`、无读取错误、**无不可达根**的报告时才 `mark_authoritative()`，此前 `get()` 继续逐条核对落盘条目是否还在，播放参数的清空只认 `FreshnessEngine.verified_keys()`（整趟校验成功后的键集合，见 `MediaCollections.get_playback`）。索引落盘是原子写并串行在实例锁上（`MediaIndex.save` / `clear_file`），`on_pass_end` 与 `on_unload` 并发调用不会写出截断 JSON。封面 URL 的版本号用毫秒（`MPUtils.coverUrl` 的 `Math.round(秒 * 1000)`，取后端 `cover_mtime`）；封面文件发生变化时 `_refresh_covers` 除了重算 `has_cover`/`cover_mtime`，还会删掉受影响条目的缩略图缓存行 —— `ThumbCache` 只按媒体文件的 mtime/size 失效，替换同名 `folder.jpg` 不改媒体文件，不删行会继续返回旧图。解析来源或解码器切换由 `scanner.COVER_GENERATION` 经 `CoverStore` 注入 `ThumbCache` 的 `generation` 列让旧封面行自动失效并由重建覆盖（不整库清空）；`_refresh_covers` 重算 `has_cover` 与建索引时的元数据判据同源（内核可用时以内核判定为准）。S5 起权威刷新（全根、非 `partial`、无读取错误、无不可达根）在 `pass_end` 后台启动一次缺失视频封面预热：`CoverStore.warm_missing(limit=..., stop_event=...)` 只选 `kind == 'video'`、`has_cover` 为真且 `ThumbCache` 缺失的条目，顺序执行（并发固定 1）、逐条走 `ThumbCache.get`、失败不写缓存、内核不可用（`off`/missing/冷却/closing）直接跳过；预热不阻塞扫描入口，`FreshnessProvider.shutdown()`/`on_unload` 置停止事件并在 `WARM_STOP_WAIT` 内等待。预热与页面并发请求命中同一键时不做 in-flight 合并（`ThumbCache.get` 不做同键去重），各自生成、后写覆盖先写（last-write-wins）；验收按该语义断言（并发 `/thumbs` N≥8、大负载并发 ≤2、预热后 `/thumbs` 直接命中且不经 `media_put_thumb` 回写）。`CoverStore` 在首次使用缓存前锁内建库（schema/WAL），避免多个首次 `/thumbs` 同时连接撞 SQLite 锁。
- **设置**：顶栏 `settings` 由壳的 `PluginSettingsModal` 打开（schema 单一来源；`media_roots` 是 `directory` 字段，由壳内 `FolderPicker` 目录行选择，未标 `local_only` 时带「网络位置」入口）；内容页的歌词页设置入口发 `cubby:open-settings`，保存后壳发 `settings-saved`，内容页 `_reloadSettings()` 重读设置、歌词样式与当前视图。
- 壳类与工具：`PluginBase`、`ThumbCache`、`Bridge`（`call`、`callPlugin`、`originalUrl`、`thumbUrl`）、`Toast`、`Utils`、`PluginLifecycle`（`onHide` / `onShow` / `onDispose`）、`ShellSplitter`（按 `data-obx-splitter*` 属性接管内容内的舞台分隔条）、`MPUtils.openModal` / `closeModal` 复用的壳弹窗约定。
- 内容 iframe 继续使用的壳样式类：`.view-body`、`.view-content`、`.obx-scroll`、`.btn`、`.btn-primary`、`.btn-danger`、`.hidden`、`.empty-state`、`.empty-state-icon`、`.empty-state-text`、`.empty-state-hint`、`.obx-icon`、`.modal`（`#modal-*` 是插件自己的 `.mp-modal`，不复用壳弹窗）。
- 内容页不得再出现 chrome 标记：`.view-sub-sidebar`、`.view-toolbar`、`.sub-sidebar-brand`、`.obx-nav-item`（`tools/plugin_ui_audit.py` 的 `iframe.content-only` 会检查）。
- 消费的壳 CSS 变量：`--accent`、`--bg-app`、`--bg-surface`、`--bg-hover`、`--bg-overlay`、`--border`、`--danger`、`--danger-soft`、`--text-primary`、`--text-secondary`、`--text-muted`、`--text-on-accent`、`--transition-fast`、`--obx-accent-soft`、`--obx-glass-bg`、`--obx-glass-bg-strong`、`--obx-radius`、`--obx-radius-sm`、`--obx-shadow-1`、`--obx-shadow-2`。
- 插件自有 CSS 变量前缀：`--mp-*`（`--mp-stage-vh`、`--mp-pb-height`、`--mp-accent-2`、`--mp-accent-soft`、`--mp-glass`、`--mp-glass-strong`、`--mp-gradient`、`--mp-shadow-1`、`--mp-shadow-2`、`--mp-radius`、`--mp-radius-sm`、`--mp-pop-bottom`）与 `--lyrics-*`、`--range-val`、`--i`、`--hero-bg`。
- 共享后端基建：`FreshnessProvider` 的 `freshness_spec` 契约由 `shell/backend/freshness.py` 的 `engine_for` 消费，封面读写走 `shell/backend/thumb_cache.py` 的 `ThumbCache`，组件装配走 `shell/backend/plugin_utils.py` 的 `load_sibling`（只有入口调用）。原生内核能力经 `shell/backend/media_kernel.py` 的 `KernelOutcome` 门面进入，适配与默认值映射在 `kernel_adapter.py`（入口注入 `metadata` / `video_meta`），组件之间不互相 import。
- 界面与样式的完整约定见 `docs/plugin-ui-guide.md`。
