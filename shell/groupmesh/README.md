# group-mesh v2 多空间协议协调内核

> 位置：`shell/groupmesh`（与 `shell/backend`、`shell/frontend` 并列的壳层包）
> 依赖：仅 Python 标准库 + 用户态 Rust 伴生进程 `cubby-mesh-agent`；**不 import Flask / pywebview**

`shell/groupmesh` 是 `group-mesh` v2 的多空间业务协调层。所有后量子密码原语（ML-DSA-65、`X25519MLKEM768` TLS 1.3）、规范化签名字节拼装、四级单向本地密钥存储（`dpapi` / `passphrase` / `keyring` / `local_file`）与 P2P 16 字节二进制多路复用混合帧传输统一收口于 `native/net/agent`（`cubby-mesh-agent`）；Python 层不持有任何长期私钥或 WireGuard `PQ-PSK` 字节。

## 代码结构

| 文件 | 职责 |
| --- | --- |
| `agent_bridge.py` | 拉起用户态 `cubby-mesh-agent` 子进程，通过父子 `stdin`/`stdout` 匿名管道收发 16 字节二进制多路复用混合帧（控制帧高优插队、大块二进制直通零 Base64） |
| `change_notifier.py` | 实例级单调递增版本号长轮询唤醒器（`wait_changed`，上限 64 等待者） |
| `subnet_pool.py` | 三级多私网地址池（`100.64.0.0/10`、`10.0.0.0/8`、`172.16.0.0/12`）冷门优先 `/24` 选段、本机 OS 路由冲突检测与虚拟 IP 分配/轮换 |
| `space_dag.py` | 空间策略 `SpacePolicy` v3 + 名单 `SpaceRoster` v3 成对原子提交、频道主独占定义的身份治理与成员分配、轻量 Git DAG 分叉与最近共同祖先（LCA）权限投影、32 条上限有界待审批队列、WAL 两步预占免审口令账本与两档 `cubby:` 邀请码 |
| `space_roles.py` | 权限身份（固定七项权限闭集）与零权限展示标签的定义校验、成员分配规范化、多身份权限并集计算；频道主只能佩戴展示标签，分配身份时权限变化会推进策略版本使旧分支失效 |
| `file_plane.py` | 按空间隔离的共享目录声明、基于有效 LCA 名单的 `group` / `admins` / `owner` 访问控制、256 KiB 二进制分块读写流、断点续传、按需物化占位与增量目录镜像 |
| `coordinator.py` | 账号与多设备配对确认编排、恢复包导入导出、未入册对端 P2P 业务 RPC 白名单守卫、后台定时与变更驱动同步、无秘密 `TunnelPlan` 编译及 Windows `CubbyNetd` 服务管理 |

## 调试验收

先构建原生伴生进程与虚拟网卡守护进程：

```bash
cargo build --manifest-path native/net/Cargo.toml --release --locked --bin cubby-netd --bin cubby-mesh-agent
```

随后运行后端与多实例集成测试：

```bash
venv/Scripts/python.exe -m unittest discover -s tests -p "test_group_mesh*.py"
```
