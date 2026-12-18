# 第三方作品声明

本仓库以 Apache-2.0 发布（见根目录 `LICENSE`），版权声明见根目录 `NOTICE`。下面列出**被包含进本仓库源码**的第三方
作品及其许可。随应用分发或打包使用的 Python 依赖与 Rust crate 的许可原文统一放在
`licenses/`（`licenses/python/` 与 `licenses/rust/`，总览见 [licenses/README.md](licenses/README.md)），
本文件不重复它们的许可正文：Python 依赖清单见 [licenses/python/README.md](licenses/python/README.md)，
Rust crate 清单见下方。打包时，根 `LICENSE`、`NOTICE` 与本文件会收到产物的 `licenses/` 目录，`licenses/**` 原样保留。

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

## Rust crate（随 `cubby-kernel` 静态链接分发）

以下 crate 由 `native/Cargo.lock` 锁定版本，静态链接进原生内核二进制 `cubby-kernel`
并随安装树分发（`native/bin/<platform-key>/cubby-kernel(.exe)`，打包时收进产物）。
源码层没有复制它们的代码，但二进制包含其编译结果，按许可要求在本文声明。许可全文
按 `<crate>-<version>` 放在 `licenses/rust/`；本表是 Rust crate 清单的单一来源，
[licenses/rust/README.md](licenses/rust/README.md) 只说明文本布局与维护方式。

| crate | 版本 | 许可 | 出处 | 许可文本 |
| --- | --- | --- | --- | --- |
| base64 | 0.23.1 | MIT OR Apache-2.0 | https://github.com/marshallpierce/rust-base64 | `licenses/rust/base64-0.23.1/` |
| itoa | 1.0.19 | MIT OR Apache-2.0 | https://github.com/dtolnay/itoa | `licenses/rust/itoa-1.0.19/` |
| memchr | 2.8.4 | Unlicense OR MIT | https://github.com/BurntSushi/memchr | `licenses/rust/memchr-2.8.4/` |
| proc-macro2 | 1.0.107 | MIT OR Apache-2.0 | https://github.com/dtolnay/proc-macro2 | `licenses/rust/proc-macro2-1.0.107/` |
| quote | 1.0.47 | MIT OR Apache-2.0 | https://github.com/dtolnay/quote | `licenses/rust/quote-1.0.47/` |
| serde | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde-1.0.230/` |
| serde_core | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde_core-1.0.230/` |
| serde_derive | 1.0.230 | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | `licenses/rust/serde_derive-1.0.230/` |
| serde_json | 1.0.157 | MIT OR Apache-2.0 | https://github.com/serde-rs/json | `licenses/rust/serde_json-1.0.157/` |
| syn | 3.0.10 | MIT OR Apache-2.0 | https://github.com/dtolnay/syn | `licenses/rust/syn-3.0.10/` |
| unicode-ident | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | https://github.com/dtolnay/unicode-ident | `licenses/rust/unicode-ident-1.0.27/` |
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
| zmij | 1.0.23 | MIT | https://github.com/dtolnay/zmij | `licenses/rust/zmij-1.0.23/` |

- `serde_derive` 与它的构建期依赖（`proc-macro2`、`quote`、`syn`、`unicode-ident`）只在
  编译期运行，不进入 `cubby-kernel` 二进制，但按逐 crate 记录一并列出。
- `serde_json` 的依赖 `itoa`、`memchr`、`zmij` 与 `serde` 拆出的 `serde_core` 随二进制
  静态链接，按同一许可要求声明。
- `windows` 0.101 与它的 10 个传递依赖（`windows-collections`、`windows-core`、`windows-future`、
  `windows-link`、`windows-numerics`、`windows-reference`、`windows-result`、`windows-strings`、
  `windows-threading`、`windows-time`）只在 Windows 目标启用，提供 Media Foundation / Shell /
  GDI / COM 的 Win32 绑定；它们静态链接进 Windows 版 `cubby-kernel`，非 Windows 构建不编译。
- 许可文本是上游发布包内 `LICENSE*` / `COPYING` / `UNLICENSE` 的原文，未改写。
- 新增或升级 crate 时同步本表、`licenses/rust/` 下的文本目录与
  [native/README.md](native/README.md) 的 crate 选型段；只接受 MIT / Apache-2.0 / BSD /
  Unlicense 等宽松许可，不引入自带视频解码器的 crate。
