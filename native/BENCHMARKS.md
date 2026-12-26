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
| 抽帧池 worker 数 | 2 | 设计稿 v1 的抽帧池 1–2；只执行 `extract_frame`，不承载 `image_thumbnail` |
| 图像缩略图池 worker 数 | 上限 6，运行时不超过可用并行度 | 独立执行 `image_thumbnail`，避免缩略图并发把 `extract_frame` 堵在队列里；本机 100 图 8 并发实测 4 worker 约 148 张/s、6 worker 约 218 张/s（Pillow 约 238 张/s），见下方「缩略图速度优先」段。6 是 32 线程开发机调参上限，低核设备自动收紧；单 worker 最坏可解码 1 亿像素，6 并发最坏瞬时内存可达数 GiB，内存受限设备应下调常量或收紧 `MAX_DECODE_PIXELS` |
| 图像缩略图单文件 | 512 MiB | `image_thumbnail` 的只读文件上限；解码像素与输出由 `cubby-image` 的 `MAX_IMAGE_SIDE` / `MAX_DECODE_PIXELS` / `MAX_THUMBNAIL_BYTES` 再约束 |
| 图像缩略图 `max_size` | 1–4096，默认 600 | 旧参数兼容：等比缩到方形包围盒内、不放大 |
| 图像缩略图 `max_width`/`max_height` | 各 1–4096，必须成对，默认不发送 | 协议 1.2 非方形包围盒；提供时覆盖 `max_size`；取整与 Pillow `thumbnail((w, h))` 一致 |
| 图像缩略图 `quality` | 1–100，默认 85 | 与 `ThumbCache` 既有 JPEG 质量一致；来自 `native/core/src/limits.rs` |
| `ImageLimits`（`cubby-image` / C ABI）单边与解码像素 | 桌面 `DESKTOP`：32768 / 1 亿；移动端 `MOBILE`：16384 / 4000 万 | 按调用传入的资源预算，无全局可变状态；桌面解码/缩略图/条带阈值与既有行为一致（桌面协议只暴露 `image_thumbnail`），移动端在同进程场景更保守（RGBA 最坏约 400 MiB / 160 MiB） |
| 图像输出上限（缩略图/条带/动画） | 桌面：缩略图 8 MiB、条带 8 MiB、动画 64 MiB；移动端：4 / 6 / 8 MiB | 三个输出预算相互独立；动画上限从旧实现复用缩略图 8 MiB 有意改为独立 64 MiB（仅影响 C ABI/库动画路径，桌面协议无动画方法；16 MiB 曾使旧 Pillow 桌面路径可转换的 4400×4000 随机 GIF 约 17.6 MB 输出失败，故提高到 64 MiB，移动端保持 8 MiB）。动画上限是 `Encoder::finalize` 之后的编码后检查，不是峰值内存上限：编码器内部累计已编码帧数据，随后还会 `to_vec()` 复制输出；流式约束只保证已解码 RGBA 帧同一时刻仅保留当前一帧（Drop 计数测试验证） |
| 动画帧数与累计像素 | 桌面 2000 帧 / 4 亿累计像素；移动端 1000 帧 / 1.2 亿累计像素 | 逐帧累加并在解码后立即编码（`encode_stream`，不保留全部 RGBA 帧）；累计像素约束总解码工作量，帧缓冲峰值约为一帧 RGBA |
| 图像源文件与动画单帧输入 | 桌面源文件 512 MiB、单帧 64 MiB；移动端 256 MiB / 32 MiB | `max_file_bytes` 在核心 `thumbnail`/`dhash`/`dimensions`（with_limits 路径）、GIF 与条带字节输入上预检；`max_animation_frame_bytes` 约束 ugoira 帧路径与字节数组入口的单帧压缩大小（ugoira 不看 `max_file_bytes`） |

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
- 未做性能基准：冷启动、解析耗时与内存留给 S8 的基准工具填入下表对应段落；本段
  没有实测耗时数据，不写估计值。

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

- 样本库规模与格式分布：2026-12-18 在 Windows 开发机用 ffmpeg N-124111 生成的 6 个短样本（全部 1.2 秒）：音频 `track.mp3`、`track.flac`、`track.m4a`、`track.ogg`（各带 title/artist/album/track 标签），视频 `clip.mp4`、`clip.mkv`（都是 320×240、10fps）；样本放系统临时目录，不入仓库（ffmpeg 仅用于生成测试样本，不是产品通道）。另用 `tools/debug/kernel_session.py` 的合成样本构造器临时生成 17 种（10 音频 + 7 视频）跑一轮能力矩阵对拍。`kernel_parity.py --selfcheck` 用合成 `sample.mp3` / `sample.mp4` 验证字段形状。
- 解析每文件耗时（内核 vs 文件名基线）：S8 收口后的基准数据见下方 S8 段（`tools/debug/kernel_bench.py` 对同一组样本的解析/抽帧/内存实测）；S4 时期以已移除的旧标签库为基线的对拍数值不再保留，避免与当前基线混用。
- 字段差异与白名单（含 16 MiB 超大封面的 `too_large` 预期差异）：S8 收口后统一以文件名基线对拍（音频 `_read_by_filename`、视频无旧时长、内嵌封面只看目录封面）；6 个真实样本 `unexpected_diffs=0`，预期差异 24 条，类别为 `kernel_tag_coverage`、`audio_duration_precision`、`derived_from_expected_field_diff` 与 `video_duration_precision`。`--selfcheck` 用合成样本验证字段形状与白名单分类。本次未构造超过 16 MiB 的内嵌封面样本，`too_large_cover` 白名单类别仅由代码与单测覆盖。
- 默认值映射与 `parse_source` 诊断的验收记录：[tests/test_media_player_metadata_kernel.py](../tests/test_media_player_metadata_kernel.py) 的相关用例覆盖默认值/`album_artist` 链式回退、`album_key` 与 `MediaAlbum.artist` 不变、单次解析与 `has_cover` 同源、能力表裁剪、封面来源规则、路径本地拒绝、视频时长三分支、`debug_meta` 字段（`parse_source` / `kernel_outcome` / `kernel_error` / `kernel_available`）与 `media_kernel_status` 的 `probe` 归一化/冷却约束、`ThumbCache` generation 旧行失效；`tools/debug/kernel_parity.py` 在 6 个真实样本上 `unexpected_diffs=0`。

## S5 Windows 抽帧与后台封面预热

以下为 2026-12-18 在 Windows 11 开发机（x64 release 构建；真实样本由外部 ffmpeg N-124111 生成，ffmpeg 仅作测试样本生成器，不是产品通道）的实测；真实样本不入仓库，放在系统临时目录。原生解码器覆盖面与能力表见 [README.md](README.md) 的「Windows 平台解码器（S5）」表。

- 抽帧成功率与耗时（各容器 / 编码、`seeks` 依次尝试的实际命中位置）：真实 H.264 MP4 样本（320×240、1.2 秒、10 fps）用 `kernel_session.py --samples <目录> --no-generate --expect-frame` 验证，输出 `frame 320x240 seek=1.0 decoder=media_foundation bytes=32958`，退出码 0；该样本 `seeks=[10,3,1]` 依次尝试，10/3 秒超出 1.2 秒时长由 Media Foundation 取不到帧，命中的是 `seek=1.0`。同一样本直接发协议请求的对拍：`seek=1.0` 116.5 ms（含首次 Media Foundation 初始化）、`seek=0.12` 31.2 ms（均为 `media_foundation`）；越界的 `seek=10.0` 由 `media_foundation` 尝试后落到 `shell_thumbnail`（323.9 ms），`seek=3.0` 同理由 `shell_thumbnail` 返回（17.8 ms，结果里的 `seek` 是请求值、同文件多次 seek 为同一张代表帧）。MOV / AVI / WMV、MKV→`shell_thumbnail`、WebM VP9 `frame_unavailable`、FLV `decoder_unavailable` 的本机结果见 [README.md](README.md) 的实测表。17 种样本的完整会话（含 10 种音频解析、视频探测、内嵌封面、抽帧、并发、cancel、shutdown）本次 `--no-generate --expect-frame` 运行墙钟约 317 ms（含进程冷启动与 Python 客户端握手）。
- 超时口径记录：内核 `extract_frame` 是**整次调用 30 秒总预算、单 seek 10 秒上限**（客户端超时后发 `cancel`，内核在调用间与读取循环检查）；时长已知只有 1 个 seek，时长未知依次尝试 10/3/1 三个 seek。真实 H.264 样本上内核命中在 116.5 ms 内，未触发任何超时。产品侧已无外部抽帧通道，ffmpeg 仅用于生成测试样本，不参与封面生成链。
- 内核进程基线内存与峰值、冷启动耗时：`KernelProcess.start()`（hello 握手完成）冷启动实测 28.4–94.2 ms（两次，受系统缓存影响）；只完成握手后 `WorkingSet64` 10,022,912–10,035,200 字节（约 9.6 MiB，`PeakWorkingSet64` 同值）；连续 3 次 Media Foundation 抽帧后 `WorkingSet64` 27,713,536 字节（约 26.4 MiB）、`PeakWorkingSet64` 36,716,544 字节（约 35.0 MiB，含 Media Foundation 解码缓冲）。`capabilities.decoders.video_frame` 实测为 `media_foundation`（`.mp4/.mov/.wmv/.avi`）与 `shell_thumbnail`（`.mp4/.mov/.wmv/.avi/.mkv/.webm`）两项。
- 后台封面预热（顺序、并发固定为 1）的吞吐与失败不写缓存的核对：临时媒体根放 4 个真实 H.264 MP4（320×240、1.2 秒）+ 1 个内容损坏的 `broken.mp4`，设 `CUBBY_NATIVE_KERNEL` 指向真实内核二进制；一趟权威同步墙钟 133.6 ms 并在后台触发预热，预热线程实测 535.2 ms 顺序处理 5 个视频：`processed=5`、`warmed=4`、`failed=1`、`cancelled=false`、`skipped=false`；缓存行 4 个（143,360 字节），损坏文件失败后没有写行。预热完成后对 4 个成功条目调用 `/thumbs` 同一路径（`CoverStore.get_thumb_data`）全部命中缓存，成功条目没有再调用内核或生成器、也没有 `media_put_thumb` 回写；损坏条目按失败不缓存语义在请求时重试一次、仍不写行（整批 5 个视频在预热阶段与随后的 `/thumbs` 阶段合计调用 `extract_frame` 6 次：4 个成功各 1 次，损坏条目 2 次）。单元测试覆盖顺序执行（峰值并发 1）、`limit`、`stop_event`、权威 `pass_end` 单飞触发与非权威不触发、关闭有界等待、并发 `/thumbs` 8 路 + 假内核挂起时大负载请求并发 ≤2、同键 last-write-wins。
- Media Foundation / Shell 缩略图的能力表实测（哪些容器 / 编码真能出帧）：见 [README.md](README.md) 的「Windows 平台解码器（S5）」实测表；本次真实 H.264 MP4 命中 `media_foundation`，越界 seek 时按能力表回落到 `shell_thumbnail`，两项均出现在真实二进制的 `capabilities.decoders.video_frame`。

## S8 对拍、基准与收口

以下为 2026-12-18 在本机 Windows 11（x64 release 构建，`--rounds 3`）用
`tools/debug/kernel_bench.py` 对 6 个 ffmpeg 生成样本的实测；ffmpeg 在这里只用于生成
真实测试样本（测试夹具），不参与产品运行时。样本放系统临时目录、不入仓库；
`kernel_bench` 的 Markdown / JSON 输出与每文件明细可复跑产生。Linux 侧数据引用
[README.md](README.md) 的「Linux 平台解码器（S6）」一次性实测记录，本次未在 WSL 重跑 Linux 基准。

- 样本库规模与格式分布、解析每文件耗时、抽帧成功率与耗时、内核进程基线内存与峰值、首次启动与冷启动耗时、回退链耗时：样本 6 个——`song.mp3` / `song.flac` / `song.m4a`（1.0 秒正弦波 + title/artist/album/track 标签）、`clip.mp4` / `clip.mkv`（1.2 秒 320×240 H.264 + AAC）、`broken.mp4`（损坏文件）。格式分布 `{.mp3:1, .flac:1, .m4a:1, .mp4:2, .mkv:1}`。
  - 音频解析（内核适配路径，中位数）：`song.mp3` 0.669 ms、`song.flac` 0.724 ms、`song.m4a` 0.664 ms，全部 `kernel/ok`，字段与文件名基线相比读出 title/artist/album/album_artist/duration（mp3 另有 track）；同一批的文件名降级基线为 0.002–0.003 ms（仅按路径与文件名拼默认值，不读标签）。内核冷启动（fresh `KernelProcess.start()` 握手）93.263 ms；插件首次 `media_kernel.capabilities()` 26.468 ms（进程启动有系统缓存差异，两次读数分别来自独立冷探针与插件单例）。内存：启动后 `WorkingSet64` 9.7 MiB / `PeakWorkingSet64` 9.7 MiB；解析与抽帧负载后 44.9 MiB / 峰值 53.6 MiB（Windows `Get-Process`）。内核能力表 `ok`，解码器 `media_foundation`（`.mp4/.mov/.wmv/.avi`）与 `shell_thumbnail`（`.mp4/.mov/.wmv/.avi/.mkv/.webm`）。
  - 视频抽帧（中位数）：`clip.mp4` 时长 1.2 s，内核 `media_foundation` 成功 32.087 ms；`scanner.cover_generator` 回退链成功 30.914 ms。`clip.mkv` 时长 1.223 s，内核 `shell_thumbnail` 成功 6.789 ms；回退链成功 7.497 ms。`broken.mp4` 时长 None，内核抽帧失败 39.333 ms；回退链失败 40.586 ms（失败不写缓存）。真实视频（`clip.*`）成功率 2/2；含损坏样本的整体抽帧成功率 2/3。回退链是目录封面 → 内核平台抽帧 → None（前端 canvas 兜底），没有外部抽帧通道；`COVER_GENERATION` 已递增到 3，旧 generation 的封面缓存行自动失效。
  - 超时口径：内核 `extract_frame` 是整次调用 30 秒总预算、单 seek 10 秒上限（客户端超时后发 `cancel`，内核在调用间与读取循环检查）；本轮小样本未触发超时。Linux 的 GStreamer 解码器（`gstreamer`）每次进程启动首次探测约 0.74 秒（含完整插件扫描，见 [README.md](README.md) 的 S6 段），WSL Ubuntu 22.04 + GStreamer 1.20.3 实测真实 H.264 640×360 `seek=1.0` 可出帧、容器列表按已装解复用器裁剪、无 GStreamer 时 `decoders.video_frame=[]` 且 `decoder_unavailable`；Linux 口径与 Windows 相同，内核库不静态链接 GStreamer（`NEEDED` 只有 `libc` / `libgcc`），本次未单独测 Linux 内存。
- 负载上限与失败样本结果（含 16 MiB 封面、超大分辨率、损坏文件）：本轮实测了损坏文件 `broken.mp4`（内核抽帧与回退链均失败且不写缓存，解析时均以失败结果记录）；16 MiB 超大封面与超 8192 像素分辨率样本本轮未重新构造，沿用 S4/S5 的白名单与单元测试口径（`too_large_cover` 与内核 8192 像素限制），不将未测项记为通过。
- 选定默认路径的依据：音频标签/内嵌封面/视频时长以内核成功结果为准，内核不可用或解析失败时音频降级文件名、内嵌封面只接目录封面、视频时长返回 None；视频封面顺序为目录封面 → 平台解码器（Windows Media Foundation / Shell 缩略图，Linux GStreamer）→ None（前端 canvas 兜底）。没有第三方标签库回退，也没有外部解码器通道：ffmpeg 只在外部生成测试样本时使用，不在插件设置、API 或封面生成链中。
- 最终对拍基线与降级模式说明：`tools/debug/kernel_parity.py` 的旧基线统一为文件名基线（音频 `_read_by_filename`、视频无旧时长、内嵌封面只看目录封面）。对上述 6 个样本运行：`files=6, sources={kernel:3, filename:0}, legacy=filename, expected_diffs=24, unexpected_diffs=0`（`kernel_tag_coverage` / `audio_duration_precision` / `derived_from_expected_field_diff` / `video_duration_precision` 白名单），退出码 0；`--selfcheck` 通过（`sources={kernel:1, filename:0}, legacy=filename`，字段形状与差异分类无意外）。
- S8 收口验证记录：`tools/debug/kernel_bench.py` 用真实样本实跑（Markdown / `--json` 均可输出），空样本目录退出码 2；media-player 的 frame_kernel / metadata_kernel / api_table / tool 等测试与 `tools/plugin_ci.py --plugin media-player`、`--plugin image-viewer` 全部通过；`check_docs`、`check_tests`、`check_packaging`、`check_plugin_layering`、`check_plugins`、ruff、pyright 全部通过；全仓 tracked 文件不再含已移除的旧标签库与相关表述。

## 缩略图速度优先优化（2026-12-20 一次性本机实测）

以下数据是 2026-12-20 在 Windows 11 开发机（i9-13900KF，x64 release 构建，系统文件缓存预热）用开发期临时基准脚本的一次性测量，脚本与语料不入库；同一轮里并列跑 Pillow 默认路径作对照，数值会随机器负载波动。改动内容：JPEG 缩略图优先走 `zune-jpeg` reduced-IDCT 缩放解码（最终只保留 2 的幂档位 1/8、1/4、1/2，分数档位因质量取舍移除），解码按源格式直接产出 RGB8/RGBA8（不透明图不再走 RGBA 往返），`fast_image_resize` 用 `ImageRef` 借用源缓冲，GIF 单帧编码改 speed 30，`image_thumbnail` 使用独立图像缩略图池（上限 6 个 worker）。

- 原 12 图混合语料（2000×1500 / 1600×1200 的 JPEG/PNG/WebP，300px，4 轮 48 次）：Pillow 均值 / 中位 10.19 / 6.76 ms，内核改动前 15.98 / 15.57 ms，改动后 7.90 / 5.98 ms（同轮 Pillow 9.40 / 6.40 ms）。
- 33 图混合语料（照片 / 图形 / 透明图，含 4000×3000 的 JPEG/PNG/WebP，5 轮）：

  | 尺寸 | 路径 | 改动前均值 / 中位 | 改动后均值 / 中位 |
  | --- | --- | --- | --- |
  | 300px | 内核 | 37.21 / 17.77 ms | 27.49 / 9.91 ms |
  | 300px | Pillow | 29.97 / 13.32 ms | 28.32 / 12.54 ms |
  | 600px | 内核 | 48.49 / 20.96 ms | 33.85 / 14.20 ms |
  | 600px | Pillow | 44.46 / 24.42 ms | 43.01 / 22.94 ms |

- 4000×3000 照片 JPEG 缩到 300px（每文件 5 轮中位）：内核 90.81 ms → 41.53 ms；缩到 600px：98.70 ms → 52.07 ms。单独测该文件的 `zune-jpeg` 解码：1/8 档 39.67 ms、1/4 档 45.92 ms、全尺寸 46.34 ms（密集 JPEG 的 Huffman 解码占主要部分，reduced-IDCT 主要省在后续缩放与输出转换）。
- 100 图 8 并发（`image_thumbnail` 300px，3 轮中位）：改动前内核 62.6 张/s（墙钟 1598 ms），改动后 194.4 张/s（墙钟 514 ms；同轮 Pillow 225.6 张/s）。调参时同一 100 图负载：4 worker 149.3 张/s（`ThumbCache.generate_bulk` 660 ms），6 worker 218.0 张/s（460 ms），故取 6。
- `extract_frame` 与缩略图并发：6 个重缩略图在途时，`extract_frame` 延迟由 341.41 ms 降到 0.48 ms；8 个在途时由 456.25 ms 降到 76.62 ms。8 个场景剩余延迟来自 Python 客户端 `KernelProcess` 默认 `max_inflight=8` 信号量排队（8 个缩略图已占满），不是内核抽帧池；绕过该信号量直接向内核 stdin 连发 8 个重缩略图 + `extract_frame`，应答在 0.38 ms 到达（6 个在途时为 0.21 ms，空载基线 0.20–0.39 ms），首张重缩略图约 86–89 ms 到达。
- GIF 单帧编码（600×450 RGBA，取自语料图形 GIF，7 次中位）：speed 1 为 135.30 ms / 48948 B，speed 10 为 17.16 ms / 50050 B，speed 20 为 11.13 ms / 50326 B，speed 25 为 9.48 ms / 49277 B，speed 30 为 8.99 ms / 49402 B；固定取 speed 30。语料中 `13_graphic_2000x1500.gif` 缩到 600px 的内核耗时 150.64 ms → 24.93 ms，`23_graphic_800x600.gif` 131.99 ms → 12.56 ms（300px 分别为 53.84 → 17.33 ms、36.21 → 6.07 ms），输出字节数因量化档位略有差异。
- 质量对照（33 图对 Pillow 全量解码 + LANCZOS 参考，最终 2 的幂档位）：内核平均 PSNR 在 300px 为 36.35 → 35.69 dB、600px 为 36.75 → 36.26 dB，平均 SSIM 0.931 → 0.926、0.932 → 0.929；仍高于同参考下 Pillow 旧默认（33.72 / 34.67 dB）。高频图形 JPEG 的降低更明显（reduced-IDCT 再缩放的柔化代价），照片类基本持平；取整规则改为与 Pillow `thumbnail` 一致后，1080×1920 在 600px 的既有 338×600 / 337×600 差异已消除，本轮 33 图尺寸对照无差异。

### 缩略图正确性与取消边界（第二批，一次性本机实测）

- 非方形包围盒（协议 1.2）：真实内核与 Pillow 对 2000×1500 源图在 `max_width=300, max_height=200` 下均输出 267×200，在 `max_size=300` 下均输出 300×225；单边缺省、0、超 4096、非整数与 `max_size` 越界均返回 `bad_request`。
- 收紧为 2 的幂档位后的 33 图复测（5 轮）：300px 内核均值 / 中位 28.14 / 9.73 ms（同轮 Pillow 28.83 / 12.58 ms），600px 33.49 / 15.41 ms（Pillow 42.36 / 22.61 ms）；4000×3000 JPEG 缩到 300px 为 41.14 ms、600px 为 51.34 ms。相对首轮七档实测耗时基本持平（均值 +0.65 ms / -0.36 ms，在负载波动范围内），600px 质量明显回收（平均 PSNR 35.91 → 36.26 dB、SSIM 0.928 → 0.929）。
- 资源上限（以下为当时历史实测）：32769×100 的 PNG 经内核返回 `too_large`；`ThumbCache(size=(300,200))` 对该文件返回 `None`、不写缓存，`fallback_stats()` 记录 `fallback_blocked={'failed:too_large': 1}`；普通不支持格式（如 `.ico`）经 `unsupported_format` 回退 Pillow 并计数。Pillow 回退自身对单边、像素、文件字节与输出字节超限分别拒绝。**当前实现已完全移除 Pillow 回退**：失败只写结构化日志并计 `kernel_failed`，`fallback_stats()` 的 `fallback_*` 仅为兼容保留且恒空/0。
- 取消检查点（真实内核，发请求后延时 `cancel`，量 cancel→cancelled 应答）：4000×3000 JPEG 在 20/40 ms 取消后 0.7/1.0 ms 收到 `cancelled`（zune-jpeg 协作取消）；同尺寸 PNG 在 20/40 ms 取消后 51.0/29.3 ms 返回（PNG 单次解码约 60 ms 不可抢占，解码后检查点生效）；同尺寸 WebP 为 303.5/280.4 ms（libwebp 单次解码不可抢占）；GIF 约 4.3 ms。客户端 50 ms 超时实测 68.7 ms 返回（改动前 76.2 ms），剩余时间主要是不可抢占的 PNG 解码。
- Python 客户端后台并发限额（`image_thumbnail` 默认最多占 6/8 个通用槽）：`extract_frame` 在 8 个重缩略图在途时延迟 0.56 ms（改动前 76.62 ms，6 个在途时 0.37 ms）；100 图 8 并发吞吐实测约 243–262 张/s（同轮 Pillow 281–290 张/s），`ThumbCache.generate_bulk` 422 ms（Pillow 432 ms）。

## 缩略图编码/输出字节优化（第三批，2026-12-20 一次性本机实测；调色板与 16-bit 彩色路径已被第四批修正）

改动内容：JPEG 缩略图编码由 `image` 自带的 4:4:4/标准 Huffman 实现换成纯 Rust `jpeg-encoder` 0.7.1（baseline、4:2:0、平均色度下采样、optimized Huffman、启用 `simd` 运行期 AVX2）；PNG 缩略图改用 `png` 0.18.1 直通（第三批当时保留灰度/16-bit/调色板，调色板先缩放到 RGBA 再按最近色映射；第四批已将调色板改为索引原生最近邻、RGB/RGBA 16-bit 降为 8-bit，仅灰度保留 16-bit，见下节），压缩采用 Level 1 快速编码、仅对快速结果小于原始像素字节 1/8 的图形/调色板/alpha 图再以 Level 6 精编；静态单帧 WebP 改为直接调用 `libwebp-sys2` 0.2.0 的 `WebPEncodeRGBA`（质量 82、保留 alpha），动画路径仍走 `webp-animation`；GIF/BMP 编码不变。验证脚本仍是开发期 `.dsh/image-review/bench_e2e.py` 与 `quality_edge.py`（脚本与语料不入库）；改动前基线为上一轮最终数据，改动后为本轮 `batch3/e2e_final.json`、`quality_final.json`、`edge_final.json`。

### 33 图混合语料（5 轮；内核耗时取每文件中位数再按格式平均）

| 格式 | 数量 | 300px 字节 改动前 → 改动后（变化；改动后/Pillow） | 600px 字节 改动前 → 改动后（变化；改动后/Pillow） | 300px 内核 ms 前 → 后 | 600px 内核 ms 前 → 后 |
| --- | --- | --- | --- | --- | --- |
| JPEG | 11 | 228,666 → 149,092（-34.8%；0.99×） | 874,602 → 536,112（-38.7%；0.99×） | 10.88 → 13.15 | 15.97 → 18.25 |
| PNG | 11 | 577,108 → 518,036（-10.2%；1.04×） | 2,116,543 → 1,863,545（-12.0%；1.03×） | 13.71 → 18.58 | 14.59 → 22.34 |
| WebP | 7 | 59,658 → 54,444（-8.7%；1.02×） | 200,238 → 181,950（-9.1%；1.01×） | 86.69 → 105.13 | 99.53 → 124.54 |
| GIF | 2 | 34,396 → 34,396（0%；2.40×） | 92,206 → 92,206（0%；1.89×） | 11.87 → 16.45 | 17.77 → 22.69 |
| BMP | 2 | 405,108 → 405,108（0%；1.00×） | 1,620,108 → 1,620,108（0%；1.00×） | 10.47 → 12.67 | 14.50 → 19.78 |

- 全格式合计：300px 1,304,936 → 1,161,076 B（-11.0%），相对 Pillow 总字节 1.162× → 1.034×（Pillow 1,123,391 B）；600px 4,903,697 → 4,293,921 B（-12.4%），相对 Pillow 1.165× → 1.020×（Pillow 4,210,160 B）。
- 同轮整体耗时：300px 内核均值/中位 28.14/9.73 → 34.95/11.21 ms（同轮 Pillow 35.77/14.95 ms）；600px 33.49/15.41 → 42.76/17.62 ms（同轮 Pillow 54.99/30.04 ms）。本轮机器负载偏高，未改动的 GIF/BMP 也慢了约 25%–35%，PNG/JPEG/WebP 的毫秒差不可全归因编码改动；同轮 Pillow 仍慢于内核，整体字节已接近 Pillow。
- PNG 独立编码档位复测（11 个 PNG 语料缩到 600 方框后仅计 `png` 编码，3 轮中位之和；同机一次复测）：旧 Fast（fdeflate）2,117,143 B / 10.92 ms；Level 1 1,870,084 B / 32.00 ms；Level 3 1,866,654 B / 101.05 ms；Level 4 1,863,310 B / 99.16 ms；Level 6 1,859,994 B / 115.59 ms。Level 1 已拿到 Level 6 约 99% 的节省且快 3–4 倍，但照片上 L1 比 L3+ 更快且更小（如 4000×3000 照片缩到 600 方框：L1 569,345 B / 6.5 ms，L6 587,852 B / 28.1 ms），而图形 PNG 在 L6 上从 L1 的 13–14 KB 降到 8–9 KB（L1 0.3–0.7 ms、L6 1.8–4.4 ms）。因此采用上述两档自适应，不直接把全部 PNG 切到 Level 6；旧版日志里 Level 6 全量让 600px 照片 PNG 内核耗时从约 79 ms 涨到约 150 ms，未采用。

### 质量对照（33 图对 Pillow 全量解码 + LANCZOS 参考）

- 全体平均：300px PSNR 35.69 → 34.90 dB、SSIM 0.926 → 0.927；600px PSNR 36.26 → 35.37 dB、SSIM 0.929 → 0.930；对同参考 Pillow fair 旧路径 PSNR 34.39/34.73 dB、SSIM 0.918/0.922，内核仍高于 Pillow。内核输出对 Pillow fair 输出的 PSNR/SSIM 44.20/0.969、44.25/0.972 → 47.75/0.973、48.91/0.977（更接近）。33 图尺寸对照无差异。
- JPEG（4:2:0 的预期代价）：300px PSNR 32.45 → 30.22 dB（Pillow fair 30.63）、SSIM 0.9333 → 0.9355（Pillow 0.9468）；600px PSNR 33.17 → 30.64 dB（Pillow 30.89）、SSIM 0.9421 → 0.9441（Pillow 0.9529）。亮度 PSNR 因色度子采样下降，SSIM 略升，结构指标仍高于旧 4:4:4；若要维持旧 PSNR 需回退 4:4:4，会损失约三成字节节省。
- PNG：PSNR 43.90/43.83 dB、SSIM 0.9388/0.9340 前后不变（Pillow 43.92/43.84 dB、0.9389/0.9341），编码级变化为无损字节优化。
- WebP：300px PSNR 25.78 → 25.58 dB、SSIM 0.8622 → 0.8638（Pillow 25.591 dB / 0.8642）；600px PSNR 26.46 → 26.28 dB、SSIM 0.8644 → 0.8669（Pillow 26.266 dB / 0.8669）；与 Pillow 已基本同一水平。
- GIF（保留现状）：PSNR/SSIM 33.843 dB / 0.9753（300px）、37.338 dB / 0.9865（600px）不变；同参考 Pillow fair 仅 22.948 dB / 0.7623 与 25.361 dB / 0.8024。保留原因是实测现有内核输出使用了 256 项调色板中的 201–224 项、Pillow 只用 117–119 色；仅裁剪未用项无法把 GIF 的 LZW 最小码宽从 8 位降到 7 位（必须压到 ≤128 色），属于明显降色/降质，且要替换 `gif` crate 的 NeuQuant 路径，不在低风险范围内；故 `encode_gif` 保持 speed 30 与 256 色量化。

### 边界样本、编码器选项与正确性实测

- 边界样本（`.dsh/image-review/data/edge`，300px 方框，内核 → Pillow；调色板数值已更新为第四批最终值）：`palette.png` 17,051 B（RGB）→ 1,543 B（P；Pillow 950 B）；`palette_trns.png` 19,763 B（RGBA）→ 1,556 B（P；Pillow 963 B）；`gray16.png` 1,896 B（被旧路径转 RGB）→ 512 B（L，-73.0%；Pillow 386 B；该样本 IHDR 实为 8-bit 灰度而非 16-bit）；`opaque_rgba.png` 17,239 → 14,412 B（输出 RGB，Pillow 15,214 B 仍是 RGBA）；`tiny.png` 72 → 69 B（Pillow 69 B）；`gray.jpg` 4,686 → 1,858 B（Pillow 1,426 B）；`cmyk.jpg` 18,191 → 12,363 B（Pillow 32,634 B）；`exif_rot6.jpg` 18,467 → 12,418 B（Pillow 12,661 B）；`anim.webp` 4,986 → 4,720 B（单帧静态，Pillow 4,752 B）。`wide_over_side_limit.png` 仍按像素上限返回 `too_large`；非方形 `max_width=300, max_height=200` 输出 267×200 与 Pillow 一致；`alpha_bleed` 探测 `frac_red_dominant` 全为 0、透明区 RGB 均值与 Pillow 同量级。
- 调色板质量：第三批的 RGBA 最近色映射结果已弃用；第四批索引最近邻与 Pillow P 缩略图同档，详见下节第四批数据。
- JPEG 选项：四图 600 方框、质量 85、4:2:0 + 平均色度采样。baseline 标准 Huffman 73,023/75,869/41,486/60,405 B，baseline 优化 Huffman 68,692/72,402/33,193/57,557 B（四种样本全部变小，编码约 3.2–4.1 → 4.4–5.7 ms）；progressive 优化 Huffman 71,415/75,181/35,576/59,540 B，反而比 baseline 优化大，因此保持 baseline，不启用 progressive。
- WebP 输出经 RIFF 解析：不透明源为单个 `VP8 ` 块，透明源为 `VP8X` + `ALPH` + `VP8 `，均无 `VP8L`/`ANIM`/`ANMF`；alpha 透明区保留。JPEG 输出经 SOF 解析为 `SOF0`、三通道采样 `0x22,0x11,0x11`（4:2:0）；灰度源仍按既有约定输出 RGB JPEG。
- 正确性（含第四批更新）：`cubby-image` 合成测试覆盖 JPEG SOF0 采样/优化 Huffman/质量敏感性、WebP 单帧结构/alpha、PNG 灰度/L8、LA8 透明与不透明、1-bit 灰度、调色板 tRNS/裁剪/不透明、低 bit-depth 调色板 1/2/4-bit 与奇数尺寸、取消、真实 16-bit RGB16/RGBA16 降 8-bit、L16/LA16 保留及不透明 alpha 丢弃规则；条带重排回归见第四批。原有 10 项集成测试全部保留通过。
- 许可：本批新增 `jpeg-encoder` 0.7.1（`(MIT OR Apache-2.0) AND IJG`，启用 `simd`），第三方 crate 64 → 65；许可原文在 `licenses/rust/jpeg-encoder-0.7.1/`（含 `LICENSE-IJG`），并同步 `licenses/rust/README.md`、`THIRD_PARTY_NOTICES.md` 与 `native/README.md`。IJG 条款经用户明确确认，仅用于 JPEG 缩略图编码；`native/core/src/jpeg.rs` 的自写 4:4:4 编码器未改。

## 缩略图编码修正（第四批，2026-12-20 一次性本机实测）

本批修正：(1) 调色板 PNG 去掉逐像素 HashMap + 线性最近色扫描，按原始 1/2/4/8-bit 索引解码后用 `fast_image_resize` 库内 `ResizeAlg::Nearest` 缩放 `PixelType::U8` 索引，再按实际使用的源调色板项线性压缩 PLTE/tRNS 并按最小可容纳位深（1/2/4/8）重打包；不透明源不写 tRNS。(2) RGB16/RGBA16 PNG 在缩放前按满量程四舍五入降到 8-bit，输出 RGB8/RGBA8；L16/LA16 继续走 16-bit 路径。(3) `reorder_strips_jpeg` 恢复 `image` crate 的 `JpegEncoder`（4:4:4 baseline、标准 Huffman），`jpeg-encoder` 只用于 JPEG 缩略图。(4) `WebPEncodeRGBA` 返回非空指针但长度为 0 时先 `WebPFree` 再报错。数据文件在 `.dsh/image-speed/batch5/`（`palette16_bench.json`、`ab4_compare_final.json`、`e2e_final.json`、`quality_final.json`、`edge_final.json`、`review_batch4_after.json`）。

### 调色板 PNG（600×450；同轮 5 次中位；内核请求含文件解码，Pillow 计时与评审脚本一致：打开/解码在计时外，`thumbnail`+`save(optimize=True)` 在计时内）

| 样本 | HEAD 018a47d | 第三批坏路径 | 本批 fixed | Pillow P |
| --- | --- | --- | --- | --- |
| `palette_photo256`（256 色照片型） | 12.11 ms / 593,076 B RGB / PSNR 46.85 SSIM 0.9961 | 100.31 ms / 219,397 B P / 32.63 / 0.9303 | 8.58 ms / 246,455 B P / 26.33 / 0.7756 | 5.77 ms / 238,267 B P / 26.32 / 0.7752 |
| `palette_graphic32`（32 色图形） | 4.72 ms / 26,743 B RGB / 46.85 / 0.9965 | 14.82 ms / 4,243 B P / 32.81 / 0.8906 | 3.10 ms / 2,593 B P / 25.67 / 0.7882 | 1.06 ms / 2,150 B P / 25.66 / 0.7888 |
| `palette_trns_photo256`（256 色+tRNS） | 17.01 ms / 668,883 B RGBA / 44.26 / 0.9930 | 106.41 ms / 219,315 B P / 32.57 / 0.9281 | 8.88 ms / 246,468 B P / 26.33 / 0.7756 | 6.22 ms / 238,280 B P / 26.32 / 0.7752 |
| `palette_16_bits4`（16 色 4-bit） | 9.52 ms / 467,932 B RGB / 47.93 / 0.9963 | 21.53 ms / 109,292 B P(8-bit) / 31.15 / 0.8959 | 7.00 ms / 107,834 B P(4-bit) / 26.85 / 0.7523 | 9.71 ms / 104,679 B P(4-bit) / 26.85 / 0.7518 |

- 质量对照中 PSNR/SSIM 为各输出对 Pillow 全量解码 + LANCZOS 参考；fixed 与 Pillow P 几乎相同（256 色照片 26.33 vs 26.32 dB、SSIM 0.7756 vs 0.7752；32 色图形 25.67 vs 25.66 dB、0.7882 vs 0.7888；4-bit 16 色 26.85 vs 26.85 dB、0.7523 vs 0.7518）。fixed 输出与 Pillow P 输出的互比：256 色照片 PSNR 28.48 dB / SSIM 0.8914、32 色图形 28.17 / 0.9226、低色数 28.98 / 0.8866，像素有最近邻采样网格差异但同档；因此未引入 `color_quant`/`imagequant` 重新量化。字节上 fixed 比 Pillow P 多约 3.4%（256 色照片）、3.0%（4-bit 16 色）与 20.6%（小体积 32 色图形，2,593 vs 2,150 B）。
- tRNS：`palette_trns_photo256` 的 fixed 与 Pillow P 输出均解为带 transparency 的 P 图；不透明样本无 tRNS。4-bit 16 色样本输出 IHDR `bit_depth=4,color_type=3`，1/2/4/8-bit 输入与奇数尺寸/越界由 Rust 单测覆盖。
- 评审脚本 `.dsh/image-review/batch4_checks.py` 复跑（另存 `batch5/review_batch4_after.json`）：`palette_photo256` fixed 8.28 ms / Pillow 6.12 ms（前者 246,455 B、后者 238,267 B），`palette_graphic32` fixed 2.96 ms / Pillow 0.99 ms，`palette_16_bits4` fixed 6.73 ms / Pillow 9.44 ms；同一坏路径在评审原结果里曾为 147.89 ms / 23.62 ms。

### 16-bit PNG（600×450；同为同轮 5 次中位）

| 样本 | HEAD 018a47d（旧） | 第三批坏路径（16-bit 输出） | 本批 fixed | Pillow |
| --- | --- | --- | --- | --- |
| `rgb16`（1200×900 RGB16 源） | 22.82 ms / 608,194 B RGB8 | 39.67 ms / 1,476,849 B RGB16 | 28.21 ms / 548,574 B RGB8（相对坏路径 -62.9% 字节、-28.9% 耗时；相对 HEAD -9.8% 字节） | 30.57 ms / 536,244 B RGB8 |
| `rgba16`（1200×900 RGBA16，含透明区） | 28.33 ms / 567,658 B RGBA8 | 49.78 ms / 1,471,811 B RGBA16 | 34.65 ms / 570,743 B RGBA8（相对坏路径 -61.2% 字节、-30.4% 耗时；相对 HEAD +0.5% 字节） | 64.33 ms / 525,379 B RGBA8 |
| `l16`（1200×900 L16） | 15.58 ms / 526,091 B RGB8（旧错误降为彩色，PSNR 5.69 / SSIM 0.3891） | 11.87 ms / 479,683 B L16 | 12.04 ms / 479,683 B L16（PSNR 99.0 / SSIM 1.0） | 19.57 ms / 479,448 B I;16 |
| `la16`（1200×900 LA16） | 23.00 ms / 594,311 B RGBA8（旧丢灰度位深；PSNR 47.93 / SSIM 0.9950） | 23.99 ms / 637,137 B LA16 | 24.30 ms / 637,137 B LA16（PSNR 49.20 / SSIM 0.9964） | 49.04 ms / 250,962 B RGBA8 |

- RGB16/RGBA16 fixed 质量对参考与 HEAD 旧输出一致（`review_batch4_after.json`：rgb16 46.06 dB / SSIM 0.9959，rgba16 14.03 dB / 0.8231，后者为忽略 alpha 的 RGB 指标；alpha 透明区与不透明 RGBA 丢 alpha 规则由单测验证）；L16/LA16 保留 16-bit 且修复旧错误；三组字节/耗时数据同为一次性负载下测量，坏路径对比同轮完成。

### 条带重排、WebP FFI 与回归

- 条带重排恢复旧编码行为：`native/image/src/strips.rs` 改用 `image::codecs::jpeg::JpegEncoder::new_with_quality`（4:4:4、baseline、标准 Huffman）；回归测试解析输出 SOF0 采样为 `(1,1),(1,1),(1,1)` 并与直接使用该编码器的重排结果逐字节相等；缩略图仍为 `(2,2),(1,1),(1,1)`，两者路径分离。`native/core/src/jpeg.rs` 未改。
- WebP：`encode_webp` 在 `WebPEncodeRGBA` 返回后若 `output` 非空但 `len==0`，先复制空结果标记并调用 `WebPFree`，再返回 `Encode` 错误；不透明/透明 RIFF 结构断言与单帧测试继续通过。
- 33 图混合语料同轮 A/B（`ab4_compare.py`，HEAD 旧内核 vs 本批 final，每尺寸 3 轮）：300px 均值/中位 27.31/9.75 → 26.88/9.61 ms，字节 1,304,936 → 1,161,076 B（-11.0%）；600px 32.93/15.46 → 32.46/13.68 ms，字节 4,903,697 → 4,293,921 B（-12.4%）。按格式字节变化与第三批表一致：JPEG -34.8%/-38.7%、PNG -10.2%/-12.0%、WebP -8.7%/-9.1%、GIF/BMP 0%；PNG 同轮耗时 13.00→14.25 ms（300px）、14.42→16.95 ms（600px）。同轮 `bench_e2e.py` 对 Pillow：300px 内核 27.06/9.52 ms vs Pillow 27.79/12.26 ms；600px 32.36/13.48 ms vs Pillow 42.34/21.97 ms；总字节 Pillow 1,123,391/4,210,160 B，内核为 1.034×/1.020×。质量总体仍为 PSNR 34.904/35.372 dB、SSIM 0.927/0.930（33 图参考），尺寸差异 0；边界样本 `palette.png` 1,543 B P、`palette_trns.png` 1,556 B P、`gray16.png` 512 B L、`opaque_rgba.png` 14,412 B RGB，`wide_over_side_limit.png` 仍 `too_large`，非方形 267×200 与 Pillow 一致。
- 原 12 图（`.dsh/bench_thumbnail.py`，300px，4 轮 48 次）：冷启动首张 179.8 ms、`rust_failures=0`；Pillow 均值/中位 9.31/6.19 ms、4 轮累计 432,924 B；内核 7.85/5.75 ms、4 轮累计 427,264 B。33 图与 12 图字节总计/质量数据只反映对应语料；调色板与 16-bit 彩色样本的专项见上表。
