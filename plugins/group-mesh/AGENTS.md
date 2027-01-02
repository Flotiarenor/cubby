> group-mesh ｜ manifest: plugins/group-mesh/manifest.json

## 定位与形态

- 职责：通过用户态伴生进程 `cubby-mesh-agent` 建立个人账号与多设备配对证书，以成对签名的 `SpacePolicy`（v3，含频道主定义的身份与权限）与轻量 Git DAG `SpaceRoster`（v3，含成员身份分配）管理多个独立虚拟空间，按空间隔离提供 256 KiB 二进制流式文件共享、按需物化与增量镜像、多文字频道与签名消息/附件/表情包、用户态 Minecraft 局域网联机网关，并经无秘密 `TunnelPlan`（v4）驱动 `cubby-netd` 维护多子网 `cubby0` 虚拟局域网。
- 形态：独立页插件，路由 `frontend.route` 为 `/group-mesh`；`manifest.json` 声明 `frontend.chrome`（`rail: true`、`brand`、可折叠 `nav` 含 `dynamic: true` 动态文字频道分组与 `governance` 空间管理页、`toolbar`、`status: true`、`freshness`），空间图标轨（Sidebar 2）、频道侧栏（Sidebar 3）、顶栏动作与底部多行动作状态栏均由壳 `PluginChrome.vue` 渲染。内容页带 `?content=1` 加载，承载顶部常驻横幅、首屏引导、五类内容面板（`overview`、`files`、`chat`、`governance`、`diagnostics`）、右侧可折叠按人聚合成员抽屉、成员资料浮卡与内容弹窗。同时通过 `get_extensions()` 注册 `network-location` 提供方（`/plugins/group-mesh/frontend/network-location.html`）。
- `manifest.json` 关键字段：`name` = `group-mesh`；`backend.entry` = `backend/main.py`；`backend.class` = `GroupMeshPlugin`；`frontend.entry` = `frontend/index.html`；`frontend.route` = `/group-mesh`；`keepAlive` = `true`；`permissions` = `filesystem:read`、`filesystem:write`、`network:listen`、`network:connect`；`dependencies` = `[]`；`icon` = `icon:network`；`minShellVersion` = `1.2.0`。

## 文件地图

| 文件 | 职责 | 关键符号 |
| --- | --- | --- |
| `plugins/group-mesh/manifest.json` | 插件清单与三侧栏 chrome 声明 | `name`、`keepAlive`、`permissions`、`backend`、`frontend.route`、`frontend.chrome`（`rail`、`brand`、`nav`、`toolbar`、`status`、`freshness`）、`icon`、`minShellVersion` |
| `plugins/group-mesh/backend/main.py` | 唯一组件装配入口、API 登记表与壳钩子 | `GroupMeshPlugin`、`settings_schema`、`register_api`、`get_data_root`、`get_file_roots`、`get_protected_paths`、`get_extensions`、`is_content_placeholder`、`ensure_file`、`freshness_spec`、`cache_dir`、`downloads_dir`、`on_settings_changed`、`on_load`、`on_unload` |
| `plugins/group-mesh/backend/const.py` | 共享常量、设置项 schema 与入参/错误包装器 | `DEFAULT_PORT`、`MeshRules`、`RULES`、`opts`、`run`、`require_space_id`、`SETTINGS_SCHEMA` |
| `plugins/group-mesh/backend/account_api.py` | 账号初始化、多设备一次性配对确认与恢复包接口 | `AccountApi`、`create_account`、`get_account`、`export_recovery_code`、`export_recovery_kit`、`import_recovery_code`、`import_recovery_kit`、`create_pair_code`、`cancel_pair_code`、`pair_device`、`list_pair_requests`、`confirm_pair_request`、`reject_pair_request`、`list_devices` |
| `plugins/group-mesh/backend/space_api.py` | 多空间生命周期、两档邀请码、审批、分叉解决、成员资料、在线服务与 `wait_changed` | `SpaceApi`、`get_status`、`list_spaces`、`create_space`、`join_space`、`get_invite`、`approve_join_request`、`reject_join_request`、`resend_join_request`、`request_device_add`、`remove_device`、`rotate_space_subnet`、`update_space_meta`、`leave_space`、`disband_space`、`get_space_conflicts`、`resolve_space_conflict`、`get_space_history`、`publish_service`、`withdraw_service`、`update_profile`、`get_avatar`、`get_banner`、`wait_changed` |
| `plugins/group-mesh/backend/governance_api.py` | 频道主独占的身份治理接口：权限身份与展示标签定义、成员分配、只增快速添加与账号级踢出 | `GovernanceApi`、`list_space_roles`、`upsert_space_role`、`delete_space_role`、`set_member_roles`、`add_member_role`、`remove_member` |
| `plugins/group-mesh/backend/tun_api.py` | 空间虚拟局域网开关、状态快照、Windows 服务安装卸载与 LAN 网关接口薄封装（本地引擎位于 `shell/groupmesh/lan_gateway.py`） | `TunApi`、`set_space_tun`、`get_tun_status`、`install_tun_service`、`uninstall_tun_service`、`list_lan_interfaces`、`set_local_lan_discovery`、`publish_manual_lan_room`、`withdraw_lan_room`、`get_lan_gateway_status` |
| `plugins/group-mesh/backend/files_api.py` | 按空间隔离的共享文件夹、远端浏览、流式传输、物化、镜像与统一刷新 | `FilesApi`、`add_share`、`remove_share`、`refresh_share_roots`、`list_peers`、`list_remote`、`download_remote`、`upload_remote`、`upload_status`、`cancel_upload`、`materialize_remote`、`mirror_share`、`remote_cache`、`clear_remote_cache`、`freshness_spec` |
| `plugins/group-mesh/backend/chat_api.py` | 多文字频道、签名消息、未读状态、表情回应与聊天附件分块上传/拉取/导出（存储位于 `shell/groupmesh/chat_store.py` 与 `chat_blobs.py`） | `ChatApi`、`list_channels`、`create_channel`、`update_channel`、`list_messages`、`send_message`、`mark_channel_read`、`toggle_reaction`、`chat_begin_attachment_upload`、`chat_append_attachment_chunk`、`chat_finish_attachment_upload`、`chat_abort_attachment_upload`、`fetch_chat_attachment`、`get_chat_attachment_status`、`get_chat_attachment_thumb`、`save_chat_attachment` |
| `plugins/group-mesh/backend/stickers_api.py` | 表情包分组、本地目录导入、聊天收藏与发送接口（存储位于 `shell/groupmesh/stickers.py`） | `StickersApi`、`list_sticker_packs`、`import_sticker_folder`、`add_sticker_from_chat`、`remove_sticker`、`delete_sticker_pack`、`send_sticker` |
| `plugins/group-mesh/backend/activity_api.py` | 本机活动探测 API：前台应用/游戏快照（仅本机预览，不跨设备分发） | `ActivityApi`、`get_self_activity` |
| `plugins/group-mesh/frontend/index.html` | 五类内容面板、常驻横幅、首屏引导、右侧成员抽屉、资料浮卡与内容弹窗 | `#app`、`#gm-banners`、`#onboarding-stage`、`#workspace-stage`、`#gm-content`、`#gm-panels`、`#panel-overview`、`#panel-files`、`#panel-chat`、`#panel-governance`、`#panel-diagnostics`、`#member-drawer`、`#profile-popover`、`#space-hub-modal`、`#invite-modal`、`#service-modal`、`#pair-modal`、`#recovery-modal`、`#upload-modal`、`#mirror-modal`、`#channel-modal`、`#profile-modal`、`#chat-text-preview-modal`、`#sticker-peer-modal` |
| `plugins/group-mesh/frontend/network-location.html` | 网络位置提供方嵌入页：空间 → 设备 → 共享项（进入共享项内选择文件夹）→ 宿主代开本地目录四步选择，全部文件接口按空间传 `space_id` | `#nl-spaces`、`#nl-peers`、`#nl-shares`、`#nl-share-browser`、`#nl-folder-up`、`#nl-folder-path`、`#nl-folders`、`#nl-folder-select`、`#nl-folder-back`、`#nl-share-selected`、`#nl-dest-input`、`#nl-dest`、`#nl-pick`、`#nl-run`、`#nl-cancel`、`#nl-note`、`cubby:network-location`、`FolderPicker.openDirBrowser`、`list_spaces`、`list_peers`、`list_remote`、`mirror_share` |
| `plugins/group-mesh/frontend/group-mesh.css` | 插件自有样式与 `--gm-*` 变量 | `--gm-radius`、`--gm-radius-sm`、`--gm-accent-soft`、`--gm-success-soft`、`--gm-warn-soft`、`--gm-danger-soft`、`--gm-drawer-width`、`--gm-peers-width`、`.gm-main`、`.gm-banners`、`.gm-banner`、`.gm-onboarding`、`.gm-workspace`、`.gm-panel`、`.gm-card`、`.gm-tun-strip`、`.gm-announcement`、`.gm-service-grid`、`.gm-remote`、`.gm-member-drawer`、`.gm-person-card`、`.gm-chat-surface`、`.gm-vplayer` |
| `plugins/group-mesh/frontend/js/files.js` | 文件共享频道分片：本机共享管理、成员共享浏览、上传下载进度、物化与镜像 | `window.GroupMeshFiles`、`setSpaceContext`、`renderLocalShares`、`refreshLocalShareUsage`、`refreshSpaceFiles`、`renderCacheSummary`、`renderPeers`、`selectRemoteShare`、`loadRemoteDirectory`、`renderEntries`、`downloadFile`、`materializeSelected`、`pollUploadTask`、`stopUploadPoll` |
| `plugins/group-mesh/frontend/js/chat-core.js` | 聊天共享状态/常量、安全转义与格式化、DOM/Bridge/频道身份辅助 | `window.GroupMeshChatInternal`、`runtime`、`state`、`escapeHtml`、`renderMessageBody`、`call` |
| `plugins/group-mesh/frontend/js/chat-render.js` | 消息与三档附件渲染、滚动锚定、DOM 协调更新与附件卡片局部替换 | `renderMessages`、`renderMessage`、`renderAttachmentHtml`、`patchAttachmentDom`、`messagesOnlyReactionsChanged` |
| `plugins/group-mesh/frontend/js/chat-video.js` | 视频播放器 HTML、控制条、播放状态与全屏交互 | `renderVideoPlayerHtml`、`initVideoPlayers` |
| `plugins/group-mesh/frontend/js/chat-preview.js` | 文本只读预览、图片灯箱与 Bridge URL 兼容 | `openTextPreview`、`openLightbox`、`closeLightbox` |
| `plugins/group-mesh/frontend/js/chat-attachments.js` | 附件分块上传、后台拉取轮询、保存与草稿附件卡片 | `startUpload`、`fetchAttachment`、`startAttachmentPoll`、`stopAllFetchTimers`、`resumeAttachmentPolls` |
| `plugins/group-mesh/frontend/js/chat-stickers.js` | Emoji 分类/最近使用、表情包导入/发送与选择器 | `loadStickerPacks`、`sendSticker`、`openComposerEmojiPopover`、`setStickerPacks` |
| `plugins/group-mesh/frontend/js/chat-session.js` | 频道/消息加载、已读、草稿快照、发送与频道状态 | `setSpaceContext`、`setActiveChannel`、`loadMessages`、`sendCurrent`、`resetSpaceState` |
| `plugins/group-mesh/frontend/js/chat-events.js` | 频道管理弹窗与输入/拖放/播放器/全局事件绑定 | `openChannelModal`、`bindEvents` |
| `plugins/group-mesh/frontend/js/chat.js` | 聊天入口/对外 facade：依赖注入与 `window.GroupMeshChat` 公共 API | `window.GroupMeshChat`、`init`、`setSpaceContext`、`setVisible`、`stopPolling` |
| `plugins/group-mesh/frontend/js/lan.js` | 局域网联机网关分片：网卡选择、`loopback`/`lan` 范围切换、手动发布/撤回房间与诊断展示 | `window.GroupMeshLan`、`setSpaceContext`、`loadGatewayStatus`、`publishManualRoom`、`withdrawRoom` |
| `plugins/group-mesh/frontend/js/app-core.js` | 共享状态、通用格式化/转义工具、弹窗与 Bridge 调用封装 | `window.GroupMeshApp`、`state`、`el`、`escapeHtml`、`iconHtml`、`formatSize`、`formatTime`、`openModal`、`call` |
| `plugins/group-mesh/frontend/js/app-avatars.js` | 头像/身份卡横幅安全校验、内存/本地缓存、下载与头像 DOM 渲染 | `avatarCircleHtml`、`requestAvatar`、`getCachedAvatarUrl`、`requestBanner`、`getCachedBannerUrl`、`isSafeAvatarUrl` |
| `plugins/group-mesh/frontend/js/app-members.js` | 成员资料、权限身份/展示标签模型、共享权限计算、成员浮卡内联勾选下拉与账号级移出 | `syncProfilesAndRolesFromStatus`、`mergeRolesPayload`、`getMemberProfileInfo`、`hasGovernanceAccess`、`setMemberRoleChecked`、`removeMemberRole`、`kickMember`、`removeRoleById` |
| `plugins/group-mesh/frontend/js/app-profile-ui.js` | 成员资料浮卡（支持标签直撤、勾选切换与跳转空间管理）、资料编辑与头像/横幅裁剪交互 | `openProfilePopover`、`renderProfilePopover`、`openProfileEditModal`、`saveProfileFromModal`、`openProfileCrop`、`bindProfileEditorControls` |
| `plugins/group-mesh/frontend/js/app-panels.js` | 横幅、引导、概览/诊断面板（含连接摘要）与成员抽屉渲染 | `renderBanners`、`renderOnboarding`、`renderOverviewPanel`、`renderDiagnosticsPanel`、`renderSpaceConnectionSummary`、`renderMemberDrawer` |
| `plugins/group-mesh/frontend/js/app-governance.js` | 空间管理独立双栏主从工作台：身份组与权限、成员管理、入团审批、空间资料与策略、高级与变更记录 | `renderGovernancePanel`、`openGovernanceSection`、`bindGovernanceEvents` |
| `plugins/group-mesh/frontend/js/app-activity.js` | 活动轮询与成员列表/个人资料浮卡的展示数据（只读本机接口，不上传、不共享） | `startActivityPreview`、`stopActivityPreview`、`refreshActivityPreview`、`activitySummaryText`、`activityIconUrl` |
| `plugins/group-mesh/frontend/js/app-chrome.js` | 三侧栏 `cubby:chrome` 上报、视图解析与面板切换 | `pushChrome`、`setPanel`、`resolveViewTarget`、`onChatChannelsChanged` |
| `plugins/group-mesh/frontend/js/app-sync.js` | 全量渲染、`get_status` 刷新与 `wait_changed` 长轮询 | `renderAll`、`refresh`、`startWatchLoop`、`stopWatchLoop`、`freshnessChanged` |
| `plugins/group-mesh/frontend/js/app-actions.js` | 弹窗/宿主动作分发、DOM 事件绑定与全局点击委托 | `handleHostAction`、`bindDomEvents`、`handleDelegatedClick`、`openSpaceHub` |
| `plugins/group-mesh/frontend/js/app.js` | 轻量入口：ChromeClient 握手、依赖注入与生命周期 | `init`、`bindLifecycle`、`postChrome` |

落盘产物（位于 `<全局数据根>/group-mesh/` 下）：

| 路径 | 读写符号 |
| --- | --- |
| `account/`（受保护：账号与设备密钥保险箱、`account.json`） | `SpaceStore.account_dir`、`SpaceStore.load_account_meta`、`SpaceStore.save_account_meta`、`GroupMeshPlugin.get_protected_paths` |
| `identity/`（旧版目录，原位保留不读不删，继续受保护） | `SpaceStore.legacy_identity_dir`、`SpaceStore.legacy_unused`、`GroupMeshPlugin.get_protected_paths` |
| `spaces/<space_id>/policies/*.json`、`rosters/*.json`、`certs/*.json`、`state-heads.json` | `SpaceStore.load_policies`、`SpaceStore.load_rosters`、`SpaceStore.load_certs`、`SpaceStore.load_state_heads`、`SpaceStore._paired_commit`、`SpaceStore.ingest_space_bundle` |
| `spaces/<space_id>/meta.json`、`pending-requests.json`、`auto-invites.json`、`join-request.json`、`registry.json` | `SpaceStore.load_space_meta`、`SpaceStore.list_pending_requests`、`SpaceStore.reconcile_auto_invite_wal`、`SpaceStore.load_registrations`、`MeshCoordinator._attempt_join_request` |
| `spaces/<space_id>/shares.json`、`share_roots.json`、`upload-tasks.json` | `SpaceFilePlane.load_shares`、`SpaceFilePlane.add_share`、`SpaceFilePlane.restore_upload_tasks` |
| `spaces/<space_id>/.cache/remote/<device_id>/<share_id>/` 与 `<share_id>.index.json` | `SpaceFilePlane.remote_cache_root`、`SpaceFilePlane.materialize_remote`、`SpaceFilePlane.is_content_placeholder`、`SpaceFilePlane.ensure_file` |
| `spaces/<space_id>/.cache/staging/` 与 `.cache/peers.json` | `SpaceFilePlane.staging_root`、`SpaceFilePlane.upload_remote`、`SpaceFilePlane.list_peers` |
| `downloads/<space_id>/<share_id>/`（可由 `download_dir` 设置项覆盖根） | `SpaceFilePlane.downloads_base_dir`、`SpaceFilePlane.downloads_root`、`SpaceFilePlane.download_remote` |

## 后端 API 契约

对外方法（`register_api` 暴露，均接受 `opts` 字典或对应具名参数）：

| 方法 | 入参 | 返回 | 用途 |
| --- | --- | --- | --- |
| `get_status` | `space_id?` | `success`、`revision`、`epoch`、`account`、`spaces`、`space`、`roster`、`policy`、`pending_requests`、`pair_requests`、`services`、`local_shares`、`join`、`conflicts`、`capabilities`、`tun`、`node`、`legacy_unused` | 读取账号、空间列表与当前空间完整投影 |
| `list_spaces` | 无 | `success`、`spaces`、`last_selected_space_id` | 列出已加入或待审批空间摘要 |
| `create_account` / `get_account` | `name`、`device_name?` / 无 | `success`、`account`、`personal_space_id?` | 创建主设备后量子账号与「我的设备」空间 / 读取公开账号信息 |
| `export_recovery_code` / `export_recovery_kit` | `confirm`、`passphrase?` | `success`、`recovery_code` 或 `kit` | 主设备导出裸恢复码或 Argon2id 加密恢复包 |
| `import_recovery_code` / `import_recovery_kit` | `recovery_code` 或 `kit`、`passphrase?`、`device_name?` | `success`、`account`、`recovered_spaces?` | 恢复主设备根身份并拉回自有空间 |
| `create_pair_code` / `cancel_pair_code` / `pair_device` | 无 / `pair_id` / `pair_code`、`device_name?` | `success`、`pair_id`、`offer_id`、`pair_code`、`expires_at` / `account` | 生成或作废 300s 配对码 / 从属设备发起配对绑定 |
| `list_pair_requests` / `confirm_pair_request` / `reject_pair_request` | 无 / `offer_id`、`accept` / `offer_id` | `success`、`requests` / `cert`、`personal_space_id` | 主设备查看、确认签发或拒绝从属设备配对请求 |
| `list_devices` | `space_id?` | `success`、`space_id?`、`members`、`devices` | 按账号聚合列出空间成员及其设备与虚拟 IP |
| `create_space` / `join_space` / `get_invite` | `name`、`icon?`、`subnet?`、`roles?` / `invite` / `space_id`、`auto_approve?`、`ttl_minutes?`、`max_uses?` | `success`、`space_id`、`subnet`、`vip`、`policy_id`、`roster_id` / `join` / `invite`、`expires_at` | 创建空间（默认带管理员与高级管理员两种权限身份）/ 凭邀请码加入空间 / 生成普通或免审 `cubby:` 邀请码 |
| `approve_join_request` / `reject_join_request` / `resend_join_request` / `request_device_add` | `space_id`、`device_key?`、`base_head_id?` | `success`、`roster_id?`、`version?`、`vip?` / `join?` | 批准或拒绝入团申请 / 重发待审批请求 / 同账号追加设备请求 |
| `remove_member` / `list_space_roles` / `upsert_space_role` / `delete_space_role` / `set_member_roles` / `add_member_role` | `space_id`、`account_pub`、`role_ids`、`role_id?`、`name?`、`kind?`（`permission` / `display`）、`permissions?`、`color?`、`icon?`、`position?`、`base_head_id?` | `success`、`roles`、`roles` 定义与 `member_roles`、`roster_id`、`version` | 账号级踢出（清空全部设备与分配）/ 读取身份与展示标签 / 频道主独占定义和分配权限身份与展示标签；`display` 恒为空权限，`add_member_role` 只增不减 |
| `remove_device` / `rotate_space_subnet` / `update_space_meta` | `space_id`、`device_key` / `subnet?` / `announcement?`、`icon?`、`name?`、`hub_device_key?`、`base_head_id?` | `success`、`roster_id`、`version`、`policy_version?`、`subnet?`、`subnet_epoch?` | 移除单个设备 / 轮换虚拟 `/24` 子网 / 更新空间公告与名称 |
| `leave_space` / `disband_space` | `space_id`、`expected_head_ids?`、`selected_head_id?` | `success`、`space_id?`、`disbanded?`、`policy_version?`、`roster_id?` | 退出空间 / 频道主主设备成对签发解散终态 |
| `get_space_conflicts` / `resolve_space_conflict` / `get_space_history` | `space_id`、`keep_head_id?`、`expected_head_ids?` | `success`、`conflicted?`、`conflicts?` / `roster_id`、`version` / `heads`、`lca_roster_id`、`history` | 查询 DAG 分叉与 LCA / 频道主合并冲突分支 / 读取签名历史 |
| `set_space_tun` / `get_tun_status` / `install_tun_service` / `uninstall_tun_service` | `space_id?`、`enabled?` | `success`、`tun`、`daemon`、`service`、`local` | 切换单空间虚拟网并下发无秘密 `TunnelPlan` / 查询状态 / Windows 服务安装卸载 |
| `publish_service` / `withdraw_service` | `space_id`、`name`、`port`、`kind` / `space_id`、`service_id` | `success`、`service` / `service_id` | 发布或撤回本机空间内在线服务 |
| `wait_changed` | `since_revision?`、`epoch?`、`timeout_s?` | `success`、`changed`、`revision`、`epoch`、`closed?` | 实例级单调版本号长轮询 |
| `add_share` / `remove_share` / `refresh_share_roots` | `space_id`（必传）、`share_id?`、`path?`、`read?`、`write?`、`max_bytes?` | `success`、`space_id`、`share_id?`、`roots?`、`scanned_at?`、`action?` | 管理空间本机共享目录及扫描容量 |
| `list_peers` / `list_remote` / `download_remote` / `upload_remote` / `upload_status` / `cancel_upload` / `materialize_remote` / `mirror_share` / `remote_cache` / `clear_remote_cache` | `space_id`（必传）、`device_id?`、`share_id?`、`path?`、`local_path?`、`remote_path?`、`task_id?`、`destination?`、`overwrite?` | `success`、`space_id` 及对应 `peers`、`shares`、`entries`、`local_path`、`task`、`root`、`fetched`、`unchanged`、`items` | 按空间有效（LCA）ACL 浏览与传输成员共享文件 |
| `get_node_status` / `get_settings` / `save_settings` | 无 / 设置字典 | `running`、`listening`、`port`、`bind` / 设置键值 | 查询控制面监听地址 / 壳统一设置读写 |
| `get_self_activity` | 无 | `success`、`supported`、`enabled`、`activity`（`kind`、`source`、`app_id`、`name`、`icon`；游戏带 `started_at`/`elapsed_seconds`，音乐带 `title`/`artist`，配置了外部格式时带 `outer`）、`suppressed?` | 读取活动快照：受 `activity_visible`（总开关）、`activity_source`（`auto` 或候选 `app_id`）控制。候选项由 `get_settings_schema` 按当前运行情况动态生成：先游戏（Steam 路径识别，Alt-Tab 后保持到进程退出），再音乐软件，最后其他有可见窗口且含标题的软件；`auto` 时游戏优先、没有游戏时取正在播放的音乐，选中音乐软件且正在播放时覆盖游戏，选中其他软件则展示该软件。其他软件的 `app_id` 是 `app:<16hex>` 稳定短哈希，不暴露完整 `exe` 本机路径。外部显示格式按来源 `app_id` 存在设置存储的 `activity_formats` 中：模板只渲染成成员列表外侧的 `outer`（支持 `{name}` = 应用/歌曲名、`{time}` = 已持续时间；个人资料浮卡仍显示默认应用名），只跟随对应应用/游戏/音乐软件，切换来源不复制，换回时自动恢复；`get_settings` 的 `activity_custom_text` 是当前所选来源的模板编辑值。音乐优先读 SMTC（歌名/歌手来自媒体属性）；SMTC 没有会话时，对已知音乐软件（网易云/QQ/酷狗/酷我/汽水/Apple Music/iTunes/Spotify 等）用 WASAPI 会话 State=Active 且峰值不为零判定正在播放，并取可见窗口标题作为歌名。仅本机展示，不跨设备分发 |

壳按名调用的成员：

| 成员 | 入参 | 返回 | 用途 |
| --- | --- | --- | --- |
| `get_data_root` | 无 | `Path` | 插件数据根目录 |
| `get_file_roots` | 无 | `List[Path]` | 允许 `/file` 访问插件数据根及自定义 `download_dir` |
| `get_protected_paths` | 无 | `List[Path]` | 保护 `account/`、遗留 `identity/` 及各空间的 `auto-invites.json`、`policies/`、`rosters/`、`chat-blobs/staging/` 不被文件路由读取 |
| `get_extensions` | 无 | `List[dict]` | 注册 `network-location` 目录选择器扩展 |
| `is_content_placeholder` | `path` | `bool` | 识别 `spaces/<space_id>/.cache/remote/` 下的按需占位文件 |
| `ensure_file` | `path` | `None` | 首次读取物化占位文件时拉取真实二进制内容 |
| `freshness_spec` | 无 | `Dict[str, Any]` | 汇总所有空间的本地共享目录接入壳统一刷新引擎 |
| `cache_dir` / `downloads_dir` | 无 | `Path` | 缓存与下载基目录属性 |
| `on_settings_changed` / `on_load` / `on_unload` | `changed_keys` / 无 / 无 | `None` | 监听重绑、拉起伴生进程与后台同步、卸载清理 |

## 前端结构

DOM 结构树（`plugins/group-mesh/frontend/index.html`）：

- `#app` → `.view-body.gm-main`
  - `#gm-banners.gm-banners` → `#error-banner`、`#legacy-banner`、`#pair-requests-banner`、`#conflict-banner`、`#pending-join-banner`、`#join-wait-banner`
  - `#onboarding-stage.view-content.gm-onboarding.obx-scroll` → `#onboarding-body.gm-onboarding-inner`
  - `#workspace-stage.gm-workspace`
    - `#gm-content.view-content.gm-content.obx-scroll` → `#gm-panels.gm-panels.obx-stagger`
      - `section.gm-panel#panel-overview[data-panel="overview"]` → `#space-hero-card`（`#overview-space-name`、`#overview-role-badge`、`#overview-hero-actions`、`#overview-tun-strip`、`#overview-announcement`）、`#services-card`（`#services-count-badge`、`#btn-open-publish-service`、`#services-body`）
      - `section.gm-panel#panel-files[data-panel="files"]` → `#local-shares-body`、`#add-share-form`（`#share-id-input`、`#share-path-input`、`#btn-browse-share-dir`、`#share-read-select`、`#share-write-select`、`#btn-add-share`）、`#remote-cache-summary`、`#btn-clear-remote-cache`、`#btn-refresh-peers`、`#remote-transfer-status`、`.gm-remote`（`#remote-peers-list`、`#remote-breadcrumb`、`#remote-entries-body`）
      - `section.gm-panel#panel-governance[data-panel="governance"]` → `.gm-gov-shell`（`#gov-nav`、`#gov-workspace`、`#gov-readonly-notice`、`#gov-pane-roles`、`#gov-pane-members`、`#gov-pane-approvals`、`#gov-pane-settings`、`#gov-pane-advanced`）
      - `section.gm-panel#panel-diagnostics[data-panel="diagnostics"]` → `#account-diag-actions`、`#account-diag-body`、`#tun-diag-actions`、`#tun-diag-body`、`#space-conn-summary-card`（`#space-conn-summary-actions`、`#space-conn-summary-body`）、`#lan-diag-card`（`#lan-diag-body`）
    - `aside#member-drawer.gm-member-drawer.obx-scroll` → `#member-drawer-title`、`#btn-close-members`、`#member-drawer-body`
  - 十一个 `.modal` 弹窗：`#space-hub-modal`、`#invite-modal`、`#service-modal`、`#pair-modal`、`#recovery-modal`、`#upload-modal`、`#mirror-modal`、`#channel-modal`、`#profile-modal`、`#chat-text-preview-modal`、`#sticker-peer-modal`

脚本装载顺序：

1. `js/files.js`：定义 `window.GroupMeshFiles`，装载期不触碰 DOM
2. `js/chat-core.js`：建立 `window.GroupMeshChatInternal` 共享状态/工具，不触碰 DOM
3. `js/chat-render.js`：消息/附件渲染与协调更新，依赖 core
4. `js/chat-video.js`：视频播放器，依赖 core
5. `js/chat-preview.js`：文本预览与图片灯箱，依赖 core
6. `js/chat-attachments.js`：附件上传/拉取/轮询，依赖 core、render
7. `js/chat-stickers.js`：表情与表情包，依赖 core
8. `js/chat-session.js`：频道/消息/草稿/发送，依赖 core、render、attachments
9. `js/chat-events.js`：频道弹窗与事件绑定，依赖 core、session、stickers、attachments
10. `js/chat.js`：定义 `window.GroupMeshChat` 入口 facade，不依赖主控制器即可装载
11. `js/lan.js`：定义 `window.GroupMeshLan`，不依赖主控制器即可装载
12. `js/app-core.js`：建立 `window.GroupMeshApp` 共享状态与通用工具
13. `js/app-avatars.js`：头像缓存与渲染，依赖 core
14. `js/app-members.js`：资料/身份组模型与共享治理辅助，依赖 core、avatars
15. `js/app-profile-ui.js`：资料浮卡与编辑交互，依赖 core、avatars、members
16. `js/app-panels.js`：面板与成员抽屉渲染，依赖 core、avatars、members
17. `js/app-governance.js`：空间管理独立双栏主从工作台，依赖 core、avatars、members、panels
18. `js/app-activity.js`：本机活动预览轮询与概览卡片渲染，依赖 core
19. `js/app-chrome.js`：三侧栏同步与视图切换，依赖 core
20. `js/app-sync.js`：全量渲染与长轮询，依赖 core、members、panels、governance、profile-ui、chrome
21. `js/app-actions.js`：动作与事件委托，依赖以上 app-* 模块
22. `js/app.js`：初始化 `ChromeClient`、注入插件依赖、执行首屏 `get_status` 并启动长轮询

动态渲染的类名与属性清单：

- `.gm-badge-owner`、`.gm-badge-admin`、`.gm-badge-accent`、`.gm-badge-ok`、`.gm-badge-warn`、`.gm-badge-danger`、`.gm-badge-muted`
- `.gm-vip-pill`、`.gm-dot`、`.gm-share-btn.is-active`、`.gm-announcement-empty`
- 事件委托属性：`data-copy-text`、`data-confirm-pair`、`data-reject-pair`、`data-resolve-head`、`data-expected-heads`、`data-approve-join`、`data-reject-join`、`data-toggle-space-tun`、`data-install-tun`、`data-withdraw-service`、`data-remove-device`、`data-remove-share`、`data-peer-device`、`data-peer-share`、`data-nav-dir`、`data-download-path`、`data-cancel-upload`

## 与壳的契约

- 壳类：`.view-body`、`.view-content`、`.modal`、`.modal-box`、`.modal-body`、`.modal-footer`、`.btn`、`.btn-primary`、`.btn-danger`、`.btn-sm`、`.empty-state`、`.empty-state--inline`、`.obx-scroll`、`.obx-card-lift`、`.obx-anim-scale`、`.obx-stagger`。
- 壳 CSS 变量：`--bg-app`、`--bg-surface`、`--bg-hover`、`--border`、`--accent`、`--success`、`--warning`、`--danger`、`--danger-soft`、`--text-primary`、`--text-secondary`、`--text-muted`、`--radius`、`--radius-sm`、`--transition-fast`、`--obx-shadow-2`。
- 插件自有 CSS 变量前缀：`--gm-*`。
- 共享前端组件：`/shell/chrome-client.js`（`window.ChromeClient` 上报 `rail`、`brand`、`badges`、`nav`、`actions`、`status`、`statusItems`，接收 `cubby:view`、`cubby:action` 含 `chrome:rail-select` / `chrome:rail-footer` / `chrome:status-action` / `invite` / `members` / `refresh` / `settings-saved` 及 `cubby:freshness`）、`window.Bridge.call`、`window.Icons.html`、`window.Toast.success`、`window.confirmDialog`、`window.Shell.dialog`、`window.FolderPicker.openDirBrowser`、`window.Freshness.sync`、`window.PluginLifecycle`（`onShow` / `onHide` / `onDispose`）。
- 共享后端基建：`shell.backend.plugin_base.PluginBase`、`shell.backend.plugin_utils.load_sibling`、`shell.backend.freshness.engine_for`、`shell.groupmesh.coordinator.MeshCoordinator`。
- 界面与交互规范见 [docs/plugin-ui-guide.md](../../docs/plugin-ui-guide.md)。
