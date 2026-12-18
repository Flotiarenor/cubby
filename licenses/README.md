# licenses

第三方许可原文统一放在本目录，按来源分两类：

- `python/`：应用运行时依赖与打包工具（来自 `requirements.txt` 的发行包与 PyInstaller）的许可文本，按 `<name>-<version>/` 归档，清单见 [python/README.md](python/README.md)；
- `rust/`：随 `cubby-kernel` 链接的 Rust crate 许可文本，按 `<crate>-<version>/` 归档，清单见 [rust/README.md](rust/README.md)。

许可声明（名称、版本、许可表达式、出处）的单一来源是仓库根 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)；本目录只存放从上游发行包原样复制的许可文本，不改写内容。打包收集会把本目录收进安装树（见 `docs/Releases/AGENTS.md`）。

项目自身的许可全文是仓库根 [LICENSE](../LICENSE)，版权声明是 [NOTICE](../NOTICE)；本目录不放这两份文件，打包收集会把它们一并收到产物的 `licenses/` 目录（`licenses/LICENSE` 与 `licenses/NOTICE`）。
