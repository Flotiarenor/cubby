# licenses

本目录分两层：

- **原始许可目录（保留在仓库供审计）**：第三方许可原文按来源分三类归档，内容从上游发行包原样复制、不改写：
  - `python/`：应用运行时依赖与打包工具（来自 `requirements.txt` 的发行包与 PyInstaller）的许可文本，按 `<name>-<version>/` 归档，清单见 [python/README.md](python/README.md)；
  - `rust/`：`cubby-kernel`、`cubby-image` 与网络原生后端（`native/net` 的 `cubby-mesh-agent`、`cubby-netd`、`cubby-net-crypto`、`cubby-net-core`）链接的第三方 Rust crate 许可文本，按 `<crate>-<version>/` 归档，清单见 [rust/README.md](rust/README.md)；
  - `wintun/`：随 Windows 分发的预编译 `wintun.dll`（Wintun 预编译二进制）许可文本，出处与义务见 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。
- **发布包分发的去重聚合单文件**：`THIRD_PARTY_LICENSES.txt` 由 `tools/build_licenses.py` 扫描上面三类目录（排除各级 `README.md`），按规范化正文的 SHA-256 无损去重生成：组件索引把每个组件映射到许可编号，每份唯一许可原文只收录一次。仓库里的原始许可目录保留作为审计真相，不再原样打进发布包；发布包 `licenses/` 只分发聚合文件以及项目自身的 `LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md`。改 `licenses/**` 后运行 `venv/Scripts/python tools/build_licenses.py` 重新生成聚合文件，`--check` 用于门禁校验。

许可声明（名称、版本、许可表达式、出处）的单一来源是仓库根 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)；本目录只存放从上游发行包原样复制的许可文本，不改写内容。打包收集规则见 `docs/Releases/AGENTS.md`。

项目自身的许可全文是仓库根 [LICENSE](../LICENSE)，版权声明是 [NOTICE](../NOTICE)；本目录不放这两份文件，打包收集会把它们连同 `THIRD_PARTY_NOTICES.md` 与聚合文件一并收到产物的 `licenses/` 目录（`licenses/LICENSE`、`licenses/NOTICE`、`licenses/THIRD_PARTY_NOTICES.md`、`licenses/THIRD_PARTY_LICENSES.txt`）。
