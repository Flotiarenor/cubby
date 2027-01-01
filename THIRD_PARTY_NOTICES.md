# 第三方作品声明

本仓库以 Apache-2.0 发布（见根目录 `LICENSE`），版权声明见根目录 `NOTICE`。下面列出**被包含进本仓库源码**的第三方
作品及其许可。随应用分发或打包使用的 Python 依赖与 Rust crate 的许可原文统一放在
`licenses/`（`licenses/python/`、`licenses/rust/` 与 `licenses/wintun/`）作为审计真相，总览见
[licenses/README.md](licenses/README.md)，本文件不重复它们的许可正文：Python 依赖清单见
[licenses/python/README.md](licenses/python/README.md)，Rust crate 清单见下方两张表，
Wintun 预编译二进制见下方专节。发布包不直接分发这些原始许可目录，而是分发由
`tools/build_licenses.py` 无损去重聚合的单文件 `licenses/THIRD_PARTY_LICENSES.txt`；打包时
根 `LICENSE`、`NOTICE` 与本文件也会收到产物 `licenses/`，该目录只收集这 4 个文件
（`licenses/LICENSE`、`licenses/NOTICE`、`licenses/THIRD_PARTY_NOTICES.md`、
`licenses/THIRD_PARTY_LICENSES.txt`）。

---

## Inno Setup 简体中文语言包（`docs/Releases/ChineseSimplified.isl`）

- 出处：Inno Setup 官方源码仓库 `jrsoftware/issrc`，标签 `is-6_7_3`，路径
  `Files/Languages/Unofficial/ChineseSimplified.isl`
- 许可：Inno Setup License（Jordan Russell / Martijn Laan），全文见下
- 使用方式：许可正文与上游文件内的版权头**逐字保留**；`.isl` 顶部另有仓库加的十几行
  来源说明（出处、为何入仓、不手改译文），从上游重新取回后要补回这段说明。该文件是
  Inno Setup 的简体中文消息表，编译器在打包 Windows 安装器时读取它；Inno Setup 自带的
  `Languages\` 目录没有中文，所以它随仓库走。仓库只做 vendor，不在此逐条修改译文。
- 义务：源码再分发必须保留文件内的版权声明与下方的许可条件原文，见许可第 1 条。

```
Inno Setup License
==================

Except where otherwise noted, all of the documentation and software included in the Inno
Setup package is copyrighted by Jordan Russell.

Copyright (C) 1997-2026 Jordan Russell. All rights reserved.
Portions Copyright (C) 2000-2026 Martijn Laan. All rights reserved.

This software is provided "as-is," without any express or implied warranty. In no event shall
the author be held liable for any damages arising from the use of this software.

Permission is granted to anyone to use this software for any purpose, including commercial
applications, and to alter and redistribute it, provided that the following conditions are met:

1. All redistributions of source code files must retain all copyright notices that are currently
   in place, and this list of conditions without modification.

2. All redistributions in binary form must retain all occurrences of the above copyright notice
   and web site addresses that are currently in place (for example, in the About boxes).

3. The origin of this software must not be misrepresented; you must not claim that you wrote
   the original software. If you use this software to distribute a product, an acknowledgment
   in the product documentation would be appreciated but is not required.

4. Modified versions in source or binary form must be plainly marked as such, and must not
   be misrepresented as being the original software.

Jordan Russell
jr-2020 AT jrsoftware.org
https://jrsoftware.org/
```

---

## jmcomic 2.6.19

- 出处：https://github.com/hect0x7/JMComic-Crawler-Python
- 许可：MIT License
- 版权：Copyright (c) 2023 hect0x7
- 使用方式：**衍生**。`plugins/manga-library/backend/libs/jm_mini.py`（移动端接口的
  域名引导、请求签名、响应解密、实体解析、图片 URL 拼接，以及乱序图片的分割数计算与
  条带重排）是在阅读 jmcomic 实现并对其抓包对照后精简移植的，只保留下载路径；
  `plugins/manga-library/backend/downloader.py` 的进度与取消语义沿用同一套钩子顺序。
  移植结果与上游逐像素对照的用例见 `tests/test_manga_library_jm_decode.py` 与
  `tests/test_manga_library_jm_protocol.py`。
- 义务：MIT 要求在所有副本或实质性部分中保留上面的版权声明与下面的许可全文。

```
MIT License

Copyright (c) 2023 hect0x7

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## pixivpy 3.13.0

- 出处：https://github.com/upbit/pixivpy
- 许可：The Unlicense（公有领域奉献）
- 使用方式：**衍生**。`plugins/pixiv-sync/backend/libs/pixiv_mini.py` 从 pixivpy 3.13.0
  大幅精简而来，只保留 refresh_token 认证、关注新作流、关注列表、用户作品、收藏与图片
  下载，返回值改为原始 JSON dict。
- 义务：The Unlicense 把著作权奉献给公有领域，**不要求**署名或保留声明；这里记录出处
  与许可，是为了让"这段代码从哪来、受什么约束"可被复核。
- 上游许可全文（`upbit/pixivpy` 的 `LICENSE`）：

```
This is free and unencumbered software released into the public domain.

Anyone is free to copy, modify, publish, use, compile, sell, or
distribute this software, either in source code form or as a compiled
binary, for any purpose, commercial or non-commercial, and by any
means.

In jurisdictions that recognize copyright laws, the author or authors
of this software dedicate any and all copyright interest in the
software to the public domain. We make this dedication for the benefit
of the public at large and to the detriment of our heirs and
successors. We intend this dedication to be an overt act of
relinquishment in perpetuity of all present and future rights to this
software under copyright law.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS BE LIABLE FOR ANY CLAIM, DAMAGES OR
OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
OTHER DEALINGS IN THE SOFTWARE.

For more information, please refer to <http://unlicense.org>
```

---

## Rust crate（原生后端静态链接或编译分发）

以下 crate 由 `native/Cargo.lock` 锁定版本，供 `cubby-kernel`（媒体内核 sidecar）与
`cubby-image`（图像能力库）使用：链接进 `cubby-kernel` 的依赖随安装树分发
（`native/bin/<platform-key>/cubby-kernel(.exe)`，打包时收进产物）；`cubby-image` 的
依赖在图像方法接入内核或 Android 原生库后随产物分发。源码层没有复制它们的代码，但
二进制包含其编译结果，按许可要求在本文声明。许可全文按 `<crate>-<version>` 放在
`licenses/rust/`；本表是 Rust crate 清单的单一来源，[licenses/rust/README.md](licenses/rust/README.md)
只说明文本布局与维护方式。

| crate | 版本 | 许可 | 出处 | 许可文本 |
| --- | --- | --- | --- | --- |
| adler2 | 2.0.1 | 0BSD OR MIT OR Apache-2.0 | https://github.com/oyvindln/adler2 | `licenses/rust/adler2-2.0.1/` |
| autocfg | 1.5.2 | Apache-2.0 OR MIT | https://github.com/cuviper/autocfg | `licenses/rust/autocfg-1.5.2/` |
| base64 | 0.23.1 | MIT OR Apache-2.0 | https://github.com/marshallpierce/rust-base64 | `licenses/rust/base64-0.23.1/` |
| bitflags | 2.13.2 | MIT OR Apache-2.0 | https://github.com/bitflags/bitflags | `licenses/rust/bitflags-2.13.2/` |
| bytemuck | 1.25.2 | Zlib OR Apache-2.0 OR MIT | https://github.com/Lokathor/bytemuck | `licenses/rust/bytemuck-1.25.2/` |
| byteorder-lite | 0.1.0 | Unlicense OR MIT | https://github.com/image-rs/byteorder-lite | `licenses/rust/byteorder-lite-0.1.0/` |
| cc | 1.15.0 | MIT OR Apache-2.0 | https://github.com/rust-lang/cc-rs | `licenses/rust/cc-1.15.0/` |
| cfg-if | 1.0.5 | MIT OR Apache-2.0 | https://github.com/rust-lang/cfg-if | `licenses/rust/cfg-if-1.0.5/` |
| color_quant | 1.1.0 | MIT | https://github.com/image-rs/color_quant.git | `licenses/rust/color_quant-1.1.0/` |
| crc32fast | 1.5.6 | MIT OR Apache-2.0 | https://github.com/srijs/rust-crc32fast | `licenses/rust/crc32fast-1.5.6/` |
| document-features | 0.2.12 | MIT OR Apache-2.0 | https://github.com/slint-ui/document-features | `licenses/rust/document-features-0.2.12/` |
| fast_image_resize | 6.2.0 | MIT OR Apache-2.0 | https://github.com/cykooz/fast_image_resize | `licenses/rust/fast_image_resize-6.2.0/` |
| fdeflate | 0.3.7 | MIT OR Apache-2.0 | https://github.com/image-rs/fdeflate | `licenses/rust/fdeflate-0.3.7/` |
| find-msvc-tools | 0.1.18 | MIT OR Apache-2.0 | https://github.com/rust-lang/cc-rs | `licenses/rust/find-msvc-tools-0.1.18/` |
| flate2 | 1.1.11 | MIT OR Apache-2.0 | https://github.com/rust-lang/flate2-rs | `licenses/rust/flate2-1.1.11/` |
| gif | 0.14.2 | MIT OR Apache-2.0 | https://github.com/image-rs/image-gif | `licenses/rust/gif-0.14.2/` |
| image | 0.25.10 | MIT OR Apache-2.0 | https://github.com/image-rs/image | `licenses/rust/image-0.25.10/` |
| image-webp | 0.2.5 | MIT OR Apache-2.0 | https://github.com/image-rs/image-webp | `licenses/rust/image-webp-0.2.5/` |
| imagesize | 0.15.0 | MIT | https://github.com/Roughsketch/imagesize | `licenses/rust/imagesize-0.15.0/` |
| itoa | 1.0.19 | MIT OR Apache-2.0 | https://github.com/dtolnay/itoa | `licenses/rust/itoa-1.0.19/` |
| jpeg-encoder | 0.7.1 | (MIT OR Apache-2.0) AND IJG | https://github.com/vstroebel/jpeg-encoder | `licenses/rust/jpeg-encoder-0.7.1/` |
| libc | 0.2.191 | MIT OR Apache-2.0 | https://github.com/rust-lang/libc | `licenses/rust/libc-0.2.191/` |
| libwebp-sys2 | 0.1.11 | BSD-3-Clause | https://github.com/qnighy/libwebp-sys2-rs | `licenses/rust/libwebp-sys2-0.1.11/` |
| libwebp-sys2 | 0.2.0 | BSD-3-Clause | https://github.com/qnighy/libwebp-sys2-rs | `licenses/rust/libwebp-sys2-0.2.0/` |
| litrs | 1.1.0 | MIT OR Apache-2.0 | https://github.com/LukasKalbertodt/litrs | `licenses/rust/litrs-1.1.0/` |
| log | 0.4.35 | MIT OR Apache-2.0 | https://github.com/rust-lang/log | `licenses/rust/log-0.4.35/` |
| memchr | 2.8.4 | Unlicense OR MIT | https://github.com/BurntSushi/memchr | `licenses/rust/memchr-2.8.4/` |
| miniz_oxide | 0.8.9 | MIT OR Zlib OR Apache-2.0 | https://github.com/Frommi/miniz_oxide/tree/master/miniz_oxide | `licenses/rust/miniz_oxide-0.8.9/` |
| miniz_oxide | 0.9.1 | MIT OR Zlib OR Apache-2.0 | https://github.com/Frommi/miniz_oxide/tree/master/miniz_oxide | `licenses/rust/miniz_oxide-0.9.1/` |
| moxcms | 0.8.2 | BSD-3-Clause OR Apache-2.0 | https://github.com/awxkee/moxcms.git | `licenses/rust/moxcms-0.8.2/` |
| num-traits | 0.2.19 | MIT OR Apache-2.0 | https://github.com/rust-num/num-traits | `licenses/rust/num-traits-0.2.19/` |
| pkg-config | 0.3.34 | MIT OR Apache-2.0 | https://github.com/rust-lang/pkg-config-rs | `licenses/rust/pkg-config-0.3.34/` |
| png | 0.18.1 | MIT OR Apache-2.0 | https://github.com/image-rs/image-png | `licenses/rust/png-0.18.1/` |
| proc-macro2 | 1.0.107 | MIT OR Apache-2.0 | https://github.com/dtolnay/proc-macro2 | `licenses/rust/proc-macro2-1.0.107/` |
| pxfm | 0.2.2 | BSD-3-Clause OR Apache-2.0 | https://github.com/awxkee/pxfm | `licenses/rust/pxfm-0.2.2/` |
| quick-error | 2.0.1 | MIT/Apache-2.0 | http://github.com/tailhook/quick-error | `licenses/rust/quick-error-2.0.1/` |
| quote | 1.0.47 | MIT OR Apache-2.0 | https://github.com/dtolnay/quote | `licenses/rust/quote-1.0.47/` |
| serde | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde-1.0.230/` |
| serde_core | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde_core-1.0.230/` |
| serde_derive | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde_derive-1.0.230/` |
| serde_json | 1.0.157 | MIT OR Apache-2.0 | https://github.com/serde-rs/json | `licenses/rust/serde_json-1.0.157/` |
| shlex | 2.0.1 | MIT OR Apache-2.0 | https://github.com/comex/rust-shlex | `licenses/rust/shlex-2.0.1/` |
| simd-adler32 | 0.3.10 | MIT | https://github.com/mcountryman/simd-adler32 | `licenses/rust/simd-adler32-0.3.10/` |
| syn | 3.0.10 | MIT OR Apache-2.0 | https://github.com/dtolnay/syn | `licenses/rust/syn-3.0.10/` |
| thiserror | 2.0.21 | MIT OR Apache-2.0 | https://github.com/dtolnay/thiserror | `licenses/rust/thiserror-2.0.21/` |
| thiserror-impl | 2.0.21 | MIT OR Apache-2.0 | https://github.com/dtolnay/thiserror | `licenses/rust/thiserror-impl-2.0.21/` |
| unicode-ident | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | https://github.com/dtolnay/unicode-ident | `licenses/rust/unicode-ident-1.0.27/` |
| vcpkg | 0.2.15 | MIT/Apache-2.0 | https://github.com/mcgoo/vcpkg-rs | `licenses/rust/vcpkg-0.2.15/` |
| webp-animation | 0.10.0 | MIT OR Apache-2.0 | https://github.com/blaind/webp-animation | `licenses/rust/webp-animation-0.10.0/` |
| weezl | 0.1.12 | MIT OR Apache-2.0 | https://github.com/image-rs/weezl | `licenses/rust/weezl-0.1.12/` |
| windows | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-0.101.0/` |
| windows-collections | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-collections-0.101.0/` |
| windows-core | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-core-0.101.0/` |
| windows-future | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-future-0.101.0/` |
| windows-link | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-link-0.101.0/` |
| windows-numerics | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-numerics-0.101.0/` |
| windows-reference | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-reference-0.101.0/` |
| windows-result | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-result-0.101.0/` |
| windows-strings | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-strings-0.101.0/` |
| windows-threading | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-threading-0.101.0/` |
| windows-time | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-time-0.101.0/` |
| zlib-rs | 0.6.10 | Zlib | https://github.com/trifectatechfoundation/zlib-rs | `licenses/rust/zlib-rs-0.6.10/` |
| zmij | 1.0.23 | MIT | https://github.com/dtolnay/zmij | `licenses/rust/zmij-1.0.23/` |
| zune-core | 0.5.5 | MIT OR Apache-2.0 OR Zlib | https://github.com/etemesi254/zune-image | `licenses/rust/zune-core-0.5.5/` |
| equivalent | 1.0.3 | Apache-2.0 OR MIT | https://github.com/indexmap-rs/equivalent | `licenses/rust/equivalent-1.0.3/` |
| hashbrown | 0.17.2 | MIT OR Apache-2.0 | https://github.com/rust-lang/hashbrown | `licenses/rust/hashbrown-0.17.2/` |
| indexmap | 2.15.0 | Apache-2.0 OR MIT | https://github.com/indexmap-rs/indexmap | `licenses/rust/indexmap-2.15.0/` |
| serde_spanned | 1.1.3 | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | `licenses/rust/serde_spanned-1.1.3/` |
| toml | 1.2.3+spec-1.1.0 | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | `licenses/rust/toml-1.2.3+spec-1.1.0/` |
| toml_datetime | 1.1.3+spec-1.1.0 | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | `licenses/rust/toml_datetime-1.1.3+spec-1.1.0/` |
| toml_parser | 1.1.7+spec-1.1.0 | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | `licenses/rust/toml_parser-1.1.7+spec-1.1.0/` |
| toml_writer | 1.2.0+spec-1.1.0 | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | `licenses/rust/toml_writer-1.2.0+spec-1.1.0/` |
| version_check | 0.9.5 | MIT/Apache-2.0 | https://github.com/SergioBenitez/version_check | `licenses/rust/version_check-0.9.5/` |
| winnow | 1.0.5 | MIT | https://github.com/winnow-rs/winnow | `licenses/rust/winnow-1.0.5/` |
| winresource | 0.1.34 | MIT | https://github.com/BenjaminRi/winresource | `licenses/rust/winresource-0.1.34/` |
| zune-jpeg | 0.5.17 | MIT OR Apache-2.0 OR Zlib | https://github.com/etemesi254/zune-image/tree/dev/crates/zune-jpeg | `licenses/rust/zune-jpeg-0.5.17/` |

- `serde_derive` 与它的构建期依赖（`proc-macro2`、`quote`、`syn`、`unicode-ident`）只在
  编译期运行，不进入 `cubby-kernel` 二进制，但按逐 crate 记录一并列出。
- `serde_json` 的依赖 `itoa`、`memchr`、`zmij` 与 `serde` 拆出的 `serde_core` 随二进制
  静态链接，按同一许可要求声明。
- `windows` 0.101 与它的 10 个传递依赖（`windows-collections`、`windows-core`、`windows-future`、
  `windows-link`、`windows-numerics`、`windows-reference`、`windows-result`、`windows-strings`、
  `windows-threading`、`windows-time`）只在 Windows 目标启用，提供 Media Foundation / Shell /
  GDI / COM 的 Win32 绑定；它们静态链接进 Windows 版 `cubby-kernel`，非 Windows 构建不编译。
- `webp-animation` 0.10.0 经 `libwebp-sys2` 0.2.0 与 0.1.11 静态编入 libwebp C 源码；
  `libwebp-sys2-*/c_src/COPYING` 是 libwebp 的 BSD-3-Clause 原文，`c_src/PATENTS` 是其
  附加专利授权，均随对应 crate 的许可目录收录。
- `image` 0.25.10（仅启用 jpeg/png/gif/bmp/webp/ico 特性）及其传递依赖（`zune-jpeg`、
  `zune-core`、`image-webp`、`png`、`gif`、`moxcms`、`pxfm`、`bytemuck`、`color_quant`、
  `byteorder-lite` 等）、`fast_image_resize` 6.2.0、`imagesize` 0.15.0 是 `cubby-image`
  的直接或传递依赖；仅当图像库被编译进产物时其二进制才包含这些 crate。
- `jpeg-encoder` 0.7.1 是 `cubby-image` 的直接依赖，仅用于 JPEG 缩略图编码（4:2:0 色度
  采样、优化 Huffman，启用 `simd` 做运行期 AVX2 检测）；许可为
  `(MIT OR Apache-2.0) AND IJG`。MIT 与 Apache 文本之外，`licenses/rust/jpeg-encoder-0.7.1/`
  收录 IJG 附加条款原文，按其要求在此声明使用了 IJG 代码。IJG 条款不在常规宽松许可列表内，
  经用户明确确认后仅对该缩略图编码路径引入；`native/core/src/jpeg.rs` 的抽帧 JPEG 编码仍是
  仓库内自写实现，`native/image/src/strips.rs` 的条带重排使用 `image` crate 的 `JpegEncoder`
  （4:4:4 baseline、标准 Huffman），两者都不使用该 crate。
- 许可文本是上游发布包内 `LICENSE*` / `COPYING` / `UNLICENSE` 的原文，未改写。
- 新增或升级 crate 时同步本表、`licenses/rust/` 下的文本目录与
  [native/README.md](native/README.md) 的 crate 选型段；只接受 MIT / Apache-2.0 / BSD /
  Unlicense 等宽松许可（`jpeg-encoder` 的 IJG 条款按上条例外登记），不引入自带视频解码器的
  crate。

---

## Rust crate（网络原生后端 `native/net/Cargo.lock`）

以下 crate 由 `native/net/Cargo.lock` 锁定版本，供 `cubby-mesh-agent`、`cubby-netd`、
`cubby-net-crypto` 与 `cubby-net-core` 使用：它们静态链接进 `cubby-mesh-agent(.exe)` 与
`cubby-netd(.exe)`，Windows 安装服务时随二进制一同部署，Linux 构建也链接对应平台可用的
子集；其中 `windows-*` / `windows_*` 只在 Windows 目标编译，`nix`、`netlink-*`、
`route_manager`、`redox_syscall` 等只在对应 Unix/Redox 目标编译，`wasi`、`wasm-bindgen*`、
`js-sys` 等只在 wasm 目标编译。源码层没有复制它们的代码，但二进制包含其编译结果，按许可
要求在本文声明。许可全文按 `<crate>-<version>` 放在 `licenses/rust/`；本表与上方
`native/Cargo.lock` 表共同构成 Rust crate 清单的单一来源，[licenses/rust/README.md](licenses/rust/README.md)
只说明文本布局与维护方式。下表中与上方表重叠的 16 个版本共用同一许可目录。

| crate | 版本 | 许可 | 出处 | 许可文本 |
| --- | --- | --- | --- | --- |
| aead | 0.5.2 | MIT OR Apache-2.0 | https://github.com/RustCrypto/traits | `licenses/rust/aead-0.5.2/` |
| ahash | 0.8.17 | MIT OR Apache-2.0 | https://github.com/tkaitchuck/ahash | `licenses/rust/ahash-0.8.17/` |
| argon2 | 0.5.3 | MIT OR Apache-2.0 | https://github.com/RustCrypto/password-hashes/tree/master/argon2 | `licenses/rust/argon2-0.5.3/` |
| async-channel | 2.5.0 | Apache-2.0 OR MIT | https://github.com/smol-rs/async-channel | `licenses/rust/async-channel-2.5.0/` |
| async-task | 4.8.0 | Apache-2.0 OR MIT | https://github.com/smol-rs/async-task | `licenses/rust/async-task-4.8.0/` |
| async-trait | 0.1.95 | MIT OR Apache-2.0 | https://github.com/dtolnay/async-trait | `licenses/rust/async-trait-0.1.95/` |
| atomic-waker | 1.1.2 | Apache-2.0 OR MIT | https://github.com/smol-rs/atomic-waker | `licenses/rust/atomic-waker-1.1.2/` |
| autocfg | 1.5.2 | Apache-2.0 OR MIT | https://github.com/cuviper/autocfg | `licenses/rust/autocfg-1.5.2/` |
| aws-lc-rs | 1.20.0 | ISC AND (Apache-2.0 OR ISC) | https://github.com/aws/aws-lc-rs | `licenses/rust/aws-lc-rs-1.20.0/` |
| aws-lc-sys | 0.48.0 | ISC AND (Apache-2.0 OR ISC) AND Apache-2.0 AND MIT AND BSD-3-Clause AND (Apache-2.0 OR ISC OR MIT) AND (Apache-2.0 OR ISC OR MIT-0) | https://github.com/aws/aws-lc-rs | `licenses/rust/aws-lc-sys-0.48.0/` |
| base64 | 0.22.1 | MIT OR Apache-2.0 | https://github.com/marshallpierce/rust-base64 | `licenses/rust/base64-0.22.1/` |
| base64 | 0.23.1 | MIT OR Apache-2.0 | https://github.com/marshallpierce/rust-base64 | `licenses/rust/base64-0.23.1/` |
| base64ct | 1.8.3 | Apache-2.0 OR MIT | https://github.com/RustCrypto/formats | `licenses/rust/base64ct-1.8.3/` |
| bitflags | 2.13.3 | MIT OR Apache-2.0 | https://github.com/bitflags/bitflags | `licenses/rust/bitflags-2.13.3/` |
| blake2 | 0.10.6 | MIT OR Apache-2.0 | https://github.com/RustCrypto/hashes | `licenses/rust/blake2-0.10.6/` |
| block-buffer | 0.10.4 | MIT OR Apache-2.0 | https://github.com/RustCrypto/utils | `licenses/rust/block-buffer-0.10.4/` |
| blocking | 1.7.0 | Apache-2.0 OR MIT | https://github.com/smol-rs/blocking | `licenses/rust/blocking-1.7.0/` |
| boringtun | 0.7.1 | BSD-3-Clause | https://github.com/cloudflare/boringtun | `licenses/rust/boringtun-0.7.1/` |
| bumpalo | 3.20.4 | MIT OR Apache-2.0 | https://github.com/fitzgen/bumpalo | `licenses/rust/bumpalo-3.20.4/` |
| bytes | 1.12.2 | MIT | https://github.com/tokio-rs/bytes | `licenses/rust/bytes-1.12.2/` |
| cc | 1.16.0 | MIT OR Apache-2.0 | https://github.com/rust-lang/cc-rs | `licenses/rust/cc-1.16.0/` |
| cfg-if | 1.0.5 | MIT OR Apache-2.0 | https://github.com/rust-lang/cfg-if | `licenses/rust/cfg-if-1.0.5/` |
| cfg_aliases | 0.2.2 | MIT | https://github.com/katharostech/cfg_aliases | `licenses/rust/cfg_aliases-0.2.2/` |
| chacha20 | 0.9.1 | Apache-2.0 OR MIT | https://github.com/RustCrypto/stream-ciphers | `licenses/rust/chacha20-0.9.1/` |
| chacha20poly1305 | 0.10.1 | Apache-2.0 OR MIT | https://github.com/RustCrypto/AEADs/tree/master/chacha20poly1305 | `licenses/rust/chacha20poly1305-0.10.1/` |
| cipher | 0.4.4 | MIT OR Apache-2.0 | https://github.com/RustCrypto/traits | `licenses/rust/cipher-0.4.4/` |
| cmake | 0.1.58 | MIT OR Apache-2.0 | https://github.com/rust-lang/cmake-rs | `licenses/rust/cmake-0.1.58/` |
| concurrent-queue | 2.5.0 | Apache-2.0 OR MIT | https://github.com/smol-rs/concurrent-queue | `licenses/rust/concurrent-queue-2.5.0/` |
| core-foundation | 0.10.1 | MIT OR Apache-2.0 | https://github.com/servo/core-foundation-rs | `licenses/rust/core-foundation-0.10.1/` |
| core-foundation-sys | 0.8.7 | MIT OR Apache-2.0 | https://github.com/servo/core-foundation-rs | `licenses/rust/core-foundation-sys-0.8.7/` |
| cpufeatures | 0.2.17 | MIT OR Apache-2.0 | https://github.com/RustCrypto/utils | `licenses/rust/cpufeatures-0.2.17/` |
| crossbeam-utils | 0.8.23 | MIT OR Apache-2.0 | https://github.com/crossbeam-rs/crossbeam | `licenses/rust/crossbeam-utils-0.8.23/` |
| crypto-common | 0.1.7 | MIT OR Apache-2.0 | https://github.com/RustCrypto/traits | `licenses/rust/crypto-common-0.1.7/` |
| curve25519-dalek | 4.1.4 | BSD-3-Clause | https://github.com/dalek-cryptography/curve25519-dalek/tree/main/curve25519-dalek | `licenses/rust/curve25519-dalek-4.1.4/` |
| curve25519-dalek-derive | 0.1.1 | MIT/Apache-2.0 | https://github.com/dalek-cryptography/curve25519-dalek | `licenses/rust/curve25519-dalek-derive-0.1.1/` |
| digest | 0.10.7 | MIT OR Apache-2.0 | https://github.com/RustCrypto/traits | `licenses/rust/digest-0.10.7/` |
| dunce | 1.0.5 | CC0-1.0 OR MIT-0 OR Apache-2.0 | https://gitlab.com/kornelski/dunce | `licenses/rust/dunce-1.0.5/` |
| encoding_rs | 0.8.35 | (Apache-2.0 OR MIT) AND BSD-3-Clause | https://github.com/hsivonen/encoding_rs | `licenses/rust/encoding_rs-0.8.35/` |
| errno | 0.3.15 | MIT OR Apache-2.0 | https://github.com/lambda-fairy/rust-errno | `licenses/rust/errno-0.3.15/` |
| event-listener | 5.4.2 | Apache-2.0 OR MIT | https://github.com/smol-rs/event-listener | `licenses/rust/event-listener-5.4.2/` |
| event-listener-strategy | 0.5.4 | Apache-2.0 OR MIT | https://github.com/smol-rs/event-listener-strategy | `licenses/rust/event-listener-strategy-0.5.4/` |
| fastrand | 2.5.0 | Apache-2.0 OR MIT | https://github.com/smol-rs/fastrand | `licenses/rust/fastrand-2.5.0/` |
| fiat-crypto | 0.2.9 | MIT OR Apache-2.0 OR BSD-1-Clause | https://github.com/mit-plv/fiat-crypto | `licenses/rust/fiat-crypto-0.2.9/` |
| find-msvc-tools | 0.1.18 | MIT OR Apache-2.0 | https://github.com/rust-lang/cc-rs | `licenses/rust/find-msvc-tools-0.1.18/` |
| fips204 | 0.4.6 | MIT OR Apache-2.0 | https://github.com/integritychain/fips204 | `licenses/rust/fips204-0.4.6/` |
| flume | 0.12.0 | Apache-2.0/MIT | https://github.com/zesterer/flume | `licenses/rust/flume-0.12.0/` |
| futures-core | 0.3.34 | MIT OR Apache-2.0 | https://github.com/rust-lang/futures-rs | `licenses/rust/futures-core-0.3.34/` |
| futures-io | 0.3.34 | MIT OR Apache-2.0 | https://github.com/rust-lang/futures-rs | `licenses/rust/futures-io-0.3.34/` |
| futures-lite | 2.7.0 | Apache-2.0 OR MIT | https://github.com/smol-rs/futures-lite | `licenses/rust/futures-lite-2.7.0/` |
| futures-sink | 0.3.34 | MIT OR Apache-2.0 | https://github.com/rust-lang/futures-rs | `licenses/rust/futures-sink-0.3.34/` |
| generic-array | 0.14.7 | MIT | https://github.com/fizyk20/generic-array.git | `licenses/rust/generic-array-0.14.7/` |
| getifaddrs | 0.6.2 | MIT OR Apache-2.0 | https://github.com/mmastrac/getifaddrs | `licenses/rust/getifaddrs-0.6.2/` |
| getrandom | 0.2.17 | MIT OR Apache-2.0 | https://github.com/rust-random/getrandom | `licenses/rust/getrandom-0.2.17/` |
| getrandom | 0.4.4 | MIT OR Apache-2.0 | https://github.com/rust-random/getrandom | `licenses/rust/getrandom-0.4.4/` |
| hex | 0.4.3 | MIT OR Apache-2.0 | https://github.com/KokaKiwi/rust-hex | `licenses/rust/hex-0.4.3/` |
| hmac | 0.12.1 | MIT OR Apache-2.0 | https://github.com/RustCrypto/MACs | `licenses/rust/hmac-0.12.1/` |
| inout | 0.1.4 | MIT OR Apache-2.0 | https://github.com/RustCrypto/utils | `licenses/rust/inout-0.1.4/` |
| ip_network | 0.4.1 | BSD-2-Clause | https://github.com/JakubOnderka/ip_network | `licenses/rust/ip_network-0.4.1/` |
| ip_network_table | 0.2.0 | BSD-2-Clause | https://github.com/JakubOnderka/ip_network_table | `licenses/rust/ip_network_table-0.2.0/` |
| ip_network_table-deps-treebitmap | 0.5.0 | MIT | https://github.com/JakubOnderka/treebitmap | `licenses/rust/ip_network_table-deps-treebitmap-0.5.0/` |
| ipnet | 2.12.3 | MIT OR Apache-2.0 | https://github.com/krisprice/ipnet | `licenses/rust/ipnet-2.12.3/` |
| itoa | 1.0.19 | MIT OR Apache-2.0 | https://github.com/dtolnay/itoa | `licenses/rust/itoa-1.0.19/` |
| jobserver | 0.1.36 | MIT OR Apache-2.0 | https://github.com/rust-lang/jobserver-rs | `licenses/rust/jobserver-0.1.36/` |
| js-sys | 0.3.108 | MIT OR Apache-2.0 | https://github.com/wasm-bindgen/wasm-bindgen/tree/master/crates/js-sys | `licenses/rust/js-sys-0.3.108/` |
| keccak | 0.1.6 | Apache-2.0 OR MIT | https://github.com/RustCrypto/sponges/tree/master/keccak | `licenses/rust/keccak-0.1.6/` |
| libc | 0.2.192 | MIT OR Apache-2.0 | https://github.com/rust-lang/libc | `licenses/rust/libc-0.2.192/` |
| libloading | 0.9.1 | ISC | https://github.com/nagisa/rust_libloading/ | `licenses/rust/libloading-0.9.1/` |
| lock_api | 0.4.14 | MIT OR Apache-2.0 | https://github.com/Amanieu/parking_lot | `licenses/rust/lock_api-0.4.14/` |
| log | 0.4.35 | MIT OR Apache-2.0 | https://github.com/rust-lang/log | `licenses/rust/log-0.4.35/` |
| memchr | 2.8.4 | Unlicense OR MIT | https://github.com/BurntSushi/memchr | `licenses/rust/memchr-2.8.4/` |
| memoffset | 0.9.1 | MIT | https://github.com/Gilnaa/memoffset | `licenses/rust/memoffset-0.9.1/` |
| mio | 1.2.6 | MIT | https://github.com/tokio-rs/mio | `licenses/rust/mio-1.2.6/` |
| netconfig-rs | 0.1.7 | MIT | https://github.com/tun-rs/netconfig-rs | `licenses/rust/netconfig-rs-0.1.7/` |
| netlink-packet-core | 0.9.0 | MIT | https://github.com/rust-netlink/netlink-packet-core | `licenses/rust/netlink-packet-core-0.9.0/` |
| netlink-packet-core | 1.0.0 | MIT | https://github.com/rust-netlink/netlink-packet-core | `licenses/rust/netlink-packet-core-1.0.0/` |
| netlink-packet-route | 0.33.0 | MIT | https://github.com/rust-netlink/netlink-packet-route | `licenses/rust/netlink-packet-route-0.33.0/` |
| netlink-packet-route | 1.0.0-rc3 | MIT | https://github.com/rust-netlink/netlink-packet-route | `licenses/rust/netlink-packet-route-1.0.0-rc3/` |
| netlink-sys | 0.9.0 | MIT | https://github.com/rust-netlink/netlink-sys | `licenses/rust/netlink-sys-0.9.0/` |
| nix | 0.30.1 | MIT | https://github.com/nix-rust/nix | `licenses/rust/nix-0.30.1/` |
| nix | 0.31.4 | MIT | https://github.com/nix-rust/nix | `licenses/rust/nix-0.31.4/` |
| nix | 0.32.0 | MIT | https://github.com/nix-rust/nix | `licenses/rust/nix-0.32.0/` |
| once_cell | 1.21.4 | MIT OR Apache-2.0 | https://github.com/matklad/once_cell | `licenses/rust/once_cell-1.21.4/` |
| opaque-debug | 0.3.1 | MIT OR Apache-2.0 | https://github.com/RustCrypto/utils | `licenses/rust/opaque-debug-0.3.1/` |
| parking | 2.2.1 | Apache-2.0 OR MIT | https://github.com/smol-rs/parking | `licenses/rust/parking-2.2.1/` |
| parking_lot | 0.12.5 | MIT OR Apache-2.0 | https://github.com/Amanieu/parking_lot | `licenses/rust/parking_lot-0.12.5/` |
| parking_lot_core | 0.9.12 | MIT OR Apache-2.0 | https://github.com/Amanieu/parking_lot | `licenses/rust/parking_lot_core-0.9.12/` |
| password-hash | 0.5.0 | MIT OR Apache-2.0 | https://github.com/RustCrypto/traits/tree/master/password-hash | `licenses/rust/password-hash-0.5.0/` |
| pin-project-lite | 0.2.19 | Apache-2.0 OR MIT | https://github.com/taiki-e/pin-project-lite | `licenses/rust/pin-project-lite-0.2.19/` |
| piper | 0.2.5 | MIT OR Apache-2.0 | https://github.com/smol-rs/piper | `licenses/rust/piper-0.2.5/` |
| pkg-config | 0.3.34 | MIT OR Apache-2.0 | https://github.com/rust-lang/pkg-config-rs | `licenses/rust/pkg-config-0.3.34/` |
| poly1305 | 0.8.0 | Apache-2.0 OR MIT | https://github.com/RustCrypto/universal-hashes | `licenses/rust/poly1305-0.8.0/` |
| portable-atomic | 1.15.0 | Apache-2.0 OR MIT | https://github.com/taiki-e/portable-atomic | `licenses/rust/portable-atomic-1.15.0/` |
| proc-macro2 | 1.0.113 | MIT OR Apache-2.0 | https://github.com/dtolnay/proc-macro2 | `licenses/rust/proc-macro2-1.0.113/` |
| quote | 1.0.47 | MIT OR Apache-2.0 | https://github.com/dtolnay/quote | `licenses/rust/quote-1.0.47/` |
| r-efi | 7.2.0 | MIT OR Apache-2.0 OR LGPL-2.1-or-later | https://github.com/r-efi/r-efi | `licenses/rust/r-efi-7.2.0/` |
| rand_core | 0.6.4 | MIT OR Apache-2.0 | https://github.com/rust-random/rand | `licenses/rust/rand_core-0.6.4/` |
| redox_syscall | 0.5.18 | MIT | https://gitlab.redox-os.org/redox-os/syscall | `licenses/rust/redox_syscall-0.5.18/` |
| ring | 0.17.14 | Apache-2.0 AND ISC | https://github.com/briansmith/ring | `licenses/rust/ring-0.17.14/` |
| route_manager | 0.2.19 | Apache-2.0 | https://github.com/tun-rs/route_manager | `licenses/rust/route_manager-0.2.19/` |
| rustc_version | 0.4.1 | MIT OR Apache-2.0 | https://github.com/djc/rustc-version-rs | `licenses/rust/rustc_version-0.4.1/` |
| rustls | 0.23.49 | Apache-2.0 OR ISC OR MIT | https://github.com/rustls/rustls | `licenses/rust/rustls-0.23.49/` |
| rustls-pki-types | 1.16.0 | MIT OR Apache-2.0 | https://github.com/rustls/pki-types | `licenses/rust/rustls-pki-types-1.16.0/` |
| rustls-webpki | 0.103.17 | ISC | https://github.com/rustls/webpki | `licenses/rust/rustls-webpki-0.103.17/` |
| rustversion | 1.0.23 | MIT OR Apache-2.0 | https://github.com/dtolnay/rustversion | `licenses/rust/rustversion-1.0.23/` |
| scopeguard | 1.2.0 | MIT OR Apache-2.0 | https://github.com/bluss/scopeguard | `licenses/rust/scopeguard-1.2.0/` |
| semver | 1.0.28 | MIT OR Apache-2.0 | https://github.com/dtolnay/semver | `licenses/rust/semver-1.0.28/` |
| serde | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde-1.0.230/` |
| serde_core | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde_core-1.0.230/` |
| serde_derive | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde_derive-1.0.230/` |
| serde_json | 1.0.158 | MIT OR Apache-2.0 | https://github.com/serde-rs/json | `licenses/rust/serde_json-1.0.158/` |
| sha2 | 0.10.9 | MIT OR Apache-2.0 | https://github.com/RustCrypto/hashes | `licenses/rust/sha2-0.10.9/` |
| sha3 | 0.10.9 | MIT OR Apache-2.0 | https://github.com/RustCrypto/hashes | `licenses/rust/sha3-0.10.9/` |
| shlex | 2.0.1 | MIT OR Apache-2.0 | https://github.com/comex/rust-shlex | `licenses/rust/shlex-2.0.1/` |
| signal-hook-registry | 1.4.9 | MIT OR Apache-2.0 | https://github.com/vorner/signal-hook | `licenses/rust/signal-hook-registry-1.4.9/` |
| smallvec | 1.16.7 | MIT OR Apache-2.0 | https://github.com/smallvec/smallvec | `licenses/rust/smallvec-1.16.7/` |
| socket2 | 0.6.7 | MIT OR Apache-2.0 | https://github.com/rust-lang/socket2 | `licenses/rust/socket2-0.6.7/` |
| spin | 0.9.9 | MIT | https://github.com/mvdnes/spin-rs.git | `licenses/rust/spin-0.9.9/` |
| subtle | 2.6.1 | BSD-3-Clause | https://github.com/dalek-cryptography/subtle | `licenses/rust/subtle-2.6.1/` |
| syn | 2.0.119 | MIT OR Apache-2.0 | https://github.com/dtolnay/syn | `licenses/rust/syn-2.0.119/` |
| syn | 3.0.12 | MIT OR Apache-2.0 | https://github.com/dtolnay/syn | `licenses/rust/syn-3.0.12/` |
| system-configuration-sys | 0.6.0 | MIT OR Apache-2.0 | https://github.com/mullvad/system-configuration-rs | `licenses/rust/system-configuration-sys-0.6.0/` |
| thiserror | 2.0.27 | MIT OR Apache-2.0 | https://github.com/dtolnay/thiserror | `licenses/rust/thiserror-2.0.27/` |
| thiserror-impl | 2.0.27 | MIT OR Apache-2.0 | https://github.com/dtolnay/thiserror | `licenses/rust/thiserror-impl-2.0.27/` |
| tokio | 1.55.1 | MIT | https://github.com/tokio-rs/tokio | `licenses/rust/tokio-1.55.1/` |
| tokio-macros | 2.7.2 | MIT | https://github.com/tokio-rs/tokio | `licenses/rust/tokio-macros-2.7.2/` |
| tokio-rustls | 0.26.6 | MIT OR Apache-2.0 | https://github.com/rustls/tokio-rustls | `licenses/rust/tokio-rustls-0.26.6/` |
| tracing | 0.1.45 | MIT | https://github.com/tokio-rs/tracing | `licenses/rust/tracing-0.1.45/` |
| tracing-attributes | 0.1.32 | MIT | https://github.com/tokio-rs/tracing | `licenses/rust/tracing-attributes-0.1.32/` |
| tracing-core | 0.1.37 | MIT | https://github.com/tokio-rs/tracing | `licenses/rust/tracing-core-0.1.37/` |
| tun-rs | 2.8.21 | Apache-2.0 | https://github.com/tun-rs/tun-rs | `licenses/rust/tun-rs-2.8.21/` |
| typenum | 1.20.1 | MIT OR Apache-2.0 | https://github.com/paholg/typenum | `licenses/rust/typenum-1.20.1/` |
| unicode-ident | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | https://github.com/dtolnay/unicode-ident | `licenses/rust/unicode-ident-1.0.27/` |
| universal-hash | 0.5.1 | MIT OR Apache-2.0 | https://github.com/RustCrypto/traits | `licenses/rust/universal-hash-0.5.1/` |
| untrusted | 0.9.0 | ISC | https://github.com/briansmith/untrusted | `licenses/rust/untrusted-0.9.0/` |
| version_check | 0.9.5 | MIT/Apache-2.0 | https://github.com/SergioBenitez/version_check | `licenses/rust/version_check-0.9.5/` |
| wasi | 0.11.1+wasi-snapshot-preview1 | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | https://github.com/bytecodealliance/wasi | `licenses/rust/wasi-0.11.1+wasi-snapshot-preview1/` |
| wasm-bindgen | 0.2.131 | MIT OR Apache-2.0 | https://github.com/wasm-bindgen/wasm-bindgen | `licenses/rust/wasm-bindgen-0.2.131/` |
| wasm-bindgen-macro | 0.2.131 | MIT OR Apache-2.0 | https://github.com/wasm-bindgen/wasm-bindgen/tree/master/crates/macro | `licenses/rust/wasm-bindgen-macro-0.2.131/` |
| wasm-bindgen-macro-support | 0.2.131 | MIT OR Apache-2.0 | https://github.com/wasm-bindgen/wasm-bindgen/tree/main/crates/macro-support | `licenses/rust/wasm-bindgen-macro-support-0.2.131/` |
| wasm-bindgen-shared | 0.2.131 | MIT OR Apache-2.0 | https://github.com/wasm-bindgen/wasm-bindgen/tree/master/crates/shared | `licenses/rust/wasm-bindgen-shared-0.2.131/` |
| widestring | 1.2.1 | MIT OR Apache-2.0 | https://github.com/VoidStarKat/widestring-rs | `licenses/rust/widestring-1.2.1/` |
| windows | 0.61.3 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-0.61.3/` |
| windows-collections | 0.2.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-collections-0.2.0/` |
| windows-core | 0.61.2 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-core-0.61.2/` |
| windows-future | 0.2.1 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-future-0.2.1/` |
| windows-implement | 0.60.2 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-implement-0.60.2/` |
| windows-interface | 0.59.3 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-interface-0.59.3/` |
| windows-link | 0.1.3 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-link-0.1.3/` |
| windows-link | 0.2.1 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-link-0.2.1/` |
| windows-link | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-link-0.101.0/` |
| windows-numerics | 0.2.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-numerics-0.2.0/` |
| windows-result | 0.3.4 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-result-0.3.4/` |
| windows-strings | 0.4.2 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-strings-0.4.2/` |
| windows-sys | 0.52.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-sys-0.52.0/` |
| windows-sys | 0.61.2 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-sys-0.61.2/` |
| windows-sys | 0.101.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-sys-0.101.0/` |
| windows-targets | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-targets-0.52.6/` |
| windows-threading | 0.1.0 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows-threading-0.1.0/` |
| windows_aarch64_gnullvm | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows_aarch64_gnullvm-0.52.6/` |
| windows_aarch64_msvc | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows_aarch64_msvc-0.52.6/` |
| windows_i686_gnu | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows_i686_gnu-0.52.6/` |
| windows_i686_gnullvm | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows_i686_gnullvm-0.52.6/` |
| windows_i686_msvc | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows_i686_msvc-0.52.6/` |
| windows_x86_64_gnu | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows_x86_64_gnu-0.52.6/` |
| windows_x86_64_gnullvm | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows_x86_64_gnullvm-0.52.6/` |
| windows_x86_64_msvc | 0.52.6 | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | `licenses/rust/windows_x86_64_msvc-0.52.6/` |
| winreg | 0.56.0 | MIT | https://github.com/gentoo90/winreg-rs | `licenses/rust/winreg-0.56.0/` |
| x25519-dalek | 2.0.1 | BSD-3-Clause | https://github.com/dalek-cryptography/curve25519-dalek/tree/main/x25519-dalek | `licenses/rust/x25519-dalek-2.0.1/` |
| zerocopy | 0.8.66 | BSD-2-Clause OR Apache-2.0 OR MIT | https://github.com/google/zerocopy | `licenses/rust/zerocopy-0.8.66/` |
| zerocopy-derive | 0.8.66 | BSD-2-Clause OR Apache-2.0 OR MIT | https://github.com/google/zerocopy | `licenses/rust/zerocopy-derive-0.8.66/` |
| zeroize | 1.9.2 | Apache-2.0 OR MIT | https://github.com/RustCrypto/utils | `licenses/rust/zeroize-1.9.2/` |
| zeroize_derive | 1.5.0 | Apache-2.0 OR MIT | https://github.com/RustCrypto/utils | `licenses/rust/zeroize_derive-1.5.0/` |
| zmij | 1.0.23 | MIT | https://github.com/dtolnay/zmij | `licenses/rust/zmij-1.0.23/` |

- `aws-lc-rs` 1.20.0 与 `aws-lc-sys` 0.48.0 的许可表达式含 ISC 与 `Apache-2.0 OR ISC`；
  `aws-lc-sys` 还包含源自 BoringSSL / OpenSSL 的代码，但其许可清单明确这些代码按
  Apache-2.0、ISC、MIT、BSD-3-Clause 等宽松许可授权（`aws-lc/LICENSE` 收录了完整的
  兼容声明与各来源版权，`aws-lc/third_party/fiat/LICENSE` 为 fiat 的 MIT 原文），不存在
  GPL / LGPL / MPL 或旧版 OpenSSL 广告条款义务。两者随 rustls 的 `aws_lc_rs` 特性静态编入
  `cubby-net-crypto`；`aws-lc-sys` 固定启用 `prebuilt-nasm` 使用预编译 NASM 目标文件，
  其构建依赖（`cc`、`cmake`、`dunce`、`pkg-config`）只在编译期使用，不进入最终二进制。
- `ring` 0.17.14 为 `Apache-2.0 AND ISC`：`LICENSE` 说明其新代码采用 ISC（`LICENSE-other-bits`）、
  源自 BoringSSL 的代码按 Apache-2.0 或 ISC（`LICENSE-BoringSSL` 为 Apache-2.0 原文），
  另有内嵌 `once_cell` 的 Apache-2.0/MIT 与 fiat 的 MIT 原文，均随目录收录。
- `rustls` 0.23.49（`Apache-2.0 OR ISC OR MIT`）、`rustls-webpki` 0.103.17（ISC）、
  `untrusted` 0.9.0（ISC）、`libloading` 0.9.1（ISC）与 `boringtun` 0.7.1（BSD-3-Clause）
  均为宽松许可。`boringtun` 的 crates.io 0.7.1 包内未附独立 LICENSE 文件，
  `licenses/rust/boringtun-0.7.1/LICENSE.md` 取自同版本上游标签 `boringtun-0.7.1`
  （https://github.com/cloudflare/boringtun 的 `LICENSE.md`），内容未改写。
- `r-efi` 7.2.0 的许可表达式为 `MIT OR Apache-2.0 OR LGPL-2.1-or-later`（三选一）；
  上游发布包未附独立 `LICENSE*` 文件，许可声明与版权集中在 `AUTHORS` 中，故
  `licenses/rust/r-efi-7.2.0/` 原样收录 `AUTHORS` 并以同内容 `LICENSE` 副本保留；
  分发按其中的 MIT 或 Apache-2.0 宽松选项履行，不触发 LGPL-2.1-or-later 义务。该 crate
  仅由 `getrandom` 在 UEFI/EFI 目标上使用。
- `wasi` 0.11.1+wasi-snapshot-preview1 为 `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT`，
  收录 `LICENSE-APACHE`、`LICENSE-Apache-2.0_WITH_LLVM-exception` 与 `LICENSE-MIT`；
  `encoding_rs` 0.8.35 为 `(Apache-2.0 OR MIT) AND BSD-3-Clause`，另收录 `COPYRIGHT`
  与 WHATWG 许可原文 `LICENSE-WHATWG`；`zerocopy` / `zerocopy-derive` 为
  `BSD-2-Clause OR Apache-2.0 OR MIT`，收录三份原文；`fiat-crypto` 为
  `MIT OR Apache-2.0 OR BSD-1-Clause`，另收录 `COPYRIGHT` 与 `LICENSE-BSD-1`；
  `dunce` 1.0.5 为 `CC0-1.0 OR MIT-0 OR Apache-2.0`；`flume` 0.12.0 与
  `version_check` 0.9.5、`curve25519-dalek-derive` 0.1.1 的 `Apache-2.0/MIT` 或
  `MIT/Apache-2.0` 是 Cargo 旧式斜杠写法，含义等同宽松的双许可选择。
- `parking` 2.2.1、`futures-lite` 2.7.0 与 `atomic-waker` 1.1.2 的
  `LICENSE-THIRD-PARTY`、`tracing-core` 0.1.37 的 `src/spin/LICENSE`、`cfg_aliases` 0.2.2 的
  `NOTICES.md` 均按上游原相对路径收录；`tun-rs` 2.8.21 的
  `vendor/wintun-0.14.1/LICENSE.txt` 是 crate 内嵌 Wintun 预编译二进制的许可原文，
  与 `licenses/wintun/LICENSE.txt` 同源。
- `serde_json` 1.0.158 等仅用于 `cubby-net-*` 的版本与上方 `cubby-kernel` 使用的
  `serde_json` 1.0.157 等版本并存；`syn`、`proc-macro2`、`quote`、`unicode-ident`、
  `serde_derive`、`thiserror-impl`、`tokio-macros`、`tracing-attributes`、
  `zeroize_derive`、`zerocopy-derive` 等过程宏只在编译期运行，不进入二进制，但按逐 crate
  记录一并列出。
- 因 Windows 构建不会下载仅 Unix / macOS / wasm / Redox 目标的依赖，上述少数 crate 的
  许可原文取自 crates.io 对应版本发布包（docs.rs 源码快照）或同版本上游标签，内容未改写；
  `r-efi` 见前述 `AUTHORS` 说明。
- `tun-rs` 2.8.21 本身为 Apache-2.0；网络后端只使用其 TUN 抽象与 Wintun 绑定，
  不启用 `wintun-embed` 内嵌 DLL 特性（DLL 单独部署于 `native/bin/windows-x86_64/`）。

---

## Wintun 预编译二进制（`native/bin/windows-x86_64/wintun.dll`）

- 出处：Wintun（WireGuard LLC）官方网站 https://www.wintun.net/ ，预编译签名二进制发行包
  `wintun-0.14.1.zip`（https://www.wintun.net/builds/wintun-0.14.1.zip）；与 `tun-rs` 2.8.21
  在 `vendor/wintun-0.14.1/` 内附带的官方 amd64/arm64/x86 二进制及许可文本同版本。
- 许可：Wintun **源码**以 GPL-2.0 发布；随仓库分发的 `wintun.dll` 是预编译二进制，
  不按 GPL-2.0 分发，而适用 WireGuard LLC 的 **Prebuilt Binaries License**（Wintun License），
  原文见 `licenses/wintun/LICENSE.txt`（取自同版本官方发行包内 `LICENSE.txt` 与 tun-rs
  `vendor/wintun-0.14.1/LICENSE.txt`，内容未改写）。该许可不是 GPL / LGPL / MPL，也不是
  常规宽松许可证，而是专有二进制许可。
- 使用方式：`cubby-netd` 在 Windows 上通过 `tun-rs` 的 Wintun 后端及其 `wintun.h` 定义的
  Permitted API 加载与使用该 DLL；`wintun.dll` 只在 Windows 上随 `cubby-netd` 服务安装
  复制到 `C:\Program Files\Cubby\net\`（`cubby-netd --install-service --wintun <path>`），
  Linux 构建与安装不包含该 DLL。仓库不修改、反编译或抽取该二进制。
- 义务（按 Prebuilt Binaries License 第 3 条）：不得逆向工程、反编译、反汇编、抽取或修改
  软件；不得修改或基于软件创建衍生作品（仅可通过 `wintun.h` 的 Permitted API 使用）；不得
  移除软件中的专有声明、标签或版权；非经 WireGuard LLC 事先书面同意不得转售、再分发、
  出租、出借、转让或再许可软件，例外是软件随只通过 Permitted API 使用它的其他软件一同
  分发；不得用 WireGuard LLC、WireGuard、Wintun 或其贡献者名义为衍生产品背书。
- 相关声明：`tun-rs` 2.8.21 的 `vendor/wintun-0.14.1/LICENSE.txt` 同时收录在
  `licenses/rust/tun-rs-2.8.21/`，两者内容一致；Windows 安装器/服务部署时保持
  `wintun.dll` 原样，不改写其签名或内容。
