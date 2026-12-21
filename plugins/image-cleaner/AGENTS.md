> image-cleaner ｜ manifest: plugins/image-cleaner/manifest.json

## 定位与形态

- 职责：扫描宿主「图片相册」的全部根目录，按快速 / 完整 MD5 聚出完全重复分组、按 dHash 汉明距离聚出相似分组，再把勾选项交给宿主的删除接口。
- 形态：内嵌 companion；宿主插件是 `image-viewer`。新壳读 `get_extensions` 的 `native` 声明，用 `NativePanel` 在宿主页内容槽渲染原生面板（宿主侧栏/顶栏保留，内容 iframe 用 `v-show` 隐藏），逻辑页是 `frontend/native.html`，只提交 schema blocks 并处理动作；不认 `native` 的旧壳回落 `embedUrl` → `frontend/index.html`。
- 设置归属：原生面板顶栏的「设置」发 `open-settings`，由壳拦截并用 `PluginSettingsModal` 打开本插件的 `settings_schema`；保存成功后壳向逻辑页回发 `settings-saved`，逻辑页重读扫描缓存。面板不再自绘设置页。`root_dir` 是 `type: "info"` 的只读行，值是宿主「图片相册」的主根；要换目录仍到图片相册的设置里改，本插件不做跨插件写入。
- 缩略图预览：面板卡片用 `Bridge.thumbUrl(...)` 给出缩略图 URL，点缩略图由壳的 `NativePanel` 打开预览；预览渲染的是同一个缩略图 URL，不另取原图。
- `manifest.json` 关键字段：`name` = `image-cleaner`；`backend.entry` = `backend/main.py`；`backend.class` = `ImageCleanerPlugin`；`frontend.entry` = `frontend/index.html`；`frontend.route` = `/image-cleaner`；`permissions` = `filesystem:read`、`filesystem:write`；`dependencies` = `["image-viewer"]`；`icon` = `icon:paintbrush`；`hidden` = `true`。
- 旧内嵌页的宿主容器：`HostChannel.mountToolbar` 的 `container` 取 `host-toolbar`，`selector` 取 `#cleaner-actions`，宿主把它解析到 `image-viewer` 的 `#extension-view-actions`。

## 文件地图

| 文件 | 职责 | 关键符号 |
| --- | --- | --- |
| `plugins/image-cleaner/backend/main.py` | 入口（facade）：`settings_schema` 引用、`register_api` 绑定表、壳按名调用的钩子、装配与宿主兼容成员 | `ImageCleanerPlugin`、`settings_schema`、`register_api`、`get_status`、`get_settings`、`get_extensions`、`get_data_root`、`get_file_roots`、`delete_files`、`_notify_host_derived`、`ensure_thumb`、`get_thumb_data`、`freshness_spec`、`on_settings_changed`、`on_unload`、`_get_host`、`_host_root_listings` |
| `plugins/image-cleaner/backend/const.py` | 设置项 schema、扫描扩展名、dHash 版本、扩展入口条目（纯数据，只有入口加载） | `SETTINGS_SCHEMA`、`ALLOWED_EXTENSIONS`、`DHASH_VERSION`、`SCAN_MODES`、`EXTENSION_ENTRIES`、`extension_entries` |
| `plugins/image-cleaner/backend/cancel.py` | 后台扫描的取消点（分组与后台任务共用） | `ScanCancelled`、`check_cancel` |
| `plugins/image-cleaner/backend/host.py` | 宿主适配：根清单与虚拟路径前缀、数据根 / 文件根、缩略图转发 | `HostBridge`、`roots`、`abs_for_rel`、`data_root`、`file_roots`、`name`、`ensure_thumb`、`thumb_data` |
| `plugins/image-cleaner/backend/hashes.py` | 逐图 dHash 指纹库：经 `shell.backend.image_native.dhash`（Rust C ABI）计算，库不可用/读图失败返回 None 且不缓存；条目缓存、原子落盘（脏标记，无改动不重写）、幽灵清理；`DHASH_VERSION=4` 使正式旧版 v2 与中间构建可能由 Pillow 写入的 v3 缓存全部失效重算，哈希 0 是合法值 | `DHashStore`、`DHASH_CACHE_FILE`、`path`、`entries`、`key_for_abs`、`get`、`save`、`drop`、`prune`、`clear` |
| `plugins/image-cleaner/backend/scanner.py` | 全库递归收集图片（跳过隐藏目录、同一物理文件只收一条、带虚拟前缀） | `AlbumScanner`、`all_files` |
| `plugins/image-cleaner/backend/duplicates.py` | 完全重复分组：尺寸分桶 → 首尾 64KB 快速指纹 → 整文件 MD5 | `DuplicateFinder`、`groups`、`_file_quick_hash`、`_file_full_hash` |
| `plugins/image-cleaner/backend/similar.py` | 视觉相似分组：dHash 与汉明距离并查集、阈值解析 | `SimilarFinder`、`resolve_threshold`、`dhash_all`、`groups` |
| `plugins/image-cleaner/backend/results.py` | 扫描结果缓存：读写、过期标记与失效文件过滤 | `ScanResults`、`SCAN_CACHE_FILE`、`path`、`load`、`save`、`save_result`、`get_cached_scan`、`mark_stale`、`persist_stale`、`clear_stale` |
| `plugins/image-cleaner/backend/pipeline.py` | 扫描编排：收集 → 分组 → 写结果缓存（同步入口与后台任务共用）；`regroup_all` 接收可选的取消检查点，取消时不写任何模式的结果 | `ScanPipeline`、`collect`、`group`、`duplicate_scan`、`similar_scan`、`regroup_all` |
| `plugins/image-cleaner/backend/background.py` | 后台扫描任务：单飞、进度投影与取消 | `ScanTaskRunner`、`start`、`worker`、`status`、`cancel`、`shutdown` |
| `plugins/image-cleaner/backend/freshness.py` | 统一刷新规格与钩子、引擎去抖重置；`pass_end` 只在完整无错的校验趟重新分组（取消 / 预算用尽 / 读取错误只把结果标为过期）；`content_version` 取指纹库的条目版本（`DHashStore.version`，与 `DHASH_VERSION` 同源） | `FreshnessProvider`、`spec`、`reset_throttle`、`derive`、`prune`、`audit`、`pass_end`、`rebuild` |
| `plugins/image-cleaner/frontend/native.html` | 原生逻辑页骨架：无样式、无 chrome，只装载统一客户端与业务脚本 | `/shell/native-client.js`、`js/native.js` |
| `plugins/image-cleaner/frontend/js/native.js` | 原生面板逻辑：拉数据、编译 schema blocks 与顶栏 toolbar、处理动作、按任务状态轮询；打开面板时做一次被动同步，settle 后刷新保留勾选与分页，`onDispose` 销毁刷新控件 | `state`、`PAGE_SIZE`、`POLL_MS`、`SCAN_START_TIMEOUT_MS`、`client`、`render`、`buildBlocks`、`buildToolbar`、`groupBlocks`、`emptyBlock`、`snapshotTask`、`syncTaskState`、`reloadAfterSettle`、`refreshAfterScan`、`startPolling`、`mountFreshness`、`loadResults`、`init`、`runVerify`、`cancelScan`、`confirmDelete`、`selectGroup`、`selectAll`、`keepOneAll`、`handleAction`、`open-settings`、`settings-saved` |
| `plugins/image-cleaner/frontend/index.html` | 旧壳回落的内嵌页骨架、内嵌态标记、脚本装载 | `#app`、`.view-body`、`#cleaner-toolbar`、`.view-toolbar`、`.cleaner-toolbar`、`.toolbar-group`、`.cleaner-meta`、`.cleaner-scope`、`#cleaner-root`、`.cleaner-root`、`#cleaner-actions`、`#btn-settings`、`.btn`、`.btn-sm`、`.view-content`、`.cleaner-content`、`.obx-scroll`、`.cleaner-tabs`、`#tab-dupe`、`#tab-similar`、`#cleaner-scanned`、`.cleaner-scanned`、`#cleaner-freshness`、`.cleaner-freshness`、`#cleaner-results`、`.cleaner-results`、`.cleaner-footer`、`#cleaner-selected`、`.cleaner-selected`、`#btn-keep-one-all`、`#btn-delete`、`.btn-danger`、`is-embedded` |
| `plugins/image-cleaner/frontend/image-cleaner.css` | 旧内嵌页的全部样式 | `#app`、`.cleaner-toolbar`、`.cleaner-meta`、`.cleaner-scope`、`.cleaner-root`、`.cleaner-content`、`.cleaner-freshness`、`.cleaner-tabs`、`.cleaner-tabs .btn.active`、`.cleaner-results`、`.cleaner-scanned`、`.cleaner-more`、`.cleaner-footer`、`.cleaner-selected`、`.cleaner-group`、`.cleaner-group-head`、`.cleaner-group-head span`、`.cleaner-files`、`.cleaner-file`、`.cleaner-file img`、`.cleaner-file span`、`.cleaner-file input`、`html.is-embedded .cleaner-toolbar`、`--bg-hover`、`--bg-surface`、`--text-primary`、`--text-secondary`、`--text-on-accent`、`--border`、`--accent` |
| `plugins/image-cleaner/frontend/js/app.js` | 旧内嵌页的单类前端：挂载共享控件与宿主工具栏、读缓存渲染、勾选与删除；挂载后由本页发起一次被动同步 | `ImageCleaner`、`mode`、`groups`、`selected`、`pageSize`、`visibleCount`、`lightbox`、`freshness`、`init`、`_bind`、`_mountHostToolbar`、`_mountFreshness`、`openSettings`、`_displayPath`、`updateStatus`、`switchMode`、`_loadResults`、`render`、`keepOneInGroup`、`keepOneForAll`、`_syncCheckboxes`、`showMore`、`updateSelected`、`deleteSelected`、`_escapeHtml`、`_escapeAttr` |

**落盘产物**：宿主 `get_data_root` 下 `.cache` 子目录 `image-cleaner` 中的 `scan_cache.json`，条目键 `groups`、`scanned`、`saved_at`、`stale`，读写符号 `ScanResults.path`、`load`、`save`、`save_result`、`persist_stale`、`get_cached_scan`（写盘走 `shell.backend.json_cache.write_json` 的临时文件 + `os.replace` 原子替换）；同一目录中的 `dhash.json`，条目键 `v`、`mtime`、`hash`，读写符号 `DHashStore.path`、`entries`、`get`、`save`、`key_for_abs`、`drop`、`prune`；同一目录中的 `freshness.db` 由壳的统一刷新引擎通过 `get_cache_dir` 维护。

## 后端 API 契约

`register_api` 登记的方法如下。

| 方法 | 入参 | 返回 | 用途 |
| --- | --- | --- | --- |
| `duplicate_scan` | 无 | `{groups, scanned}`，组含 `hash`、`size`、`files` | 全库完全重复分组（同步入口） |
| `similar_scan` | `threshold`，可为 `None` | `{groups, scanned}`，组含 `files` | 全库视觉相似分组（同步入口） |
| `scan_start` | `mode` 取 `dupe` / `similar`，`threshold` | `{started, running, mode}`；已有任务时 `{started, running}` 叠加 `scan_status` 字段 | 起后台扫描任务 |
| `scan_status` | 无 | `{running, done, success, cancelled, mode, total, processed, current, groups}` | 后台任务状态投影 |
| `scan_cancel` | 无 | `{success}`；无任务时 `{success, error}` | 取消插件任务或统一校验 |
| `get_cached_scan` | `mode` | `{groups, scanned, cached, stale, saved_at}` | 读结果缓存 |
| `delete_files` | `rel_paths` | `{deleted, errors}` | 转发宿主的删除实现；有成功删除时调宿主的 `invalidate_derived('image-cleaner:delete')` 并重置引擎去抖（删完的 `autoSync('')` 不被 5 秒窗口挡掉），旧宿主用 `getattr` 跳过，失败不影响删除结果 |
| `get_status` | 无 | `{host, root_dir, roots, scope}` | 扫描范围与宿主名 |
| `get_settings` | 无 | `threshold`、`root_dir` | 设置值与只读信息行 |
| `save_settings` | `settings` | `{success}` 或 `{success, error}` | 基类写入设置存储 |

壳按名调用的成员如下。

| 成员 | 入参 | 返回 | 用途 |
| --- | --- | --- | --- |
| `get_extensions` | 无 | 条目含 `host`、`id`、`label`、`icon`、`description`、`section`、`native`、`embedUrl`、`placement`、`scope`；`native` 含 `url`、`title` | 注册宿主侧栏入口与原生面板逻辑页 |
| `freshness_spec` | 无 | 规格键 `roots`、`prefixes`、`include`、`derive`、`prune`、`on_verified`、`on_pass_end`、`rebuild`、`content_version`、`unit`、`min_sync_interval` | 声明统一刷新规格；钩子由 `FreshnessProvider` 提供，不经壳按名从入口取 |
| `on_settings_changed` | `changed_keys` | 无 | 阈值变更作废相似分组并重置引擎去抖 |
| `on_unload` | 无 | 无 | 取消在跑的扫描任务 |
| `delete_files` | `rel_paths` | `{deleted, errors}` | 转发宿主的删除实现；有成功删除时调宿主的 `invalidate_derived('image-cleaner:delete')` 并重置引擎去抖（删完的 `autoSync('')` 不被 5 秒窗口挡掉），旧宿主用 `getattr` 跳过，失败不影响删除结果 |
| `get_data_root` | 无 | 宿主数据根 `Path` | 本插件的缓存与 `thumb_dir` 从它派生 |
| `get_file_roots` | 无 | `[Path]` | `/file` 允许访问的根列表（转发宿主） |
| `ensure_thumb` / `get_thumb_data` | `rel_path` | 无 / `(bytes, mime)` | `/thumbs` 代理宿主的缩略图 |

`register_api` 的键名与顺序与迁移前逐字一致，值绑定到对应组件；`tests/test_image_cleaner_api_table.py` 锁定这张表与这些入口钩子。

## 前端结构

原生逻辑页（`frontend/native.html`）不产生 DOM：

- `<body>` 只装载 `/shell/native-client.js` 与 `js/native.js`，不引入样式表；壳的 `NativePanel` 负责可见界面。
- 刷新控件的挂载点是**隐藏节点**：`mountFreshness` 在 `#cleaner-freshness` 不存在时创建一个 `host.hidden = true` 的 div 挂到 `document.body`（面板本身不占位），只借 `Freshness.mount` 的状态、校验按钮与 `onChange`；每个原生页打开时挂一次，`onDispose` 调句柄的 `destroy()` 收掉。
- 向壳提交的 blocks 类型：`text`（状态行带 `dot` 语义点）、`banner`（失败常驻 + `notice-dismiss`「知道了」）、`confirm`（删除的阻断确认，壳画成面板内模态层）、`progress`（总数未知时 `indeterminate`）、`actions`、`checkbox-list`、`empty`。反馈分档与 pixiv-sync 一致：成功走消息级 `toast`（`render` 第三个参数），失败留常驻 `banner`，不可逆的删除用 `confirm` 块。
- 壳消息：逻辑页装载 `/shell/native-client.js`，用 `NativeExtension.create({ onInit, onAction, onDispose })`；客户端负责 `cubby:native-ready` / `native-init` / `schema` / `native-action` / `native-error` 与 pagehide 清理，本页只实现 `init`、`handleAction` 与 blocks 构造。
- 数据来源：`Bridge.call` 的 `get_cached_scan`、`delete_files`；校验进度与取消走 `Freshness.mount` 返回的 `state`、`verify`、`cancel`、`autoSync`；被动同步发现变化或校验收尾时走 `reloadAfterSettle()` —— 只更新结果字段（groups / scanned / cached / stale / error）并**保留勾选与分页**（只把结果里已不存在的文件从选中集合剔除）；切模式、显式重读与 `settings-saved` 走 `loadResults()` 的完整重置路径（清空勾选与分页）。设置由壳的 `PluginSettingsModal` 读写后端 `settings_schema`，保存后逻辑页收 `settings-saved`。

旧内嵌页（`frontend/index.html`，只给不认 `native` 的旧壳）DOM 结构如下。

- `#app`、`.view-body`
  - `#cleaner-toolbar`、`.view-toolbar`、`.cleaner-toolbar`
    - `.toolbar-group`、`.cleaner-meta`
      - `.cleaner-scope`
      - `#cleaner-root`、`.cleaner-root`
    - `#cleaner-actions`、`.toolbar-group`
      - `#btn-settings`、`.btn`、`.btn-sm`
  - `.view-content`、`.cleaner-content`、`.obx-scroll`
    - `.cleaner-tabs`
      - `#tab-dupe`、`.btn`、`.btn-sm`、`active`
      - `#tab-similar`、`.btn`、`.btn-sm`
      - `#cleaner-scanned`、`.cleaner-scanned`
      - `#cleaner-freshness`、`.cleaner-freshness`
    - `#cleaner-results`、`.cleaner-results`
  - `.cleaner-footer`
    - `#cleaner-selected`、`.cleaner-selected`
    - `#btn-keep-one-all`、`.btn`
    - `#btn-delete`、`.btn`、`.btn-danger`

脚本装载顺序：原生逻辑页先加载 `/shell/native-client.js`，再加载 `js/native.js`；旧内嵌页在 `<head>` 内用内联脚本按 `?embed` 参数给文档根元素加 `is-embedded` 类，随后引入 `<link rel="stylesheet" href="image-cleaner.css">`，`</body>` 前先加载 `js/app.js`，再由内联脚本执行 `new ImageCleaner` 与 `init`。

`#cleaner-freshness` 内的节点由共享控件渲染，旧内嵌页不拼接：`.obx-fresh`、`.obx-fresh-status`、`.obx-fresh-verify`、`.obx-fresh-card`。

旧内嵌页动态渲染的类名与属性：`.cleaner-group`、`.cleaner-group-head`、`.cleaner-files`、`.cleaner-file`、`.cleaner-more`、`.empty-state`、`.empty-state--error`、`.empty-state-icon`、`.empty-state-text`、`.empty-state-hint`；`id="cleaner-more"`、`data-select-group`、`data-keep-one`、`data-view-file`、`data-group-index`、`data-file`；`#tab-dupe` 与 `#tab-similar` 上切换 `active`。

## 与壳的契约

- 原生内容：`shell/frontend/src/components/NativePanel.vue` 承载逻辑 iframe（`cubby:native-ready` / `cubby:native-init` / `cubby:native-action`），`shell/frontend/src/components/SchemaRenderer.vue` 渲染 `cubby:schema` 的 blocks；schema 类型见 `shell/frontend/src/core/plugin-content.ts`。
- 壳基类 `PluginBase`（`shell/backend/plugin_base.py`）：`settings_schema`、`register_api`、`get_settings`、`save_settings`、`setting`、`get_dependency`、`get_extensions`、`freshness_spec`、`on_settings_changed`、`on_unload`、`get_data_root`、`get_file_roots`、`thumb_dir`、`ensure_thumb`、`get_thumb_data`。
- 宿主成员（`image-viewer` 实例）：`name`、`get_data_root`、`get_file_roots`、`thumb_dir`、`ensure_thumb`、`get_thumb_data`、`delete_files`、`invalidate_derived`、`list_roots`，其中 `list_roots` 的条目键是 `path`、`prefix`。
- 共享后端基建：`shell/backend/tasks.py` 的 `BackgroundTask`（`kind`、`extra`、`start`、`update`、`status`、`cancel`、`cancelled`、`state`）；`shell/backend/freshness.py` 的 `engine_for`、`request_cancel`、`reset_throttle` 与规格键 `content_version`、`min_sync_interval`；`shell/backend/media_catalog.py` 的 `IMAGE_EXTENSIONS`。
- 共享前端组件（按分段，见 `shell/frontend/AGENTS.md`）：`base.js` 的 `Bridge.call`、`Bridge.callSystem`、`Bridge.thumbUrl`、`Utils.escapeHtml`；`toast.js` 的 `Toast.warning` / `Toast.error` / `Toast.success`；`dialogs.js` 的 `confirmDialog`；`settings.js` 的 `openSettingsModal`；`lightbox.js` 的 `createLightbox`；`host-channel.js` 的 `HostChannel.mountToolbar` / `HostChannel.requestSettings` / `HostChannel.onCallback`；`freshness.js` 的 `Freshness.mount`（返回 `state`、`verify`、`cancel`、`autoSync`、`destroy`）。
- 预览：原生面板的卡片缩略图由壳的 `NativePanel` 打开遮罩预览（`SchemaRenderer` 的 `preview` 事件），图片地址就是 `Bridge.thumbUrl(...)` 的缩略图；旧内嵌页仍用 `createLightbox` 在本文档内预览，不读宿主窗口上的对象。
- 根目录：`root_dir` 是宿主 `image-viewer` 的主根（`list_roots()` 的第一项），在本插件 `settings_schema` 里是 `info` 只读行；壳设置弹窗只展示，不写跨插件设置。要换目录仍到图片相册的设置里改。
- 设置动作：native 顶栏的 `open-settings` 由壳拦截并打开 `PluginSettingsModal`；保存成功后壳向逻辑页发 `settings-saved`，逻辑页重读缓存。`threshold` 的写入由壳弹窗直接调用本插件 `save_settings`。
- 壳 CSS 变量：`--bg-surface`、`--bg-hover`、`--text-primary`、`--text-secondary`、`--text-on-accent`、`--border`、`--accent`。
- 壳布局与组件类：`.view-body`、`.view-toolbar`、`.toolbar-group`、`.view-content`、`.obx-scroll`、`.btn`、`.btn-sm`、`.btn-danger`、`.btn.active`、`.empty-state`、`.empty-state-icon`、`.empty-state-text`、`.empty-state-hint`、`.empty-state--error`、`.obx-icon`、`.field-info`。
- 插件自有 CSS 变量前缀：无。

壳前端契约见 `docs/plugin-ui-guide.md`。
