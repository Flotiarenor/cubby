# group-mesh 虚拟网卡隧道内核（`cubby-netd`）设计契约

本文件是 `native/net/`（Rust 数据面守护进程 `cubby-netd`）与 `shell/groupmesh/`、`plugins/group-mesh/`（Python 控制面）之间的唯一架构与接口契约。

---

## 1. 目标与边界

- **用户体验目标**：用户只安装 Cubby 一个安装包，不需要额外下载或配置 WireGuard 等第三方工具。
- **物理隔离媒体内核**：网络引擎独立位于 `native/net/`，编译产物为独立二进制 `cubby-netd`（Windows 为 `cubby-netd.exe`），不接入、不修改已冻结的媒体 sidecar `cubby-kernel`。
- **数据面选型**：`boringtun`（纯库，BSD-3）+ `tun-rs` / Wintun（Apache-2.0），保留标准 WireGuard 线协议格式（可与 Linux 内核 WireGuard、官方 WireGuard 客户端直接互通）。
- **控制面复用**：沿用现有 `shell/groupmesh/` 的身份、签名 `Roster` 与注册表传播，不引入专用公网引导节点或中心服务器。可达双栈成员可通过 L3 转发兼任 Hub 中继。
- **后量子预留**：不修改 `boringtun` 握手实现；每个对端原生支持 256-bit `preshared_key`（WireGuard `Noise_IKpsk2`），供后续阶段由控制面经 `ML-KEM-768` 定期协商并热更新注入。

---

## 2. 进程形态与权限安全模型

### Windows
- **普通用户态主程序**：Cubby 桌面端（Python + Vue）始终以普通用户态运行，不要求整机管理员启动。
- **高权限独立服务**：`cubby-netd.exe` 以 Windows Service（`SYSTEM`）方式运行，安装于受系统保护目录（如 `C:\Program Files\Cubby\net\`），只允许 `SYSTEM`、`Administrators`、`TrustedInstaller` 写权限。
- **路径 ACL 校验**：服务模式启动前必须校验自身二进制、所在目录、所有上级目录与同目录 `wintun.dll` 的 Windows ACL，存在任何非受信任主体写权限（Untrusted Write ACE）时拒绝启动，防止本地提权。
- **开发调试入口**：支持 `--foreground` 前台运行模式（用于本机管理员终端调试与自动化测试），以及 `--no-tun` 环回/单测模式。
- **最小化 IPC 面**：本地 Named Pipe（默认 `\\.\pipe\cubby-netd`）仅接受结构化 JSON 控制命令，**绝不接受文件路径、脚本或可执行命令**。

### Linux
- 进程需要 `CAP_NET_ADMIN` 或 `root` 以创建 `/dev/net/tun`；本地 IPC 使用权限 `0600` 的 Unix Domain Socket（默认 `/run/cubby-netd.sock` 或由 `--ipc` 指定）。

### Android（后续阶段衔接）
- 数据面核心 crate（`cubby-net-core`）保持与 OS TUN 解耦，支持直接从外部传入 `tun_fd`（来自 Android `VpnService`），后续可经 C ABI 编译为 `libcubby_net.so` 打包进 APK。

---

## 3. 目录与模块划分

### Rust 侧（`native/net/`，独立 Cargo workspace）

```
native/net/
├── Cargo.toml            # 独立 workspace，成员：core、daemon
├── core/                 # cubby-net-core：纯数据面与协议契约（无 Windows Service 依赖）
│   └── src/
│       ├── lib.rs
│       ├── config.rs     # 期望态配置结构、密钥解码、校验
│       ├── peer_table.rs # 多对端路由表（AllowedIPs 最长前缀匹配、pubkey/index 查找、热更新与撤销）
│       ├── ipc.rs        # NDJSON 控制协议消息定义（Request / Response / StatusSnapshot）
│       └── engine.rs     # boringtun::noise::Tunn 封装、UDP ↔ 虚拟包收发循环、tick 定时器、内存环回测试
└── daemon/               # cubby-netd：二进制入口
    └── src/
        ├── main.rs       # CLI 参数（--foreground / --ipc / --version / --check-acl）
        ├── tun_io.rs     # tun-rs 虚拟网卡创建、IP/MTU 配置与读写桥接
        ├── ipc_server.rs # Windows Named Pipe / Unix Domain Socket 控制服务
        ├── acl_win.rs    # Windows 路径与 wintun.dll 写权限 ACL 校验
        └── service_win.rs# Windows Service 控制循环（后续接入安装器）
```

### Python 侧（`shell/groupmesh/` + `plugins/group-mesh/`）

- `shell/groupmesh/crypto_prims.py`：新增 `wg_keypair_from_sign_seed(seed)`，使用独立域标签 `b'cubby-groupmesh-wg-x25519-v1'` 从设备 Ed25519 种子确定性派生 RFC 7748 32 字节小端 X25519 密钥对（与 Noise 静态 DH 密钥域分离，不新增私钥文件）。
- `shell/groupmesh/identity.py`：`Device` 新增派生字段 `wg_private` / `wg_public`（与 `dh_private` / `dh_public` 同方式在创建与加载时自动派生）。
- `shell/groupmesh/roster.py`：`RosterEntry` 新增向后兼容的可选映射：
  - `device_vips: Dict[str, str]`（key 为设备 Ed25519 公钥 base64，value 为分配的虚拟 IPv4 如 `"10.144.200.1"`）；
  - `device_wg_keys: Dict[str, str]`（key 为设备 Ed25519 公钥 base64，value 为该设备的 WireGuard X25519 公钥 base64）；
  - **严格向后兼容**：旧版不含这两个字段的 `roster.json` 按空字典解析；序列化时若两者为空则省略字段，**保证旧版名单的规范化签名哈希字节完全不变**。
- `shell/groupmesh/tun_config.py`：纯函数模块，将 `(Identity, Roster, Registry, local_options)` 翻译为符合第 4 节契约的 `apply_config` JSON 负载，并支持成员移除后的差量/全量收敛。
- `plugins/group-mesh/backend/net_client.py`：跨平台本地 IPC 客户端（Windows Named Pipe / Linux Unix Socket），支持 `ping`、`apply_config`、`get_status`、`stop_tunnel`，服务未安装或未运行时返回明确降级状态，不阻断现有 `group-mesh` 功能。

---

## 4. 本地 IPC 协议（v1，NDJSON）

传输：单行 UTF-8 JSON（以 `\n` 结尾），单行上限 1 MiB；请求-响应一一对应，按 `id` 关联。

### 请求信封

```json
{"id": "req-1", "method": "ping", "params": {}}
```

### 响应信封

```json
{"id": "req-1", "ok": true, "result": {}}
{"id": "req-1", "ok": false, "error": {"code": "bad_request", "message": "..."}}
```

错误码固定为：`bad_request`、`unauthorized`、`not_running`、`tun_error`、`acl_violation`、`internal`。

### 方法集

1. **`ping`**
   - 入参：`{}`
   - 返回：`{"version": "0.1.0", "protocol": 1, "platform": "windows-x86_64", "running": false}`

2. **`apply_config`**（幂等全量期望态下发：新增/更新对端、热更新 `preshared_key` / `endpoint`、移除不在列表中的旧对端）
   - 入参：
     ```json
     {
       "interface_name": "cubby0",
       "private_key": "<base64 32B X25519>",
       "virtual_ip": "10.144.200.1",
       "prefix_len": 24,
       "mtu": 1420,
       "listen_port": 51820,
       "enable_forward": false,
       "peers": [
         {
           "device_id": "c71918c1cc88",
           "public_key": "<base64 32B X25519>",
           "preshared_key": "<optional base64 32B>",
           "endpoint": "192.168.31.16:51820",
           "allowed_ips": ["10.144.200.0/24"],
           "persistent_keepalive_secs": 25
         }
       ]
     }
     ```
   - 规则：
     - `private_key` 与 `preshared_key` 严禁写入任何日志或 `get_status` 响应；
     - `endpoint` 可为 `null`（如 Hub 侧等待 Spoke 主动发起连接）或 IPv4 / `[IPv6]:port`；
     - 重复调用 `apply_config` 时，若 `public_key` 与 `preshared_key` 未变，尽量复用已有 `Tunn` 会话，不中断在途连接；`preshared_key` 变更时更新对端密钥并触发重新握手；列表中消失的对端立即撤销并释放。
   - 返回：`{"running": true, "listen_port": 51820, "peer_count": 1}`

3. **`get_status`**
   - 入参：`{}`
   - 返回：
     ```json
     {
       "running": true,
       "interface_name": "cubby0",
       "virtual_ip": "10.144.200.1",
       "prefix_len": 24,
       "listen_port": 51820,
       "peers": [
         {
           "device_id": "c71918c1cc88",
           "public_key": "<base64 32B>",
           "endpoint": "192.168.31.16:51820",
           "allowed_ips": ["10.144.200.0/24"],
           "last_handshake_unix": 1767117000,
           "rx_bytes": 102400,
           "tx_bytes": 51200,
           "has_preshared_key": true
         }
       ]
     }
     ```

4. **`stop_tunnel`**
   - 入参：`{}`
   - 行为：销毁虚拟网卡、关闭 UDP 套接字、清空对端表（但保持 IPC 服务存活以接受下次 `apply_config`）。
   - 返回：`{"running": false}`

---

## 5. 验收基线

1. **Rust 单元测试（无需管理员权限）**：
   - 两个 `cubby-net-core` 引擎实例在内存/本机 UDP 环回完成 WireGuard 握手、IPv4 包双向加解密、`AllowedIPs` 最长前缀匹配、Hub 模式跨对端转发、`preshared_key` 热更新与对端撤销。
   - IPC 协议序列化/反序列化、敏感密钥脱敏、非法配置拒绝。
2. **Python 单元测试（无需管理员权限）**：
   - `wg_keypair_from_sign_seed` 确定性与域分离测试（与 `dh_keypair_from_sign_seed` 不同、符合 RFC 7748）；
   - `RosterEntry` 旧版名单无损兼容与新版 `device_vips` / `device_wg_keys` 验签；
   - `tun_config` 生成（mesh 与 hub-relay 模式）、成员移除撤销收敛、`net_client` 对 mock IPC 服务的完整往返与未启动优雅降级。
3. **跨机实测**：
   - 本机 `cubby-netd.exe --foreground` 直接与 `omnibox-linux` 内核 WireGuard（`10.144.200.2`）握手互通并 `ping` / 传输校验，验证 100% 标准 WireGuard 线协议互操作。
