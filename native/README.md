# 原生内核（Rust sidecar）

`cubby-kernel` 是壳自有的共享 sidecar，也是与 Python 后端并列的 Rust 原生后端的当前
实现：v1 负责解析音频标签 / 时长、内嵌封面、视频信息与（S5 起的）平台抽帧。它只读
媒体文件、只经 stdin/stdout 说 JSON 行协议（v1）、不持有用户状态与缓存——这是协议 v1
的服务边界，不是 Rust 后端的职责上限；原生后端的定位、状态与缓存归属、图像能力方向见
下文「原生后端定位与图像能力方向」。子系统约定与阅读路径见
[AGENTS.md](AGENTS.md)；基准与资源上限的阈值与依据见 [BENCHMARKS.md](BENCHMARKS.md)。

本文件按 S6 原生侧完成时的实际状态编写：完整能力矩阵（10 种音频扩展名 + 7 种视频扩展名、
5 种内嵌封面）不变；Windows 构建注册 Media Foundation 与 Shell 缩略图，Linux 构建在运行时
动态加载 GStreamer（`gstreamer`，无构建期链接）；`decoders.video_frame` 为运行期探测结果，
其它平台为空数组。S4 适配层与 S5 插件侧（`cover_generator` / 后台预热 / 封面世代）已合入；
Android 进程内 `libcubby_image.so`（`native/image-ffi` 的 C ABI 动态库）已可交叉编译；
Python/Android 壳的适配接线尚未包含在 Rust 侧改动中。后续步骤在各自段落后追加，不推翻
已冻结的协议与 trait。

## 目录

```
native/
├── Cargo.toml            # workspace：成员 core、image、image-ffi 与 cli
├── Cargo.lock            # 入库；构建与发布统一 --locked
├── rust-toolchain.toml   # 只固定 channel 与 components（rustfmt、clippy）
├── core/                 # cubby-kernel-core：库（协议、解析、抽帧公共路径、解码器 trait）
├── image/                # cubby-image：图像能力库（无协议依赖、可配置 ImageLimits）
├── image-ffi/            # cubby-image-ffi：稳定 C ABI cdylib（Android libcubby_image.so / 主机 DLL）
├── cli/                  # cubby-kernel-cli：二进制 cubby-kernel 的协议循环与进程入口
├── bin/                  # 构建产物复制目标（.gitignore；由 tools/build_native.py 写）
├── target/               # cargo 输出（.gitignore）
├── BENCHMARKS.md         # 分段骨架：S2a / S2b / S4 / S5 / S6 / S8
├── AGENTS.md             # 子系统约定与阅读路径
└── README.md
```

## 工具链（S2a 完成时实测，S2b 沿用同一锁定版本）

`rust-toolchain.toml` 的 `channel` 为 `1.100.1`，`components` 为 `["rustfmt", "clippy"]`。
下面是在本仓库实际运行的版本输出（本机安装历史不是仓库事实）：

```text
$ rustc --version
rustc 1.100.1 (20ddd0171 2026-11-25)
$ cargo --version
cargo 1.100.1 (3acc79c0c 2026-11-05)
$ cargo fmt --version
rustfmt 1.11.0-stable (20ddd01716 2026-11-25)
$ cargo clippy --version
clippy 0.1.100 (20ddd01716 2026-11-25)
```

`rustup` 只承担按 `rust-toolchain.toml` 取工具链与补目标；桌面内核与主机 DLL 构建使用
宿主 x86_64 目标（Windows 的 `x86_64-pc-windows-msvc`、Linux 的 `x86_64-unknown-linux-gnu`）。
Android 进程内图像库额外交叉编译到 `aarch64-linux-android` 与 `x86_64-linux-android`：

```powershell
rustup target add --toolchain 1.100.1 aarch64-linux-android x86_64-linux-android
venv/Scripts/python.exe native/image-ffi/build_android.py --ndk <NDK r28+ 目录>
```

脚本与产物细节见 [image-ffi/README.md](image-ffi/README.md)。

## 构建与检查

Windows（`cargo` 在 `%USERPROFILE%\.cargo\bin`，不在默认 PATH 时先补上）：

```powershell
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
venv/Scripts/python.exe tools/build_native.py
native/bin/windows-x86_64/cubby-kernel.exe --version
venv/Scripts/python.exe tools/build_native.py --check
```

Linux：

```bash
venv/bin/python tools/build_native.py
native/bin/linux-x86_64/cubby-kernel --version
venv/bin/python tools/build_native.py --check
```

Rust 侧检查在 `native/` 下执行（CI 的 native job 同命令）：

```bash
cd native
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test --locked
```

- `tools/build_native.py` 的 `cwd` 固定为 `<仓库根>/native`：rustup 的
  `rust-toolchain.toml` 按当前目录向上查找，在仓库根用 `--manifest-path` 调用不会命中
  固定工具链；脚本用 `cargo build --release --locked`，再用 `shutil.copy2` 把
  `native/target/release/cubby-kernel(.exe)` 复制到 `native/bin/<platform-key>/`
  （保留 Linux 可执行位）。平台键与目标路径来自 `shell/backend/native_platform.py`。
- `--version` 固定输出 `<semver> (protocol <major>.<minor>)`，例如 `0.1.0 (protocol 1.2)`；
  `build_native.py --check` 校验产物存在、版本行格式与协议主版本为 1。
- 首次构建需要从 crates.io 取依赖并生成 / 核对 `native/Cargo.lock`；`--locked` 保证
  CI 与发布用同一份锁定版本。离线环境需要预先有对应的 registry 缓存；不使用 vendoring。
  CI 缓存 `native/target`，不改 `Cargo.lock`。
- 协议冒烟：

  ```bash
  venv/Scripts/python.exe tools/debug/kernel_session.py --bin native/bin/windows-x86_64/cubby-kernel.exe --samples <新临时目录> --expect-no-decoder
  ```

  `--samples` 目录不存在或缺少同名样本时生成 17 种合成样本（10 种音频 + 7 种视频，
  文件名 `sample<ext>`），已有同名文件直接复用；`--no-generate` 只用已有样本
  （S5/S6 的真实 ffmpeg 样本走这条，缺的格式可先不带 `--no-generate` 补一次合成样本）。
  会话按 `hello.capabilities.parsers` 逐扩展名跑 `parse_audio` / `probe_video`，按
  `embedded_cover` 逐扩展名跑 `extract_cover`；断言开关见脚本顶部说明。脚本不得 import
  `shell.backend`，只用标准库。合成 `sample.mp4` 不是真实视频：Windows 上解码器可用时
  抽帧命令应改用 `--expect-frame --no-generate` 并先把 `sample.mp4` 换成 ffmpeg 生成的
  真实 H.264 MP4（上面的 `--expect-no-decoder` 示例适用于没有可用解码器的平台；Windows
  上验证降级时不再断言"无解码器"）。

- 图像 C ABI（不扩展桌面 JSON 协议）：

  ```powershell
  cd native
  cargo test --locked -p cubby-image -p cubby-image-ffi
  cargo build --release -p cubby-image-ffi      # native/target/release/cubby_image_ffi.dll（Linux: libcubby_image_ffi.so）
  cd ..
  venv/Scripts/python.exe native/image-ffi/tests/ctypes_smoke.py
  ```

  C ABI v1 的六类操作、错误码、内存所有权、取消句柄、limits 默认值与 Android `.so`
  交叉编译/ELF 16 KB 页对齐校验见 [image-ffi/README.md](image-ffi/README.md) 与
  [image-ffi/include/cubby_image.h](image-ffi/include/cubby_image.h)。桌面 sidecar 的
  JSON 方法集不变，`image_thumbnail` 仍是唯一图像协议方法。

## 协议与进程行为

- 线路：stdin/stdout 每行一个 UTF-8 JSON 对象；stdout 只由单写者逐行写出并 flush；
  人类日志只写 stderr（库代码不向 stdout 打印）。启动第一行是 `hello` 事件。
- 方法集在协议 v1 基础上按次版本递增扩展：v1.1 新增 `image_thumbnail`，v1.2 为其增加
  可选 `max_width`/`max_height` 非方形包围盒参数。当前方法为
  `capabilities`、`parse_audio`、`probe_video`、`extract_cover`、`extract_frame`、
  `image_thumbnail`、`cancel`、`shutdown` + `hello` 事件；错误码
  `bad_request`、`not_found`、`not_a_file`、`io`、`unsupported_format`、`parse_failed`、
  `decoder_unavailable`、`frame_unavailable`、`too_large`、`unknown_method`、`cancelled`、
  `internal`。
- 线程模型：独立 stdin 读线程按 1 MiB 行上限切分（行长超限时丢弃到换行，只保留前缀
  里的 id 回 `too_large`）；分发线程即时处理 `cancel`（查在途表点亮取消标志）；短请求池
  （4 个 worker）执行 `capabilities`/`parse_audio`/`probe_video`/`extract_cover`，抽帧池
  （2 个 worker）执行 `extract_frame`，图像缩略图池（`IMAGE_POOL_WORKERS` 为上限 6，
  运行时不超过可用并行度）单独执行 `image_thumbnail`；响应由 worker 在互斥锁内整行写 stdout。
- `image_thumbnail`（协议 1.2）：参数 `path`（绝对路径）、`max_size`（1–4096，默认 600，
  等比缩小到方形包围盒内、不放大）、可选 `max_width`/`max_height`（各 1–4096，必须成对
  提供；提供时覆盖 `max_size`，按非方形包围盒等比缩小、不放大）、`quality`（1–100，默认
  85）；目标尺寸取整与 Pillow `thumbnail((w, h))` 一致；成功返回
  `{data_b64, mime, width, height}`，单张输出上限 8 MiB。`mime` 按源格式保持：JPEG 用
  传入质量经 `jpeg-encoder` 编成 baseline 4:2:0（平均色度下采样、优化 Huffman），PNG 保留
  灰度（含 LA/GA）的 8/16-bit 与调色板/alpha 语义：RGB/RGBA 8-bit 直通，真 16-bit RGB/RGBA
  先按满量程四舍五入降到 8-bit 再缩放输出 RGB8/RGBA8；不透明 RGBA 仍输出无 alpha 的
  灰度/RGB；调色板走索引原生路径（保留 1/2/4/8-bit 输入索引，用 `fast_image_resize` 的
  `Nearest` 直接缩放索引，按使用到的源调色板项线性压缩 PLTE 与 tRNS，并按最小可容纳位深
  重打包输出 Indexed；不透明调色板不写 tRNS）。GIF 保留 alpha（单帧编码 speed 30 不变）、
  BMP 输出 RGB、WebP 直接调用静态 libwebp 的单图有损入口 `WebPEncodeRGBA`（质量 82，保留
  alpha）；不把 PNG/WebP 统一转成 JPEG。解码走 `cubby-image`：JPEG 优先用 `zune-jpeg` 的
  reduced-IDCT 缩放解码（只用 2 的幂档位 1/8、1/4、1/2，按目标尺寸选缩小最强且两边仍不小于
  目标的一档，不够时回退全尺寸，再交给 `fast_image_resize` 精确缩放；分数档位因速度收益
  有限且柔化画面而不用），PNG 直接用 `png` 解码/编码，其余格式走 `image`；解码按
  源格式直接产出 RGB8 或 RGBA8（不透明 PNG/BMP/JPEG 不经过 RGBA 往返），缩放通过
  `ImageRef` 借用源缓冲。PNG 压缩先用 Level 1，高度可压缩的图形/调色板/alpha 图再用
  Level 6 重编码；结构、alpha 与尺寸规则不变，见 [BENCHMARKS.md](BENCHMARKS.md)。支持
  `.png/.jpg/.jpeg/.gif/.bmp/.webp`，错误映射为 `bad_request` / `not_found` /
  `not_a_file` / `too_large` / `unsupported_format` / `parse_failed` / `io` / `internal`；
  `image_thumbnail` 使用独立图像缩略图池，不与 `extract_frame` 争用抽帧池。
- 取消：目标请求以 `cancelled` 结束；目标已完成或 id 不存在时 `cancel` 仍返回
  `ok:true`。`shutdown` 先写应答，再取消在途请求，最多等 0.5 秒后以退出码 0 退出；stdin
  EOF 时取消在途请求，最多等 2 秒收尾后以退出码 0 退出。
  `image_thumbnail` 的取消回调在解码头/解码后、缩放前后、编码前后检查；JPEG 缩放解码还交给
  `zune-jpeg` 按 MCU 轮询协作取消。单次底层 PNG/WebP 解码或各编码器单次调用内部不可抢占，
  PNG 快速/精编两遍之间也检查取消；取消会等当前不可抢占调用返回后在下一个检查点生效。
- 响应写出前检查编码后长度，超过 24 MiB 单行上限时改写为同 id 的 `too_large` 错误行。
  16 MiB 封面的 base64 约 22.4 MiB，落在单行上限内。
- `extract_frame` 的参数校验（`seeks` 非空、有限、非负、最多 8 项；`quality` 1–31、
  默认 3；`max_width` 0–4096、默认 640）先于解码器可用性判定。有可用解码器时再依次检查
  路径 / 文件类型、容器候选与解码：无可用解码器 → `decoder_unavailable`（不碰路径）；
  有解码器但容器没有候选 → `decoder_unavailable`；候选全部取不到帧 → `frame_unavailable`；
  路径错误（`not_found` / `not_a_file`）只在可用性检查通过后才出现。Windows 的候选与
  回落顺序见「Windows 平台解码器（S5）」，Linux 的候选见「Linux 平台解码器（S6）」，
  其它平台没有解码器，行为与 S2a/S2b 相同。

## 能力矩阵（S2b）

能力表是运行期事实：`hello` 与 `capabilities` 返回同一份表。扩展名决定是否收录，
能力表决定是否走内核。`parsers.audio` 覆盖 10 种扩展名、`parsers.video` 覆盖 7 种、
`parsers.embedded_cover` 冻结为 5 项；每个扩展名都声明完整字段集（音频 7 个：
`title`/`artist`/`album`/`album_artist`/`track`/`duration`/`has_cover`；视频 6 个：
`duration`/`width`/`height`/`container`/`video_codec`/`has_embedded_cover`），缺失值
一律 `null`。只有声明了操作所需字段的扩展名，适配层才采用内核结果（采用判据以设计稿
为准）。

### 音频（`parse_audio`）

| 扩展名 | `format` | 解析范围 | 备注 |
| --- | --- | --- | --- |
| `.wav` | `wav` | RIFF/WAVE：`fmt ` 的 `byte_rate` 与 `data` 块长度算时长；`LIST/INFO` 的 `INAM`/`IART`/`IPRD`/`ITRK`；可选 `id3 ` 块补 `TPE2` 等缺失字段 | `has_cover` 恒为 `false`：`.wav` 不在 `parsers.embedded_cover` |
| `.mp3` | `mp3` | ID3v2（2.2/2.3/2.4）文本帧 `TIT2`/`TPE1`/`TALB`/`TPE2`/`TRCK`，ID3v1 补缺；时长优先 Xing / Info / VBRI 帧数，否则按首帧码率与音频数据长度估算 | `album_artist` 只来自 ID3v2 `TPE2`；无 Xing 的 VBR 为近似值 |
| `.flac` | `flac` | `fLaC` + STREAMINFO（时长）+ VORBIS_COMMENT + PICTURE；开头可带 ID3v2 前缀（按长度跳过） | PICTURE 块长度 24 位，内嵌封面不可能超过 16 MiB 上限（编译期断言） |
| `.m4a` | `m4a` | ISO BMFF：`ftyp` + `moov`（`mvhd` 时长；`udta/meta/ilst` 的 `©nam`/`©ART`/`©alb`/`aART`/`trkn`/`covr`） | `moov` 可在 `mdat` 之后 |
| `.aac` | `aac` | 原始 ADTS：标签与封面来自文件开头的 ID3v2（`TIT2`/`TPE1`/`TALB`/`TPE2`/`TRCK`/`APIC`）；时长按 ADTS 帧头累计 `1024 × (raw_data_blocks + 1)` 个采样 / 采样率 | 没有 ID3v2 时标签为 `null`；ADTS 本身没有标签原语；`has_cover` 来自 ID3v2 `APIC` |
| `.ogg` | `ogg`（内含 Opus 流时为 `opus`） | Ogg 页扫描：Vorbis 识别头（采样率）+ 注释头（Vorbis comment）；时长 = 末页有效 granule / 采样率 | 不支持 Ogg FLAC / Theora / Speex（`parse_failed`）；`has_cover` 恒为 `false` |
| `.opus` | `opus` | Ogg Opus：`OpusHead`（pre-skip）+ `OpusTags`；时长 = (末 granule − pre-skip) / 48000 | `.ogg` 里的 Opus 流也按内容判为 `opus`；`has_cover` 恒为 `false` |
| `.wma` | `wma` | ASF：File Properties 的 Play Duration 与 Preroll（时长 = play/1e7 − preroll/1000）；Content Description 的 Title / Author → 标题 / 艺术家；Extended Content Description 与 Header Extension 里的 `WM/AlbumTitle`、`WM/AlbumArtist`、`WM/TrackNumber`（`WM/Track` 为 0 基值 +1） | 标签原语为 UTF-16LE；`WM/Picture` 不读；`has_cover` 恒为 `false` |
| `.ape` | `ape` | Monkey's Audio：3.98+（descriptor + header data 的 `blocks_per_frame`/`final_frame_blocks`/`total_frames`/`sample_rate`）算时长，更早版本按旧头估算；标签来自文件末尾 APEv2（ID3v1 补缺） | 旧头部很少见，字段偏移按公开布局取；APEv2 标签超过 32 MiB 时忽略（时长仍解析） |
| `.wv` | `wv` | WavPack：`wvpk` 块头的 `total_samples` 与采样率索引（索引 15 时读元数据子块 `0x27` 的 3 字节自定义采样率）；标签来自末尾 APEv2（ID3v1 补缺） | `total_samples` 为 `0xFFFFFFFF` 或采样率缺失时 `duration` 为 `null` |

### 视频（`probe_video`）

| 扩展名 | `format` | `container` | 解析范围 | 备注 |
| --- | --- | --- | --- | --- |
| `.mp4` | `mp4` | `isobmff` | `moov`/`mvhd` 时长、视频轨 `tkhd` 宽高、`stsd` 编码、`ilst/covr` 封面存在性 | `has_embedded_cover` 为真当且仅当 `covr` 在 16 MiB 上限内可取 |
| `.mkv` | `mkv` | `ebml` | Segment/Info 的 `Duration` × `TimestampScale`（纳秒）/ 1e9；Tracks 中第一条 `TrackType=1` 的轨：`Video/PixelWidth`、`PixelHeight`、`CodecID` | `CodecID` 映射：`V_MPEG4/ISO/AVC`→`h264`、`V_MPEGH/ISO/HEVC`→`hevc`、`V_VP8`/`V_VP9`、`V_AV1`、`V_MPEG4/ISO/ASP|SP|AP`→`mpeg4`、`V_MPEG2`/`V_MPEG1`、`V_THEORA`；其它 `null` |
| `.webm` | `webm` | `ebml` | 同 MKV（`DocType` 通常为 `webm`） | 同上 |
| `.avi` | `avi` | `riff` | 首个 `RIFF/AVI ` 的 `hdrl`：`avih`（`total_frames × microsec_per_frame` 时长、宽高兜底）与第一条 `vids` 流的 `strh`（`length × scale / rate` 时长兜底）与 `strf` 的 `BITMAPINFOHEADER`（宽 / 高 / 编码） | 编码取 `biCompression`（退回 `fccHandler`）：H264/AVC1/X264、HEVC/H265、XVID/DIVX/DX50/FMP4/MP4V/MP42/MP43→`mpeg4`、MJPG、VP80、VP90、AV01、WMV3、WVC1；未压缩 / 未知 → `null`；OpenDML `AVIX` 不解析 |
| `.mov` | `mov` | `isobmff` | 复用 ISO BMFF / QuickTime `moov` 解析；允许没有 `ftyp`（旧 QuickTime 直接以 `moov`/`mdat` 起始）；宽高、时长、编码同 MP4 | 不解析封面（`.mov` 不在 `embedded_cover`）；编码映射额外含 ProRes（`apcn`/`apch`/`apcs`/`apco`→`prores`）与 Motion JPEG（`jpeg`/`mjpa`/`mjpb`→`mjpeg`） |
| `.flv` | `flv` | `flv` | `onMetaData` 的 `duration`/`width`/`height`/`videocodecid`；没有可用元数据时时长退回"最后一个音视频标签时间戳 / 1000"；编码取第一条视频标签的 codec id，其次 `videocodecid` | 不解析 AVC/HEVC 的 SPS，宽高只来自元数据；codec id 映射 1→`jpeg`、2→`h263`、3/6→`screen`/`screen2`、4/5→`vp6`/`vp6a`、7→`h264`、12→`hevc` |
| `.wmv` | `wmv` | `asf` | 同 ASF：File Properties 时长 + 视频 Stream Properties 的 `BITMAPINFOHEADER`（宽 / 高 / 四字码） | 编码映射：WMV3→`wmv3`、WVC1→`vc1`、WMV1/WMV2、MP43/MP4S/MP42→`mpeg4`、H264/X264/AVC1→`h264`、HEVC/H265、MJPG→`mjpeg`；其它 `null` |

### 内嵌封面（`extract_cover`）与抽帧

| 操作 | 覆盖范围 |
| --- | --- |
| `extract_cover` | `.mp3`（ID3v2 `APIC`，优先图片类型 3）、`.flac`（`PICTURE`，`-->` URL 不算）、`.m4a`/`.mp4`（`ilst/covr`，类型 13 JPEG / 14 PNG / 其它按魔数）、`.aac`（开头 ID3v2 的 `APIC`） |
| `extract_frame` | Windows：`media_foundation`（`.mp4`/`.mov`/`.wmv`/`.avi`）→ `shell_thumbnail`（`.mp4`/`.mov`/`.wmv`/`.avi`/`.mkv`/`.webm`）；Linux：`gstreamer`（容器按探测到的解复用器动态声明，见「Linux 平台解码器（S6）」）；其它平台无解码器（`decoder_unavailable`） |

字段语义：缺失标签一律 `null`（不填默认值）；`duration` 为浮点秒；`track` 归一化为
非负整数（`"3/12"` 取 3）或 `null`；`format` 是容器短名，只用于诊断；`has_cover` /
`has_embedded_cover` 表示"在 16 MiB 上限内 `extract_cover` 能返回字节"，与
`extract_cover` 同一判据（超限时 `parse_audio.has_cover=false`，`extract_cover` 返回
`too_large`）。

**能力矩阵自检**：`native/core/src/matrix_tests.rs` 遍历能力表声明，构造 17 种合成
最小容器（WAV、ID3v2 MP3、FLAC、M4A、AAC/ADTS+ID3、Ogg Vorbis、Ogg Opus、ASF WMA、
MAC+APEv2 APE、WavPack+APEv2、MP4、MKV、WebM、AVI、MOV、FLV、ASF WMV），逐扩展名验证
"声明了就有解析器、返回字段覆盖声明、有标签样本的字段值正确、无标签样本的标签字段为
`null`、`probe_video` 与 `parse_audio` 不越界（未声明操作返回 `unsupported_format`）、
损坏文件返回 `parse_failed`、封面矩阵与 `extract_cover` 实现一致"。矩阵与实现不一致时
测试失败。

### 已知缺口（S2b 实际实现边界）

- `.aac`：标签只能来自文件开头的 ID3v2；没有 ID3v2 的原始 ADTS 流全部标签为 `null`，
  也不读 ID3v1 尾部。
- `.ogg` / `.opus`：只支持 Vorbis 与 Opus 流；Ogg FLAC / Theora / Speex 返回
  `parse_failed`。Vorbis comment 里的 `METADATA_BLOCK_PICTURE` 不取（两种格式都不在
  `parsers.embedded_cover`）。`has_cover` 恒为 `false`。
- `.wma` / `.wmv`：`WM/Picture` 等二进制属性不读；ASF 描述对象超过 16 MiB 时跳过该对象
  （其它对象里的字段仍解析）。WMA 的音频流参数（采样率 / 声道 / 位深）不输出（协议
  结果里没有对应字段）。
- `.ape`：3.98+ 头部的时长按规范字段计算；更早版本的旧头部按 `total_frames` /
  `final_frame_blocks` 与固定 `blocks_per_frame`（3.95+ 294912、更早 73728）估算，未用
  真实旧样本验证。APEv2 标签超过 32 MiB 时整段忽略（标签为 `null`，时长仍解析）。
- `.wv`：自定义采样率只读元数据子块 `0x27` 的 3 字节 LE；`total_samples` 为
  `0xFFFFFFFF` 时 `duration` 为 `null`。
- `.mkv` / `.webm`：只取 Segment 的 Info 与 Tracks 首条视频轨；`Tags`、`Attachments`、
  `DisplayWidth`/`DisplayHeight` 不读（`Attachments` 里的封面不当作内嵌封面，两种格式
  不在 `embedded_cover`）。`Duration` 缺失时为 `null`；直播式未知长度 `Cluster` 之前的
  字段仍解析，遇到未知长度的非容器元素即停止扫描。
- `.avi`：只解析首个 `RIFF/AVI `（OpenDML 的 `AVIX` 段忽略）；未压缩 / 未识别的四字码
  返回 `video_codec=null`；`strf` 的 `biCompression` 优先于 `strh` 的 `fccHandler`。
- `.mov`：与 MP4 共用 `moov` 解析；封面一律不读，`has_embedded_cover` 恒为 `false`；
  压缩编码只映射已知四字码，其余 `null`。
- `.flv`：宽高与时长以 `onMetaData` 为准；缺元数据时宽高为 `null`、时长为最后标签
  时间戳 / 1000 的近似值；不解析 SPS，因此仅靠视频标签时宽高仍为 `null`。
- 平台解码器：S2b 时 `decoders.video_frame` 为空数组；S5 起 Windows 构建注册 Media
  Foundation 与 Shell 缩略图（见「Windows 平台解码器（S5）」）；S6 起 Linux 构建在运行时
  动态加载 GStreamer（解码器名 `gstreamer`，见「Linux 平台解码器（S6）」）。
- S2a 起保留的边界：FLAC 的 PICTURE 块长度 24 位使 FLAC 封面 `too_large` 结构性不可达；
  `.wav` 的 `has_cover` 恒为 `false`；MP3 无 Xing 时是 CBR 估计；`extract_frame` 错误
  优先级为参数校验 → 解码器可用性 → 路径 / 容器；响应超 `too_large` 改写在当前方法集上
  不可达（只有协议单元测试覆盖）。

## 路径契约与编码限制

- 内核只接受绝对路径字符串：空路径、相对路径（含 `C:rel`、`\root-only`）、含 NUL 的
  路径由内核拒绝为 `bad_request`；Python 侧（S3）在写 stdin 前本地拒绝同一批形态，
  并额外拒绝无法无损编码为 UTF-8 的路径（非 UTF-8 文件名、未配对代理项）。
- 先校验形态，再只读打开：目录、设备、FIFO、socket 返回 `not_a_file`；符号链接按目标
  判定；UNC 路径按普通文件检查；Windows 上拒绝 `\\.\...` 设备命名空间与不是
  `\\?\<盘符>:\...` / `\\?\UNC\...` 的扩展前缀形态，打开前统一补 `\\?\` 长路径前缀。
- 只读打开，打开前后各 `metadata` 一次确认为普通文件；内核不写媒体文件。路径按 UTF-8
  传输；内核不按环境变量解析路径，cwd 由壳侧启动时固定为系统临时目录。
- 单文件上限：音频解析 / 音频封面 256 MiB；视频探测 / MP4 封面 8 GiB；超限 `too_large`。

## 抽帧公共路径与解码器 trait（冻结）

- `native/core/src/decoder.rs`：`VideoDecoder` trait（`name`、`containers`、`is_available`、
  `decode_frame`）与 `DecoderRegistry`（只列可用解码器、按容器取第一个可用实现、
  生成 `decoders.video_frame` 条目）；`DecodeContext` 提供单 seek 10 秒时间检查点与取消
  检查点（`check_interrupt` / `remaining`）。
- 解码器只产出 RGB8 原始帧；像素上限、缩放、JPEG 编码与输出字节上限统一走
  `native/core/src/frame.rs` 的 `finalize_frame`：单边不超过 8192 像素，`max_width` 为 0
  保持原尺寸、否则等比缩小到不超过 `max_width`，上限 4096；`quality` 1–31 映射到 JPEG
  质量 `100 - (quality - 1) * 3`（默认 3 → 94），编码后不超过 2 MiB，`mime` 固定
  `image/jpeg`。
- JPEG 编码与缩放是仓库内实现（`native/core/src/jpeg.rs`、`frame.rs`），不引第三方编码
  器 crate：抽帧公共路径只需要基线 JPEG（4:4:4、顺序 DCT、标准 Huffman 表），自写实现
  避免 IJG 系许可进入许可清单。编码结果用 Pillow 解码核对过尺寸与像素梯度（开发期验证，
  验证脚本不入库）。
- S5 起 Windows 注册两个解码器：`media_foundation` 为主、`shell_thumbnail` 为次级尝试（见
  下节）；S6 起 Linux 注册一个运行时动态加载的 `gstreamer`（见后节）。注册表用
  `candidates_for` 按容器列出全部可用候选，`extract_frame` 依次尝试。`capabilities` 每次
  重新调用 `is_available` 探测。

## Windows 平台解码器（S5）

Windows 构建（`x86_64-pc-windows-msvc`）在 `native/core/src/windows_decoder/` 注册两个解码器，
按顺序出现在 `capabilities.decoders.video_frame`（只列运行期探测为可用的项）：

| 解码器名 | 实现 | 声明的容器 | 说明 |
| --- | --- | --- | --- |
| `media_foundation` | `IMFSourceReader`（`native/core/src/windows_decoder/media_foundation.rs`） | `.mp4`、`.mov`、`.wmv`、`.avi` | 首条视频流协商成 RGB32 后按 seek 取帧；每个进程一次 `MFStartup`；抽帧池工作线程首次使用时按 MTA 做 `CoInitializeEx` |
| `shell_thumbnail` | `IShellItemImageFactory::GetImage`（`native/core/src/windows_decoder/shell_thumbnail.rs`） | `.mp4`、`.mov`、`.wmv`、`.avi`、`.mkv`、`.webm` | 独立 STA 线程 `shell-thumbnail-sta` 做 COM 初始化与取图；`HBITMAP` 由 GDI `GetDIBits` 读成 BGRA 后转 RGB8；只用 `SIIGBF_THUMBNAILONLY`（不接受文件图标） |

- 可用性：`media_foundation` 要求当前线程 COM MTA 初始化成功且 `MFStartup` 成功；
  `shell_thumbnail` 要求 STA 线程的 `CoInitializeEx` 成功。任一项失败只让对应解码器不进入
  能力表，另一个仍可用，解析与 `parse_audio` 不受影响。
- 同一容器的候选顺序：`media_foundation` 先按 `seeks` 顺序尝试，全部取不到帧再由
  `shell_thumbnail` 尝试。`shell_thumbnail` 不区分 seek：在第一个 seek 成功即返回（同一张
  代表帧），结果里的 `seek` 是外层请求的那个值。`max_width == 0` 时向 Shell 请求 1024 边长
  （Shell 缩略图没有"原始尺寸"），否则请求 `max_width` 的方形包围盒；缩放、像素上限与
  JPEG 编码仍由 `finalize_frame` 统一完成。
- 错误码：无可用解码器、或容器没有候选 → `decoder_unavailable`（Windows 上 `.flv` 属于
  容器没有候选）；候选全部取不到帧 → `frame_unavailable`；可用性检查通过后才暴露路径错误
  （`not_found` / `not_a_file`）。S2a 的"参数校验 → 解码器可用性 → 路径 / 容器"在 Windows 上
  体现为"参数 → 可用性 → 路径 → 容器候选"。
- Windows 前提：Windows 10/11 的 Media Foundation（N 版需安装 Media Feature Pack）；H.264 为
  系统内置，HEVC / AV1 需要已安装对应扩展；MKV / WebM 不在 Media Foundation 候选里，只由
  Shell 缩略图尝试，依赖系统已安装的缩略图处理程序（Web Media Extensions 或第三方扩展）；
  FLV 不在任何候选里。缺组件时能力表可能仍列出对应解码器，但具体文件按 `frame_unavailable`
  返回；如果 Shell 缩略图的 COM 初始化也失败，能力表只剩实际可用的项。
- 已知缺口与限制：
  - `.flv` 无解码器（`decoder_unavailable`）；VP9 / AV1 的 WebM 在未装 Web Media Extensions
    的机器上通常是 `frame_unavailable`。
  - 不处理旋转元数据（`MF_MT_VIDEO_ROTATION` / 容器 rotation），输出为解码器给出的存储方向；
    不做 HDR 色调映射；Shell 缩略图丢弃 alpha，且同一文件的多个 seek 返回同一张缩略图。
  - `media_foundation` 的 COM 调用（打开源、协商类型、`SetCurrentPosition`、`ReadSample`）是
    同步的，无法在调用中途抢占；`cancel` 与单 seek 时间预算在调用之间与读取循环里检查，
    Shell 路径在等待应答时按 50 ms 分片检查。客户端 30 秒总预算到点发 `cancel` 后，最坏要等
    当前阻塞调用返回。
  - 超过 8 GiB 的视频文件仍被 `open_media` 拒绝为 `too_large`；传给 MF / Shell 的是原始路径
    字符串（未加 `\\?\` 长路径前缀），超长路径能否打开未单独验证。
- 实测（Windows 11 26200，ffmpeg 生成 2 秒 640×360 测试片段，x64 release 构建）：

  | 样本 | 结果 | `decoder` | 备注 |
  | --- | --- | --- | --- |
  | H.264 MP4（`seeks=[10,3,1]`） | 成功 | `media_foundation` | `seek=1.0`（10 / 3 秒超出 2 秒时长，取不到帧） |
  | H.264 MOV / AVI、WMV2 WMV | 成功 | `media_foundation` | 各取 `seek=1.0` |
  | H.264 MKV | 成功 | `shell_thumbnail` | MF 不声明 MKV；本机 Shell 缩略图处理程序可用 |
  | VP9 WebM | `frame_unavailable` | （`shell_thumbnail` 候选） | 本机未装 Web Media Extensions |
  | H.264 FLV | `decoder_unavailable` | — | 能力表缺口 |
  | `kernel_session --expect-frame --no-generate` | 退出 0 | `media_foundation` | 真实 H.264 MP4 作为 `sample.mp4`；输出 640×360、`seek=1.0` |

  抽帧结果另用 ffmpeg 抽帧与 Pillow 对比过方向与颜色：正常方向的平均绝对差约 16–18，
  上下翻转约 41–42、BGR 交换约 87，说明两个解码器的行序与 RGB 字节序正确。

- 真实视频对拍补充（12 个本机 MP4，横 / 竖 / 方形、I/P/B 帧，样本不入仓）：合成测试片段
  未暴露的两处缺陷已在此轮修复：
  - JPEG 编码器的自然序下标曾把水平 / 垂直频率写反，编码出的每个 8×8 块整体转置；真实
    画面看起来像块状花屏。回归用例 `horizontal_frequencies_stay_in_row_zero` 锁定下标。
  - Media Foundation 的媒体时间线以首帧时间戳为起点（带编辑列表 / 负 DTS 的文件首帧不在
    0），按相对时间 seek 会整体落早 1–2 帧；现在先读首帧时间戳、用
    `target_on_timeline` 叠加后再定位，并跳过早于目标的样本。
  修复后与 FFmpeg 同目标时间的抽帧平均绝对差 0.5–5.1（JPEG 4:4:4 有损），12 个样本全部
  可解码。Windows Explorer 缩略图由 Shell 自行选择代表帧，不一定在 10% 时间点，有时选到
  片头 / 字幕或界面浮层，和按 seek 取帧不是同一语义；`extract_frame` 仍按 `seeks` 取帧，
  `shell_thumbnail` 只作为 MF 无候选时的回退。

## Linux 平台解码器（S6）

Linux 构建（`x86_64-unknown-linux-gnu`）在 `native/core/src/linux_decoder/` 注册一个解码器
`gstreamer`，只在运行时按 soname `dlopen` 系统库（`libgstreamer-1.0.so.0`、`libgstapp-1.0.so.0`、
`libgobject-2.0.so.0`），编译不要求 GStreamer 开发包，产物没有 GStreamer 的 `DT_NEEDED`
（`readelf -d` 实测只有 `libgcc_s.so.1` 与 `libc.so.6`）。方案选择**进程内动态加载**而不是
`gst-launch-1.0` 子进程：`extract_frame` 要按 `seeks` 顺序真正定位，`gst-launch-1.0` 没有 seek
能力；进程内 `playbin` + `appsink` 可直接用 `gst_element_seek_simple` 定位，帧仍按 RGB8 原始
像素交给 `finalize_frame`，没有临时文件与子进程清理问题。

- 管线：`gst_element_factory_make("playbin", ...)` 建源；`gst_parse_bin_from_description`
  建视频分支 `videoconvert ! video/x-raw,format=RGB ! appsink name=cubbysink max-buffers=1
  drop=true sync=false`；`g_object_set` 设 `uri`（`file://` + 百分号编码的绝对路径）、
  `video-sink`、`audio-sink`（`fakesink sync=false`，不接声音设备、不按实时时钟节拍）。不用
  `gst_parse_launch` 拼整条字符串：嵌套 `video-sink` 描述在单字符串里的引号规则与 `gst-launch`
  的 argv 解析不同，实测会静默得到缺 `appsink` 的部分管线。
- 取帧：每次 `decode_frame` 新建一条管线 → PAUSED 预滚（按 200 ms 分片等 async-done）→
  `gst_element_seek_simple(100ns, FLUSH | ACCURATE)` → PLAYING → `gst_app_sink_try_pull_sample`
  按 100 ms 分片等待（片间检查取消与单 seek 10 秒预算；`gst_app_sink_is_eos` 立即识别 EOS，
  超出时长的 seek 不空等）→ 从样本 caps 读宽高、从 buffer 提取 RGB 字节 → 丢样本、管线置
  NULL 并释放（`Pipeline` 的 `Drop` 覆盖提前返回 / 取消 / 超时）。行按 4 字节对齐时去填充
  （GStreamer 的 RGB 行跨度是 4 的倍数；实测 5×3 帧为 48 字节），紧排也接受；不认识的布局
  返回 `Ok(None)`。
- 错误语义：无可用解码器或容器没有候选 → `decoder_unavailable`；候选取不到帧（EOS、打不开、
  无视频流、编码插件缺失、布局不认识）→ `frame_unavailable`；取消 → `cancelled`；宽高超过
  8192 像素 → `too_large`；`max_width` / `quality` / JPEG / 2 MiB 上限仍走 `finalize_frame`。
- 探测与能力：`libgstreamer-1.0.so.0`、`libgstapp-1.0.so.0`、`libgobject-2.0.so.0` 都能
  `dlopen`（`RTLD_NOW`）、全部符号都能 `dlsym`、`gst_init` 成功、核心元素 `playbin`、
  `decodebin`、`videoconvert`、`appsink`、`fakesink` 都存在，才可用；容器逐个按解复用器工厂
  是否存在声明：

  | 容器 | 需要的解复用器 | Ubuntu 22.04 的包 |
  | --- | --- | --- |
  | `.mp4`、`.mov` | `qtdemux` | `gstreamer1.0-plugins-good` |
  | `.mkv`、`.webm` | `matroskademux` | `gstreamer1.0-plugins-good` |
  | `.avi` | `avidemux` | `gstreamer1.0-plugins-good` |
  | `.flv` | `flvdemux` | `gstreamer1.0-plugins-good` |
  | `.wmv` | `asfdemux` | `gstreamer1.0-plugins-ugly` |

  核心元素与 `appsink` 来自 `gstreamer1.0-plugins-base`；解码器插件不在探测阶段判断：
  H.264 由 `avdec_h264`（`gstreamer1.0-libav`）或系统其它 H.264 解码器提供；AVI / FLV 里的
  H.264 还需要 `h264parse`（`gstreamer1.0-plugins-bad`）。缺解码器时容器仍可能在能力表里，
  具体文件按 `frame_unavailable` 返回（与 Windows 缺 HEVC 扩展同语义）。
- 无 GStreamer / 缺核心元素：`decoders.video_frame` 为空数组，`extract_frame` 返回
  `decoder_unavailable`；解析、`parse_audio`、`probe_video`、`extract_cover` 不受影响
  （不链接 GStreamer，内核仍可启动）。部分插件缺失只裁剪能力表（缺解复用器 → 不声明该容器）。
- 运行时依赖与推荐安装（Ubuntu 22.04 / Debian 12，实测 GStreamer 1.20.3）：
  最小可用集合 `gstreamer1.0-plugins-base gstreamer1.0-plugins-good
  gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-libav`：核心元素 + 六个
  解复用器（含 `asfdemux`，7 个容器全部声明）；H.264（MP4/MOV/MKV/AVI/FLV/WMV）、VP8/VP9
  WebM 可解码（`avdec_h264`、`h264parse`、`vp9dec`、`avdec_wmv3`）。只装
  `base + good + libav` 时能力表有 6 个容器（无 `.wmv`），MP4/MOV/MKV/WebM 的 H.264/VP9
  可用，但 AVI / FLV 里的 H.264 因缺 `h264parse` 会 `frame_unavailable`。`gstreamer1.0-tools`
  只用于诊断（内核不调用 `gst-launch-1.0` / `gst-inspect-1.0`）。不静态自带 GStreamer 库或
  插件；打包产物只带内核二进制，运行环境决定能力。
- 环境与临时文件：CLI 在创建线程前调用 `decoder::prepare_platform_environment()`：Linux 上
  设置 `GST_REGISTRY=<临时目录>/cubby-kernel-gst-registry-<uid>-<pid>.bin` 与
  `GST_REGISTRY_UPDATE=no`（调用方已设置则不覆盖）；`server::run` 返回后
  `cleanup_platform_environment()` 删除该临时文件。每进程独立路径是为了让能力表反映**当前**
  安装的 GStreamer 插件：固定缓存会缓存插件清单，安装新插件后旧 registry 仍看不到（实测装
  `plugins-bad` 后旧文件里没有 `h264parse`，删掉重建才识别）。GStreamer 1.20 在 registry 文件
  不存在时仍会生成一次（写入该临时文件），之后不再更新；`~/.cache/gstreamer-1.0` 不会被写。
  启动代价：每进程首次探测重新扫描插件，本机 hello 实测约 0.74 秒（含进程启动与完整插件
  扫描）。异常退出（被杀）时临时文件可能残留，下次同 pid 启动会先删除同名文件。
- 验证（WSL Ubuntu 22.04，rustc/cargo 1.100.1，GStreamer 1.20.3，ffmpeg 4.4.2，`DISPLAY=`
  空值）：
  - `cargo fmt --check`、`cargo clippy --all-targets -- -D warnings`、`cargo test --locked`
    通过（Linux：core 单元 137、cli 单元 4、cli 集成 6）；
  - `tools/build_native.py` 与 `--check` 通过；`readelf -d native/bin/linux-x86_64/cubby-kernel`
    的 `NEEDED` 只有 `libgcc_s.so.1`、`libc.so.6`，`ldd` 无 GStreamer；
  - `kernel_session.py --samples <目录> --no-generate --expect-frame` 通过（真实 H.264
    `sample.mp4`，`extract_frame: frame 640x360 seek=1.0 decoder=gstreamer`，并发生效、cancel
    走 `cancelled`、shutdown 退出 0）；`seeks=[10,3,1]` 的 2 秒片段命中 `seek=1.0`；
    `max_width=320, quality=1` → 320×180，`max_width=0` → 原尺寸 640×360；
  - 真实容器（ffmpeg 生成的 2 秒 640×360 片段）：H.264 MP4/MOV/AVI/MKV/FLV、VP9 WebM、WMV2
    WMV 全部经 `gstreamer` 取帧成功；合成（非视频）`sample.mp4` → `frame_unavailable`，
    `.wav` → `decoder_unavailable`，缺失路径 → `not_found`；
  - 无 GStreamer 降级：临时移走 `libgstreamer-1.0.so.0` 与 `libgstapp-1.0.so.0` 后
    `kernel_session.py --no-generate --expect-no-decoder` 退出 0（`video_frame=[]`、抽帧
    `decoder_unavailable`、解析 / 封面仍通过），恢复后 `gstreamer` 重新列出；这只验证了
    「库缺失」路径，缺核心元素 / 缺解复用器的路径由单元测试与探测代码覆盖；
  - 方向与颜色：ffmpeg 参考帧与内核 JPEG 解码成原始 RGB 后，正常方向平均绝对差 5.5（同一
    seek 的帧选择差异与 JPEG 有损），上下翻转 40.4、BGR 交换 85.4。
  - 真实视频对拍（同样的 12 个本机 MP4，最终源码重建后）：与 FFmpeg 同一目标时间的抽帧
    平均绝对差通常 1.9–9.9，一个高运动场景为 26.1（未进一步归因）；画面无块状损坏，
    与 Windows 对拍的 JPEG 编码修复一致。
- 已知缺口与限制：
  - 旋转元数据（MP4/MOV 的 matrix / GStreamer 的 video-orientation）与 HDR 色调映射未处理；
    输出为解码器给出的存储方向与转换后的 SDR 像素（未用旋转样本验证）。
  - 不解析 `GstVideoMeta`：只接受紧排或行按 4 字节对齐的 RGB；其它行跨度或非 RGB caps 按
    `frame_unavailable`。
  - 解码器插件覆盖取决于系统安装（HEVC / AV1 / MPEG-2 等需对应插件）；`.wmv` 只在
    `asfdemux` 存在时声明；候选只来自上表 7 个协议视频扩展名。FLV 在 Windows 解码器上
    仍是缺口，在 Linux 上由 `flvdemux` 决定。
  - 音频被 `fakesink sync=false` 忽略（不播放、不占用声音设备）；需要显示系统的 sink 一概
    不用，无头环境可用。
  - `gst_init` 是进程级且只调用一次；探测失败（例如库缺失）后即使运行中安装 GStreamer，
    `is_available` 也保持 `false`，需要重启内核进程（S3 的崩溃 / 重置路径会重启）。
  - 启动插件扫描约 0.74 秒（hello 前）；为换取新插件即时可见而不用持久 registry 缓存。
  - 本地真实验证覆盖 WSL Ubuntu 22.04 + GStreamer 1.20.3 与 Docker Ubuntu 24.04 +
    GStreamer 1.24.2；Debian 12 / GStreamer 1.22 由 CI 的 with-gstreamer 作业覆盖（已通过）。
    Windows 上做过 `cargo check --target x86_64-unknown-linux-gnu`（不链接）。

## 平台缓存行为与只读边界

- 媒体文件只读：内核不写媒体文件、索引、数据库或用户状态；解析与抽帧不落盘任何派生
  数据（缓存、封面世代与索引由 Python 侧持有）。
- 平台库会写系统缓存：Windows 的 Shell 缩略图使用系统级缩略图缓存；Media Foundation 可能
  写其自身缓存，硬件解码路径还会由显卡驱动写缓存。Linux 的 GStreamer registry 指向每进程
  独立的临时文件并在退出前删除（见「Linux 平台解码器（S6）」），不写 `~/.cache/gstreamer-1.0`。
  Windows 二进制经 `windows` crate 链接到系统导入库（Media Foundation、Shell、GDI、COM 的
  DLL 仍在运行时加载）；Linux 二进制的动态依赖只有 libc / libgcc（GStreamer 库与插件全部
  运行时 `dlopen`）；都不静态接入第三方解码库。本仓库文档不宣称"系统无写入"。
- 内核不依赖窗口系统；Linux 无头环境以 `DISPLAY=` 空值运行协议会话（S6 已按此验证）。

## 资源与负载上限

阈值集中在 `native/core/src/limits.rs`，依据见 [BENCHMARKS.md](BENCHMARKS.md) 的阈值表：
控制行 1 MiB、单行 24 MiB、封面 16 MiB、帧 2 MiB、单边 8192 像素、单 seek 10 秒、
音频文件 256 MiB、视频文件 8 GiB、ID3v2 标签 64 MiB、FLAC 单块 32 MiB、WAV `LIST` 4 MiB、
MP4 `moov` 64 MiB、顶层盒 4096、盒嵌套 12 层、解析循环 10 万次、Ogg 单包 16 MiB、
APEv2 标签 32 MiB、ASF 描述对象 16 MiB、ASF 对象嵌套 4 层、FLV 脚本标签 4 MiB、
EBML 字符串 1 KiB、短请求池 4、抽帧池 2、图像缩略图池 6。
图像缩略图池的 6 是上限，运行时取 `min(6, 可用并行度)`；每个 worker 最坏可解码 1 亿像素
（原始 RGBA 约 400 MiB，叠加解码/转换临时缓冲可达 GiB 级），6 并发最坏瞬时内存可达数 GiB。
该值来自 32 线程开发机基准，不是低配设备承诺；内存受限设备应下调 `IMAGE_POOL_WORKERS`
或收紧 `MAX_DECODE_PIXELS`。

## crate 选型与许可

- 直接依赖：
  - `cubby-kernel-core`：`serde`（`derive`）、`serde_json`、`base64`，以及仅在 Windows 目标启用的
    `windows`（0.101，Microsoft，MIT OR Apache-2.0）。`windows` 拉入 10 个同许可的传递 crate
    （`windows-core`、`windows-collections`、`windows-future`、`windows-link`、`windows-numerics`、
    `windows-reference`、`windows-result`、`windows-strings`、`windows-threading`、`windows-time`）。
  - `cubby-image`：`image` 0.25.10（MIT OR Apache-2.0，仅开 `jpeg`、`png`、`gif`、`bmp`、`webp`、
    `ico`）、`zune-jpeg` 0.5.17（MIT OR Apache-2.0，与 `image` 已锁定的版本相同，用于 JPEG
    缩略图 reduced-IDCT 缩放解码）、`fast_image_resize` 6.2.0（MIT OR Apache-2.0）、
    `imagesize` 0.15.0（MIT，仅开 `jpeg`、`png`、`gif`、`bmp`、`webp`）、`webp-animation`
    0.10.0（MIT OR Apache-2.0，启用 `static`，经 `libwebp-sys2` 0.2.0 / 0.1.11 静态编入
    libwebp C 源码，BSD-3-Clause）、`jpeg-encoder` 0.7.1（`(MIT OR Apache-2.0) AND IJG`，
    启用 `simd`，用于 JPEG 缩略图编码）、`png` 0.18.1（MIT OR Apache-2.0，与 `image`
    锁定的同版本，直接用于 PNG 缩略图解码/编码）、`libwebp-sys2` 0.2.0（BSD-3-Clause，
    启用 `static` 与 `0_5`，直接调用静态 libwebp 的单帧有损编码）与 `bytemuck` 1.25.2
    （Zlib OR Apache-2.0 OR MIT，用于灰度 16-bit 缓冲的切片转换）；后三个及其许可原本已在依赖树
    与清单中，只有 `jpeg-encoder` 是新增第三方 crate。
  - `Cargo.lock` 现锁定 65 个第三方 crate（原有 23 个 + 图像能力 42 个；其中 M0 为 41 个，
    缩略图编码优化新增 `jpeg-encoder` 1 个）。S2b 补齐 12 种格式
    时未新增 crate（各容器解析器为仓库内自写实现）；S5 只为 Windows 平台解码新增 `windows`
    及其传递依赖；S6 的 Linux 解码器未新增 crate（只用 std 与系统 `libdl` 做
    `dlopen`/`dlsym`，GStreamer 库与插件在运行时按系统安装加载），不引任何自带视频解码器的 crate。
- Windows 解码只用 `windows` crate 的 Win32 绑定（Media Foundation、`IShellItemImageFactory`、
  GDI、COM），许可文本在 `licenses/rust/windows*/`；非 Windows 目标不编译这些代码与依赖。
  Linux 解码不引入新许可文本（`libdl` 是 glibc 的一部分，GStreamer 由运行环境提供、不随产物
  分发）。
- 不引任何自带视频解码器的 crate、不引视频编解码 SDK；平台视频抽帧仍走系统解码器；
  图像库只处理静态图与动画图像。各媒体容器格式按规范自写解析。
- 许可清单一律并入仓库根 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)（单一
  来源，不在此维护第二份）；每个 crate 的许可全文放在 `licenses/rust/<crate>-<version>/`，
  说明见 [licenses/rust/README.md](../licenses/rust/README.md)。新增 crate 前先过许可与体积
  评估，并同步许可文本、`THIRD_PARTY_NOTICES.md` 与本节的清单。

## 平台键与产物位置

- 平台键与仓库内相对路径的唯一实现是 `shell/backend/native_platform.py`：
  `windows-x86_64` → `native/bin/windows-x86_64/cubby-kernel.exe`；`linux-x86_64` →
  `native/bin/linux-x86_64/cubby-kernel`；其它组合抛 `PlatformKeyError`。
  `native/cli` 的 `hello.platform` 输出同一组键（`windows-x86_64` / `linux-x86_64`；
  非这两个目标的构建输出 `unsupported`，不属于发布范围）。
- `native/bin/` 与 `native/target/` 不入库；`native/Cargo.lock`、`licenses/rust/`、
  `native/BENCHMARKS.md` 与本文档入库。`native/target/` 不进打包收集范围，打包只收
  `native/bin/<platform-key>/` 这一层。
- 二进制放仓库根 `native/` 而不是 `res/`（`/res/*` 是免令牌静态路由，见
  `shell/backend/file_server.py` 的开放式端点）；内核二进制不是秘密，`/res` 的取舍只
  解决免令牌问题。
- Windows 二进制以 console 子系统构建（不设 `windows_subsystem = "windows"`），由壳侧
  用 `CREATE_NO_WINDOW` 隐藏控制台；`CREATE_NEW_PROCESS_GROUP` 只作附加标志，`cwd` 由
  壳侧固定为系统临时目录、`stdin`/`stdout`/`stderr` 为二进制管道（S3 落地，本仓库不
  在 Rust 侧设置这些进程属性）。

## 原生后端定位与图像能力（库与 C ABI 已实装，Python 接线待做）

Cubby 的后端由 Python 与 Rust 两个并列的后端构成，不是“Python 主后端 + 若干原生解析
小部件”。Python 后端负责插件宿主与业务编排：Flask 路由、插件加载、设置与用户配置、
目录与数据生命周期、跨插件契约。Rust 原生后端负责偏向内核的工作：格式解析、媒体解码
与编码、图像处理、批量计算，以及这些计算产生的派生数据与大块内存的持有。

前文描述的 `cubby-kernel` v1——只读媒体文件、只经 stdin/stdout 说 JSON 行协议、不持有
用户状态与缓存——是协议 v1 这一阶段的服务边界，不是 Rust 的职责上限。后续原生能力可以
持有缓存与内存；数据放哪一侧由所有权与性能决定。形态保持“一个共享原生核心，多种承载”：
桌面为 sidecar 进程，Android 为进程内原生库（`native/image-ffi` 的 C ABI `cdylib`）；
共享 Python ctypes 适配层 `shell/backend/image_native.py` 在桌面随包加载
`cubby_image_ffi.dll`/`libcubby_image_ffi.so`、在 Android 加载 `libcubby_image.so`，
不按插件各自启动原生进程。桌面 `image_thumbnail` 的 sidecar 协议路径继续保留且协议不扩展。

### 图像能力（运行时已完全移出 Pillow）

需要替换的运行时调用点：

| 调用点 | 需要的能力 |
| --- | --- |
| `shell/backend/thumb_cache.py` | 多格式解码、等比缩小、按源格式或统一格式编码 JPEG/PNG/WebP |
| `plugins/image-viewer/backend/thumbs.py` | 仅读文件头取宽高；旧兼容入口的 300px 缩略图复用同一管线 |
| `plugins/image-cleaner/backend/hashes.py` | 解码、转灰度、缩到 9×8、相邻像素比较得到 dHash |
| `plugins/pixiv-sync/backend/pixiv_sync/gif_convert.py` | 多帧 GIF 解码（逐帧时长、循环次数），编码无损动画 WebP |
| `plugins/pixiv-sync/backend/pixiv_sync/ugoira.py` | zip 内 PNG 帧解码转 RGB，编码有损动画 WebP，带帧时长、循环与帧数/像素上限 |
| `plugins/manga-library/backend/libs/jm_mini.py` | 解码、转 RGB、按条带公式重排行、编码 JPEG |

状态：`native/image` 的六类图像能力（缩略图、尺寸、dHash、GIF→无损 WebP、ugoira 帧序列→
有损 WebP、漫画条带重排）与 `native/image-ffi` 的稳定 C ABI 已通过独立评审、主机 ctypes
冒烟与 Android 交叉编译。Python 侧统一经 `shell/backend/image_native.py` 调用：桌面随包
动态库由 `tools/build_native.py` 复制到 `native/bin/<platform-key>/` 并由打包收集；
Android 由 Chaquopy 加载 `libcubby_image.so`。`thumb_cache` 默认生成器、image-viewer 尺寸与
旧散文件缩略图、image-cleaner dHash、pixiv-sync GIF/ugoira、manga-library 条带重排及
pixiv 清理脚本均已移除 Pillow 运行时调用或改为纯标准库；桌面 `ThumbCache` 删除 Pillow
回退（`THUMBNAIL_RENDER_VERSION=2`），`DHASH_VERSION=4`（正式旧版 v2 与中间 Pillow/Rust
混用阶段可能写入的 v3 缓存全部失效）。`main.py` 的 Linux 窗口图标
直接使用仓库 `res/brand/png/cubby-blue-256.png`（冻结时在 `_MEIPASS` 下查找），不再在运行时
转码或写用户配置目录。桌面 JSON 协议仍只有 `image_thumbnail` 一个图像方法，未扩展。
Pillow 仅保留在 `requirements-dev.txt` 供开发/测试夹具与对拍 oracle，不进 `requirements.txt`、
安装包、APK、`HIDDEN_IMPORTS` 或运行时许可清单；`tests/test_no_pillow_runtime.py` 以 AST
与屏蔽 PIL 导入的子进程动态校验阻断回退。

选型（2026-12-20 调研，版本以实施时入库的锁定值为准）：

| 需求 | crate | 版本 | 许可 | 说明 |
| --- | --- | --- | --- | --- |
| 通用解码与部分编码 | `image` | 0.25.10 | MIT OR Apache-2.0 | 关闭默认特性，只开 `jpeg`、`png`、`gif`、`bmp`、`webp`、`ico`，避免 AVIF/EXR 等重依赖；JPEG 解码走 `zune-jpeg`，GIF 支持多帧，WebP 走 `image-webp` |
| WebP 静图有损/无损编解码 | `image-webp` | 0.2.5 | MIT OR Apache-2.0 | 随 `image` 的 `webp` 特性引入，纯 Rust；解码覆盖有损/无损/alpha/动画，**不编码动画** |
| 动画 WebP 编码（无损与有损） | `webp-animation` | 0.10.0 | MIT OR Apache-2.0 | 经 `libwebp-sys2` 0.2.0（BSD-3-Clause）封装 libwebp；帧时间戳、循环、无损/有损与质量可配；启用 `static` 编入内置 libwebp，是这组选型唯一的 C 依赖 |
| JPEG 缩略图编码 | `jpeg-encoder` | 0.7.1 | (MIT OR Apache-2.0) AND IJG | 纯 Rust；仅用于 `cubby-image` 的 JPEG 缩略图：baseline、4:2:0（平均色度下采样）、optimized Huffman、`simd` 运行期 AVX2；IJG 附加条款原文见 `licenses/rust/jpeg-encoder-0.7.1/LICENSE-IJG`，经用户明确确认接受；`native/core/src/jpeg.rs` 抽帧仍用自写 4:4:4 编码器，`native/image/src/strips.rs` 条带重排用 `image` 自带的 4:4:4/标准 Huffman 编码器 |
| PNG 缩略图解码/编码 | `png` | 0.18.1 | MIT OR Apache-2.0 | 与 `image` 已锁定的版本相同，在 `cubby-image` 直接声明；灰度保留 8/16-bit，RGB/RGBA 16-bit 缩略图降 8-bit，调色板索引原生最近邻并保留 tRNS，压缩级可配，避免低 bit-depth 或调色板 PNG 被展开成 8-bit RGBA/RGB |
| SIMD 缩放 | `fast_image_resize` | 6.2.0 | MIT OR Apache-2.0 | 多种像素类型与重采样核，x86 上使用 SIMD；要求 Rust 1.87+ |
| 只读文件头尺寸 | `imagesize` | 0.15.0 | MIT | 按格式裁剪特性到 jpeg/png/gif/bmp/webp，不解码整图 |
| dHash | 仓库内 `native/image/src/hash.rs` | — | — | 不引 `imagehash`：0.3.0 会再引入旧版 `image` 0.24；只保留 `image` 解码、`fast_image_resize` 缩放与 64 次相邻比较的业务逻辑 |

`jpeg-encoder` 的许可声明是 `(MIT OR Apache-2.0) AND IJG`；用户明确确认接受该 IJG 条款后，
仅将 `cubby-image` 的 JPEG 缩略图编码切到它（4:2:0、优化 Huffman、baseline；progressive
在本机四图小样本上反而比 baseline 增大，未启用）。`native/core/src/jpeg.rs` 的抽帧 JPEG
编码仍是仓库内自写的 4:4:4 基线实现；`native/image/src/strips.rs` 的漫画条带重排恢复
`image` crate 的 `JpegEncoder`（4:4:4、baseline、标准 Huffman），两者都不使用
`jpeg-encoder`，该 crate 只用于缩略图。
`mozjpeg`、`turbojpeg` 一类绑定仍未选用。`img_hash` 停更且锁定旧版 `image`；
`rosetta-squint-hash` 很新、使用量极小，不作为基础依赖。不手写任何解码器、编码器或插值核；
留在仓库内的只有业务语义：dHash 的相邻比较、漫画条带的坐标计算、缓存与失效规则。

### 可复用的原生资产

平台视频解码器（Windows Media Foundation / Shell 缩略图、Linux GStreamer）不直接用于
静态图像：可用性取决于机器上的解码器或插件、不覆盖动画 GIF/WebP 逐帧解码、Android
没有这些库。可复用的是它们的分层：解码器只产出原始像素，变换与编码走公共路径。
`RawFrame`/`EncodedFrame` 契约、`finalize_frame` 的缩放、质量映射与字节上限、
`DecodeContext` 的取消与超时检查点、`path_guard.rs` 与 `limits.rs` 的输入和资源边界、
`server.rs` 的并发与单写者语义都可直接复用。长期方向是视频首帧与图片缩略图统一到
“原始像素 → 缩放/灰度/编码 → 字节”的管线；视频输出属冻结的 v1 契约，只在经过对拍、
确认不破坏现有语义后才迁移。

### 落点、所有权与 Android

- `native/image` 库 crate（不依赖协议层）承载文件头尺寸、解码适配、缩略图、dHash、
  流式动画 WebP 编码（GIF 无损/ugoira 有损不透明）与条带重排，资源上限通过 `ImageLimits`
  按调用传入（`DESKTOP` 保持桌面缩略图协议与解码/缩略图/条带阈值，动画输出上限有意由旧实现
  复用缩略图的 8 MiB 改为独立 64 MiB，覆盖旧 Pillow 可转换的约 17.6 MB 大型 GIF；`MOBILE`
  为 Android 保守预算且动画输出保持 8 MiB）；桌面 JSON 协议不追加
  方法，`image_thumbnail` 仍经 sidecar 使用该库。独立 crate
`native/image-ffi`（包名 `cubby-image-ffi`，库名 `cubby_image_ffi`，`cdylib`+`rlib`）把六类
  操作暴露为稳定 C ABI，不依赖 `cubby-kernel-core`、不带 GStreamer/Windows 解码器，由
  Python ctypes 或 Kotlin JNI 进程内加载（Android 脚本把 Cargo 产物
  `libcubby_image_ffi.so` 复制为 `native/bin/android/<abi>/libcubby_image.so`）；`libwebp`
  由 NDK clang 静态编译。`native/cli`
  不依赖 `image-ffi`。
- 缓存与内存遵守“同一份数据只有一个写入者”：派生、可重建、计算密集的缓存（缩略图
  字节、dHash 条目、图像尺寸元数据）适合归 Rust 持有；插件配置与业务对象留 Python；
  持久共享状态用单一写入者。迁移先走“Rust 计算返回字节、Python 现有缓存不动”，基准
  证明全量物化是瓶颈后再把缓存所有权交 Rust，不做双写。
- 验证：真实语料对拍（渐进式 JPEG、CMYK、EXIF 方向、隔行与 16 位 PNG、透明图、
  有损/无损/动画 WebP、带 disposal 的 GIF、截断与超大样本）；dHash 不假设逐位一致；
  以 `tests/test_no_pillow_runtime.py` 和屏蔽 PIL 导入的子进程验证运行时无 Pillow 依赖；
  新增 crate 按 `native/AGENTS.md` 登记许可
  文本与 `THIRD_PARTY_NOTICES.md`；基准先证明功能等价再写入 `native/BENCHMARKS.md`。

### 里程碑

M0 选型验证（真实样本的解码成功率、输出与许可）→ M1 文件头尺寸与 dHash → M2 缩略图 →
M3 动画 WebP 与漫画条带，运行时不再导入 Pillow → M4 Android 交叉编译与真机验证 →
M5（可选，按基准）缓存归 Rust。完整设计稿（背景、取舍与待定项）在本地的
`.dsh/native-kernel-design.md`「下一阶段」一节，设计稿不入库。

### M0 试验状态（2026-12-20）

已新增 `native/image` 库 crate（包名 `cubby-image`，workspace 成员）与试验入口
`native/image/examples/probe.rs`，cargo 单元与集成测试 7 项通过。用 Pillow 生成的
15 个样本核对：文件头尺寸 15/15 一致；dHash 逐位一致 1/15，其余汉明距离 1–4；缩略图
尺寸全部一致，与 Pillow 结果的平均绝对差 0.3–3.0（0–255 标度）；GIF 转无损 WebP 的
帧数、循环次数、逐帧时长与首帧像素均一致；条带重排输出可正常解码。

图像库上限集中在 `native/image/src/limits.rs`，全部由 `ImageLimits` 按调用传入、无全局
可变状态：桌面默认 `DESKTOP` 保持单边 32768 像素、解码总像素 1 亿、缩略图输出 8 MiB、
条带输出 8 MiB、动画 2000 帧与累计 4 亿像素、源文件 512 MiB 与单帧压缩输入 64 MiB；
**动画输出上限从旧实现复用缩略图的 8 MiB 有意改为独立 64 MiB**（16 MiB 曾使旧 Pillow
桌面路径可转换的约 17.6 MB 大型 GIF 失败，提高到 64 MiB；移动端保持 8 MiB；桌面 JSON
协议只暴露 `image_thumbnail`，不暴露动画路径，因此桌面协议行为不变）。动画输出上限是
`Encoder::finalize` 之后的编码后检查，不是峰值内存上限：编码器内部累计已编码帧数据，
输出还会再复制一份。移动端建议 `MOBILE` 为单边 16384、解码 4000 万像素、缩略图 4 MiB、
条带 6 MiB、动画 1000 帧/1.2 亿累计像素/输出 8 MiB、单帧 32 MiB、源文件 256 MiB；ugoira
帧路径只按 `max_animation_frame_bytes` 逐帧约束，不使用 `max_file_bytes`。
`native/image-ffi` 的 C ABI 在 `limits=NULL` 时按目标选择默认（`target_os="android"` 用
`MOBILE`，其余用 `DESKTOP`）。M0 新增 41 个第三方 crate，后续缩略图编码优化新增
`jpeg-encoder` 0.7.1（`Cargo.lock` 现共 65 个第三方 crate，本次新增的 `cubby-image-ffi`
只用已有依赖、未新增 crate），许可文本与两张清单表已同步；其中 `jpeg-encoder` 的 IJG
条款经用户明确确认，原文在 `licenses/rust/jpeg-encoder-0.7.1/`。

## 步骤取舍与未做事项

- S6 原生侧已完成（Linux GStreamer 运行时动态加载、能力探测、容器矩阵与真实抽帧验证）；
  S4 适配层与 S5 插件侧（`cover_generator`、后台预热、封面世代）也已合入。Android 进程内
  图像库 C ABI 与 aarch64/x86_64 ELF 产物已实装并通过交叉编译校验；Python/Android 壳接线与
  真机加载未完成。性能基准（Linux 冷启动含 GStreamer 插件扫描、各容器
  抽帧耗时）由 S8 写入 `native/BENCHMARKS.md` 的对应段落，
  本 README 的 Linux 段只记录本机一次性实测数据。
- S2b 未做性能基准；冷启动、解析耗时、内存与抽帧基准由 S8 的基准工具写入
  `native/BENCHMARKS.md`（当前只记录阈值与依据）。
- S2b 未接入 Python 生产代码（S4 做适配层与能力表采用）；16 MiB 超大封面的
  `too_large` 预期差异、真实媒体库逐文件对拍与白名单由 S4/S8 的 `kernel_parity.py` 记录。
- 各格式的标签覆盖范围见上表与「已知缺口」；能力矩阵与实现的一致性由
  `matrix_tests.rs` 自检，真实样本不入仓。
