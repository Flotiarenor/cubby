# licenses/rust

`cubby-kernel`、`cubby-image` 与网络原生后端（`native/net` 的 `cubby-mesh-agent`、
`cubby-netd`、`cubby-net-crypto`、`cubby-net-core`）使用的第三方 crate 许可全文。
**许可清单的单一来源是仓库根 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)**
（含 crate 名、锁定版本、许可表达式与出处）；这里保留许可原文作为审计真相，发布包分发的是
`tools/build_licenses.py` 去重聚合后的 `licenses/THIRD_PARTY_LICENSES.txt`，不维护第二份清单。

目录按 `<crate>-<version>` 命名，文件是上游发布的许可原文，未经改写：

| crate | 版本 | 许可 | 许可文本 |
| --- | --- | --- | --- |
| adler2 | 2.0.1 | 0BSD OR MIT OR Apache-2.0 | `adler2-2.0.1/LICENSE-0BSD`、`adler2-2.0.1/LICENSE-APACHE`、`adler2-2.0.1/LICENSE-MIT` |
| autocfg | 1.5.2 | Apache-2.0 OR MIT | `autocfg-1.5.2/LICENSE-APACHE`、`autocfg-1.5.2/LICENSE-MIT` |
| base64 | 0.23.1 | MIT OR Apache-2.0 | `base64-0.23.1/LICENSE-APACHE`、`base64-0.23.1/LICENSE-MIT` |
| bitflags | 2.13.2 | MIT OR Apache-2.0 | `bitflags-2.13.2/LICENSE-APACHE`、`bitflags-2.13.2/LICENSE-MIT` |
| bytemuck | 1.25.2 | Zlib OR Apache-2.0 OR MIT | `bytemuck-1.25.2/LICENSE-APACHE`、`bytemuck-1.25.2/LICENSE-MIT`、`bytemuck-1.25.2/LICENSE-ZLIB` |
| byteorder-lite | 0.1.0 | Unlicense OR MIT | `byteorder-lite-0.1.0/LICENSE-MIT`、`byteorder-lite-0.1.0/UNLICENSE` |
| cc | 1.15.0 | MIT OR Apache-2.0 | `cc-1.15.0/LICENSE-APACHE`、`cc-1.15.0/LICENSE-MIT` |
| cfg-if | 1.0.5 | MIT OR Apache-2.0 | `cfg-if-1.0.5/LICENSE-APACHE`、`cfg-if-1.0.5/LICENSE-MIT` |
| color_quant | 1.1.0 | MIT | `color_quant-1.1.0/LICENSE` |
| crc32fast | 1.5.6 | MIT OR Apache-2.0 | `crc32fast-1.5.6/LICENSE-APACHE`、`crc32fast-1.5.6/LICENSE-MIT` |
| document-features | 0.2.12 | MIT OR Apache-2.0 | `document-features-0.2.12/LICENSE-APACHE`、`document-features-0.2.12/LICENSE-MIT` |
| fast_image_resize | 6.2.0 | MIT OR Apache-2.0 | `fast_image_resize-6.2.0/LICENSE-APACHE`、`fast_image_resize-6.2.0/LICENSE-MIT` |
| fdeflate | 0.3.7 | MIT OR Apache-2.0 | `fdeflate-0.3.7/LICENSE-APACHE`、`fdeflate-0.3.7/LICENSE-MIT` |
| find-msvc-tools | 0.1.18 | MIT OR Apache-2.0 | `find-msvc-tools-0.1.18/LICENSE-APACHE`、`find-msvc-tools-0.1.18/LICENSE-MIT` |
| flate2 | 1.1.11 | MIT OR Apache-2.0 | `flate2-1.1.11/LICENSE-APACHE`、`flate2-1.1.11/LICENSE-MIT` |
| gif | 0.14.2 | MIT OR Apache-2.0 | `gif-0.14.2/LICENSE-APACHE`、`gif-0.14.2/LICENSE-MIT` |
| image | 0.25.10 | MIT OR Apache-2.0 | `image-0.25.10/LICENSE-APACHE`、`image-0.25.10/LICENSE-MIT` |
| image-webp | 0.2.5 | MIT OR Apache-2.0 | `image-webp-0.2.5/LICENSE-APACHE`、`image-webp-0.2.5/LICENSE-MIT` |
| imagesize | 0.15.0 | MIT | `imagesize-0.15.0/LICENSE` |
| itoa | 1.0.19 | MIT OR Apache-2.0 | `itoa-1.0.19/LICENSE-APACHE`、`itoa-1.0.19/LICENSE-MIT` |
| jpeg-encoder | 0.7.1 | (MIT OR Apache-2.0) AND IJG | `jpeg-encoder-0.7.1/LICENSE-APACHE`、`jpeg-encoder-0.7.1/LICENSE-IJG`、`jpeg-encoder-0.7.1/LICENSE-MIT` |
| libc | 0.2.191 | MIT OR Apache-2.0 | `libc-0.2.191/LICENSE-APACHE`、`libc-0.2.191/LICENSE-MIT` |
| libwebp-sys2 | 0.1.11 | BSD-3-Clause | `libwebp-sys2-0.1.11/c_src/COPYING`、`libwebp-sys2-0.1.11/c_src/PATENTS`、`libwebp-sys2-0.1.11/LICENSE` |
| libwebp-sys2 | 0.2.0 | BSD-3-Clause | `libwebp-sys2-0.2.0/c_src/COPYING`、`libwebp-sys2-0.2.0/c_src/PATENTS`、`libwebp-sys2-0.2.0/LICENSE` |
| litrs | 1.1.0 | MIT OR Apache-2.0 | `litrs-1.1.0/LICENSE-APACHE`、`litrs-1.1.0/LICENSE-MIT` |
| log | 0.4.35 | MIT OR Apache-2.0 | `log-0.4.35/LICENSE-APACHE`、`log-0.4.35/LICENSE-MIT` |
| memchr | 2.8.4 | Unlicense OR MIT | `memchr-2.8.4/COPYING`、`memchr-2.8.4/LICENSE-MIT`、`memchr-2.8.4/UNLICENSE` |
| miniz_oxide | 0.8.9 | MIT OR Zlib OR Apache-2.0 | `miniz_oxide-0.8.9/LICENSE`、`miniz_oxide-0.8.9/LICENSE-APACHE.md`、`miniz_oxide-0.8.9/LICENSE-MIT.md`、`miniz_oxide-0.8.9/LICENSE-ZLIB.md` |
| miniz_oxide | 0.9.1 | MIT OR Zlib OR Apache-2.0 | `miniz_oxide-0.9.1/LICENSE`、`miniz_oxide-0.9.1/LICENSE-APACHE.md`、`miniz_oxide-0.9.1/LICENSE-MIT.md`、`miniz_oxide-0.9.1/LICENSE-ZLIB.md` |
| moxcms | 0.8.2 | BSD-3-Clause OR Apache-2.0 | `moxcms-0.8.2/LICENSE-APACHE.md`、`moxcms-0.8.2/LICENSE.md` |
| num-traits | 0.2.19 | MIT OR Apache-2.0 | `num-traits-0.2.19/LICENSE-APACHE`、`num-traits-0.2.19/LICENSE-MIT` |
| pkg-config | 0.3.34 | MIT OR Apache-2.0 | `pkg-config-0.3.34/LICENSE-APACHE`、`pkg-config-0.3.34/LICENSE-MIT` |
| png | 0.18.1 | MIT OR Apache-2.0 | `png-0.18.1/LICENSE-APACHE`、`png-0.18.1/LICENSE-MIT` |
| proc-macro2 | 1.0.107 | MIT OR Apache-2.0 | `proc-macro2-1.0.107/LICENSE-APACHE`、`proc-macro2-1.0.107/LICENSE-MIT` |
| pxfm | 0.2.2 | BSD-3-Clause OR Apache-2.0 | `pxfm-0.2.2/LICENSE-APACHE.md`、`pxfm-0.2.2/LICENSE.md` |
| quick-error | 2.0.1 | MIT/Apache-2.0 | `quick-error-2.0.1/LICENSE-APACHE`、`quick-error-2.0.1/LICENSE-MIT` |
| quote | 1.0.47 | MIT OR Apache-2.0 | `quote-1.0.47/LICENSE-APACHE`、`quote-1.0.47/LICENSE-MIT` |
| serde | 1.0.230 | MIT OR Apache-2.0 | `serde-1.0.230/LICENSE-APACHE`、`serde-1.0.230/LICENSE-MIT` |
| serde_core | 1.0.230 | MIT OR Apache-2.0 | `serde_core-1.0.230/LICENSE-APACHE`、`serde_core-1.0.230/LICENSE-MIT` |
| serde_derive | 1.0.230 | MIT OR Apache-2.0 | `serde_derive-1.0.230/LICENSE-APACHE`、`serde_derive-1.0.230/LICENSE-MIT` |
| serde_json | 1.0.157 | MIT OR Apache-2.0 | `serde_json-1.0.157/LICENSE-APACHE`、`serde_json-1.0.157/LICENSE-MIT` |
| shlex | 2.0.1 | MIT OR Apache-2.0 | `shlex-2.0.1/LICENSE-APACHE`、`shlex-2.0.1/LICENSE-MIT` |
| simd-adler32 | 0.3.10 | MIT | `simd-adler32-0.3.10/LICENSE.md` |
| syn | 3.0.10 | MIT OR Apache-2.0 | `syn-3.0.10/LICENSE-APACHE`、`syn-3.0.10/LICENSE-MIT` |
| thiserror | 2.0.21 | MIT OR Apache-2.0 | `thiserror-2.0.21/LICENSE-APACHE`、`thiserror-2.0.21/LICENSE-MIT` |
| thiserror-impl | 2.0.21 | MIT OR Apache-2.0 | `thiserror-impl-2.0.21/LICENSE-APACHE`、`thiserror-impl-2.0.21/LICENSE-MIT` |
| unicode-ident | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | `unicode-ident-1.0.27/LICENSE-APACHE`、`unicode-ident-1.0.27/LICENSE-MIT`、`unicode-ident-1.0.27/LICENSE-UNICODE` |
| vcpkg | 0.2.15 | MIT/Apache-2.0 | `vcpkg-0.2.15/LICENSE-APACHE`、`vcpkg-0.2.15/LICENSE-MIT` |
| webp-animation | 0.10.0 | MIT OR Apache-2.0 | `webp-animation-0.10.0/LICENSE-APACHE`、`webp-animation-0.10.0/LICENSE-MIT` |
| weezl | 0.1.12 | MIT OR Apache-2.0 | `weezl-0.1.12/LICENSE-APACHE`、`weezl-0.1.12/LICENSE-MIT` |
| windows | 0.101.0 | MIT OR Apache-2.0 | `windows-0.101.0/LICENSE-APACHE`、`windows-0.101.0/LICENSE-MIT` |
| windows-collections | 0.101.0 | MIT OR Apache-2.0 | `windows-collections-0.101.0/LICENSE-APACHE`、`windows-collections-0.101.0/LICENSE-MIT` |
| windows-core | 0.101.0 | MIT OR Apache-2.0 | `windows-core-0.101.0/LICENSE-APACHE`、`windows-core-0.101.0/LICENSE-MIT` |
| windows-future | 0.101.0 | MIT OR Apache-2.0 | `windows-future-0.101.0/LICENSE-APACHE`、`windows-future-0.101.0/LICENSE-MIT` |
| windows-link | 0.101.0 | MIT OR Apache-2.0 | `windows-link-0.101.0/LICENSE-APACHE`、`windows-link-0.101.0/LICENSE-MIT` |
| windows-numerics | 0.101.0 | MIT OR Apache-2.0 | `windows-numerics-0.101.0/LICENSE-APACHE`、`windows-numerics-0.101.0/LICENSE-MIT` |
| windows-reference | 0.101.0 | MIT OR Apache-2.0 | `windows-reference-0.101.0/LICENSE-APACHE`、`windows-reference-0.101.0/LICENSE-MIT` |
| windows-result | 0.101.0 | MIT OR Apache-2.0 | `windows-result-0.101.0/LICENSE-APACHE`、`windows-result-0.101.0/LICENSE-MIT` |
| windows-strings | 0.101.0 | MIT OR Apache-2.0 | `windows-strings-0.101.0/LICENSE-APACHE`、`windows-strings-0.101.0/LICENSE-MIT` |
| windows-threading | 0.101.0 | MIT OR Apache-2.0 | `windows-threading-0.101.0/LICENSE-APACHE`、`windows-threading-0.101.0/LICENSE-MIT` |
| windows-time | 0.101.0 | MIT OR Apache-2.0 | `windows-time-0.101.0/LICENSE-APACHE`、`windows-time-0.101.0/LICENSE-MIT` |
| zlib-rs | 0.6.10 | Zlib | `zlib-rs-0.6.10/LICENSE` |
| zmij | 1.0.23 | MIT | `zmij-1.0.23/LICENSE-MIT` |
| zune-core | 0.5.5 | MIT OR Apache-2.0 OR Zlib | `zune-core-0.5.5/LICENSE-APACHE`、`zune-core-0.5.5/LICENSE-MIT`、`zune-core-0.5.5/LICENSE-ZLIB` |
| equivalent | 1.0.3 | Apache-2.0 OR MIT | `equivalent-1.0.3/LICENSE-APACHE`、`equivalent-1.0.3/LICENSE-MIT` |
| hashbrown | 0.17.2 | MIT OR Apache-2.0 | `hashbrown-0.17.2/LICENSE-APACHE`、`hashbrown-0.17.2/LICENSE-MIT` |
| indexmap | 2.15.0 | Apache-2.0 OR MIT | `indexmap-2.15.0/LICENSE-APACHE`、`indexmap-2.15.0/LICENSE-MIT` |
| serde_spanned | 1.1.3 | MIT OR Apache-2.0 | `serde_spanned-1.1.3/LICENSE-APACHE`、`serde_spanned-1.1.3/LICENSE-MIT` |
| toml | 1.2.3+spec-1.1.0 | MIT OR Apache-2.0 | `toml-1.2.3+spec-1.1.0/LICENSE-APACHE`、`toml-1.2.3+spec-1.1.0/LICENSE-MIT` |
| toml_datetime | 1.1.3+spec-1.1.0 | MIT OR Apache-2.0 | `toml_datetime-1.1.3+spec-1.1.0/LICENSE-APACHE`、`toml_datetime-1.1.3+spec-1.1.0/LICENSE-MIT` |
| toml_parser | 1.1.7+spec-1.1.0 | MIT OR Apache-2.0 | `toml_parser-1.1.7+spec-1.1.0/LICENSE-APACHE`、`toml_parser-1.1.7+spec-1.1.0/LICENSE-MIT` |
| toml_writer | 1.2.0+spec-1.1.0 | MIT OR Apache-2.0 | `toml_writer-1.2.0+spec-1.1.0/LICENSE-APACHE`、`toml_writer-1.2.0+spec-1.1.0/LICENSE-MIT` |
| version_check | 0.9.5 | MIT/Apache-2.0 | `version_check-0.9.5/LICENSE-APACHE`、`version_check-0.9.5/LICENSE-MIT` |
| winnow | 1.0.5 | MIT | `winnow-1.0.5/LICENSE-MIT` |
| winresource | 0.1.34 | MIT | `winresource-0.1.34/LICENSE` |
| zune-jpeg | 0.5.17 | MIT OR Apache-2.0 OR Zlib | `zune-jpeg-0.5.17/LICENSE-APACHE`、`zune-jpeg-0.5.17/LICENSE-MIT`、`zune-jpeg-0.5.17/LICENSE-ZLIB` |

## 网络原生后端（`native/net`）新增目录

M1 为网络原生后端（`native/net/Cargo.lock` 的 `cubby-mesh-agent`、`cubby-netd`、
`cubby-net-crypto`、`cubby-net-core`）补齐第三方 crate 许可文本：该 workspace 共锁定 173 个
第三方 crate，其中 17 个版本与上表重叠（`autocfg` 1.5.2、`base64` 0.23.1、`cfg-if` 1.0.5、
`find-msvc-tools` 0.1.18、`itoa` 1.0.19、`log` 0.4.35、`memchr` 2.8.4、`pkg-config` 0.3.34、
`quote` 1.0.47、`serde`/`serde_core`/`serde_derive` 1.0.230、`shlex` 2.0.1、`unicode-ident` 1.0.27、
`version_check` 0.9.5、`windows-link` 0.101.0、`zmij` 1.0.23），共用上表目录；下表列出其余 156 个新增目录：

| crate | 版本 | 许可 | 许可文本 |
| --- | --- | --- | --- |
| aead | 0.5.2 | MIT OR Apache-2.0 | `aead-0.5.2/LICENSE-APACHE`、`aead-0.5.2/LICENSE-MIT` |
| ahash | 0.8.17 | MIT OR Apache-2.0 | `ahash-0.8.17/LICENSE-APACHE`、`ahash-0.8.17/LICENSE-MIT` |
| argon2 | 0.5.3 | MIT OR Apache-2.0 | `argon2-0.5.3/LICENSE-APACHE`、`argon2-0.5.3/LICENSE-MIT` |
| async-channel | 2.5.0 | Apache-2.0 OR MIT | `async-channel-2.5.0/LICENSE-APACHE`、`async-channel-2.5.0/LICENSE-MIT` |
| async-task | 4.8.0 | Apache-2.0 OR MIT | `async-task-4.8.0/LICENSE-APACHE`、`async-task-4.8.0/LICENSE-MIT` |
| async-trait | 0.1.95 | MIT OR Apache-2.0 | `async-trait-0.1.95/LICENSE-APACHE`、`async-trait-0.1.95/LICENSE-MIT` |
| atomic-waker | 1.1.2 | Apache-2.0 OR MIT | `atomic-waker-1.1.2/LICENSE-APACHE`、`atomic-waker-1.1.2/LICENSE-MIT`、`atomic-waker-1.1.2/LICENSE-THIRD-PARTY` |
| aws-lc-rs | 1.20.0 | ISC AND (Apache-2.0 OR ISC) | `aws-lc-rs-1.20.0/LICENSE` |
| aws-lc-sys | 0.48.0 | ISC AND (Apache-2.0 OR ISC) AND Apache-2.0 AND MIT AND BSD-3-Clause AND (Apache-2.0 OR ISC OR MIT) AND (Apache-2.0 OR ISC OR MIT-0) | `aws-lc-sys-0.48.0/LICENSE`、`aws-lc-sys-0.48.0/aws-lc/LICENSE`、`aws-lc-sys-0.48.0/aws-lc/third_party/fiat/LICENSE` |
| base64 | 0.22.1 | MIT OR Apache-2.0 | `base64-0.22.1/LICENSE-APACHE`、`base64-0.22.1/LICENSE-MIT` |
| base64ct | 1.8.3 | Apache-2.0 OR MIT | `base64ct-1.8.3/LICENSE-APACHE`、`base64ct-1.8.3/LICENSE-MIT` |
| bitflags | 2.13.3 | MIT OR Apache-2.0 | `bitflags-2.13.3/LICENSE-APACHE`、`bitflags-2.13.3/LICENSE-MIT` |
| blake2 | 0.10.6 | MIT OR Apache-2.0 | `blake2-0.10.6/LICENSE-APACHE`、`blake2-0.10.6/LICENSE-MIT` |
| block-buffer | 0.10.4 | MIT OR Apache-2.0 | `block-buffer-0.10.4/LICENSE-APACHE`、`block-buffer-0.10.4/LICENSE-MIT` |
| blocking | 1.7.0 | Apache-2.0 OR MIT | `blocking-1.7.0/LICENSE-APACHE`、`blocking-1.7.0/LICENSE-MIT` |
| boringtun | 0.7.1 | BSD-3-Clause | `boringtun-0.7.1/LICENSE.md` |
| bumpalo | 3.20.4 | MIT OR Apache-2.0 | `bumpalo-3.20.4/LICENSE-APACHE`、`bumpalo-3.20.4/LICENSE-MIT` |
| bytes | 1.12.2 | MIT | `bytes-1.12.2/LICENSE` |
| cc | 1.16.0 | MIT OR Apache-2.0 | `cc-1.16.0/LICENSE-APACHE`、`cc-1.16.0/LICENSE-MIT` |
| cfg_aliases | 0.2.2 | MIT | `cfg_aliases-0.2.2/LICENSE`、`cfg_aliases-0.2.2/NOTICES.md` |
| chacha20 | 0.9.1 | Apache-2.0 OR MIT | `chacha20-0.9.1/LICENSE-APACHE`、`chacha20-0.9.1/LICENSE-MIT` |
| chacha20poly1305 | 0.10.1 | Apache-2.0 OR MIT | `chacha20poly1305-0.10.1/LICENSE-APACHE`、`chacha20poly1305-0.10.1/LICENSE-MIT` |
| cipher | 0.4.4 | MIT OR Apache-2.0 | `cipher-0.4.4/LICENSE-APACHE`、`cipher-0.4.4/LICENSE-MIT` |
| cmake | 0.1.58 | MIT OR Apache-2.0 | `cmake-0.1.58/LICENSE-APACHE`、`cmake-0.1.58/LICENSE-MIT` |
| concurrent-queue | 2.5.0 | Apache-2.0 OR MIT | `concurrent-queue-2.5.0/LICENSE-APACHE`、`concurrent-queue-2.5.0/LICENSE-MIT` |
| core-foundation | 0.10.1 | MIT OR Apache-2.0 | `core-foundation-0.10.1/LICENSE-APACHE`、`core-foundation-0.10.1/LICENSE-MIT` |
| core-foundation-sys | 0.8.7 | MIT OR Apache-2.0 | `core-foundation-sys-0.8.7/LICENSE-APACHE`、`core-foundation-sys-0.8.7/LICENSE-MIT` |
| cpufeatures | 0.2.17 | MIT OR Apache-2.0 | `cpufeatures-0.2.17/LICENSE-APACHE`、`cpufeatures-0.2.17/LICENSE-MIT` |
| crossbeam-utils | 0.8.23 | MIT OR Apache-2.0 | `crossbeam-utils-0.8.23/LICENSE-APACHE`、`crossbeam-utils-0.8.23/LICENSE-MIT` |
| crypto-common | 0.1.7 | MIT OR Apache-2.0 | `crypto-common-0.1.7/LICENSE-APACHE`、`crypto-common-0.1.7/LICENSE-MIT` |
| curve25519-dalek | 4.1.4 | BSD-3-Clause | `curve25519-dalek-4.1.4/LICENSE` |
| curve25519-dalek-derive | 0.1.1 | MIT/Apache-2.0 | `curve25519-dalek-derive-0.1.1/LICENSE-APACHE`、`curve25519-dalek-derive-0.1.1/LICENSE-MIT` |
| digest | 0.10.7 | MIT OR Apache-2.0 | `digest-0.10.7/LICENSE-APACHE`、`digest-0.10.7/LICENSE-MIT` |
| dunce | 1.0.5 | CC0-1.0 OR MIT-0 OR Apache-2.0 | `dunce-1.0.5/LICENSE` |
| encoding_rs | 0.8.35 | (Apache-2.0 OR MIT) AND BSD-3-Clause | `encoding_rs-0.8.35/COPYRIGHT`、`encoding_rs-0.8.35/LICENSE-APACHE`、`encoding_rs-0.8.35/LICENSE-MIT`、`encoding_rs-0.8.35/LICENSE-WHATWG` |
| errno | 0.3.15 | MIT OR Apache-2.0 | `errno-0.3.15/LICENSE-APACHE`、`errno-0.3.15/LICENSE-MIT` |
| event-listener | 5.4.2 | Apache-2.0 OR MIT | `event-listener-5.4.2/LICENSE-APACHE`、`event-listener-5.4.2/LICENSE-MIT` |
| event-listener-strategy | 0.5.4 | Apache-2.0 OR MIT | `event-listener-strategy-0.5.4/LICENSE-APACHE`、`event-listener-strategy-0.5.4/LICENSE-MIT` |
| fastrand | 2.5.0 | Apache-2.0 OR MIT | `fastrand-2.5.0/LICENSE-APACHE`、`fastrand-2.5.0/LICENSE-MIT` |
| fiat-crypto | 0.2.9 | MIT OR Apache-2.0 OR BSD-1-Clause | `fiat-crypto-0.2.9/COPYRIGHT`、`fiat-crypto-0.2.9/LICENSE-APACHE`、`fiat-crypto-0.2.9/LICENSE-BSD-1`、`fiat-crypto-0.2.9/LICENSE-MIT` |
| fips204 | 0.4.6 | MIT OR Apache-2.0 | `fips204-0.4.6/LICENSE-APACHE`、`fips204-0.4.6/LICENSE-MIT` |
| flume | 0.12.0 | Apache-2.0/MIT | `flume-0.12.0/LICENSE-APACHE`、`flume-0.12.0/LICENSE-MIT` |
| futures-core | 0.3.34 | MIT OR Apache-2.0 | `futures-core-0.3.34/LICENSE-APACHE`、`futures-core-0.3.34/LICENSE-MIT` |
| futures-io | 0.3.34 | MIT OR Apache-2.0 | `futures-io-0.3.34/LICENSE-APACHE`、`futures-io-0.3.34/LICENSE-MIT` |
| futures-lite | 2.7.0 | Apache-2.0 OR MIT | `futures-lite-2.7.0/LICENSE-APACHE`、`futures-lite-2.7.0/LICENSE-MIT`、`futures-lite-2.7.0/LICENSE-THIRD-PARTY` |
| futures-sink | 0.3.34 | MIT OR Apache-2.0 | `futures-sink-0.3.34/LICENSE-APACHE`、`futures-sink-0.3.34/LICENSE-MIT` |
| generic-array | 0.14.7 | MIT | `generic-array-0.14.7/LICENSE` |
| getifaddrs | 0.6.2 | MIT OR Apache-2.0 | `getifaddrs-0.6.2/LICENSE-APACHE`、`getifaddrs-0.6.2/LICENSE-MIT` |
| getrandom | 0.2.17 | MIT OR Apache-2.0 | `getrandom-0.2.17/LICENSE-APACHE`、`getrandom-0.2.17/LICENSE-MIT` |
| getrandom | 0.4.4 | MIT OR Apache-2.0 | `getrandom-0.4.4/LICENSE-APACHE`、`getrandom-0.4.4/LICENSE-MIT` |
| hex | 0.4.3 | MIT OR Apache-2.0 | `hex-0.4.3/LICENSE-APACHE`、`hex-0.4.3/LICENSE-MIT` |
| hmac | 0.12.1 | MIT OR Apache-2.0 | `hmac-0.12.1/LICENSE-APACHE`、`hmac-0.12.1/LICENSE-MIT` |
| inout | 0.1.4 | MIT OR Apache-2.0 | `inout-0.1.4/LICENSE-APACHE`、`inout-0.1.4/LICENSE-MIT` |
| ip_network | 0.4.1 | BSD-2-Clause | `ip_network-0.4.1/LICENSE` |
| ip_network_table | 0.2.0 | BSD-2-Clause | `ip_network_table-0.2.0/LICENSE` |
| ip_network_table-deps-treebitmap | 0.5.0 | MIT | `ip_network_table-deps-treebitmap-0.5.0/LICENSE-MIT` |
| ipnet | 2.12.3 | MIT OR Apache-2.0 | `ipnet-2.12.3/LICENSE-APACHE`、`ipnet-2.12.3/LICENSE-MIT` |
| jobserver | 0.1.36 | MIT OR Apache-2.0 | `jobserver-0.1.36/LICENSE-APACHE`、`jobserver-0.1.36/LICENSE-MIT` |
| js-sys | 0.3.108 | MIT OR Apache-2.0 | `js-sys-0.3.108/LICENSE-APACHE`、`js-sys-0.3.108/LICENSE-MIT` |
| keccak | 0.1.6 | Apache-2.0 OR MIT | `keccak-0.1.6/LICENSE-APACHE`、`keccak-0.1.6/LICENSE-MIT` |
| libc | 0.2.192 | MIT OR Apache-2.0 | `libc-0.2.192/LICENSE-APACHE`、`libc-0.2.192/LICENSE-MIT` |
| libloading | 0.9.1 | ISC | `libloading-0.9.1/LICENSE` |
| lock_api | 0.4.14 | MIT OR Apache-2.0 | `lock_api-0.4.14/LICENSE-APACHE`、`lock_api-0.4.14/LICENSE-MIT` |
| memoffset | 0.9.1 | MIT | `memoffset-0.9.1/LICENSE` |
| mio | 1.2.6 | MIT | `mio-1.2.6/LICENSE` |
| netconfig-rs | 0.1.7 | MIT | `netconfig-rs-0.1.7/LICENSE` |
| netlink-packet-core | 0.9.0 | MIT | `netlink-packet-core-0.9.0/LICENSE-MIT` |
| netlink-packet-core | 1.0.0 | MIT | `netlink-packet-core-1.0.0/LICENSE-MIT` |
| netlink-packet-route | 0.33.0 | MIT | `netlink-packet-route-0.33.0/LICENSE-MIT` |
| netlink-packet-route | 1.0.0-rc3 | MIT | `netlink-packet-route-1.0.0-rc3/LICENSE-MIT` |
| netlink-sys | 0.9.0 | MIT | `netlink-sys-0.9.0/LICENSE-MIT` |
| nix | 0.30.1 | MIT | `nix-0.30.1/LICENSE` |
| nix | 0.31.4 | MIT | `nix-0.31.4/LICENSE` |
| nix | 0.32.0 | MIT | `nix-0.32.0/LICENSE` |
| once_cell | 1.21.4 | MIT OR Apache-2.0 | `once_cell-1.21.4/LICENSE-APACHE`、`once_cell-1.21.4/LICENSE-MIT` |
| opaque-debug | 0.3.1 | MIT OR Apache-2.0 | `opaque-debug-0.3.1/LICENSE-APACHE`、`opaque-debug-0.3.1/LICENSE-MIT` |
| parking | 2.2.1 | Apache-2.0 OR MIT | `parking-2.2.1/LICENSE-APACHE`、`parking-2.2.1/LICENSE-MIT`、`parking-2.2.1/LICENSE-THIRD-PARTY` |
| parking_lot | 0.12.5 | MIT OR Apache-2.0 | `parking_lot-0.12.5/LICENSE-APACHE`、`parking_lot-0.12.5/LICENSE-MIT` |
| parking_lot_core | 0.9.12 | MIT OR Apache-2.0 | `parking_lot_core-0.9.12/LICENSE-APACHE`、`parking_lot_core-0.9.12/LICENSE-MIT` |
| password-hash | 0.5.0 | MIT OR Apache-2.0 | `password-hash-0.5.0/LICENSE-APACHE`、`password-hash-0.5.0/LICENSE-MIT` |
| pin-project-lite | 0.2.19 | Apache-2.0 OR MIT | `pin-project-lite-0.2.19/LICENSE-APACHE`、`pin-project-lite-0.2.19/LICENSE-MIT` |
| piper | 0.2.5 | MIT OR Apache-2.0 | `piper-0.2.5/LICENSE-APACHE`、`piper-0.2.5/LICENSE-MIT` |
| poly1305 | 0.8.0 | Apache-2.0 OR MIT | `poly1305-0.8.0/LICENSE-APACHE`、`poly1305-0.8.0/LICENSE-MIT` |
| portable-atomic | 1.15.0 | Apache-2.0 OR MIT | `portable-atomic-1.15.0/LICENSE-APACHE`、`portable-atomic-1.15.0/LICENSE-MIT` |
| proc-macro2 | 1.0.113 | MIT OR Apache-2.0 | `proc-macro2-1.0.113/LICENSE-APACHE`、`proc-macro2-1.0.113/LICENSE-MIT` |
| r-efi | 7.2.0 | MIT OR Apache-2.0 OR LGPL-2.1-or-later | `r-efi-7.2.0/AUTHORS`、`r-efi-7.2.0/LICENSE` |
| rand_core | 0.6.4 | MIT OR Apache-2.0 | `rand_core-0.6.4/COPYRIGHT`、`rand_core-0.6.4/LICENSE-APACHE`、`rand_core-0.6.4/LICENSE-MIT` |
| redox_syscall | 0.5.18 | MIT | `redox_syscall-0.5.18/LICENSE` |
| ring | 0.17.14 | Apache-2.0 AND ISC | `ring-0.17.14/LICENSE`、`ring-0.17.14/LICENSE-BoringSSL`、`ring-0.17.14/LICENSE-other-bits`、`ring-0.17.14/src/polyfill/once_cell/LICENSE-APACHE`、`ring-0.17.14/src/polyfill/once_cell/LICENSE-MIT`、`ring-0.17.14/third_party/fiat/LICENSE` |
| route_manager | 0.2.19 | Apache-2.0 | `route_manager-0.2.19/LICENSE` |
| rustc_version | 0.4.1 | MIT OR Apache-2.0 | `rustc_version-0.4.1/LICENSE-APACHE`、`rustc_version-0.4.1/LICENSE-MIT` |
| rustls | 0.23.49 | Apache-2.0 OR ISC OR MIT | `rustls-0.23.49/LICENSE-APACHE`、`rustls-0.23.49/LICENSE-ISC`、`rustls-0.23.49/LICENSE-MIT` |
| rustls-pki-types | 1.16.0 | MIT OR Apache-2.0 | `rustls-pki-types-1.16.0/LICENSE-APACHE`、`rustls-pki-types-1.16.0/LICENSE-MIT` |
| rustls-webpki | 0.103.17 | ISC | `rustls-webpki-0.103.17/LICENSE` |
| rustversion | 1.0.23 | MIT OR Apache-2.0 | `rustversion-1.0.23/LICENSE-APACHE`、`rustversion-1.0.23/LICENSE-MIT` |
| scopeguard | 1.2.0 | MIT OR Apache-2.0 | `scopeguard-1.2.0/LICENSE-APACHE`、`scopeguard-1.2.0/LICENSE-MIT` |
| semver | 1.0.28 | MIT OR Apache-2.0 | `semver-1.0.28/LICENSE-APACHE`、`semver-1.0.28/LICENSE-MIT` |
| serde_json | 1.0.158 | MIT OR Apache-2.0 | `serde_json-1.0.158/LICENSE-APACHE`、`serde_json-1.0.158/LICENSE-MIT` |
| sha2 | 0.10.9 | MIT OR Apache-2.0 | `sha2-0.10.9/LICENSE-APACHE`、`sha2-0.10.9/LICENSE-MIT` |
| sha3 | 0.10.9 | MIT OR Apache-2.0 | `sha3-0.10.9/LICENSE-APACHE`、`sha3-0.10.9/LICENSE-MIT` |
| signal-hook-registry | 1.4.9 | MIT OR Apache-2.0 | `signal-hook-registry-1.4.9/LICENSE-APACHE`、`signal-hook-registry-1.4.9/LICENSE-MIT` |
| smallvec | 1.16.7 | MIT OR Apache-2.0 | `smallvec-1.16.7/LICENSE-APACHE`、`smallvec-1.16.7/LICENSE-MIT` |
| socket2 | 0.6.7 | MIT OR Apache-2.0 | `socket2-0.6.7/LICENSE-APACHE`、`socket2-0.6.7/LICENSE-MIT` |
| spin | 0.9.9 | MIT | `spin-0.9.9/LICENSE` |
| subtle | 2.6.1 | BSD-3-Clause | `subtle-2.6.1/LICENSE` |
| syn | 2.0.119 | MIT OR Apache-2.0 | `syn-2.0.119/LICENSE-APACHE`、`syn-2.0.119/LICENSE-MIT` |
| syn | 3.0.12 | MIT OR Apache-2.0 | `syn-3.0.12/LICENSE-APACHE`、`syn-3.0.12/LICENSE-MIT` |
| system-configuration-sys | 0.6.0 | MIT OR Apache-2.0 | `system-configuration-sys-0.6.0/LICENSE-APACHE`、`system-configuration-sys-0.6.0/LICENSE-MIT` |
| thiserror | 2.0.27 | MIT OR Apache-2.0 | `thiserror-2.0.27/LICENSE-APACHE`、`thiserror-2.0.27/LICENSE-MIT` |
| thiserror-impl | 2.0.27 | MIT OR Apache-2.0 | `thiserror-impl-2.0.27/LICENSE-APACHE`、`thiserror-impl-2.0.27/LICENSE-MIT` |
| tokio | 1.55.1 | MIT | `tokio-1.55.1/LICENSE` |
| tokio-macros | 2.7.2 | MIT | `tokio-macros-2.7.2/LICENSE` |
| tokio-rustls | 0.26.6 | MIT OR Apache-2.0 | `tokio-rustls-0.26.6/LICENSE-APACHE`、`tokio-rustls-0.26.6/LICENSE-MIT` |
| tracing | 0.1.45 | MIT | `tracing-0.1.45/LICENSE` |
| tracing-attributes | 0.1.32 | MIT | `tracing-attributes-0.1.32/LICENSE` |
| tracing-core | 0.1.37 | MIT | `tracing-core-0.1.37/LICENSE`、`tracing-core-0.1.37/src/spin/LICENSE` |
| tun-rs | 2.8.21 | Apache-2.0 | `tun-rs-2.8.21/LICENSE`、`tun-rs-2.8.21/vendor/wintun-0.14.1/LICENSE.txt` |
| typenum | 1.20.1 | MIT OR Apache-2.0 | `typenum-1.20.1/LICENSE`、`typenum-1.20.1/LICENSE-APACHE`、`typenum-1.20.1/LICENSE-MIT` |
| universal-hash | 0.5.1 | MIT OR Apache-2.0 | `universal-hash-0.5.1/LICENSE-APACHE`、`universal-hash-0.5.1/LICENSE-MIT` |
| untrusted | 0.9.0 | ISC | `untrusted-0.9.0/LICENSE.txt` |
| wasi | 0.11.1+wasi-snapshot-preview1 | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | `wasi-0.11.1+wasi-snapshot-preview1/LICENSE-APACHE`、`wasi-0.11.1+wasi-snapshot-preview1/LICENSE-Apache-2.0_WITH_LLVM-exception`、`wasi-0.11.1+wasi-snapshot-preview1/LICENSE-MIT` |
| wasm-bindgen | 0.2.131 | MIT OR Apache-2.0 | `wasm-bindgen-0.2.131/LICENSE-APACHE`、`wasm-bindgen-0.2.131/LICENSE-MIT` |
| wasm-bindgen-macro | 0.2.131 | MIT OR Apache-2.0 | `wasm-bindgen-macro-0.2.131/LICENSE-APACHE`、`wasm-bindgen-macro-0.2.131/LICENSE-MIT` |
| wasm-bindgen-macro-support | 0.2.131 | MIT OR Apache-2.0 | `wasm-bindgen-macro-support-0.2.131/LICENSE-APACHE`、`wasm-bindgen-macro-support-0.2.131/LICENSE-MIT` |
| wasm-bindgen-shared | 0.2.131 | MIT OR Apache-2.0 | `wasm-bindgen-shared-0.2.131/LICENSE-APACHE`、`wasm-bindgen-shared-0.2.131/LICENSE-MIT` |
| widestring | 1.2.1 | MIT OR Apache-2.0 | `widestring-1.2.1/LICENSE-APACHE`、`widestring-1.2.1/LICENSE-MIT` |
| windows | 0.61.3 | MIT OR Apache-2.0 | `windows-0.61.3/LICENSE-APACHE`、`windows-0.61.3/LICENSE-MIT` |
| windows-collections | 0.2.0 | MIT OR Apache-2.0 | `windows-collections-0.2.0/LICENSE-APACHE`、`windows-collections-0.2.0/LICENSE-MIT` |
| windows-core | 0.61.2 | MIT OR Apache-2.0 | `windows-core-0.61.2/LICENSE-APACHE`、`windows-core-0.61.2/LICENSE-MIT` |
| windows-future | 0.2.1 | MIT OR Apache-2.0 | `windows-future-0.2.1/LICENSE-APACHE`、`windows-future-0.2.1/LICENSE-MIT` |
| windows-implement | 0.60.2 | MIT OR Apache-2.0 | `windows-implement-0.60.2/LICENSE-APACHE`、`windows-implement-0.60.2/LICENSE-MIT` |
| windows-interface | 0.59.3 | MIT OR Apache-2.0 | `windows-interface-0.59.3/LICENSE-APACHE`、`windows-interface-0.59.3/LICENSE-MIT` |
| windows-link | 0.1.3 | MIT OR Apache-2.0 | `windows-link-0.1.3/LICENSE-APACHE`、`windows-link-0.1.3/LICENSE-MIT` |
| windows-link | 0.2.1 | MIT OR Apache-2.0 | `windows-link-0.2.1/LICENSE-APACHE`、`windows-link-0.2.1/LICENSE-MIT` |
| windows-numerics | 0.2.0 | MIT OR Apache-2.0 | `windows-numerics-0.2.0/LICENSE-APACHE`、`windows-numerics-0.2.0/LICENSE-MIT` |
| windows-result | 0.3.4 | MIT OR Apache-2.0 | `windows-result-0.3.4/LICENSE-APACHE`、`windows-result-0.3.4/LICENSE-MIT` |
| windows-strings | 0.4.2 | MIT OR Apache-2.0 | `windows-strings-0.4.2/LICENSE-APACHE`、`windows-strings-0.4.2/LICENSE-MIT` |
| windows-sys | 0.52.0 | MIT OR Apache-2.0 | `windows-sys-0.52.0/LICENSE-APACHE`、`windows-sys-0.52.0/LICENSE-MIT` |
| windows-sys | 0.61.2 | MIT OR Apache-2.0 | `windows-sys-0.61.2/LICENSE-APACHE`、`windows-sys-0.61.2/LICENSE-MIT` |
| windows-sys | 0.101.0 | MIT OR Apache-2.0 | `windows-sys-0.101.0/LICENSE-APACHE`、`windows-sys-0.101.0/LICENSE-MIT` |
| windows-targets | 0.52.6 | MIT OR Apache-2.0 | `windows-targets-0.52.6/LICENSE-APACHE`、`windows-targets-0.52.6/LICENSE-MIT` |
| windows-threading | 0.1.0 | MIT OR Apache-2.0 | `windows-threading-0.1.0/LICENSE-APACHE`、`windows-threading-0.1.0/LICENSE-MIT` |
| windows_aarch64_gnullvm | 0.52.6 | MIT OR Apache-2.0 | `windows_aarch64_gnullvm-0.52.6/LICENSE-APACHE`、`windows_aarch64_gnullvm-0.52.6/LICENSE-MIT` |
| windows_aarch64_msvc | 0.52.6 | MIT OR Apache-2.0 | `windows_aarch64_msvc-0.52.6/LICENSE-APACHE`、`windows_aarch64_msvc-0.52.6/LICENSE-MIT` |
| windows_i686_gnu | 0.52.6 | MIT OR Apache-2.0 | `windows_i686_gnu-0.52.6/LICENSE-APACHE`、`windows_i686_gnu-0.52.6/LICENSE-MIT` |
| windows_i686_gnullvm | 0.52.6 | MIT OR Apache-2.0 | `windows_i686_gnullvm-0.52.6/LICENSE-APACHE`、`windows_i686_gnullvm-0.52.6/LICENSE-MIT` |
| windows_i686_msvc | 0.52.6 | MIT OR Apache-2.0 | `windows_i686_msvc-0.52.6/LICENSE-APACHE`、`windows_i686_msvc-0.52.6/LICENSE-MIT` |
| windows_x86_64_gnu | 0.52.6 | MIT OR Apache-2.0 | `windows_x86_64_gnu-0.52.6/LICENSE-APACHE`、`windows_x86_64_gnu-0.52.6/LICENSE-MIT` |
| windows_x86_64_gnullvm | 0.52.6 | MIT OR Apache-2.0 | `windows_x86_64_gnullvm-0.52.6/LICENSE-APACHE`、`windows_x86_64_gnullvm-0.52.6/LICENSE-MIT` |
| windows_x86_64_msvc | 0.52.6 | MIT OR Apache-2.0 | `windows_x86_64_msvc-0.52.6/LICENSE-APACHE`、`windows_x86_64_msvc-0.52.6/LICENSE-MIT` |
| winreg | 0.56.0 | MIT | `winreg-0.56.0/LICENSE` |
| x25519-dalek | 2.0.1 | BSD-3-Clause | `x25519-dalek-2.0.1/LICENSE` |
| zerocopy | 0.8.66 | BSD-2-Clause OR Apache-2.0 OR MIT | `zerocopy-0.8.66/LICENSE-APACHE`、`zerocopy-0.8.66/LICENSE-BSD`、`zerocopy-0.8.66/LICENSE-MIT` |
| zerocopy-derive | 0.8.66 | BSD-2-Clause OR Apache-2.0 OR MIT | `zerocopy-derive-0.8.66/LICENSE-APACHE`、`zerocopy-derive-0.8.66/LICENSE-BSD`、`zerocopy-derive-0.8.66/LICENSE-MIT` |
| zeroize | 1.9.2 | Apache-2.0 OR MIT | `zeroize-1.9.2/LICENSE-APACHE`、`zeroize-1.9.2/LICENSE-MIT` |
| zeroize_derive | 1.5.0 | Apache-2.0 OR MIT | `zeroize_derive-1.5.0/LICENSE-APACHE`、`zeroize_derive-1.5.0/LICENSE-MIT` |

## 网络原生后端（`native/net`）说明

M1 新增的 157 个目录全部从 crates.io 对应版本发布包原样复制（Windows 本地未下载的
Unix / macOS / wasm / Redox 目标依赖从 crates.io 发布包源码快照与同版本上游标签补齐），
文件布局与命名沿用本目录惯例；Windows crate 上游的 `license-mit` / `license-apache-2.0`
按既有布局存为 `LICENSE-MIT` / `LICENSE-APACHE`。需要特别说明的许可：

- `aws-lc-rs` 1.20.0（`ISC AND (Apache-2.0 OR ISC)`）与 `aws-lc-sys` 0.48.0（另含
  Apache-2.0、MIT、BSD-3-Clause、`MIT-0` 选项）：`aws-lc-sys` 收录根 `LICENSE`、
  `aws-lc/LICENSE`（含 BoringSSL / OpenSSL 来源声明）与 `aws-lc/third_party/fiat/LICENSE`，
  全部为宽松许可，无 GPL/LGPL/MPL 或旧版 OpenSSL 广告条款。
- `ring` 0.17.14（`Apache-2.0 AND ISC`）收录 `LICENSE`、`LICENSE-BoringSSL`（Apache-2.0）、
  `LICENSE-other-bits`（ISC）、`src/polyfill/once_cell/` 的两份许可与
  `third_party/fiat/LICENSE`；`rustls`（`Apache-2.0 OR ISC OR MIT`）、`rustls-webpki`
  （ISC）、`untrusted`（ISC）、`libloading`（ISC）与 `boringtun`（BSD-3-Clause）均为宽松许可。
  `boringtun` 的 crates.io 包未带 LICENSE 文件，原文取自上游同版本标签的 `LICENSE.md`。
- `r-efi` 7.2.0 为 `MIT OR Apache-2.0 OR LGPL-2.1-or-later` 三许可选项；上游以 `AUTHORS`
  文件承载许可声明与版权，未提供独立 `LICENSE*`；本目录原样收录 `AUTHORS` 与同内容
  `LICENSE` 副本，按 MIT 或 Apache-2.0 选项分发。
- `wasi` 为 `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT`；`encoding_rs` 为
  `(Apache-2.0 OR MIT) AND BSD-3-Clause`（含 `COPYRIGHT` 与 `LICENSE-WHATWG`）；
  `zerocopy` / `zerocopy-derive` 为 `BSD-2-Clause OR Apache-2.0 OR MIT`；`fiat-crypto` 为
  `MIT OR Apache-2.0 OR BSD-1-Clause`（含 `COPYRIGHT`、`LICENSE-BSD-1`）；`dunce` 为
  `CC0-1.0 OR MIT-0 OR Apache-2.0`；`parking`、`futures-lite`、`atomic-waker` 另含
  `LICENSE-THIRD-PARTY`；`tracing-core` 另含 `src/spin/LICENSE`；`cfg_aliases` 另含
  `NOTICES.md`；`tun-rs` 另含 `vendor/wintun-0.14.1/LICENSE.txt`（Wintun 预编译二进制
  许可，与 `licenses/wintun/LICENSE.txt` 一致）。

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

## 图像能力（`cubby-image`）新增说明

M0 引入 `cubby-image`：直接依赖 `image` 0.25.10（仅 jpeg/png/gif/bmp/webp/ico 特性）、
`fast_image_resize` 6.2.0、`imagesize` 0.15.0 与 `webp-animation` 0.10.0（`static` 编入
libwebp），连同传递依赖新增 41 个第三方 crate，`Cargo.lock` 合计 64 个；许可原文均取自
crates.io 发布包。`libwebp-sys2` 0.2.0 与 0.1.11 的 `c_src/COPYING`、`c_src/PATENTS`
是内置 libwebp 的 BSD-3-Clause 与附加专利授权原文。`zlib-rs`、`miniz_oxide`、`zune-*` 等
含 Zlib 许可，属宽松许可。

缩略图编码/输出字节优化为 `cubby-image` 直接引入 `jpeg-encoder` 0.7.1（同时直接声明已在
依赖树中的 `png` 0.18.1、`libwebp-sys2` 0.2.0 与 `bytemuck` 1.25.2，不新增它们的许可
条目），新增 1 个第三方 crate，`Cargo.lock` 合计 65 个（图像能力共 42 个）。`jpeg-encoder`
的许可表达式是 `(MIT OR Apache-2.0) AND IJG`：MIT、Apache 与 IJG 附加条款原文分别放在
`jpeg-encoder-0.7.1/LICENSE-MIT`、`LICENSE-APACHE`、`LICENSE-IJG`，未改写；IJG 条款仅
适用于其中源自 IJG/mozjpeg 的 DCT 实现。该 crate 仅用于 JPEG 缩略图编码；抽帧
`native/core/src/jpeg.rs` 与条带重排 `native/image/src/strips.rs`（`image` crate 的
`JpegEncoder`，4:4:4 baseline/标准 Huffman）都不使用它。使用前已由用户明确确认接受 IJG
条款，并在 [native/README.md](../../native/README.md) 与
[THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md) 声明。

## 维护

- 版本以 `native/Cargo.lock` 与 `native/net/Cargo.lock` 为准；各自的 `--locked` 构建与测试
  不会改动锁定版本。
- 新增或升级 crate 时：把新版本的许可原文按同样布局复制进来、删掉被替换版本的目录、
  同步本表、[native/README.md](../../native/README.md) 的 crate 段与仓库根
  [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)。
- 许可全文取自 crates.io 发布的 crate 包内 `LICENSE*` / `COPYING` / `UNLICENSE` 文件；
  本地 Cargo registry 缓存里的同名文件与发布包一致，可直接复制，不手工改写文本。
- 这里列出 `cubby-kernel`/`cubby-image` 与 `native/net` 网络原生后端链接的第三方 crate；
  过程宏等构建期依赖（如 `serde_derive`、`proc-macro2`、`quote`、`syn`、`unicode-ident`）
  不进入二进制，但按"逐 crate 记录"一并列入。
