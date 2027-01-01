# group-mesh v2 虚拟网卡与伴生进程架构设计契约

本文件定义 `group-mesh` v2（M1）中 Python 内核协调层（`shell/groupmesh/`）、用户态密码学与转发伴生进程 `cubby-mesh-agent`（`native/net/agent` + `native/net/crypto`）与特权虚拟网卡守护进程 `cubby-netd`（`native/net/daemon` + `native/net/core`）之间的进程边界、权限分层、`cubby.netd.tunnel/3` 本地 IPC 契约与故障降级语义。

---

## 1. 目标与总体边界

- **单安装包与独立网络内核**：网络栈独立位于 Cargo workspace `native/net/Cargo.toml`（成员：`agent`、`core`、`crypto`、`daemon`），编译为 `cubby-mesh-agent` 与 `cubby-netd` 两个独立二进制，不修改已冻结的媒体内核 `cubby-kernel`。
- **私钥不出 Rust 边界**：长期身份私钥、设备 WireGuard X25519 私钥与后量子预共享密钥（`PQ-PSK`）仅在 `cubby-mesh-agent` 与 `cubby-netd` 之间流转；Python 层只编排不含私钥的 `TunnelPlan`。
- **多空间单网卡隔离**：整机仅维护单张 `cubby0` 虚拟网卡，承载多个彼此隔离的虚拟空间 `/24` 子网与多绑定 IPv4 地址；数据面采用 `boringtun` 标准 WireGuard 线协议并注入每对端 256-bit `PQ-PSK`。
- **控制面与文件面可独立运行**：`cubby-netd` 未安装、未运行或被拒绝访问时，账号管理、多空间 DAG 同步、配对恢复与 P2P 文件面均照常工作，虚拟局域网状态通过 `tun_effective` 如实反馈。

---

## 2. 进程边界与权限分层

系统分为三层进程，最小权限逐层收窄：

### 2.1 Python 内核协调层（普通用户态，`shell/groupmesh/`）

负责多空间状态机、子网冲突检测、P2P 业务编排与面向插件的 API 聚合，不接触任何私钥字节：

| 模块 | 职责 | 关键符号 |
| --- | --- | --- |
| `shell/groupmesh/coordinator.py` | 中心协调器：生命周期、P2P 入站 RPC 分发、无密钥 `TunnelPlan` 编译、Windows 服务安装/卸载、状态投影 | `MeshCoordinator`、`compile_tunnel_plan`、`reconcile_tun`、`set_space_tun`、`get_tun_status`、`install_tun_service`、`uninstall_tun_service` |
| `shell/groupmesh/space_dag.py` | 多空间 DAG 策略与成员花名册存储、LCA 冲突裁决、设备注册表与 `tun_effective` 计算 | `SpaceStore`、`build_space_summary`、`compute_role_and_capabilities`、`publish_own_registration` |
| `shell/groupmesh/subnet_pool.py` | 三层冷门优先 IPv4 `/24` 子网池分配与宿主机路由冲突检查 | `LEGAL_POOLS`、`TIER_POOLS`、`validate_virtual_subnet`、`list_local_os_ipv4_networks`、`subnet_conflicts_with_environment` |
| `shell/groupmesh/file_plane.py` | 空间文件共享目录索引、分块传输与上传任务编排 | `SpaceFilePlane`、`handle_inbound_file_op` |
| `shell/groupmesh/agent_bridge.py` | 与 `cubby-mesh-agent` 通信的匿名 `stdin`/`stdout` 16 字节二进制多路复用桥及二进制探测 | `AgentBridge`、`MeshError`、`find_agent_binary`、`find_netd_binary`、`find_wintun_dll` |
| `shell/groupmesh/change_notifier.py` | 修订号与变更事件通知器 | `ChangeNotifier` |

**三层冷门优先 `/24` 子网池**（`shell/groupmesh/subnet_pool.py` 与 `native/net/core/src/config.rs` 双端强制校验）：

- 合法虚拟地址池并集为 `100.64.0.0/10`、`10.0.0.0/8`、`172.16.0.0/12`；永久排除 `192.168.0.0/16`、回环、链路本地、组播与广播地址。
- 自动分配按冷门优先顺序探测：`100.64.0.0/10` → `10.128.0.0/9` → `172.24.0.0/13`（避开常规家用与容器默认网段），并经 `list_local_os_ipv4_networks`（忽略 `cubby0` 自身）过滤宿主机已有路由。

### 2.2 用户态密码学与转发伴生进程 `cubby-mesh-agent`（普通用户态，`native/net/agent` + `native/net/crypto`）

由 `AgentBridge` 以子进程方式拉起，仅通过父子匿名 `stdin`/`stdout` 管道通信：

- **身份与凭据保险箱**：`native/net/agent/src/secret_store.rs` 持有账号 `ML-DSA-65` 种子与设备派生密钥（`ML-DSA-65` 签名、`Ed25519` TLS 传输、`X25519` WireGuard 密钥，`native/net/crypto/src/keys.rs`）。
- **混合后量子控制面与数据面终结**：默认监听 `[::]:19443`，在 `native/net/crypto/src/tls.rs` 中通过 `pq_only_crypto_provider` 锁定 TLS 1.3 与 `X25519MLKEM768`（零降级），仅允许 `TLS13_AES_256_GCM_SHA384` 与 `TLS13_CHACHA20_POLY1305_SHA256`，并通过 TLS Exporter（`EXPORTER_AUTH_BIND`、`EXPORTER_WG_PSK`）完成通道绑定认证与每对端 `PQ-PSK` 协商（存入 `PqPskTable`）。
- **16 字节二进制多路复用帧**：`native/net/crypto/src/frame.rs`（`HybridFrame`）与 `shell/groupmesh/agent_bridge.py` 共享定长 16 字节大端帧头（`magic=0x43`、`version=0x01`、`frame_type`、`flags`、`stream_id`、`header_len`、`payload_len`），后接 UTF-8 JSON 头（上限 1 MiB）与零 Base64 原始二进制负载（上限 4 MiB），同时用于节点间 P2P 流与父子进程控制桥。
- **进程内拼装与直连特权守护进程**：`native/net/agent/src/netd_client.rs` 接收 Python 提交的无密钥 `TunnelPlan`（`tun.apply_plan`），调用 `assemble_tunnel_v3_snapshot` 在 Rust 内存中注入 `DeviceKeys::wg_priv_bytes` 与按 `(device_key, wg_public)` 复合键查找的 `PQ-PSK` 及 `psk_epoch`，经 `call_netd` 直接发送 `cubby.netd.tunnel/3` 快照至 `cubby-netd`，并在返回前剥离任何密钥材料。

### 2.3 特权虚拟网卡守护进程 `cubby-netd`（高权限，`native/net/daemon` + `native/net/core`）

独占操作系统虚拟网卡与路由操作权限，绝不解析路径脚本或执行外部命令：

| 模块 | 职责 | 关键符号 |
| --- | --- | --- |
| `native/net/daemon/src/main.rs` | CLI 入口（`--foreground`、`--no-tun`、`--ipc`、`--version`、`--check-acl`、`--service`、`--install-service`、`--uninstall-service`、`--service-status`、`--install-dir`、`--wintun`） | `default_ipc_path`、`parse_args` |
| `native/net/daemon/src/controller.rs` | 守护进程状态机：配置校验、空空间自动拆网卡、热协调与地址回滚、状态查询 | `DaemonController`、`RunningEngine`、`can_hot_reconcile` |
| `native/net/daemon/src/ipc_server.rs` | Windows Named Pipe / Linux Unix Domain Socket 服务端、双向身份校验与帧编解码 | `serve`、`build_windows_pipe_sddl`、`check_windows_pipe_client`、`check_unix_peer_cred`、`handle_connection` |
| `native/net/daemon/src/tun_io.rs` | 基于 `tun-rs` / Wintun 的单网卡 `cubby0` 创建、多 `/24` IPv4 地址先增后删协调与逆序回滚 | `TunPacketIo`、`TunDeviceHandle`、`reconcile_bindings`、`rollback_added`、`AddressSyncError` |
| `native/net/daemon/src/acl_win.rs` | Windows 保护路径与 `wintun.dll` 写权限 ACL 校验（仅信任 `SYSTEM`、`Administrators`、`TrustedInstaller`） | `verify_protected_path` |
| `native/net/daemon/src/service_win.rs` | Windows `CubbyNetd` 服务注册、安装/卸载、状态查询与服务控制循环 | `SERVICE_NAME`、`DEFAULT_INSTALL_DIR`、`install_service`、`uninstall_service`、`query_service_status`、`run_as_service` |
| `native/net/core/src/config.rs` | `cubby.netd.tunnel/3` 配置结构、三层子网池校验、跨空间隔离校验与密钥脱敏 `Debug` 实现 | `SCHEMA_TUNNEL_V3`、`TunnelConfig`、`VirtualSpaceConfig`、`PeerConfig`、`AllowedIpEntry`、`is_allowed_virtual_subnet` |
| `native/net/core/src/ipc.rs` | IPC 请求/响应信封、`ErrorCode` 枚举、`TunnelStatus` / `VirtualSpaceStatus` 与方法分发 | `MAX_LINE_BYTES`、`Request`、`Response`、`ErrorCode`、`TunnelController`、`dispatch` |
| `native/net/core/src/peer_table.rs` | 多对端路由表、`AllowedIPs` 最长前缀匹配、空间归属反查与双 `Tunn` 轮换宽限期 | `PeerTable`、`Peer`、`RetiringTunn`、`PSK_GRACE_PERIOD`、`PeerStats` |
| `native/net/core/src/engine.rs` | `boringtun::noise::Tunn` UDP 数据面引擎、250ms 定时器与 Hub 转发循环 | `TunnelEngine`、`EngineHandle`、`PacketIo`、`MemoryPacketIo`、`NullPacketIo` |

**`PQ-PSK` 双 `Tunn` 无缝轮换**：当某个对端的 `preshared_key` 更新时，`PeerTable::reconcile_at` 为新 `Tunn` 分配新 `sender_index`，并将旧 `Tunn` 保留在 `Peer::retiring`（`RetiringTunn`）中维持 `PSK_GRACE_PERIOD`（30 秒）宽限期，确保在途密文包平稳过渡且宽限期结束后自动销毁旧会话。

---

## 3. `cubby.netd.tunnel/3` 本地 IPC 契约与双向身份校验

### 3.1 传输通道与双向身份校验

在客户端向守护进程发送任何 WireGuard 私钥或 `PQ-PSK` 之前，两端均强制执行 OS 级身份校验，拒绝未授权进程劫持或伪造通道：

- **Windows Named Pipe**：
  - 默认路径：`\\.\pipe\cubby-netd`（可通过环境变量 `CUBBY_NETD_IPC` 或 `--ipc` 覆盖）；服务端启用 `reject_remote_clients(true)` 禁止远程 SMB 访问。
  - **服务端校验客户端**：`build_windows_pipe_sddl` 构造管道 SDDL，授予 `SY`（`SYSTEM`）与 `BA`（`Administrators`）完全控制，并在存在 `CUBBY_NETD_ALLOWED_SID` 或非 `SYSTEM` 运行时仅授予对应 SID 读写权限；以 `SYSTEM` 服务运行且未指定 `CUBBY_NETD_ALLOWED_SID` 时，允许 `IU`（交互式登录用户）打开句柄以兼容 UAC 拆分令牌，随后由 `check_windows_pipe_client` 通过 `GetNamedPipeClientProcessId` + `OpenProcessToken` 校验客户端属于 `WinLocalSystemSid`、指定/同用户 SID，或经 `token_is_admin_or_linked_admin`（`TokenLinkedToken`）确认其关联令牌具备本地管理员权限。
  - **客户端校验服务端**：`netd_client::verify_windows_pipe_server` 通过 `GetNamedPipeServerProcessId` 与 `GetNamedPipeServerSessionId` 校验服务端位于 Session 0（系统服务会话）、持有 `S-1-5-18`（`SYSTEM`）或与当前用户同 SID，校验不通过立即返回 `ipc_unauthorized` 并中止发送。
- **Linux Unix Domain Socket**：
  - 默认路径：特权运行时为 `/run/cubby-netd/cubby-netd.sock`（非特权回退 `$XDG_RUNTIME_DIR/cubby-netd.sock`），均可通过 `CUBBY_NETD_IPC` 或 `--ipc` 覆盖；当配置 `CUBBY_NETD_ALLOWED_UID` / `CUBBY_NETD_ALLOWED_GID` 时执行 `chown` 并设置权限 `0660`，否则设置为 `0600`。
  - **服务端校验客户端**：`check_unix_peer_cred` 通过 `SO_PEERCRED` 校验连接方满足 `uid == 0`、与服务端同 UID、或命中 `CUBBY_NETD_ALLOWED_UID` / `CUBBY_NETD_ALLOWED_GID`。
  - **客户端校验服务端**：`netd_client::verify_unix_server_cred` 通过 `SO_PEERCRED` 校验服务端 `uid == 0` 或与客户端同 UID，不通过则返回 `ipc_unauthorized`。

### 3.2 帧格式与大小上限

- 单帧/单行上限统一为 **2 MiB**（`cubby_net_core::ipc::MAX_LINE_BYTES`）。
- `ipc_server::handle_connection` 自动探测首字节：
  - 首字节为 `0x00` 时按 **4 字节大端长度前缀帧**（`u32 BE length` + UTF-8 JSON 负载）读写，`cubby-mesh-agent`（`netd_client::exchange_framed`）默认采用此模式；
  - 否则按 **单行 UTF-8 NDJSON**（`\n` 结尾，兼容 `\r\n`）读写，供诊断工具与单测直接交互。

### 3.3 请求与响应信封

- 请求（`Request`）：`{"id": <any>, "method": "<name>", "params": <object>}`
- 成功响应（`Response`）：`{"id": <any>, "ok": true, "result": <object>}`
- 失败响应（`Response`）：`{"id": <any>, "ok": false, "error": {"code": "<ErrorCode>", "message": "<text>"}}`

固定错误码（`ErrorCode`）：`bad_request`、`invalid_config`、`unauthorized`、`ipc_unauthorized`、`not_running`、`tun_error`、`apply_failed_rolled_back`、`apply_degraded`、`acl_violation`、`internal`。

### 3.4 核心命令集

1. **`ping`**
   - 入参：`{}`
   - 返回：`{"version", "protocol", "platform", "running"}`（由 `ping_result` 生成）。

2. **`apply_config`**（幂等全量期望态快照下发）
   - 入参为 `TunnelConfig`（可直传或包裹于 `{"config": ...}`）：
     - 顶层字段：`schema`（固定 `"cubby.netd.tunnel/3"`）、`interface_name`（默认 `"cubby0"`）、`private_key`（Base64 32B X25519）、`mtu`（`576..=65535`，默认 `1420`）、`listen_port`（默认 `51820`）、`virtual_spaces`、`peers`。
     - `virtual_spaces` 每项（`VirtualSpaceConfig`）：`space_id`、`subnet`（三层合法地址池内的 `/24`）、`local_vip`（主机位 `1..=253` 且归属该 `subnet`）、`enabled`、`hub_forwarding`。
     - `peers` 每项（`PeerConfig`）：`device_id`、`device_key_fp`、`public_key`（Base64 32B X25519）、`preshared_key`（可选 Base64 32B `PQ-PSK`）、`psk_epoch`、`endpoint`（可选 IPv4 或 `[IPv6]:port`）、`persistent_keepalive_secs`、`allowed_ips`（`AllowedIpEntry::Scoped`，每条必须携带 `{"space_id": "...", "ip": "<cidr>"}`）。
   - 校验与隔离规则（`TunnelConfig::validate` 与 `PeerConfig::validate`）：
     - 拒绝非 `/24`、不在三层地址池内（包括 `192.168.0.0/16`）或重复的 `space_id`；
     - 拒绝任意两个已启用空间的 `/24` 网段重叠；
     - 拒绝无 `space_id`、引用未知 `space_id` 或 CIDR 越出所属空间 `subnet` 的 `allowed_ips` 条目，强制执行跨空间子网隔离；
     - 拒绝重复的 `device_id` 或 `public_key`。
   - 生命周期与热协调规则（`DaemonController::apply_config`）：
     - **空空间自动拆网卡**：当 `TunnelConfig::should_destroy_interface` 为真（即 `cubby.netd.tunnel/3` 下无任何 `enabled: true` 的空间）时，停止 `TunnelEngine` 并彻底释放 `cubby0` 网卡与路由，返回 `{"running": false, "interface_destroyed": true, "applied_config_id", "active_spaces": 0, "peer_count": 0}`。
     - **热协调与回滚**：接口名、MTU、监听端口未变且未处于降级态时，`TunDeviceHandle::reconcile_bindings` 按“先增新地址、后删旧地址”顺序同步多子网 VIP（避免 Windows 瞬时零地址）；任一步骤失败时执行逆序回滚并返回 `apply_failed_rolled_back`，若回滚不完整则标记 `degraded = true` 并返回 `apply_degraded`。
     - **密钥保密**：`private_key` 与 `preshared_key` 经 `Debug` 脱敏为 `<redacted>`，严禁写入日志或 `get_status` 响应。
   - 成功返回：`{"running": true, "listen_port", "peer_count", "applied_config_id", "active_spaces"}`。

3. **`get_status`**
   - 入参：`{}`
   - 返回 `TunnelStatus`：包含 `running`、`degraded`、`data_plane_pq`、`applied_config_id`、`interface_name`、`virtual_ip`、`prefix_len`、`mtu`、`listen_port`、`enable_forward`、`virtual_spaces`（含各空间的 `address_present` 实测绑定状态与 `forwarding_active`）与 `peers`（`PeerStats`：含 `device_id`、`public_key`、`endpoint`、`allowed_ips`、`allowed_count`、`rx_bytes`、`tx_bytes`、`last_handshake_unix`、`has_preshared_key`、`pq_psk_active`、`persistent_keepalive_secs`）。引擎未运行时返回 `running: false` 及空列表。

4. **`stop_tunnel`**
   - 入参：`{}`
   - 行为：幂等停止 `TunnelEngine`、关闭 UDP 套接字并销毁 `cubby0` 虚拟网卡，同时保持 IPC 服务继续监听。
   - 返回：`{"running": false}`。

---

## 4. 跨平台部署与故障降级

### 4.1 Windows 部署（`CubbyNetd` 服务 + Wintun）

- **主程序非提权运行**：Cubby 桌面端与 `cubby-mesh-agent` 始终在普通用户态运行。
- **按需提权安装服务**：用户开启虚拟局域网或点击安装网络服务时，`MeshCoordinator.install_tun_service` 通过 `default_windows_service_runner`（`ShellExecuteW("runas", ...)`）以 UAC 提权执行 `cubby-netd.exe --install-service --wintun <path>`，将二进制与 `wintun.dll` 部署至受保护目录 `C:\Program Files\Cubby\net` 并注册为自启动 `SYSTEM` 服务 `CubbyNetd`。
- **启动前 ACL 强制校验**：服务模式启动前由 `acl_win::verify_protected_path` 逐级检查二进制、同目录 `wintun.dll` 及全部父目录的 DACL，发现任何非受信任主体的写权限 ACE 即拒绝启动（亦可通过 `--check-acl <path>` 单独验证）。
- **调试模式**：支持 `--foreground` 前台运行与 `--no-tun` 无网卡环回/单测模式。

### 4.2 Linux 部署（systemd + `CAP_NET_ADMIN`）

- 由 systemd 服务或具备 `CAP_NET_ADMIN` / `root` 权限的守护进程启动 `cubby-netd`，监听 `/run/cubby-netd/cubby-netd.sock`（可通过 `CUBBY_NETD_ALLOWED_UID` / `CUBBY_NETD_ALLOWED_GID` 授予桌面用户组访问权限并自动设置 `0660`）。
- 未以系统服务运行时，也可通过 `CUBBY_NETD_IPC` 或 `--ipc` 指定用户态调试套接字配合 `--no-tun` 做联调测试。

### 4.3 故障降级与状态诚实反映

- **零阻断降级**：`reconcile_tun(ignore_unavailable=True)` 在 `cubby-netd` 未安装、未启动、超时或权限未就绪（`tun_unavailable`、`timeout`、`ipc_unauthorized`）时仅记录未生效结果，不阻断控制面同步与文件面传输。
- **期望态与生效态分离**：`SpaceStore.build_space_summary` 分别输出 `tun_desired`（用户对该空间的开关意图）与 `tun_effective`：
  - `true`：空间期望开启、无本地子网冲突，且 `cubby-netd` 实测 `enabled && address_present`；
  - `false`：空间未开启，或 `cubby-netd` 未运行/未上报该空间；
  - `"degraded"`：空间期望开启但发生本地路由冲突，或守护进程上报该空间但网卡地址未能成功绑定；
  - `"conflict"`：空间 DAG 存在子网分叉冲突（`subnet_diverged`），冲突解决前禁止启用虚拟网。
- **全局状态聚合**：`MeshCoordinator.get_tun_status` 综合 `cubby-mesh-agent` 转发的 `tun.status` 与本机服务状态（Windows `sc query CubbyNetd`），如实向前端呈现 `daemon.available`、`daemon.running`、`daemon.degraded`、`daemon.data_plane_pq`、`service.installed`、`service.running` 与错误列表。
