# licenses/rust

`cubby-kernel` 静态链接的第三方 crate 许可全文。**许可清单的单一来源是仓库根
[THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)**（含 crate 名、锁定版本、许可
表达式与出处）；这里放随包分发的许可文本，不维护第二份清单。

目录按 `<crate>-<version>` 命名，文件是上游发布的许可原文，未经改写：

| crate | 版本 | 许可 | 许可文本 |
| --- | --- | --- | --- |
| base64 | 0.23.1 | MIT OR Apache-2.0 | `base64-0.23.1/LICENSE-MIT`、`base64-0.23.1/LICENSE-APACHE` |
| itoa | 1.0.19 | MIT OR Apache-2.0 | `itoa-1.0.19/LICENSE-MIT`、`itoa-1.0.19/LICENSE-APACHE` |
| memchr | 2.8.4 | Unlicense OR MIT | `memchr-2.8.4/UNLICENSE`、`memchr-2.8.4/LICENSE-MIT`、`memchr-2.8.4/COPYING` |
| proc-macro2 | 1.0.107 | MIT OR Apache-2.0 | `proc-macro2-1.0.107/LICENSE-MIT`、`proc-macro2-1.0.107/LICENSE-APACHE` |
| quote | 1.0.47 | MIT OR Apache-2.0 | `quote-1.0.47/LICENSE-MIT`、`quote-1.0.47/LICENSE-APACHE` |
| serde | 1.0.230 | MIT OR Apache-2.0 | `serde-1.0.230/LICENSE-MIT`、`serde-1.0.230/LICENSE-APACHE` |
| serde_core | 1.0.230 | MIT OR Apache-2.0 | `serde_core-1.0.230/LICENSE-MIT`、`serde_core-1.0.230/LICENSE-APACHE` |
| serde_derive | 1.0.230 | MIT OR Apache-2.0 | `serde_derive-1.0.230/LICENSE-MIT`、`serde_derive-1.0.230/LICENSE-APACHE` |
| serde_json | 1.0.157 | MIT OR Apache-2.0 | `serde_json-1.0.157/LICENSE-MIT`、`serde_json-1.0.157/LICENSE-APACHE` |
| syn | 3.0.10 | MIT OR Apache-2.0 | `syn-3.0.10/LICENSE-MIT`、`syn-3.0.10/LICENSE-APACHE` |
| unicode-ident | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | `unicode-ident-1.0.27/LICENSE-MIT`、`unicode-ident-1.0.27/LICENSE-APACHE`、`unicode-ident-1.0.27/LICENSE-UNICODE` |
| windows | 0.101.0 | MIT OR Apache-2.0 | `windows-0.101.0/LICENSE-MIT`、`windows-0.101.0/LICENSE-APACHE` |
| windows-collections | 0.101.0 | MIT OR Apache-2.0 | `windows-collections-0.101.0/LICENSE-MIT`、`windows-collections-0.101.0/LICENSE-APACHE` |
| windows-core | 0.101.0 | MIT OR Apache-2.0 | `windows-core-0.101.0/LICENSE-MIT`、`windows-core-0.101.0/LICENSE-APACHE` |
| windows-future | 0.101.0 | MIT OR Apache-2.0 | `windows-future-0.101.0/LICENSE-MIT`、`windows-future-0.101.0/LICENSE-APACHE` |
| windows-link | 0.101.0 | MIT OR Apache-2.0 | `windows-link-0.101.0/LICENSE-MIT`、`windows-link-0.101.0/LICENSE-APACHE` |
| windows-numerics | 0.101.0 | MIT OR Apache-2.0 | `windows-numerics-0.101.0/LICENSE-MIT`、`windows-numerics-0.101.0/LICENSE-APACHE` |
| windows-reference | 0.101.0 | MIT OR Apache-2.0 | `windows-reference-0.101.0/LICENSE-MIT`、`windows-reference-0.101.0/LICENSE-APACHE` |
| windows-result | 0.101.0 | MIT OR Apache-2.0 | `windows-result-0.101.0/LICENSE-MIT`、`windows-result-0.101.0/LICENSE-APACHE` |
| windows-strings | 0.101.0 | MIT OR Apache-2.0 | `windows-strings-0.101.0/LICENSE-MIT`、`windows-strings-0.101.0/LICENSE-APACHE` |
| windows-threading | 0.101.0 | MIT OR Apache-2.0 | `windows-threading-0.101.0/LICENSE-MIT`、`windows-threading-0.101.0/LICENSE-APACHE` |
| windows-time | 0.101.0 | MIT OR Apache-2.0 | `windows-time-0.101.0/LICENSE-MIT`、`windows-time-0.101.0/LICENSE-APACHE` |
| zmij | 1.0.23 | MIT | `zmij-1.0.23/LICENSE-MIT` |

## S2b 说明

S2b 补齐其余 12 种格式（`.aac`、`.ogg`、`.opus`、`.wma`、`.ape`、`.wv`、`.mkv`、`.webm`、
`.avi`、`.mov`、`.flv`、`.wmv`）时**未新增任何 crate**：各容器解析器为仓库内自写实现，
依赖与锁定版本仍是上表的 12 个 crate，许可文本不变。

## S5 说明

S5 为 Windows 平台解码器（Media Foundation 与 Shell 缩略图）新增 `windows` crate 0.101 与它的
10 个传递依赖（`windows-core`、`windows-collections`、`windows-future`、`windows-link`、
`windows-numerics`、`windows-reference`、`windows-result`、`windows-strings`、`windows-threading`、
`windows-time`），均为 Microsoft 的 MIT OR Apache-2.0；仅 Windows 目标编译，非 Windows 构建不
编译也不链接它们。许可原文取自 crates.io 发布包（上游文件名为 `license-mit` /
`license-apache-2.0`，按本目录的 `LICENSE-MIT` / `LICENSE-APACHE` 布局存放，内容未经改写）。

## 维护

- 版本以 `native/Cargo.lock` 为准；`cargo build --release --locked` / `cargo test --locked`
  不会改动锁定版本。
- 新增或升级 crate 时：把新版本的许可原文按同样布局复制进来、删掉被替换版本的目录、
  同步本表、[native/README.md](../../native/README.md) 的 crate 段与仓库根
  [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)。
- 许可全文取自 crates.io 发布的 crate 包内 `LICENSE*` / `COPYING` / `UNLICENSE` 文件；
  本地 Cargo registry 缓存里的同名文件与发布包一致，可直接复制，不手工改写文本。
- 这里只列随 `cubby-kernel` 链接的 crate；`serde_derive`、`proc-macro2`、`quote`、`syn`、
  `unicode-ident` 是构建期过程宏依赖，不进入二进制，但按"逐 crate 记录"一并列入。
