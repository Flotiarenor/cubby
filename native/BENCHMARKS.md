# 原生内核：资源阈值与基准记录

本文件收集两类可复核数据：**阈值与依据**（S2a 起确定，改 `native/core/src/limits.rs`
时同步改这里）与**实测基准**（S4 起按步骤填入，S8 由 `tools/debug/kernel_bench.py`
生成最终数据）。未填的段落写「待填」并注明由哪一步、哪个工具产出，不写估计值冒充实测。

## 阈值与依据（S2a 起，S2b 增补）

协议层的分级上限与设计稿 v1 冻结值一致；其余是内核侧实现阈值。所有常量都定义在
`native/core/src/limits.rs`，解析器与抽帧路径引用同一组常量。

| 项 | 阈值 | 依据 |
| --- | --- | --- |
| 控制请求行（stdin 一行） | 1 MiB | 请求只携带路径与少量参数，1 MiB 足够且能挡住把大负载塞进请求；超限行由内核丢弃并（能识别 id 时）回 `too_large` |
| 响应行（stdout 一行，不含换行） | 24 MiB | 协议单行上限；16 MiB 封面 base64 约 22.37 MiB + JSON 包装，仍落在上限内；编码后超限由内核改写为 `too_large` 错误行，绝不写出超长行 |
| 内嵌封面（解码后字节） | 16 MiB | 保留现有高分辨率内嵌封面行为；v1 不做缩放 / 转码，超限返回 `too_large` |
| 抽帧结果（编码后字节） | 2 MiB | 640 宽 JPEG 的合理上限；更大的帧由 `max_width` / `quality` 控制，超限返回 `too_large` |
| 单边像素 | 8192 | 内存与解码时间护栏；解码器在返回前用 `validate_raw_frame` 校验 |
| 单 seek 时间预算 | 10 秒 | 设计稿 v1 的单 seek 上限；`DecodeContext` 提供检查点，超时按该 seek 未取到可用帧处理（继续下一个 seek） |
| `extract_frame` 总预算 | 30 秒（客户端） | 设计稿 v1；由 Python 客户端计时并在超时后 `cancel`，内核不重复计时 |
| `seeks` | 非空、有限、非负、最多 8 项 | 与设计稿 v1 一致；Python 侧 `seek_positions` 最多给 3 个位置 |
| `quality` | 1–31，默认 3 | 对齐 ffmpeg `-q:v` 的量纲；映射到 JPEG 质量 `100 - (quality - 1) * 3`（默认 3 → 94），只保证"数值越小质量越高"，不承诺逐字节一致 |
| `max_width` | 0–4096，默认 640；0 表示原始尺寸 | 设计稿 v1；`finalize_frame` 等比缩小并保持宽高比 |
| 音频解析 / 音频封面单文件 | 256 MiB | 音频远小于此；挡住被当作音频解析的巨型文件与路径型误配 |
| 视频探测 / MP4 封面单文件 | 8 GiB | 常见影片体积在几 GiB 内；解析只按盒长度跳过 `mdat`，不读整文件 |
| ID3v2 标签 | 64 MiB | 标签整体读入内存解析；16 MiB 封面 + 常见标签远小于此，超限返回 `too_large` |
| ID3v2 文本帧 | 1 MiB | 文本标签异常上限；超大的文本帧被跳过而不是让整个文件失败 |
| FLAC 元数据块 | 32 MiB | 单块读入上限；`PICTURE` 块长度只有 24 位（最大 16 MiB - 1），因此 FLAC 内嵌封面不会触发 16 MiB 的 `too_large`（`flac.rs` 有编译期断言钉住这条依赖） |
| WAV `LIST` 块 | 4 MiB | 只读 `INFO` 子块；超出部分不解析（标签在块开头） |
| MP4 `moov` 盒 | 64 MiB | 元数据与内嵌封面在 `moov` 内；大 `mdat` 只跳过不读 |
| MP4 顶层盒个数 | 4096 | 防止畸形文件把顶层扫描拖成无限循环 |
| MP4 盒嵌套深度 | 12 | 只进入已知容器（`trak`/`mdia`/`minf`/`stbl`/`udta`/`meta`/`ilst`），限制递归深度 |
| 解析器单文件循环次数 | 100000 | ID3 帧、FLAC 块、MP4 盒、Ogg 页、EBML 元素、ASF 对象、RIFF 块与解析器内部循环的迭代护栏，防止死循环式畸形输入 |
| Ogg 单个逻辑包 | 16 MiB | Vorbis comment 包 / OpusTags 包跨页拼装的读取上限；超过返回 `too_large`（识别头与注释头远小于此） |
| APEv2 标签（`.ape` / `.wv` 末尾） | 32 MiB | 整段读入内存解析；超过时**忽略该标签**（`title`/`artist` 等为 `null`，时长仍解析），不为此类格式读入超大内嵌封面（`.ape`/`.wv` 不在 `embedded_cover`） |
| ASF 描述对象（Content / Extended Content Description、Metadata、Metadata Library） | 16 MiB | 单个描述对象读入上限；超过时跳过该对象，其它对象里的字段仍解析（WMA 的 `WM/Picture` 在 Extended Content Description 里，可能很大） |
| ASF 对象嵌套深度 | 4 | 只进入 Header Extension 里的描述 / 元数据对象；限制嵌套深度 |
| FLV `onMetaData` 脚本标签 | 4 MiB | 元数据读取上限；超过时忽略元数据（时长退回按标签时间戳估算，宽高为 `null`） |
| EBML 字符串元素（如 `CodecID`） | 1 KiB | 编码标识是短字符串；超过按无法判定处理（`video_codec=null`） |
| 短请求池 worker 数 | 4 | 内核侧并发处理 `capabilities` / `parse_audio` / `probe_video` / `extract_cover` |
| 抽帧池 worker 数 | 2 | 设计稿 v1 的抽帧池 1–2；S2a 尚无解码器，池已建立并独立于短请求池 |

## S2a 骨架

- 范围：Rust workspace（core 库 + cubby-kernel 二进制）、协议循环与并发 / 取消 /
  `shutdown` / EOF 语义、首批解析（WAV、MP3、FLAC、M4A 标签与时长；MP4 时长与信息；
  MP3 / FLAC / M4A / MP4 / AAC 内嵌封面）、路径契约、负载上限、冻结的解码器 trait 与
  抽帧公共路径（缩放 + 基线 JPEG 编码 + 上限校验）。
- 验证（S2a 完成时实际执行）：`cargo fmt --check`、`cargo clippy --all-targets -- -D
  warnings`、`cargo test --locked`（88 个用例：core 单元 78、cli 单元 4、cli 集成 6）；
  `tools/build_native.py` 构建与 `--check`；`tools/debug/kernel_session.py --expect-no-decoder`
  在新建临时目录上生成并解析五种合成样本。JPEG 编码另用 Pillow 解码核对过尺寸与像素
  梯度（开发期一次性验证，脚本不入库）。
- 未做性能基准：冷启动、解析耗时、内存与 ffmpeg 对比留给 S8 的基准工具填入下表对应
  段落；本段没有实测耗时数据，不写估计值。

## S2b 其余格式与完整能力矩阵

- 范围：补齐其余 6 种音频（`.aac`、`.ogg`、`.opus`、`.wma`、`.ape`、`.wv`）与其余 6 种
  视频容器（`.mkv`、`.webm`、`.avi`、`.mov`、`.flv`、`.wmv`）；能力表扩展为 10 种音频 +
  7 种视频，逐扩展名声明完整字段（音频 7、视频 6）；`parsers.embedded_cover` 保持 5 项；
  `decoders.video_frame` 仍为空数组。S2b **未新增 crate**：依赖仍是 `serde`、`serde_json`、
  `base64` 及其 9 个传递依赖，许可清单与 `licenses/rust/` 文本不变。
- 验证（S2b 完成时实际执行）：`cargo fmt --check`、`cargo clippy --all-targets -- -D
  warnings`、`cargo test --locked`（131 个用例：core 单元 121，其中 `matrix_tests.rs` 5 条
  覆盖 17 种合成容器；cli 单元 4、cli 集成 6）；`tools/build_native.py` 与 `--check`；
  `tools/debug/kernel_session.py --samples <新临时目录> --expect-no-decoder` 生成 17 种
  合成样本并逐扩展名 `parse_audio` / `probe_video` / `extract_cover` 断言，退出码 0；
  `--no-generate` 缺目录退出 2、已有 17 种样本时退出 0。
- 未做性能基准：新增格式的解析耗时、真实样本上的成功率与内存仍由 S8 的基准工具实测；
  本段不含耗时数字，不写估计值。
- 已知缺口（合成样本与实现核对中发现，细节见 `native/README.md` 的「已知缺口」）：
  - `.aac` 标签只来自 ID3v2 前缀（ADTS 无标签原语）；没有 ID3v2 的样本标签全为 `null`。
  - `.ogg` / `.opus` 不取 `METADATA_BLOCK_PICTURE`（不在 `embedded_cover`），`has_cover`
    恒为 `false`；Ogg FLAC / Theora / Speex 不支持。
  - `.wma` / `.wmv` 的 `WM/Picture` 等二进制属性不读；`.ape` 旧版本头部时长是估算式，
    未有真实旧样本验证；`.wv` 自定义采样率仅读元数据子块 `0x27`。
  - `.mkv` / `.webm` 只读 Info 与首条视频轨（`Attachments` 封面不算内嵌封面）；
    `.flv` 宽高只来自 `onMetaData`；`.avi` 不解析 OpenDML 扩展段；`.mov` 不取封面。
  - 能力矩阵自检以合成容器为准；真实媒体库的逐文件对拍与白名单留给 S4/S8 的
    `kernel_parity.py`。

## S4 解析接入

- 样本库规模与格式分布：2026-12-18 在 Windows 开发机用 ffmpeg N-124111 生成的 6 个短样本（全部 1.2 秒）：音频 `track.mp3`、`track.flac`、`track.m4a`、`track.ogg`（各带 title/artist/album/track 标签），视频 `clip.mp4`、`clip.mkv`（都是 320×240、10fps）；样本放系统临时目录，不入仓库。另用 `tools/debug/kernel_session.py` 的合成样本构造器临时生成 17 种（10 音频 + 7 视频）跑一轮能力矩阵对拍。`kernel_parity.py --selfcheck` 用合成 `sample.mp3` / `sample.mp4` 验证字段形状（通过）。
- 解析每文件耗时（内核 vs 旧路径）：真实样本 6 个文件 `adapted_seconds=0.0804`（约 13.4 ms/文件，含一次内核懒启动握手与逐文件能力表读取）vs 旧路径 `legacy_seconds=0.0185`（约 3.1 ms/文件）；17 种合成样本一轮 `adapted_seconds=0.0846` vs `legacy_seconds=0.0171`。同一趟里的 4 个真实音频全部 `内核成功`、字段零差异。数量级仅供 S8 基准对照（短样本、冷启动、无缓存），不作为门槛。
- 字段差异与白名单（含 16 MiB 超大封面的 `too_large` 预期差异）：真实样本意外差异 0；预期差异 2 条，均为视频时长精度（`video_duration_precision`）：`clip.mp4` 内核 1.2 s vs mutagen 1.2232 s，`clip.mkv` 内核 1.223 s vs mutagen `None`；4 个音频的 `title/artist/album/album_artist/track/duration`、`album_key`、`MediaAlbum.artist` 与 `has_cover` 全部一致。17 种合成样本一轮意外差异 0、预期差异 28 条：`kernel_tag_coverage`（`.aac`/`.wav`/`.wma` 内核按格式读到标签而 mutagen 回退默认值；`.ape`/`.wv` 内核读到 track 号而 mutagen 为 0）、`derived_from_expected_field_diff`（随字段差异变化的 `album_key` / `MediaAlbum.artist`）、`cover_selection_order`（`.aac` 内核读到内嵌封面）、`video_duration_precision`（avi/flv/mkv/webm 内核有值而 mutagen 为 `None`）。本次未构造超过 16 MiB 的内嵌封面样本，`too_large_cover` 白名单类别仅由代码与单测覆盖。
- 默认值映射与 `parse_source` 诊断的验收记录：[tests/test_media_player_metadata_kernel.py](../tests/test_media_player_metadata_kernel.py) 18 个用例覆盖默认值/`album_artist` 链式回退、`album_key` 与 `MediaAlbum.artist` 不变、单次解析与 `has_cover` 同源、能力表裁剪、封面来源规则、路径本地拒绝、视频时长三分支、`debug_meta` 字段（`parse_source` / `kernel_outcome` / `kernel_error` / `kernel_available`）与 `media_kernel_status` 的 `probe` 归一化/冷却约束、`ThumbCache` generation 旧行失效；`tools/debug/kernel_parity.py` 在真实样本与 17 种合成样本上均 `unexpected_diffs=0`。

## S5 Windows 抽帧与后台封面预热

以下为 2026-12-18 在 Windows 11 开发机（x64 release 构建，ffmpeg N-124111）的实测；真实样本不入仓库，放在系统临时目录。原生解码器覆盖面与能力表见 [README.md](README.md) 的「Windows 平台解码器（S5）」表。

- 抽帧成功率与耗时（各容器 / 编码、`seeks` 依次尝试的实际命中位置）：真实 H.264 MP4 样本（320×240、1.2 秒、10 fps）用 `kernel_session.py --samples <目录> --no-generate --expect-frame` 验证，输出 `frame 320x240 seek=1.0 decoder=media_foundation bytes=32958`，退出码 0；该样本 `seeks=[10,3,1]` 依次尝试，10/3 秒超出 1.2 秒时长由 Media Foundation 取不到帧，命中的是 `seek=1.0`。同一样本直接发协议请求的对拍：`seek=1.0` 116.5 ms（含首次 Media Foundation 初始化）、`seek=0.12` 31.2 ms（均为 `media_foundation`）；越界的 `seek=10.0` 由 `media_foundation` 尝试后落到 `shell_thumbnail`（323.9 ms），`seek=3.0` 同理由 `shell_thumbnail` 返回（17.8 ms，结果里的 `seek` 是请求值、同文件多次 seek 为同一张代表帧）。MOV / AVI / WMV、MKV→`shell_thumbnail`、WebM VP9 `frame_unavailable`、FLV `decoder_unavailable` 的本机结果见 [README.md](README.md) 的实测表。17 种样本的完整会话（含 10 种音频解析、视频探测、内嵌封面、抽帧、并发、cancel、shutdown）本次 `--no-generate --expect-frame` 运行墙钟约 317 ms（含进程冷启动与 Python 客户端握手）。
- 与 ffmpeg 每 seek 30 秒口径的差异记录：内核 `extract_frame` 是**整次调用 30 秒总预算、单 seek 10 秒上限**（客户端超时后发 `cancel`，内核在调用间与读取循环检查）；ffmpeg 通道 `video_ffmpeg.extract_frame` 的 `FRAME_TIMEOUT = 30` 是**每个 seek 各 30 秒**：时长已知只有 1 个 seek（最坏 30 秒），时长未知依次尝试 10/3/1 三个 seek（最坏 90 秒）。真实 H.264 样本上内核命中在 116.5 ms 内，未触发任何超时。
- 内核进程基线内存与峰值、冷启动耗时：`KernelProcess.start()`（hello 握手完成）冷启动实测 28.4–94.2 ms（两次，受系统缓存影响）；只完成握手后 `WorkingSet64` 10,022,912–10,035,200 字节（约 9.6 MiB，`PeakWorkingSet64` 同值）；连续 3 次 Media Foundation 抽帧后 `WorkingSet64` 27,713,536 字节（约 26.4 MiB）、`PeakWorkingSet64` 36,716,544 字节（约 35.0 MiB，含 Media Foundation 解码缓冲）。`capabilities.decoders.video_frame` 实测为 `media_foundation`（`.mp4/.mov/.wmv/.avi`）与 `shell_thumbnail`（`.mp4/.mov/.wmv/.avi/.mkv/.webm`）两项。
- 后台封面预热（顺序、并发固定为 1）的吞吐与失败不写缓存的核对：临时媒体根放 4 个真实 H.264 MP4（320×240、1.2 秒）+ 1 个内容损坏的 `broken.mp4`，模拟无 ffmpeg（`find_ffmpeg` 返回空）并设 `CUBBY_NATIVE_KERNEL` 指向真实内核二进制；一趟权威同步墙钟 133.6 ms 并在后台触发预热，预热线程实测 535.2 ms 顺序处理 5 个视频：`processed=5`、`warmed=4`、`failed=1`、`cancelled=false`、`skipped=false`；缓存行 4 个（143,360 字节），损坏文件失败后没有写行。预热完成后对 4 个成功条目调用 `/thumbs` 同一路径（`CoverStore.get_thumb_data`）全部命中缓存，成功条目没有再调用内核或生成器、也没有 `media_put_thumb` 回写；损坏条目按失败不缓存语义在请求时重试一次、仍不写行（整批 5 个视频在预热阶段与随后的 `/thumbs` 阶段合计调用 `extract_frame` 6 次：4 个成功各 1 次，损坏条目 2 次）。单元测试覆盖顺序执行（峰值并发 1）、`limit`、`stop_event`、权威 `pass_end` 单飞触发与非权威不触发、关闭有界等待、并发 `/thumbs` 8 路 + 假内核挂起时大负载请求并发 ≤2、同键 last-write-wins。
- Media Foundation / Shell 缩略图的能力表实测（哪些容器 / 编码真能出帧）：见 [README.md](README.md) 的「Windows 平台解码器（S5）」实测表；本次真实 H.264 MP4 命中 `media_foundation`，越界 seek 时按能力表回落到 `shell_thumbnail`，两项均出现在真实二进制的 `capabilities.decoders.video_frame`。

## S8 对拍、基准与移除 mutagen

以下为 2026-12-18 在本机 Windows 11（x64 release 构建，ffmpeg N-124111，`--rounds 3`）用
`tools/debug/kernel_bench.py` 对 6 个 ffmpeg 生成样本的实测；样本放系统临时目录、不入仓库。
`kernel_bench` 的 Markdown / JSON 输出与每文件明细可复跑产生。Linux 侧数据引用
[README.md](README.md) 的「Linux 平台解码器（S6）」一次性实测记录，本次未在 WSL 重跑 Linux 基准。

- 样本库规模与格式分布、解析每文件耗时、抽帧成功率与耗时、内核进程基线内存与峰值、首次启动与冷启动耗时、回退链耗时、与 ffmpeg 通道的对比：样本 6 个——`song.mp3` / `song.flac` / `song.m4a`（1.0 秒正弦波 + title/artist/album/track 标签）、`clip.mp4` / `clip.mkv`（1.2 秒 320×240 H.264 + AAC）、`broken.mp4`（损坏文件）。格式分布 `{.mp3:1, .flac:1, .m4a:1, .mp4:2, .mkv:1}`。
  - 音频解析（内核适配路径，中位数）：`song.mp3` 0.698 ms、`song.flac` 0.683 ms、`song.m4a` 0.630 ms，全部 `kernel/ok`，字段与文件名基线相比读出 title/artist/album/album_artist/duration（mp3 另有 track）；同一批的文件名降级基线为 0.002–0.003 ms（仅按路径与文件名拼默认值，不读标签）。内核冷启动（fresh `KernelProcess.start()` 握手）93.864 ms；插件首次 `media_kernel.capabilities()` 28.869 ms（进程启动有系统缓存差异，两次读数分别来自独立冷探针与插件单例）。内存：启动后 `WorkingSet64` 9.6 MiB / `PeakWorkingSet64` 9.6 MiB；解析与抽帧负载后 45.0 MiB / 峰值 53.9 MiB（Windows `Get-Process`）。内核能力表 `ok`，解码器 `media_foundation`（`.mp4/.mov/.wmv/.avi`）与 `shell_thumbnail`（`.mp4/.mov/.wmv/.avi/.mkv/.webm`）。
  - 视频抽帧（中位数）：`clip.mp4` 时长 1.2 s，内核 `media_foundation` 成功 28.417 ms；ffmpeg 通道成功 52.710 ms；`scanner.cover_generator` 回退链成功 26.089 ms。`clip.mkv` 时长 1.223 s，内核 `shell_thumbnail` 成功 8.903 ms；ffmpeg 成功 54.068 ms；回退链成功 8.320 ms。`broken.mp4` 时长 None，内核抽帧失败 42.920 ms；ffmpeg 失败 165.994 ms；回退链失败 153.298 ms（失败不写缓存）。真实视频（`clip.*`）成功率 2/2；含损坏样本的整体抽帧成功率 2/3。
  - 口径差异：与 S5 一致，内核 `extract_frame` 是整次调用 30 秒总预算、单 seek 10 秒上限，ffmpeg 通道 `FRAME_TIMEOUT = 30` 是每个 seek 各 30 秒（时长未知最多 3 个 seek、最坏 90 秒）；本轮小样本未触发超时。Linux 的 GStreamer 解码器（`gstreamer`）每次进程启动首次探测约 0.74 秒（含完整插件扫描，见 [README.md](README.md) 的 S6 段），WSL Ubuntu 22.04 + GStreamer 1.20.3 实测真实 H.264 640×360 `seek=1.0` 可出帧、容器列表按已装解复用器裁剪、无 GStreamer 时 `decoders.video_frame=[]` 且 `decoder_unavailable`；Linux 口径与 Windows 相同，内核库不静态链接 GStreamer（`NEEDED` 只有 `libc` / `libgcc`），本次未单独测 Linux 内存。
- 负载上限与失败样本结果（含 16 MiB 封面、超大分辨率、损坏文件）：本轮实测了损坏文件 `broken.mp4`（内核抽帧、ffmpeg 与回退链均失败且不写缓存，解析时均以失败结果记录）；16 MiB 超大封面与超 8192 像素分辨率样本本轮未重新构造，沿用 S4/S5 的白名单与单元测试口径（`too_large_cover` 与内核 8192 像素限制），不将未测项记为通过。
- 选定默认路径的依据：音频标签/内嵌封面/视频时长以内核成功结果为准，内核不可用或解析失败时音频降级文件名、内嵌封面只接目录封面、视频时长返回 None；视频封面顺序为目录封面 → 平台解码器（Windows Media Foundation / Shell 缩略图，Linux GStreamer）→ ffmpeg 可选通道 → 前端 canvas 兜底。运行时已无 mutagen 回退；它只在维护工具（`plugins/media-player/tool/library_tool.py` 的 `albums` 读写标签）里作为 `requirements-dev.txt` 的可选依赖按需导入。
- 移除 mutagen 后的最终对拍基线与降级模式说明：`tools/debug/kernel_parity.py` 在维护环境（有 mutagen）用旧 mutagen 路径作基线、无 mutagen 时自动降级为文件名基线。对上述 6 个样本（有 mutagen）运行：`files=6, sources={kernel:3, filename:0}, legacy=mutagen, expected_diffs=2, unexpected_diffs=0`（两条均为视频时长精度：`clip.mp4` 1.2 vs 1.2232、`clip.mkv` 1.223 vs None；音频字段零差异），退出码 0；在 `mutagen` 导入被阻止的环境下 `--selfcheck` 仍通过（`sources={kernel:0, filename:1}, legacy=filename`，字段形状与差异分类无意外），`tools/plugin_ci.py --plugin media-player` 运行 154 条测试全部通过。S8 的最终验证以无 mutagen 的运行时测试、产物 PYZ 禁用模块断言与真实产物直跑为准（见下条）。
- S8 去除 mutagen 的验证记录：`requirements.txt` 与 `HIDDEN_IMPORTS` 已删除 `mutagen`，`requirements-dev.txt` 声明 `mutagen==1.48.1` 供维护工具使用；`licenses/python` 已移除 mutagen 许可文本；`tools/check_build_tree.py` 的 `PYZ_FORBIDDEN_MODULES = ('mutagen',)` 在真实构建产物上通过（产物 PYZ 不含 `mutagen`）。真实 PyInstaller 产物（`docs/Releases/Cubby`）共 683 个文件、65.5 MB、93 个许可文件，经 `check_build_tree.py --expect-exe Cubby.exe` 校验通过；产物内 `native/bin/windows-x86_64/cubby-kernel.exe` 经 `kernel_session.py --bin ... --samples <临时目录>` 直跑通过（退出码 0，合成样本抽帧为 `frame_unavailable`、解析/封面/并发/cancel/shutdown 全通过）。无 mutagen 环境验证用 `PYTHONPATH` 指向临时 `mutagen.py`（导入即抛 `ImportError`）并把 `CUBBY_NATIVE_KERNEL=off`：media-player 的 metadata_kernel / tool / frame_kernel 测试退出码 0，`tools/plugin_ci.py --plugin media-player` 运行 154 条全部通过，`kernel_parity.py --selfcheck` 以 `legacy=filename` 通过。
