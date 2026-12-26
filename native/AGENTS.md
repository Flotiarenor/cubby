# native

Rust 原生内核 sidecar（cubby-kernel）、图像库（cubby-image）与进程内 C ABI 动态库
（cubby-image-ffi）的源码、工具链固定、许可文本与验收脚本入口。
根 [AGENTS.md](../AGENTS.md) 的全局约定仍然适用；构建命令、格式覆盖矩阵、crate 选型、
平台缓存行为与已知缺口以 [README.md](README.md) 为准，资源阈值与基准数据以
[BENCHMARKS.md](BENCHMARKS.md) 为准。本文件只写在该目录成立、且改这里时必须遵守的约定。

## 先读

- 协议 v1 的方法、错误码、能力表与负载上限是冻结契约；新增方法或字段按次版本递增
  （v1.1 新增 `image_thumbnail`，v1.2 为其增加可选 `max_width`/`max_height` 包围盒
  字段）。当前方法集为 `capabilities`、`parse_audio`、`probe_video`、
  `extract_cover`、`extract_frame`、`image_thumbnail`、`cancel`、`shutdown`，
  另有启动事件 `hello`；错误码为 `bad_request`、`not_found`、`not_a_file`、`io`、
  `unsupported_format`、`parse_failed`、`decoder_unavailable`、`frame_unavailable`、
  `too_large`、`unknown_method`、`cancelled`、`internal`。改方法、字段或错误码先改设计稿，
  再同步两侧实现，不在 Rust 里单方面扩协议。
- 写 Python 侧定位 / 构建 / 产物代码前先看 [native_platform.py](../shell/backend/native_platform.py)
  与 [build_native.py](../tools/build_native.py)；协议自检看
  [kernel_session.py](../tools/debug/kernel_session.py)。
- 改 native 目录前先读 [native/README.md](README.md)；改阈值或想加基准数据先读
  [BENCHMARKS.md](BENCHMARKS.md)。

## 命令

Rust 工具链由 `native/rust-toolchain.toml` 固定（channel 与 rustfmt、clippy 组件）。
Windows 上 cargo 默认不在 PATH 时先补 PATH；以下检查都在 `native/` 下执行：

```powershell
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
cd native
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test --locked
```

构建与产物校验（在仓库根执行）：

```powershell
venv/Scripts/python.exe tools/build_native.py
venv/Scripts/python.exe tools/build_native.py --check
```

协议会话（真实二进制；`--samples` 缺失或缺少同名样本时生成 17 种合成样本，已有同名文件
直接使用；`--no-generate` 只用已有样本）。合成 `sample.mp4` 不是真实视频：Windows 上解码器
可用时它会返回 `frame_unavailable`，验证抽帧改用 `--expect-frame` 并先把 `sample.mp4` 换成
ffmpeg 生成的真实 H.264 MP4；`--expect-no-decoder` 只适用于没有可用解码器的平台（如未安装
GStreamer 的 Linux 环境）或空注册表测试：

```powershell
venv/Scripts/python.exe tools/debug/kernel_session.py --bin native/bin/windows-x86_64/cubby-kernel.exe --samples <真实样本目录> --no-generate --expect-frame
```

（真实样本目录里放 ffmpeg 生成的真实 H.264 `sample.mp4` 与其余 16 个同名样本；合成样本
用默认生成方式构造，用于解析能力与字段断言，不用于真实抽帧。）

图像 C ABI（`native/image-ffi`，不扩展桌面 JSON 协议）：

```powershell
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
cd native
cargo build --release -p cubby-image-ffi   # 主机动态库 native/target/release/cubby_image_ffi.dll（Linux: libcubby_image_ffi.so）
cd ..
venv/Scripts/python.exe native/image-ffi/tests/ctypes_smoke.py
venv/Scripts/python.exe native/image-ffi/build_android.py --ndk <NDK r28+ 目录>  # Android aarch64/x86_64 .so 与 ELF 校验
```

Android 交叉编译需要固定工具链的 Android 目标（`rustup target add --toolchain 1.100.1
aarch64-linux-android x86_64-linux-android`）与 NDK r26+（推荐 r28c）；细节、C ABI 签名、
错误码、内存所有权与 limits 默认值见 [image-ffi/README.md](image-ffi/README.md) 与
[image-ffi/include/cubby_image.h](image-ffi/include/cubby_image.h)。

Linux 用 `venv/bin/python` 与 `native/bin/linux-x86_64/cubby-kernel`。提交前清单不含
`build_native.py` 与 `kernel_session.py`：它们是构建 / 验收工具，由打包流水线、
kernel-e2e 与需要验证 Rust 产物的本地提交前调用（登记见 [tools/AGENTS.md](../tools/AGENTS.md)）。

## 代码地图

| 路径 | 职责 | 关键符号 |
| --- | --- | --- |
| `native/Cargo.toml` | workspace 根：成员 `core`、`image`、`image-ffi` 与 `cli`、共享版本、依赖与 release profile | `workspace` |
| `native/core/src/lib.rs` | 版本常量、平台键、`--version` 行格式与公开导出 | `VERSION`、`PROTOCOL_MAJOR`、`PROTOCOL_MINOR`、`platform_key`、`version_line` |
| `native/image/` | 图像能力库（workspace 成员，cargo 包名 cubby-image）：按需解码为 RGB8/RGBA8（JPEG 缩略图走 reduced-IDCT 缩放解码）、文件头尺寸、按源格式编码的缩略图、dHash、流式动画 WebP 编码（GIF 无损/ugoira 有损不透明）、漫画条带重排；不依赖协议层；`ImageLimits` 按调用配置桌面/移动端预算 | `decode_image`、`decode_image_with_layout`、`decode_image_with_detected_alpha`、`RasterImage`、`RasterLayout`、`CancelCallback`、`ImageLimits`、`ImageError`、`image_dimensions`、`image_dimensions_with_limits`、`thumbnail_with_dimensions`、`thumbnail_with_dimensions_in_box`、`thumbnail_with_dimensions_in_box_cancellable`、`thumbnail_with_dimensions_in_box_cancellable_with_limits`、`thumbnail_jpeg`、`thumbnail_dimensions`、`thumbnail_dimensions_in_box`、`resize_rgb`、`resize_rgba`、`dhash`、`dhash_with_limits`、`gif_to_webp_lossless`、`gif_to_webp_lossless_with_limits`、`gif_to_webp_lossless_with_info`、`AnimationWebp`、`frames_to_webp_lossy`、`frames_to_webp_lossy_paths`、`frames_to_webp_lossy_paths_with_info`、`frames_to_webp_lossy_with_limits`、`reorder_strips_jpeg`、`reorder_strips_jpeg_with_limits`、`reorder_strips_jpeg_with_info_with_limits`、`reorder_rgb_rows`、`MAX_DECODE_PIXELS`、`MAX_ANIMATION_OUTPUT_BYTES` |
| `native/image/src/png_thumb.rs` | PNG 缩略图专用编码路径：灰度保留 8/16-bit，RGB/RGBA 16-bit 四舍五入降 8-bit，不透明 RGBA 仍丢弃 alpha；调色板按原始 1/2/4/8-bit 索引解码，经 `fast_image_resize` 的 `Nearest` 缩放索引，线性压缩未用 PLTE/tRNS 项并按最小位深重打包，不透明不写 tRNS；Level 1 快速编码，高度可压缩图再以 Level 6 精编 | `thumbnail_png`、`decode_png`、`palette_thumbnail`、`resize_indices_nearest`、`encode_png_output` |
| `native/image/src/strips.rs` | 漫画条带重排；JPEG 编码固定为 `image` crate 的 `JpegEncoder`（4:4:4 baseline、标准 Huffman），不使用缩略图的 jpeg-encoder 路径 | `reorder_strips_jpeg`、`reorder_rgb_rows` |
| `native/image/src/animation.rs` | 流式动画 WebP：GIF 逐帧无损、ugoira 路径/字节帧逐帧有损（丢 alpha 写不透明）；逐帧检查帧数/累计像素/取消/尺寸一致，独立动画输出上限；保留旧 `frames_to_webp_lossy` 兼容包装 | `gif_to_webp_lossless_with_info`、`frames_to_webp_lossy_paths_with_info`、`frames_to_webp_lossy_with_limits`、`AnimationWebp` |
| `native/image/src/limits.rs` | 按调用传入的资源上限：`ImageLimits::DESKTOP` 保持桌面缩略图协议与解码/缩略图/条带阈值，动画输出有意改为独立 64 MiB（旧实现复用缩略图 8 MiB；16 MiB 曾使旧 Pillow 可转换的约 17.6 MB GIF 失败）；`ImageLimits::MOBILE` 为 Android 保守预算（动画输出 8 MiB 不变）；动画与缩略图/条带输出上限独立，动画上限是编码后检查而非峰值内存上限 | `ImageLimits`、`MAX_IMAGE_SIDE`、`MAX_THUMBNAIL_BYTES`、`MAX_STRIP_OUTPUT_BYTES`、`MAX_ANIMATION_FRAMES`、`MAX_ANIMATION_TOTAL_PIXELS`、`MAX_ANIMATION_OUTPUT_BYTES`、`MAX_ANIMATION_FRAME_BYTES` |
| `native/image-ffi/` | 独立 cdylib/rlib crate（包名 cubby-image-ffi，库名 cubby_image_ffi）：稳定 C ABI，不依赖 cubby-kernel-core、不带 GStreamer/Windows 解码器；Cargo 输出 `cubby_image_ffi.dll`/`libcubby_image_ffi.so`，Android 脚本复制为 `libcubby_image.so`；全部入口 `catch_unwind`，无全局锁/全局可变解码器 | `cubby_image_thumbnail`、`cubby_image_dimensions`、`cubby_image_dhash`、`cubby_image_gif_to_webp`、`cubby_image_ugoira_to_webp`、`cubby_image_reorder_strips`、`cubby_image_cancel_create`、`cubby_image_buffer_free`、`CubbyImageBuffer`、`CubbyImageLimits`、`CubbyImageCancel` |
| `native/image-ffi/include/cubby_image.h` | ABI v1 稳定头文件：错误码、格式枚举、limits/buffer 结构、取消/释放与六类函数声明 | `CUBBY_IMAGE_ERR_*`、`CubbyImageBuffer`、`CubbyImageLimits`、`CubbyImageCancel` |
| `native/image-ffi/build_android.py` | 可复用 Android 交叉编译脚本：发现 NDK、设 linker/CC、传 `-Wl,-z,max-page-size=16384`、llvm-readelf 校验 `PT_LOAD` 16 KB 页对齐与 `NEEDED`、llvm-nm 校验导出符号、复制到 `native/bin/android/<abi>/` | `find_ndk`、`verify_elf`、`TARGETS` |
| `native/image/examples/probe.rs` | 试验用命令行入口：逐项调用图像库供与 Pillow 的样本对拍 | `info`、`dhash`、`thumb`、`strips` |
| `native/core/src/protocol.rs` | 请求 / 响应信封、行级解析与校验、响应行长度上限改写 | `Request`、`Response`、`parse_request_line`、`encode_response_line`、`best_effort_id` |
| `native/core/src/capabilities.rs` | `hello` 与 `capabilities` 的同构负载、方法 / 特性 / 解析矩阵常量 | `hello_payload`、`capabilities_payload`、`METHODS`、`FEATURES`、`AUDIO_EXTS`、`VIDEO_EXTS`、`EMBEDDED_COVER_EXTS` |
| `native/core/src/error.rs` | 错误码枚举、错误结构、IO 错误归类 | `ErrorCode`、`KernelError`、`KernelResult` |
| `native/core/src/limits.rs` | 所有资源 / 负载阈值与原始帧校验 | `MAX_CONTROL_LINE_BYTES`、`MAX_RESPONSE_LINE_BYTES`、`MAX_COVER_BYTES`、`MAX_FRAME_BYTES`、`validate_raw_frame` |
| `native/core/src/path_guard.rs` | 路径形态校验、只读打开、普通文件判定、Windows 长路径前缀 | `OpenedFile`、`open_media`、`validate_path` |
| `native/core/src/api.rs` | 业务方法（解析 / 探测 / 封面 / 抽帧 / 图像缩略图）的参数校验、能力判定、解析 / 解码调用与结果 JSON | `handle_request`、`PROCESS_METHODS`、`handle_image_thumbnail` |
| `native/core/src/cancel.rs` | 共享取消标志与检查点 | `CancelToken` |
| `native/core/src/parsers/` | 全部格式解析：WAV、MP3（ID3v2 / ID3v1）、FLAC、M4A / MP4 / MOV、AAC（ADTS + ID3v2）、Ogg / Opus、ASF（WMA / WMV）、APE（MAC + APEv2）、WavPack（+ APEv2）、EBML（MKV / WebM）、AVI、FLV、内嵌封面与分派 | `parse_audio`、`probe_video`、`extract_cover`、`CoverState`、`CoverCollector`、`AudioTags`、`parse_comment_block` |
| `native/core/src/matrix_tests.rs` | 能力矩阵自检：遍历声明的 10 个音频与 7 个视频扩展名，构造 17 种合成容器验证字段形状、`null` 语义、未声明操作的 `unsupported_format` 与损坏文件的 `parse_failed` | — |
| `native/core/src/decoder.rs` | 视频解码器 trait、解码上下文、注册表（平台注册 / 按容器列出候选 / 能力条目 / 平台环境准备与清理） | `VideoDecoder`、`DecodeContext`、`DecoderRegistry`、`RawFrame`、`register_platform_decoders`、`prepare_platform_environment`、`cleanup_platform_environment` |
| `native/core/src/windows_decoder/` | Windows 平台解码器（S5）：Media Foundation 主、Shell 缩略图次级；按需 COM 初始化、STA 线程、位图读回与 RGB8 转换 | `MediaFoundationDecoder`、`ShellThumbnailDecoder`、`copy_rgb32`、`hbitmap_to_frame`、`register_for_tests` |
| `native/core/src/linux_decoder/` | Linux 平台解码器（S6）：`gstreamer`，运行时 `dlopen` GStreamer（不形成构建期链接）；`playbin` + `appsink` 按 seek 取 RGB8、探测库 / 核心元素 / 解复用器、每进程临时 registry 与清理 | `GStreamerDecoder`、`Runtime`、`file_uri`、`RgbLayout`、`prepare_environment`、`cleanup_environment` |
| `native/core/src/frame.rs` | 抽帧公共路径：像素 / 输出上限、等比缩放、JPEG 编码与质量映射 | `finalize_frame`、`resize_bilinear`、`jpeg_quality_for`、`check_frame_size` |
| `native/core/src/jpeg.rs` | 基线 JPEG 编码（4:4:4、顺序 DCT、标准 Huffman 表） | `encode_rgb` |
| `native/cli/src/main.rs` | 进程入口：`--version`、参数与退出码、退出前清理平台临时资源 | `main` |
| `native/cli/src/server.rs` | 协议循环：行上限读取、并发池、取消、单写者 stdout、`shutdown` 与 EOF 退出；启动前做平台环境准备 | `run`、`Output`、`InFlight`、`Dispatcher`、`read_limited_line`、`spawn_pool` |
| `native/cli/tests/protocol_loop.rs` | 真实二进制上的协议验收（握手、并发、取消、非法行、超长行、退出码） | — |

## 约定

- **stdout 只写协议行**（`--version` 例外）：库代码不向 stdout 打印任何内容，人类日志
  一律写 stderr。`hello`、响应、`cancel` 应答与 `shutdown` 应答都由协议循环单写者
  逐行写出并 flush。
- **单写者与线程分池**：`stdin` 由独立读线程按 1 MiB 行上限读取；分发线程即时处理
  `cancel`，其余请求登记到在途表后按方法投入短请求池（4 个 worker）、抽帧池（2 个
  worker）或图像缩略图池（`IMAGE_POOL_WORKERS` 上限 6，运行时不超过可用并行度）；
  `extract_frame` 只走抽帧池，`image_thumbnail` 只走图像缩略图池。响应按 id 关联、
  允许乱序。修改并发结构时保持
  "接收循环不被业务处理阻塞"与"`cancel` 即时生效"两条语义，
  `native/cli/tests/protocol_loop.rs` 的并发 / 取消用例必须继续通过。
- **取消检查点边界**：`image_thumbnail` 在解码前后、缩放前后、编码前后检查取消，JPEG
  缩放解码还通过 zune-jpeg 协作取消；单次底层 PNG/WebP 解码或各编码器调用内部不可抢占，
  PNG 快速/精编两遍之间也检查取消；文档不宣称能在调用中途立即停止。
- **图像 C ABI 不扩展桌面 JSON 协议**：`image_thumbnail` 仍是 sidecar 唯一图像方法；
  尺寸、dHash、动画与条带能力只经 cubby-image 库与 `native/image-ffi` 的 C ABI 暴露。
  C ABI 保持 `#[repr(C)]` + `extern "C"`，不跨边界传 Rust 类型/`Result`/`String`/serde；
  输出缓冲必须经 `cubby_image_buffer_free` 释放；错误码固定为 `ok`/`unsupported`/
  `invalid_image`/`too_large`/`io`/`cancelled`/`internal` 与参数类 `invalid_argument`；
  取消句柄为原子标志、可跨线程 `trigger`；调用方必须保持句柄存活到所有使用它的调用返回，
  `cubby_image_cancel_free` 不得与 `trigger` 或任何使用该句柄的调用并发，且每个非空句柄
  只能释放一次（禁止二次释放）；各入口在参数/路径/文件校验前尽早复制取消标志的 `Arc` 并持有到返回，
  仅为内部加固、不改变调用方存活义务。新增外部依赖仍按许可规则登记（本 crate 无新增
  第三方依赖）。
- **`ImageLimits` 按值传入，禁止全局可变状态**：旧的无 limits Rust 入口保持 `DESKTOP`
  默认，C ABI 的 `NULL` limits 在 Android 目标取 `MOBILE`、其余取 `DESKTOP`；修改默认
  阈值时同步 `native/README.md`、`native/BENCHMARKS.md` 与 `native/image-ffi/README.md`。
  动画输出上限与缩略图/条带输出上限相互独立，不能互相复用；动画输出上限是 `finalize`
  之后的编码后检查，不是峰值内存上限（编码器内部累计帧数据，随后还会复制输出）。
- **动画流式约束**：GIF 与 ugoira 逐帧解码后立即送入 `webp_animation::Encoder`，不得
  `collect_frames()` 或保留全部 RGBA 帧；ugoira 默认丢 alpha（RGB 保留、alpha 写 255），
  与旧 Pillow `convert("RGB")` 兼容；GIF 单帧输出静态无损 WebP（VP8L，无 ANIM），多帧才
  是带 ANIM 的动画容器；`animation.rs` 单测用带 Drop 计数的假帧迭代器证明任意时刻只保留
  当前帧缓冲。
- **能力表与实现一一对应**：`METHODS`、`FEATURES` 与 `parsers` 矩阵随实现更新，不预先
  申报尚未实现的格式；S2b 起由 `matrix_tests.rs` 的自检用例遍历声明矩阵（每个扩展名
  必须能解析出声明的字段形状，未声明的操作返回 `unsupported_format`）。新增格式时同时
  更新能力表、`matrix_tests.rs` 的合成容器、`tools/debug/kernel_session.py` 的样本
  构造器与 `native/README.md` 的覆盖表；`decoders.video_frame` 只列运行期 `is_available`
  为真的解码器。
- **路径契约只在 `path_guard.rs` 实现**：不接收相对路径、空路径、含 NUL 的路径与
  Windows 设备命名空间；只读打开、只接受普通文件、符号链接按目标判定、UNC 按普通文件
  检查、Windows 打开前补长路径前缀；内核不按环境变量解析路径。Python 侧的非 UTF-8
  路径拒绝不进入内核（本目录没有对应逻辑，不要在这里补）。
- **解析器规则**：缺失标签返回 `null`，不填默认值；`track` 归一化为非负整数或 `null`；
  `has_cover` / `has_embedded_cover` 与 `extract_cover` 同一判据（负载上限内可取字节）；
  超过封面单块上限不复制像素（`CoverState` 记 `too_large`，`parse_audio.has_cover` 为
  `false`、`extract_cover` 返回 `too_large`）；只读打开、不写媒体文件；按容器规范
  独立实现。
- **资源上限集中在 `limits.rs`**：新增阈值或修改阈值时同步 `native/README.md` 与
  [BENCHMARKS.md](BENCHMARKS.md) 的阈值表（阈值与依据必须能被复核）；解析器循环、盒嵌套
  与单文件上限都要有对应常量，不在解析器里散落魔数。
- **解码器 trait 已冻结**：解码器实现只产出 RGB8 原始帧，缩放、JPEG 编码、像素上限与
  输出字节上限统一走 `frame.rs` 的 `finalize_frame`；`decode_frame` 内用
  `DecodeContext` 的检查点处理取消与单 seek 时间预算。新增解码器时同步注册表、能力表、
  `native/README.md` 的平台段与 `license`（如引入 crate）。
- **平台解码器按套间与优先级注册**：注册表由 `DecoderRegistry::platform()` 构造（CLI 启动时
  调用一次），Windows 上先 `media_foundation` 后 `shell_thumbnail`；`capabilities` 只列
  `is_available` 为真的项，`extract_frame` 用 `candidates_for` 按顺序逐个候选尝试全部 seeks，
  前一个取不到帧才轮到下一个。COM 初始化放在各自使用处：Media Foundation 在抽帧池工作
  线程按 MTA，Shell 缩略图在独立 STA 线程；初始化失败只让对应解码器不可用，不影响解析与
  `parse_audio`。容器声明是"交给该解码器尝试"的范围，不保证每个文件都能出帧（缺扩展 /
  缺缩略图处理程序时按 `frame_unavailable` 返回）。
- **Linux 解码器只在运行时加载 GStreamer**：`native/core/src/linux_decoder/` 用 `dlopen` /
  `dlsym` 按 soname 加载库，不在 `Cargo.toml` 声明 GStreamer 依赖、不硬链接（产物不得出现
  GStreamer 的 `DT_NEEDED`）；`linux_decoder` 只用标准库与系统 `libdl`。探测失败（库、符号、
  `gst_init`、核心元素）只让 `gstreamer` 不可用：`capabilities.decoders.video_frame` 为空，
  解析仍可用；容器按解复用器工厂是否存在逐个声明，缺解码插件按 `frame_unavailable` 返回。
  不要改回 `gst-launch-1.0` 子进程方案（没有 seek 能力，且无法走公共 RGB8 路径）；也不要
  在单个 `gst_parse_launch` 字符串里拼带空格的嵌套视频分支属性（实测静默丢 `appsink`），
  用 `gst_parse_bin_from_description` + `g_object_set`。CLI 在创建线程前调用
  `prepare_platform_environment`、退出前调用 `cleanup_platform_environment`；GStreamer registry
  是临时目录下的每进程独立文件（固定缓存会让新装插件不可见），不要在用户缓存目录生成
  registry。新增平台解码器时同时更新注册、能力说明与 `native/README.md` 的平台段。
- **平台键与相对路径不在这里另写一份**：唯一实现是
  [native_platform.py](../shell/backend/native_platform.py)；Rust 侧 `hello.platform`
  输出同一组键（`platform_key`）。
- **产物位置**：`native/bin/<platform-key>/` 是唯一复制目标，由 `build_native.py` 用
  `shutil.copy2` 写入（保留 Linux 可执行位）；`native/target/` 不进打包收集范围。
  `build_native.py` 的 cwd 固定为 `native/` 且复制语义不得改动（rustup 按当前目录命中
  `rust-toolchain.toml`；`copy2` 丢失可执行位会让产物在 Linux 不可执行）。
- **测试只用合成容器**：真实媒体样本不入仓；Rust 单元测试在用例内构造最小容器，CLI
  集成测试拉起真实二进制并写临时文件。`cargo test --locked` 必须通过；不要用跳过或
  忽略用例代替。
- **许可**：[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) 是许可清单的单一来源；
  新 crate 的许可全文放 `licenses/rust/<crate>-<version>/`，并同步
  [licenses/rust/README.md](../licenses/rust/README.md)、`native/README.md` 与 `THIRD_PARTY_NOTICES.md`。
  只接受 MIT / Apache-2.0 / BSD / Unlicense 等宽松许可（jpeg-encoder 的 IJG 条款经用户明确
  确认，仅用于 cubby-image 的 JPEG 缩略图编码，原文与声明仍须登记）；不引自带视频解码器的 crate。
- **日志与敏感信息**：stderr 日志不带 `data_b64` 与完整媒体路径；错误消息只带方法、错误
  码与必要的短说明。`parse_audio` / `probe_video` 的结果字段按冻结字段集输出，不因诊断
  需要扩字段。
- **文档分工**：`README.md` 写构建、覆盖矩阵、crate 选型、平台缓存与路径契约；
  `BENCHMARKS.md` 写阈值依据与实测数据；本文件只写约定与阅读路径，三者不互相复制清单。

## 相关文件

- [README.md](README.md)：构建命令、格式覆盖、平台缓存行为、crate 与许可边界、已知缺口
- [BENCHMARKS.md](BENCHMARKS.md)：资源阈值与依据、S2a / S2b / S4 / S5 / S6 / S8 基准段
- [image-ffi/README.md](image-ffi/README.md)：C ABI v1、错误码/所有权/取消、limits 桌面与移动端默认值、主机 ctypes 冒烟与 Android 交叉编译说明
- [image-ffi/include/cubby_image.h](image-ffi/include/cubby_image.h)：C ABI 稳定头文件
- [../licenses/rust/README.md](../licenses/rust/README.md)：crate 的许可文本布局与清单
- [../THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)：第三方作品声明（单一来源）
- [../shell/backend/native_platform.py](../shell/backend/native_platform.py)：平台键与内核相对路径的唯一实现
- [../tools/build_native.py](../tools/build_native.py)：构建、复制与 `--check`
- [../tools/debug/kernel_session.py](../tools/debug/kernel_session.py)：真实二进制协议会话与样本断言
- [../tools/AGENTS.md](../tools/AGENTS.md)：构建 / 验收工具在工具目录里的登记
- [../docs/Releases/AGENTS.md](../docs/Releases/AGENTS.md)：产物收集与发布门禁的规则
