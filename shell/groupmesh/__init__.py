"""group-mesh v2 多空间协议协调内核。

由用户态 Rust 伴生进程 `cubby-mesh-agent` 统一承担后量子密码原语（ML-DSA-65 / X25519MLKEM768）、
四级单向本地密钥存储与 16 字节二进制多路复用混合帧传输；Python 层仅持有已验签公开记录、
空间轻量 Git DAG 状态机、按空间隔离的文件共享平面与无秘密 `TunnelPlan` 编译器。
"""

__version__ = '2.0.0'
