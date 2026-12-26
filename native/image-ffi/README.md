# cubby-image-ffi

`cubby-image` 的稳定 C ABI 动态库：把缩略图、尺寸、dHash、GIF→无损 WebP、ugoira 帧序列→
有损 WebP、漫画条带重排六类图像操作暴露给进程内调用方。

- **Android**：`libcubby_image.so`（`aarch64-linux-android`、`x86_64-linux-android` 等），
  由 Python ctypes 或 Kotlin JNI 在进程内加载；不启动 sidecar，不依赖 `cubby-kernel-core`，
  不带 GStreamer / Windows 媒体解码器，libwebp 由 NDK clang 静态编译进 `.so`。
- **桌面主机**：Cargo 产物为 `cubby_image_ffi.dll`（Windows）或 `libcubby_image_ffi.so`
  （库目标名 `cubby_image_ffi`，避免与 `cubby-image` 的 `libcubby_image.rlib` 在同一个
  `target/` 下重名；需要交付名 `cubby_image.dll`/`libcubby_image.so` 时复制重命名即可，
  Android 脚本会自动复制为 `libcubby_image.so`）。用于 ctypes 冒烟与开发期验证。
  桌面 sidecar 的 JSON 协议不扩展，`image_thumbnail` 仍是唯一图像协议方法。
- 头文件：[include/cubby_image.h](include/cubby_image.h)（ABI v1，`#[repr(C)]` 结构 +
  `extern "C"` 函数，不跨边界传 Rust 类型 / `Result` / `String` / serde）。
- Python 运行时统一经 `shell/backend/image_native.py` 调用（纯标准库 ctypes）：桌面库由
  `tools/build_native.py` 与内核一起复制到 `native/bin/<platform-key>/` 并由
  `docs/Releases/spec_common.py` 收集；Android 由 Gradle 打包并由引导器设置
  `CUBBY_IMAGE_LIBRARY` 指向应用 native library 目录中的 `libcubby_image.so`。
  环境变量 `CUBBY_IMAGE_LIBRARY`/`CUBBY_IMAGE_LIB` 可传完整库路径或 `off`（测试/诊断）。

## 构建与测试

```powershell
# 仓库根；cargo 不在 PATH 时先补 $env:USERPROFILE\.cargo\bin
cd native
cargo test --locked --workspace            # 包含 cubby-image-ffi 的 Rust FFI 集成测试
cargo clippy --all-targets -- -D warnings
cargo fmt --check
cargo build --release -p cubby-image-ffi   # native/target/release/cubby_image_ffi.dll（Windows）
cd ..
venv/Scripts/python.exe native/image-ffi/tests/ctypes_smoke.py
```

`tests/ctypes_smoke.py` 用 Pillow 生成夹具并作为对拍 oracle（仅开发期），覆盖六类操作、
loop/时长/像素/alpha、错误码与清零、limits、取消句柄、输出释放与重复释放、8 线程并发。

### Android 交叉编译

前置：

- Rust 固定工具链（`native/rust-toolchain.toml`，当前 1.100.1）安装 Android 目标：
  `rustup target add --toolchain 1.100.1 aarch64-linux-android x86_64-linux-android`
  （或按 toolchain 文件安装后用 `cargo` 自动命中）。
- Android NDK r26+（推荐 **r28c / 28.2.13676358** 或更新，默认 16 KB 页对齐）。本机曾用
  r28c 实测；NDK 位于 `ANDROID_NDK_HOME` / `ANDROID_NDK_ROOT` / `ANDROID_HOME/ndk/*` /
  `LOCALAPPDATA/Android/Sdk/ndk/*` 时脚本自动发现，也可 `--ndk` 显式指定；显式指定的路径
  不可用（缺 clang/llvm-readelf/llvm-nm 或 sysroot）时脚本直接失败，不回退到环境发现。

```powershell
# 仓库根，venv 或其他 Python 3 均可
venv/Scripts/python.exe native/image-ffi/build_android.py --ndk D:\Android\ndk\28.2.13676358
# 或只构建一个 ABI / 调整 API 级别（探针工程 minSdk=26）
venv/Scripts/python.exe native/image-ffi/build_android.py --targets aarch64-linux-android --api 26
```

脚本行为：

1. 用 NDK 的真实 `clang.exe` 作为 `CARGO_TARGET_<TRIPLE>_LINKER` 与 C 编译器（`CC_*`），
   显式传 `--target=<triple><api>` 与 `-C link-arg=-Wl,-z,max-page-size=16384`，并设置
   `ANDROID_NDK_HOME`/`ANDROID_NDK_ROOT` 供 `libwebp-sys2` 的 cc 构建使用。
2. `cargo build --release --locked -p cubby-image-ffi --target <triple>`。
3. 用 NDK `llvm-readelf` 校验所有 `PT_LOAD` 的 `Align >= 0x4000`（16 KB 页），`NEEDED`
   必须是白名单 `{libdl.so, libm.so, libc.so}` 的子集（不含 GStreamer/Windows 等其他库）；
   用 `llvm-nm` 校验动态导出符号集合**精确等于** 12 个必需 `cubby_image_*` 符号。
4. 把 Cargo 产物 `target/<triple>/release/libcubby_image_ffi.so` 复制为
   `native/bin/android/arm64-v8a/libcubby_image.so` 与
   `native/bin/android/x86_64/libcubby_image.so`（`--out-dir` 可改；`native/bin/` 被
   `.gitignore` 忽略，不入库）。

> 实测（2026-12-20，Windows 主机 + NDK r28c + Rust 1.100.1）：两个 ABI 均编译成功，
> `PT_LOAD` 对齐全部为 `0x4000`，`NEEDED` 只有 `libdl.so`、`libm.so`、`libc.so`。
> 真机/模拟器上的 ctypes 加载与运行未在本机完成，属于 Python/Android 适配侧后续验证项。
> 若本机没有 NDK，主机 DLL 构建、Rust 测试与 ctypes 冒烟仍可独立完成；Android 产物
> 需按上述步骤安装工具链后生成。

## C ABI 一览（ABI v1）

```c
uint32_t cubby_image_abi_version(void);
int32_t  cubby_image_default_limits(CubbyImageLimits *out);

CubbyImageCancel *cubby_image_cancel_create(void);
void cubby_image_cancel_trigger(CubbyImageCancel *cancel);
void cubby_image_cancel_free(CubbyImageCancel *cancel);
void cubby_image_buffer_free(CubbyImageBuffer *buf);

int32_t cubby_image_thumbnail(const char *path, uint32_t max_width, uint32_t max_height,
                              uint8_t quality, const CubbyImageLimits *limits,
                              const CubbyImageCancel *cancel, CubbyImageBuffer *out);
int32_t cubby_image_dimensions(const char *path, uint32_t *out_width, uint32_t *out_height,
                               const CubbyImageLimits *limits);
int32_t cubby_image_dhash(const char *path, uint64_t *out_hash,
                          const CubbyImageLimits *limits, const CubbyImageCancel *cancel);
int32_t cubby_image_gif_to_webp(const char *path, const CubbyImageLimits *limits,
                                const CubbyImageCancel *cancel, CubbyImageBuffer *out);
int32_t cubby_image_ugoira_to_webp(const char *const *frame_paths, size_t frame_count,
                                   const uint32_t *delays_ms, float quality, int32_t loop_count,
                                   const CubbyImageLimits *limits,
                                   const CubbyImageCancel *cancel, CubbyImageBuffer *out);
int32_t cubby_image_reorder_strips(const uint8_t *data, size_t len, uint32_t segments,
                                   uint8_t quality, const CubbyImageLimits *limits,
                                   const CubbyImageCancel *cancel, CubbyImageBuffer *out);
```

| 操作 | 输入 | 成功输出 | 关键语义 |
| --- | --- | --- | --- |
| `thumbnail` | UTF-8 绝对路径（png/jpg/jpeg/gif/bmp/webp） | `CubbyImageBuffer`：源格式编码字节、`mime`、`format`、`width`/`height`、`frames=1` | 包围盒 `max_width`/`max_height` 1..=4096，`quality` 1..=100；不放大、取整与 Pillow `thumbnail` 一致；PNG 保留灰度/16-bit/调色板/alpha 语义（见 `native/image`） |
| `dimensions` | 路径 | `out_width`/`out_height` | 先做 `max_file_bytes` 与格式校验（不支持的扩展名→unsupported；受支持扩展名但内容损坏/垃圾→invalid_image，详见错误码表），再只读文件头取尺寸；任一非空输出指针入口先清零，另一个为 NULL 时返回 invalid_argument 且已清空的保持 0 |
| `dhash` | 路径 | `uint64_t`（入口先清零） | 与 Pillow 存在已知 1–4 bit 差异，是唯一运行时算法；取消在解码/缩放前后检查 |
| `gif_to_webp` | `.gif` 路径 | WebP 字节、`mime=image/webp`、`format=WEBP`、`width`/`height`、`frames` | **多帧**：带 ANIM 的无损动画 WebP，保留 GIF 有限/无限循环次数（0=无限）与逐帧时长；**单帧**：静态无损 WebP（VP8L，无 VP8X/ANIM/ANMF，无 loop/duration 语义）；**流式**逐帧解码并立即 `add_frame` |
| `ugoira_to_webp` | `frame_paths` 数组 + `frame_count`、等长 `delays_ms`、`quality` 0..=100、`loop_count` 0..=65535 | WebP 字节、`mime=image/webp`、`format=WEBP`、`width`/`height`、`frames` | 逐帧读路径→解码为**不透明 RGBA**（丢 alpha 值，RGB 保留，与旧 Pillow `convert("RGB")` 一致）→立即编码；一次只保留当前帧；`delay=0` 按 100 ms；有损质量 |
| `reorder_strips` | 压缩字节指针+长度（PNG/JPEG/WebP/GIF/BMP）、`segments` 0..=256、`quality` 1..=100 | JPEG 字节（4:4:4 baseline、标准 Huffman）、`mime=image/jpeg`、`format=JPEG`、`width`/`height`、`frames=1` | 输入字节 > `max_file_bytes`→too_large；解码前按文件头尺寸预检；`height < segments`（`base==0`）与 `segments=0/1` 原样返回（仍重新编码 JPEG）；取消在解码/重排/编码前后检查 |

### 路径与参数校验

- 路径必须是 NUL 结尾的 UTF-8 字符串，非空、长度 ≤ `CUBBY_IMAGE_MAX_PATH_BYTES`（32768
  字节，不含 NUL）、且为绝对路径；否则 `invalid_argument`。相对路径不做隐式解析。
- 所有入口 `catch_unwind`；空指针、非法 UTF-8、越界参数返回 `invalid_argument`；
  输出结构/输出标量在入口与失败路径清零（`data=NULL,len=0,width=height=frames=format=0,mime=NULL`；
  `out_hash=0`；`out_width`/`out_height` 各自只要非空就先清零，另一个为 NULL 时返回
  `invalid_argument` 且已清零的保持 0）。`out` 为空指针时返回 `invalid_argument`（无可清空对象）。
- 输出缓冲由 Rust 全局分配器分配，调用方复制后必须调用 `cubby_image_buffer_free(&buf)`；
  该函数释放 `data` 并把整个结构清零，对同一结构体重复调用安全（幂等）。**重新使用同一个
  非空输出结构体前必须先对旧缓冲调用 `buffer_free`**，否则旧分配会被覆盖泄漏；只能对
  本库写入或全零清零过的结构体调用，不要把同一 `data` 复制给两个结构体分别释放。
  `mime` 是静态 C 字符串，不需要也不能释放。不要用 libc `free`。
- 取消句柄契约（必须严格遵守）：
  - `CubbyImageCancel` 内部是 `Arc<AtomicBool>`；`trigger` 可从任意线程并发调用，多个
    调用可共享同一句柄。
  - 调用方必须保持句柄存活直到**所有**使用它的 FFI 调用返回。`cubby_image_cancel_free`
    不得与 `trigger` 或任何传入该句柄的调用并发（包括刚进入、尚未完成参数/路径/文件校验
    的调用）。
  - 每个非空句柄只能 `free` 一次，**不得二次释放**（未定义行为；与对同一结构体幂等清零的
    `buffer_free` 不同）。`free` 之后不得再把旧指针传给 `trigger`、`free` 或任何入口。
  - 代码加固：每个接受 `cancel` 的 FFI 入口都会在函数第一行、完成任何参数/路径/文件校验
    之前复制取消标志的 `Arc` 并持有到函数返回，把内部竞态窗口缩到最小；但这只是内部
    生命周期加固，不改变调用方必须保持句柄存活到所有调用返回的义务，也不使并发 `free`
    成为合法用法。

### 错误码与 `ImageError` 映射

| FFI 常量 | 值 | 来源（`cubby-image::ImageError` 等） | 典型场景 |
| --- | --- | --- | --- |
| `CUBBY_IMAGE_OK` | 0 | 成功 | — |
| `CUBBY_IMAGE_ERR_UNSUPPORTED` | 1 | `Unsupported`；路径扩展名不在白名单，或无扩展名提示的内存字节无法识别魔数 | `.txt` 等不支持扩展名；`reorder_strips` 传入任意非图像字节 |
| `CUBBY_IMAGE_ERR_INVALID_IMAGE` | 2 | `Decode`；受支持格式/扩展名提示下内容损坏、截断（含解码器报 `UnexpectedEof`/`InvalidData`） | 受支持扩展名但内容为垃圾（如 `fake.png` 存文本）、截断 PNG/GIF、坏帧、尺寸不一致的 ugoira 帧 |
| `CUBBY_IMAGE_ERR_TOO_LARGE` | 3 | `TooLarge` | 超 `max_side`/`max_decode_pixels`/输出/帧数/文件大小 |
| `CUBBY_IMAGE_ERR_IO` | 4 | `Io` | 文件不存在、非普通文件、权限、I/O 失败 |
| `CUBBY_IMAGE_ERR_CANCELLED` | 5 | `Cancelled` | 取消句柄已触发 |
| `CUBBY_IMAGE_ERR_INTERNAL` | 6 | `Encode`（编码器失败）、panic、内部不变量 | libwebp/编码失败、`catch_unwind` 兜底 |
| `CUBBY_IMAGE_ERR_INVALID_ARGUMENT` | 7 | `InvalidArgument` + FFI 入口参数校验 | 空指针、非 UTF-8、相对路径、路径过长、包围盒/质量/段数/loop 越界、全零 limits、非有限 quality |

`invalid_argument` 是七个核心错误码之外的参数类补充，便于调用方把“调用方 bug”与
“图像内容/资源限制”分开；头文件与测试同步锁定该值。

## 资源上限（`ImageLimits` / `CubbyImageLimits`）

`cubby-image` 的全部阈值由 `ImageLimits` 按调用传入（值类型，无全局可变状态）；旧的无
limits 参数 Rust 入口等价于 `DESKTOP`。C ABI 的 `limits` 传 `NULL` 使用当前编译目标默认：
`target_os = "android"` 用 `MOBILE`，其余（Windows/Linux/macOS 主机）用 `DESKTOP`；
`cubby_image_default_limits` 返回当前目标默认值，调用方可修改后显式传回。结构字段全为零
或任一字段为零返回 `invalid_argument`。

| 字段（`CubbyImageLimits` / `ImageLimits`） | 桌面默认 `DESKTOP` | 移动端建议 `MOBILE` | 说明 |
| --- | --- | --- | --- |
| `max_side` | 32768 | 16384 | 单边像素上限；解码前按文件头尺寸拦截 |
| `max_decode_pixels` | 100,000,000 | 40,000,000 | 总解码像素上限（RGBA 约 400 MiB / 160 MiB） |
| `max_file_bytes` | 512 MiB | 256 MiB | 路径型源文件预检上限：核心 `thumbnail`/`dhash`/`dimensions`（with_limits 路径）与 `gif_to_webp` 的源文件，以及 `reorder_strips` 的输入字节缓冲；**ugoira 帧路径是例外**，逐帧只看 `max_animation_frame_bytes` |
| `max_thumbnail_output_bytes` | 8 MiB | 4 MiB | 缩略图编码输出上限 |
| `max_strip_output_bytes` | 8 MiB | 6 MiB | 漫画条带 JPEG 输出上限（独立于缩略图） |
| `max_animation_frames` | 2000 | 1000 | 动画帧数上限（Pixiv 业务侧另有 1000 帧上限） |
| `max_animation_total_pixels` | 400,000,000 | 120,000,000 | 动画累计解码像素上限，逐帧累加 |
| `max_animation_output_bytes` | 64 MiB | 8 MiB | 动画 WebP 输出上限，**不复用缩略图 8 MiB**；桌面值从旧实现复用缩略图的 8 MiB 有意改为 64 MiB（覆盖旧 Pillow 可转换的约 17.6 MB 大型 GIF/ugoira；桌面 JSON 协议只暴露 thumbnail，协议行为不变；移动端保持 8 MiB）；是 `finalize` 之后的**编码后检查**，不是峰值内存上限 |
| `max_animation_frame_bytes` | 64 MiB | 32 MiB | 单帧压缩文件/字节缓冲上限（ugoira 路径逐帧预检） |

移动端默认更保守的原因是进程内调用与 Python/WebView 共享同一进程地址空间、设备内存与
CPU 更紧；移动端 `max_animation_total_pixels` 仍流式处理（不同时保留多帧解码结果），
主要限制总解码工作量而非峰值帧缓存。Rust 侧不再使用全局 `MAX_*` 参与新逻辑；旧常量
（`MAX_IMAGE_SIDE` 等）保留为桌面默认值的公开别名供兼容引用。

### 错误分类实际行为

- FFI 路径入口先校验扩展名白名单（`png/jpg/jpeg/gif/bmp/webp`，`gif_to_webp` 只允许 `gif`，
  ugoira 每帧同白名单）：不在白名单返回 `unsupported`，不会尝试解码；路径还必须 UTF-8、
  绝对、非空、≤`CUBBY_IMAGE_MAX_PATH_BYTES`。
- 通过扩展名校验后，解码走 `image::ImageReader::open(path).with_guessed_format()`：内容魔数
  可识别时**内容优先**（可覆盖误导性的受支持扩展名提示）；内容无法识别时沿用扩展名提示
  选择解码器。因此受支持扩展名但内容为垃圾/截断（如 `fake.png` 存文本）在
  `thumbnail`/`dimensions`/`dhash` 返回 `invalid_image(2)`，而不是 `unsupported(1)`。
- `reorder_strips` 接收内存字节，没有路径扩展名提示：完全无法识别魔数时返回
  `unsupported(1)`；可识别出受支持格式但内容截断/损坏返回 `invalid_image(2)`。
- `unsupported` 不会被用作“解码失败的兜底”；`Encode` 失败与 panic 归 `internal(6)`。

## 流式与内存行为

- **GIF→无损 WebP**：`gif_to_webp_lossless_with_info` 直接用 `GifDecoder::into_frames()`
  迭代器；每帧 `into_buffer()` 取得 RGBA 原缓冲（无 clone）后立即传入
  `webp_animation::Encoder::add_frame`，循环结束即释放。不调用 `collect_frames()`，不保留
  `Vec<RgbaImage>`。`animation.rs` 单元测试用带 Drop 计数的假帧迭代器断言：迭代器每次
  取下一帧时上一帧缓冲已经释放（任意时刻 live 帧缓冲 ≤1），编码结束后全部帧缓冲均已
  Drop，比源码文本断言更强。
- **ugoira→有损 WebP**：路径入口逐帧 `std::fs::read` → 按文件头预检尺寸 → 解码为 RGBA →
  把 alpha 写为 255（保留 RGB，丢弃透明）→ 立即 `add_frame` → 释放；同一时刻只保留当前
  一帧 RGBA。旧的 `frames_to_webp_lossy(&[Vec<u8>], ...)` 保留为兼容包装并复用同一流式
  编码器（调用方本来就持有压缩帧数组；编码器不保留已解码帧）。
- **单帧 GIF 兼容性**：`webp-animation`/libwebp 对单帧输入输出**静态无损 WebP**（VP8L，
  不含 VP8X/ANIM/ANMF），没有 loop/duration 语义，`frames=1`、像素无损；这更接近旧 Pillow
  单帧静态输出。多帧 GIF 才输出带 ANIM 块的动画容器并保留 loop。Rust 测试与 ctypes 冒烟
  都分别断言单帧无 ANIM、多帧有 ANIM 且 loop 正确。
- **ugoira alpha**：与旧 Pillow `convert("RGB")` 对齐——丢弃 alpha 值而不做合成，RGB 通道
  原样保留；WebP 输出无 `ALPH` 块，所有像素 alpha 解码为 255。
- **取消检查点**：缩略图在解码前后、缩放前后、编码前后（JPEG reduced-IDCT 还支持 zune-jpeg
  协作取消）；GIF/ugoira 在每帧解码前后、帧间、finalize 前后；条带重排在解码/重排/编码
  前后；dHash 在解码与缩放前后。底层单次解码器/编码器调用内部不可抢占，阶段边界之外的
  取消要等该调用返回。
- **线程安全**：无全局锁、无全局可变解码器/编码器；每次调用在栈上创建解码器、编码器与
  缓冲，可并发执行。ctypes `CDLL` 调用释放 GIL。
- **动画输出上限语义**：`max_animation_output_bytes` 在 `Encoder::finalize` 之后、
  `data.to_vec()` 复制之后检查。编码器内部会累计已编码帧数据，且 `to_vec()` 再复制一份
  输出，所以它是输出体积上限而不是峰值内存上限；超限时编码工作已全部完成并返回
  `too_large`。流式约束保证的是“已解码 RGBA 帧”同一时刻只保留当前一帧。
