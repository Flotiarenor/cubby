# 原生内核（Rust sidecar）

`cubby-kernel` 是壳自有的共享 sidecar：解析音频标签 / 时长、内嵌封面、视频信息与
（S5 起的）平台抽帧。它只读媒体文件、只经 stdin/stdout 说 JSON 行协议（v1），
不持有用户状态与缓存。子系统约定与阅读路径见 [AGENTS.md](AGENTS.md)；基准与资源
上限的阈值与依据见 [BENCHMARKS.md](BENCHMARKS.md)。

本文件按 S2b 完成时的实际状态编写：完整能力矩阵（10 种音频扩展名 + 7 种视频扩展名、
5 种内嵌封面、`decoders.video_frame` 仍为空数组）；尚无 Python 生产代码接入。后续步骤
在各自段落后追加，不推翻已冻结的协议与 trait。

## 目录

```
native/
├── Cargo.toml            # workspace：成员 core 与 cli
├── Cargo.lock            # 入库；构建与发布统一 --locked
├── rust-toolchain.toml   # 只固定 channel 与 components（rustfmt、clippy）
├── core/                 # cubby-kernel-core：库（协议、解析、抽帧公共路径、解码器 trait）
├── cli/                  # cubby-kernel-cli：二进制 cubby-kernel 的协议循环与进程入口
├── bin/                  # 构建产物复制目标（.gitignore；由 tools/build_native.py 写）
├── target/               # cargo 输出（.gitignore）
├── BENCHMARKS.md         # 分段骨架：S2a / S4 / S5 / S8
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

`rustup` 只承担按 `rust-toolchain.toml` 取工具链与补目标；当前构建与测试只针对宿主
x86_64 目标（Windows 的 `x86_64-pc-windows-msvc`、Linux 的 `x86_64-unknown-linux-gnu`），
由宿主工具链默认携带。CI 若需要显式声明，按 job 的平台执行
`rustup target add x86_64-pc-windows-msvc` 或 `rustup target add x86_64-unknown-linux-gnu`；
不做交叉编译。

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
- `--version` 固定输出 `<semver> (protocol <major>.<minor>)`，例如 `0.1.0 (protocol 1.0)`；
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
  `shell.backend`，只用标准库。

## 协议与进程行为

- 线路：stdin/stdout 每行一个 UTF-8 JSON 对象；stdout 只由单写者逐行写出并 flush；
  人类日志只写 stderr（库代码不向 stdout 打印）。启动第一行是 `hello` 事件。
- 方法集与错误码按设计稿 v1 冻结：`capabilities`、`parse_audio`、`probe_video`、
  `extract_cover`、`extract_frame`、`cancel`、`shutdown` + `hello` 事件；错误码
  `bad_request`、`not_found`、`not_a_file`、`io`、`unsupported_format`、`parse_failed`、
  `decoder_unavailable`、`frame_unavailable`、`too_large`、`unknown_method`、`cancelled`、
  `internal`。
- 线程模型：独立 stdin 读线程按 1 MiB 行上限切分（行长超限时丢弃到换行，只保留前缀
  里的 id 回 `too_large`）；分发线程即时处理 `cancel`（查在途表点亮取消标志）；短请求池
  （4 个 worker）执行 `capabilities`/`parse_audio`/`probe_video`/`extract_cover`，抽帧池
  （2 个 worker）执行 `extract_frame`；响应由 worker 在互斥锁内整行写 stdout。
- 取消：目标请求以 `cancelled` 结束；目标已完成或 id 不存在时 `cancel` 仍返回
  `ok:true`。`shutdown` 先写应答，再取消在途请求，最多等 0.5 秒后以退出码 0 退出；stdin
  EOF 时取消在途请求，最多等 2 秒收尾后以退出码 0 退出。
- 响应写出前检查编码后长度，超过 24 MiB 单行上限时改写为同 id 的 `too_large` 错误行。
  16 MiB 封面的 base64 约 22.4 MiB，落在单行上限内。
- `extract_frame` 的参数校验（`seeks` 非空、有限、非负、最多 8 项；`quality` 1–31、
  默认 3；`max_width` 0–4096、默认 640）先于解码器可用性判定；S2a/S2b 注册表为空，
  任何参数合法的 `extract_frame` 都返回 `decoder_unavailable`。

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
| `extract_frame` | 任意（S2b 仍无解码器）：参数校验通过后固定 `decoder_unavailable`；trait 与注册表已冻结，S5/S6 注册实现 |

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
- 平台解码器：`decoders.video_frame` 在 S2b 仍为空数组；S2a/S2b 二进制不链接任何平台
  解码库，S5/S6 再按平台注册实现（Windows Media Foundation / Shell 缩略图，Linux 运行时
  按需加载 GStreamer，解码器名 `gstreamer`）。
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
- S2a/S2b 不注册任何解码器；S5（Windows：Media Foundation 取帧，Shell 缩略图作为内核内
  次级尝试）与 S6（Linux：GStreamer 运行时按需加载，解码器名 `gstreamer`）各自实现 trait
  并注册，`capabilities` 每次重新调用 `is_available` 探测。

## 平台缓存行为与只读边界

- 媒体文件只读：内核不写媒体文件、索引、数据库或用户状态；解析与抽帧不落盘任何派生
  数据（缓存、封面世代与索引由 Python 侧持有）。
- 平台库会写系统缓存：Windows 的 Shell 缩略图使用系统级缩略图缓存；Linux 的 GStreamer
  registry 指向临时目录并关闭更新（S6 落地）。（S5/S6 的运行时依赖与静态自带项在对应
  段落补记。）S2a/S2b 的二进制不链接任何平台解码库，因此当前不会写系统缓存；本仓库
  文档不宣称"系统无写入"。
- 内核不依赖窗口系统；Linux 无头环境以 `DISPLAY=` 空值运行协议会话（S6 验收）。

## 资源与负载上限

阈值集中在 `native/core/src/limits.rs`，依据见 [BENCHMARKS.md](BENCHMARKS.md) 的阈值表：
控制行 1 MiB、单行 24 MiB、封面 16 MiB、帧 2 MiB、单边 8192 像素、单 seek 10 秒、
音频文件 256 MiB、视频文件 8 GiB、ID3v2 标签 64 MiB、FLAC 单块 32 MiB、WAV `LIST` 4 MiB、
MP4 `moov` 64 MiB、顶层盒 4096、盒嵌套 12 层、解析循环 10 万次、Ogg 单包 16 MiB、
APEv2 标签 32 MiB、ASF 描述对象 16 MiB、ASF 对象嵌套 4 层、FLV 脚本标签 4 MiB、
EBML 字符串 1 KiB、短请求池 4、抽帧池 2。

## crate 选型与许可

- 依赖只有三个直接 crate（均 MIT 或 Apache-2.0 或二者兼有）：
  `serde`（`derive`）、`serde_json`、`base64`。`Cargo.lock` 锁定 12 个第三方 crate
  （含 `serde_derive` 的构建期依赖 `proc-macro2`、`quote`、`syn`、`unicode-ident`，
  `serde_json` 的 `itoa`、`memchr`、`zmij`，以及 `serde_core`）。S2b 补齐 12 种格式时
  **未新增任何 crate**（各容器解析器为仓库内自写实现）。
- 不引任何自带视频解码器的 crate、不引编解码 SDK；JPEG 编码自写；不参考 mutagen 源码，
  各格式按容器规范独立实现。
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

## 步骤取舍与未做事项

- S2b 未做性能基准；冷启动、解析耗时、内存与 ffmpeg 对比由 S8 的基准工具写入
  `native/BENCHMARKS.md`（当前只记录阈值与依据）。
- S2b 未接入 Python 生产代码（S4 做适配层与能力表采用）；16 MiB 超大封面的
  `too_large` 预期差异、真实媒体库逐文件对拍与白名单由 S4/S8 的 `kernel_parity.py` 记录。
- 各格式的标签覆盖范围见上表与「已知缺口」；能力矩阵与实现的一致性由
  `matrix_tests.rs` 自检，真实样本不入仓。
