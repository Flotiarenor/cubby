//! `cubby-image` 的稳定 C ABI（cdylib + rlib）。
//!
//! 供 Android 进程内原生库（Python ctypes / JNI 加载 `libcubby_image.so`）与桌面主机
//! （`cubby_image_ffi.dll` / `libcubby_image_ffi.so`）直接调用，不启动 sidecar、不依赖
//! `cubby-kernel-core`、不链接 GStreamer 或 Windows 媒体解码器。
//!
//! 设计约束：
//! - 不跨边界传 Rust 类型 / `Result` / `String` / serde；只使用 `#[repr(C)]` 结构与整数、
//!   指针参数；
//! - 所有入口 `catch_unwind`，空指针 / UTF-8 / 长度 / 溢出都在入口校验；
//! - 不使用全局锁或全局可变解码器，所有状态（取消标志、编码器）都在调用栈上；
//! - 输出缓冲由 Rust 分配，调用方复制后必须调用 [`cubby_image_buffer_free`] 释放；
//!   重复释放同一清零后的结构体是安全的；要重新写入同一个非空输出结构体，必须先释放旧
//!   缓冲；不要把同一分配复制给两个结构体分别释放；
//! - 取消句柄由 [`cubby_image_cancel_create`] 创建、[`cubby_image_cancel_free`] 释放一次；
//!   调用方必须保持句柄存活直到所有使用它的调用返回，且不得在 `trigger` 或任何传入该句柄
//!   的调用入口/执行期间并发释放。各 FFI 入口会在完成任何参数/路径/文件校验之前尽早复制
//!   取消标志的 `Arc` 并持有到调用返回，但这是内部生命周期加固，不改变调用方上述存活义务；
//! - 错误码：`0 ok`、`1 unsupported`、`2 invalid_image`、`3 too_large`、`4 io`、
//!   `5 cancelled`、`6 internal`，以及调用参数校验失败的 `7 invalid_argument`。
//!
//! 头文件见 `include/cubby_image.h`。

use std::ffi::{CStr, c_char};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use image_core::{
    CancelCallback, ImageError, ImageLimits, frames_to_webp_lossy_paths_with_info,
    gif_to_webp_lossless_with_info, image_dimensions_with_limits,
    reorder_strips_jpeg_with_info_with_limits,
    thumbnail_with_dimensions_in_box_cancellable_with_limits,
};

/// ABI 版本号；结构布局或函数语义不兼容变更时递增。
pub const CUBBY_IMAGE_ABI_VERSION: u32 = 1;
/// 成功。
pub const CUBBY_IMAGE_OK: i32 = 0;
/// 格式不受支持 / 无法识别。
pub const CUBBY_IMAGE_ERR_UNSUPPORTED: i32 = 1;
/// 图像内容损坏或无法解码。
pub const CUBBY_IMAGE_ERR_INVALID_IMAGE: i32 = 2;
/// 尺寸、像素、帧数、源文件或输出超过资源上限。
pub const CUBBY_IMAGE_ERR_TOO_LARGE: i32 = 3;
/// 文件系统读失败（不存在、权限、非普通文件等）。
pub const CUBBY_IMAGE_ERR_IO: i32 = 4;
/// 调用方已触发取消。
pub const CUBBY_IMAGE_ERR_CANCELLED: i32 = 5;
/// 内部错误（编码器失败、panic 等）。
pub const CUBBY_IMAGE_ERR_INTERNAL: i32 = 6;
/// 调用参数非法或越界（空指针、非 UTF-8、相对路径、参数越界等）。
pub const CUBBY_IMAGE_ERR_INVALID_ARGUMENT: i32 = 7;

/// 输出字节格式枚举。
pub const CUBBY_IMAGE_FORMAT_UNKNOWN: u32 = 0;
pub const CUBBY_IMAGE_FORMAT_JPEG: u32 = 1;
pub const CUBBY_IMAGE_FORMAT_PNG: u32 = 2;
pub const CUBBY_IMAGE_FORMAT_GIF: u32 = 3;
pub const CUBBY_IMAGE_FORMAT_BMP: u32 = 4;
pub const CUBBY_IMAGE_FORMAT_WEBP: u32 = 5;

/// 路径字符串的最大字节数（不含结尾 NUL）；覆盖 Windows 长路径与 Android 私有目录。
pub const CUBBY_IMAGE_MAX_PATH_BYTES: usize = 32_768;

const IMAGE_EXTENSIONS: &[&str] = &["png", "jpg", "jpeg", "gif", "bmp", "webp"];

/// C ABI 资源上限；字段含义与 `cubby_image::ImageLimits` 一致，全零或任一字段为零都是
/// `invalid_argument`。传 `NULL` 表示当前平台默认预算（Android 为移动端预算，其余为桌面预算）。
#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CubbyImageLimits {
    pub max_side: u32,
    pub max_animation_frames: u32,
    pub max_decode_pixels: u64,
    pub max_file_bytes: u64,
    pub max_thumbnail_output_bytes: u64,
    pub max_strip_output_bytes: u64,
    pub max_animation_total_pixels: u64,
    pub max_animation_output_bytes: u64,
    pub max_animation_frame_bytes: u64,
}

/// 输出缓冲。`data`/`len` 由 Rust 分配，必须用 [`cubby_image_buffer_free`] 释放；
/// `mime` 指向静态字符串、无需释放。`frames` 对静态图输出为 1、动画输出为实际帧数。
#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct CubbyImageBuffer {
    pub data: *mut u8,
    pub len: usize,
    pub width: u32,
    pub height: u32,
    pub frames: u32,
    pub format: u32,
    pub mime: *const c_char,
}

/// 不透明的取消句柄：内部是线程安全的原子标志，多个调用可共享同一句柄。
/// 调用方必须保持句柄存活到所有使用它的调用返回；`cubby_image_cancel_free` 不得与
/// `trigger` 或任何仍在使用该句柄的调用并发，且每个非空句柄只能释放一次（禁止二次释放）。
pub struct CubbyImageCancel {
    flag: Arc<AtomicBool>,
}

struct Produced {
    data: Vec<u8>,
    width: u32,
    height: u32,
    frames: u32,
    format: u32,
    mime: &'static CStr,
}

unsafe fn clear_buffer(out: *mut CubbyImageBuffer) {
    if !out.is_null() {
        unsafe {
            std::ptr::write(out, std::mem::zeroed());
        }
    }
}

unsafe fn store_output(out: *mut CubbyImageBuffer, produced: Produced) {
    let boxed = produced.data.into_boxed_slice();
    let len = boxed.len();
    let data = Box::into_raw(boxed) as *mut u8;
    unsafe {
        std::ptr::write(
            out,
            CubbyImageBuffer {
                data,
                len,
                width: produced.width,
                height: produced.height,
                frames: produced.frames,
                format: produced.format,
                mime: produced.mime.as_ptr(),
            },
        );
    }
}

fn map_image_error(error: ImageError) -> i32 {
    match error {
        ImageError::Io(_) => CUBBY_IMAGE_ERR_IO,
        ImageError::Unsupported(_) => CUBBY_IMAGE_ERR_UNSUPPORTED,
        ImageError::Decode(_) => CUBBY_IMAGE_ERR_INVALID_IMAGE,
        ImageError::TooLarge(_) => CUBBY_IMAGE_ERR_TOO_LARGE,
        ImageError::Encode(_) => CUBBY_IMAGE_ERR_INTERNAL,
        ImageError::InvalidArgument(_) => CUBBY_IMAGE_ERR_INVALID_ARGUMENT,
        ImageError::Cancelled => CUBBY_IMAGE_ERR_CANCELLED,
    }
}

#[cfg(windows)]
fn normalize_windows_path(text: &str) -> Result<PathBuf, i32> {
    if text == r"\\." || text.starts_with(r"\\.\") {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        let normal = rest.starts_with(r"UNC\") || {
            let bytes = rest.as_bytes();
            bytes.len() >= 3
                && bytes[0].is_ascii_alphabetic()
                && bytes[1] == b':'
                && (bytes[2] == b'\\' || bytes[2] == b'/')
        };
        if !normal {
            return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
        }
        return Ok(PathBuf::from(text));
    }
    let normalized = text.replace('/', "\\");
    if normalized.len() > 260 {
        if let Some(rest) = normalized.strip_prefix(r"\\") {
            return Ok(PathBuf::from(format!(r"\\?\UNC\{rest}")));
        }
        return Ok(PathBuf::from(format!(r"\\?\{normalized}")));
    }
    Ok(PathBuf::from(text))
}

fn path_from_c(ptr: *const c_char) -> Result<PathBuf, i32> {
    if ptr.is_null() {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    let bytes = unsafe { CStr::from_ptr(ptr) }.to_bytes();
    if bytes.is_empty() || bytes.len() > CUBBY_IMAGE_MAX_PATH_BYTES {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    let text = std::str::from_utf8(bytes).map_err(|_| CUBBY_IMAGE_ERR_INVALID_ARGUMENT)?;
    let path = PathBuf::from(text);
    if !path.is_absolute() {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    #[cfg(windows)]
    {
        normalize_windows_path(text)
    }
    #[cfg(not(windows))]
    {
        Ok(path)
    }
}

fn validate_extension(path: &Path, allowed: &[&str]) -> Result<(), i32> {
    let ext = path
        .extension()
        .and_then(|value| value.to_str())
        .map(|value| value.to_ascii_lowercase());
    match ext {
        Some(ext) if allowed.contains(&ext.as_str()) => Ok(()),
        _ => Err(CUBBY_IMAGE_ERR_UNSUPPORTED),
    }
}

fn check_file(path: &Path, max_bytes: u64) -> Result<(), i32> {
    let metadata = std::fs::metadata(path).map_err(|_| CUBBY_IMAGE_ERR_IO)?;
    if !metadata.is_file() {
        return Err(CUBBY_IMAGE_ERR_IO);
    }
    if metadata.len() > max_bytes {
        return Err(CUBBY_IMAGE_ERR_TOO_LARGE);
    }
    Ok(())
}

/// 在 FFI 入口最前面复制取消标志的 `Arc`，供本次调用内部回调持有到返回；这只是缩小
/// 内部窗口的加固，调用方仍须保持句柄存活到调用返回且不得并发 `free`。
///
/// # Safety
/// `cancel` 必须为空指针，或指向调用方保持存活且未被并发释放的 `CubbyImageCancel`。
unsafe fn clone_cancel_flag(cancel: *const CubbyImageCancel) -> Option<Arc<AtomicBool>> {
    if cancel.is_null() {
        None
    } else {
        Some(unsafe { &*cancel }.flag.clone())
    }
}

fn cancel_callback(flag: Option<&Arc<AtomicBool>>) -> Option<CancelCallback> {
    flag.map(|flag| {
        let flag = Arc::clone(flag);
        Arc::new(move || flag.load(Ordering::SeqCst)) as CancelCallback
    })
}

fn limits_from_c(ptr: *const CubbyImageLimits) -> Result<ImageLimits, i32> {
    if ptr.is_null() {
        return Ok(ImageLimits::platform_default());
    }
    let c = unsafe { &*ptr };
    let limits = ImageLimits {
        max_side: c.max_side,
        max_decode_pixels: c.max_decode_pixels,
        max_file_bytes: c.max_file_bytes,
        max_thumbnail_output_bytes: usize::try_from(c.max_thumbnail_output_bytes)
            .map_err(|_| CUBBY_IMAGE_ERR_INVALID_ARGUMENT)?,
        max_strip_output_bytes: usize::try_from(c.max_strip_output_bytes)
            .map_err(|_| CUBBY_IMAGE_ERR_INVALID_ARGUMENT)?,
        max_animation_frames: usize::try_from(c.max_animation_frames)
            .map_err(|_| CUBBY_IMAGE_ERR_INVALID_ARGUMENT)?,
        max_animation_total_pixels: c.max_animation_total_pixels,
        max_animation_output_bytes: usize::try_from(c.max_animation_output_bytes)
            .map_err(|_| CUBBY_IMAGE_ERR_INVALID_ARGUMENT)?,
        max_animation_frame_bytes: c.max_animation_frame_bytes,
    };
    limits
        .validate()
        .map_err(|_| CUBBY_IMAGE_ERR_INVALID_ARGUMENT)?;
    Ok(limits)
}

fn limits_to_c(limits: &ImageLimits) -> Result<CubbyImageLimits, i32> {
    limits
        .validate()
        .map_err(|_| CUBBY_IMAGE_ERR_INVALID_ARGUMENT)?;
    Ok(CubbyImageLimits {
        max_side: limits.max_side,
        max_animation_frames: u32::try_from(limits.max_animation_frames)
            .map_err(|_| CUBBY_IMAGE_ERR_INTERNAL)?,
        max_decode_pixels: limits.max_decode_pixels,
        max_file_bytes: limits.max_file_bytes,
        max_thumbnail_output_bytes: limits.max_thumbnail_output_bytes as u64,
        max_strip_output_bytes: limits.max_strip_output_bytes as u64,
        max_animation_total_pixels: limits.max_animation_total_pixels,
        max_animation_output_bytes: limits.max_animation_output_bytes as u64,
        max_animation_frame_bytes: limits.max_animation_frame_bytes,
    })
}

fn format_from_mime(mime: &str) -> Result<(u32, &'static CStr), i32> {
    match mime {
        "image/jpeg" => Ok((CUBBY_IMAGE_FORMAT_JPEG, c"image/jpeg")),
        "image/png" => Ok((CUBBY_IMAGE_FORMAT_PNG, c"image/png")),
        "image/gif" => Ok((CUBBY_IMAGE_FORMAT_GIF, c"image/gif")),
        "image/bmp" => Ok((CUBBY_IMAGE_FORMAT_BMP, c"image/bmp")),
        "image/webp" => Ok((CUBBY_IMAGE_FORMAT_WEBP, c"image/webp")),
        _ => Err(CUBBY_IMAGE_ERR_INTERNAL),
    }
}

fn produced_webp(output: image_core::AnimationWebp) -> Produced {
    Produced {
        data: output.data,
        width: output.width,
        height: output.height,
        frames: output.frames,
        format: CUBBY_IMAGE_FORMAT_WEBP,
        mime: c"image/webp",
    }
}

/// 返回 ABI 版本（当前为 1）。
#[unsafe(no_mangle)]
pub extern "C" fn cubby_image_abi_version() -> u32 {
    catch_unwind(|| CUBBY_IMAGE_ABI_VERSION).unwrap_or(0)
}

/// 把当前平台默认资源上限写入 `out`；调用方可修改后显式传给各操作。
///
/// # Safety
/// `out` 必须为空指针或指向可写、对齐且大小不小于 `size_of::<CubbyImageLimits>()` 的内存。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_default_limits(out: *mut CubbyImageLimits) -> i32 {
    if out.is_null() {
        return CUBBY_IMAGE_ERR_INVALID_ARGUMENT;
    }
    catch_unwind(AssertUnwindSafe(|| {
        match limits_to_c(&ImageLimits::platform_default()) {
            Ok(limits) => {
                unsafe {
                    std::ptr::write(out, limits);
                }
                CUBBY_IMAGE_OK
            }
            Err(code) => code,
        }
    }))
    .unwrap_or(CUBBY_IMAGE_ERR_INTERNAL)
}

/// 创建取消句柄；失败返回 NULL。调用方负责 `cubby_image_cancel_free`。
#[unsafe(no_mangle)]
pub extern "C" fn cubby_image_cancel_create() -> *mut CubbyImageCancel {
    catch_unwind(|| {
        Box::into_raw(Box::new(CubbyImageCancel {
            flag: Arc::new(AtomicBool::new(false)),
        }))
    })
    .unwrap_or(std::ptr::null_mut())
}

/// 触发取消；可从任意线程调用，多个线程可同时 trigger。空句柄忽略。
///
/// # Safety
/// `cancel` 必须为空指针或来自 `cubby_image_cancel_create` 且尚未被释放的有效句柄；
/// 调用方必须保证它与 `cubby_image_cancel_free` 不并发：`free` 只能在该句柄所有 `trigger`
/// 与使用它的 FFI 调用都返回之后调用。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_cancel_trigger(cancel: *mut CubbyImageCancel) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if !cancel.is_null() {
            unsafe { &*cancel }.flag.store(true, Ordering::SeqCst);
        }
    }));
}

/// 释放取消句柄；空句柄忽略。每个非空句柄只能释放一次，不得二次调用（二次释放是未定义
/// 行为，与对同一结构体幂等清零的 `cubby_image_buffer_free` 不同）。释放后不得再对该指针
/// 调用 `trigger`、`free` 或传给任何 FFI 入口。
///
/// # Safety
/// `cancel` 必须为空指针或来自 `cubby_image_cancel_create` 且只释放一次的有效句柄；
/// 调用方必须保持句柄存活直到所有使用它的 FFI 调用（包括在校验参数前就已进入的调用）
/// 返回；不得与 `trigger` 或任何仍在使用该句柄的调用并发释放。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_cancel_free(cancel: *mut CubbyImageCancel) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if !cancel.is_null() {
            unsafe {
                drop(Box::from_raw(cancel));
            }
        }
    }));
}

/// 释放输出缓冲并把结构体清零；空指针/空 data 安全，重复调用安全。
///
/// # Safety
/// `buf` 必须为空指针或指向由本 ABI 成功写入（或全零清零）且未被复制后重复释放的
/// `CubbyImageBuffer`；`data` 必须是本库分配、尚未释放的指针。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_buffer_free(buf: *mut CubbyImageBuffer) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if buf.is_null() {
            return;
        }
        let data = unsafe { (*buf).data };
        let len = unsafe { (*buf).len };
        if !data.is_null() {
            let slice: *mut [u8] = std::ptr::slice_from_raw_parts_mut(data, len);
            unsafe {
                drop(Box::from_raw(slice));
            }
        }
        unsafe {
            std::ptr::write(buf, std::mem::zeroed());
        }
    }));
}

fn thumbnail_impl(
    path: *const c_char,
    max_width: u32,
    max_height: u32,
    quality: u8,
    limits: *const CubbyImageLimits,
    cancel_flag: Option<&Arc<AtomicBool>>,
) -> Result<Produced, i32> {
    let path = path_from_c(path)?;
    let limits = limits_from_c(limits)?;
    if max_width == 0
        || max_height == 0
        || max_width > image_core::MAX_THUMBNAIL_DIMENSION
        || max_height > image_core::MAX_THUMBNAIL_DIMENSION
    {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    if quality == 0 || quality > 100 {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    validate_extension(&path, IMAGE_EXTENSIONS)?;
    check_file(&path, limits.max_file_bytes)?;
    let callback = cancel_callback(cancel_flag);
    let (data, mime, width, height) = thumbnail_with_dimensions_in_box_cancellable_with_limits(
        &path, max_width, max_height, quality, callback, &limits,
    )
    .map_err(map_image_error)?;
    let (format, mime_c) = format_from_mime(mime)?;
    Ok(Produced {
        data,
        width,
        height,
        frames: 1,
        format,
        mime: mime_c,
    })
}

/// 生成缩略图（按源格式编码、保留 MIME 与取整语义）。
///
/// 参数：UTF-8 绝对路径 `path`、包围盒 `max_width`/`max_height`（1..=4096）、`quality`
/// （1..=100）、可选 `limits`（NULL = 平台默认）、可选 `cancel`、输出 `out`。
///
/// # Safety
/// `path` 必须为空指针或以 NUL 结尾的可读 UTF-8 字符串；`limits`/`cancel` 必须为空指针
/// 或指向有效对象；`out` 必须指向可写的 `CubbyImageBuffer`（可为未初始化内存）。
/// 若 `cancel` 非空，调用方必须保持该句柄存活直到本函数返回，且不得与本函数并发
/// `cubby_image_cancel_free`。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_thumbnail(
    path: *const c_char,
    max_width: u32,
    max_height: u32,
    quality: u8,
    limits: *const CubbyImageLimits,
    cancel: *const CubbyImageCancel,
    out: *mut CubbyImageBuffer,
) -> i32 {
    // 最早复制取消标志（先于 out 指针与任何参数/文件校验），并持有到函数返回。
    let cancel_flag = unsafe { clone_cancel_flag(cancel) };
    if out.is_null() {
        return CUBBY_IMAGE_ERR_INVALID_ARGUMENT;
    }
    unsafe {
        clear_buffer(out);
    }
    match catch_unwind(AssertUnwindSafe(|| {
        thumbnail_impl(
            path,
            max_width,
            max_height,
            quality,
            limits,
            cancel_flag.as_ref(),
        )
    })) {
        Ok(Ok(produced)) => {
            unsafe {
                store_output(out, produced);
            }
            CUBBY_IMAGE_OK
        }
        Ok(Err(code)) => code,
        Err(_) => CUBBY_IMAGE_ERR_INTERNAL,
    }
}

fn dimensions_impl(
    path: *const c_char,
    limits: *const CubbyImageLimits,
) -> Result<(u32, u32), i32> {
    let path = path_from_c(path)?;
    let limits = limits_from_c(limits)?;
    validate_extension(&path, IMAGE_EXTENSIONS)?;
    check_file(&path, limits.max_file_bytes)?;
    image_dimensions_with_limits(&path, &limits).map_err(map_image_error)
}

/// 读取文件头尺寸并校验受支持格式；`out_width`/`out_height` 在入口先清零，失败保持 0。
///
/// # Safety
/// `path` 必须为空指针或以 NUL 结尾的可读 UTF-8 字符串；`out_width`/`out_height` 必须是
/// 有效可写的 `u32` 指针；`limits` 必须为空指针或指向有效的 `CubbyImageLimits`。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_dimensions(
    path: *const c_char,
    out_width: *mut u32,
    out_height: *mut u32,
    limits: *const CubbyImageLimits,
) -> i32 {
    // 任一输出指针非空就先清零，再校验两个指针都有效，保证失败路径的可清空输出保持 0。
    unsafe {
        if !out_width.is_null() {
            *out_width = 0;
        }
        if !out_height.is_null() {
            *out_height = 0;
        }
    }
    if out_width.is_null() || out_height.is_null() {
        return CUBBY_IMAGE_ERR_INVALID_ARGUMENT;
    }
    match catch_unwind(AssertUnwindSafe(|| dimensions_impl(path, limits))) {
        Ok(Ok((width, height))) => {
            unsafe {
                *out_width = width;
                *out_height = height;
            }
            CUBBY_IMAGE_OK
        }
        Ok(Err(code)) => code,
        Err(_) => CUBBY_IMAGE_ERR_INTERNAL,
    }
}

fn dhash_impl(
    path: *const c_char,
    limits: *const CubbyImageLimits,
    cancel_flag: Option<&Arc<AtomicBool>>,
) -> Result<u64, i32> {
    let path = path_from_c(path)?;
    let limits = limits_from_c(limits)?;
    validate_extension(&path, IMAGE_EXTENSIONS)?;
    check_file(&path, limits.max_file_bytes)?;
    let callback = cancel_callback(cancel_flag);
    image_core::dhash_with_limits(&path, callback.as_ref(), &limits).map_err(map_image_error)
}

/// 计算 64 位 dHash；`out_hash` 在入口先清零，失败保持 0。
///
/// # Safety
/// `path` 必须为空指针或以 NUL 结尾的可读 UTF-8 字符串；`out_hash` 必须是有效可写的
/// `u64` 指针；`limits`/`cancel` 必须为空指针或指向有效对象；若 `cancel` 非空，调用方
/// 必须保持该句柄存活直到本函数返回，且不得与本函数并发 `cubby_image_cancel_free`。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_dhash(
    path: *const c_char,
    out_hash: *mut u64,
    limits: *const CubbyImageLimits,
    cancel: *const CubbyImageCancel,
) -> i32 {
    let cancel_flag = unsafe { clone_cancel_flag(cancel) };
    if out_hash.is_null() {
        return CUBBY_IMAGE_ERR_INVALID_ARGUMENT;
    }
    unsafe {
        *out_hash = 0;
    }
    match catch_unwind(AssertUnwindSafe(|| {
        dhash_impl(path, limits, cancel_flag.as_ref())
    })) {
        Ok(Ok(hash)) => {
            unsafe {
                *out_hash = hash;
            }
            CUBBY_IMAGE_OK
        }
        Ok(Err(code)) => code,
        Err(_) => CUBBY_IMAGE_ERR_INTERNAL,
    }
}

fn gif_impl(
    path: *const c_char,
    limits: *const CubbyImageLimits,
    cancel_flag: Option<&Arc<AtomicBool>>,
) -> Result<Produced, i32> {
    let path = path_from_c(path)?;
    let limits = limits_from_c(limits)?;
    validate_extension(&path, &["gif"])?;
    check_file(&path, limits.max_file_bytes)?;
    let callback = cancel_callback(cancel_flag);
    let output = gif_to_webp_lossless_with_info(&path, callback.as_ref(), &limits)
        .map_err(map_image_error)?;
    Ok(produced_webp(output))
}

/// GIF → 无损动画 WebP（保留 GIF 循环次数与逐帧时长；独立动画输出上限）。
///
/// # Safety
/// `path` 必须为空指针或以 NUL 结尾的可读 UTF-8 字符串；`limits`/`cancel` 必须为空指针
/// 或指向有效对象；`out` 必须指向可写的 `CubbyImageBuffer`（可为未初始化内存）。
/// 若 `cancel` 非空，调用方必须保持该句柄存活直到本函数返回，且不得与本函数并发
/// `cubby_image_cancel_free`。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_gif_to_webp(
    path: *const c_char,
    limits: *const CubbyImageLimits,
    cancel: *const CubbyImageCancel,
    out: *mut CubbyImageBuffer,
) -> i32 {
    let cancel_flag = unsafe { clone_cancel_flag(cancel) };
    if out.is_null() {
        return CUBBY_IMAGE_ERR_INVALID_ARGUMENT;
    }
    unsafe {
        clear_buffer(out);
    }
    match catch_unwind(AssertUnwindSafe(|| {
        gif_impl(path, limits, cancel_flag.as_ref())
    })) {
        Ok(Ok(produced)) => {
            unsafe {
                store_output(out, produced);
            }
            CUBBY_IMAGE_OK
        }
        Ok(Err(code)) => code,
        Err(_) => CUBBY_IMAGE_ERR_INTERNAL,
    }
}

#[allow(clippy::too_many_arguments)]
fn ugoira_impl(
    frame_paths: *const *const c_char,
    frame_count: usize,
    delays_ms: *const u32,
    quality: f32,
    loop_count: i32,
    limits: *const CubbyImageLimits,
    cancel_flag: Option<&Arc<AtomicBool>>,
) -> Result<Produced, i32> {
    let limits = limits_from_c(limits)?;
    if frame_paths.is_null() || delays_ms.is_null() || frame_count == 0 {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    if !quality.is_finite() || !(0.0..=100.0).contains(&quality) {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    if !(0..=65535).contains(&loop_count) {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    if frame_count > limits.max_animation_frames {
        return Err(CUBBY_IMAGE_ERR_TOO_LARGE);
    }
    let raw_paths = unsafe { std::slice::from_raw_parts(frame_paths, frame_count) };
    let delays = unsafe { std::slice::from_raw_parts(delays_ms, frame_count) };
    let mut paths = Vec::with_capacity(frame_count);
    for raw in raw_paths {
        let path = path_from_c(*raw)?;
        validate_extension(&path, IMAGE_EXTENSIONS)?;
        check_file(&path, limits.max_animation_frame_bytes)?;
        paths.push(path);
    }
    let callback = cancel_callback(cancel_flag);
    let output = frames_to_webp_lossy_paths_with_info(
        &paths,
        delays,
        quality,
        loop_count,
        callback.as_ref(),
        &limits,
    )
    .map_err(map_image_error)?;
    Ok(produced_webp(output))
}

/// ugoira 帧序列（路径数组）→ 有损动画 WebP。
///
/// 每帧是 UTF-8 绝对路径（受支持图片格式），逐帧解码为不透明 RGBA（丢弃 alpha 值，与旧
/// Pillow `convert("RGB")` 兼容）并立即送入编码器；不会保留全部帧缓冲。
/// `delays_ms` 与 `frame_paths` 等长，0 按 100 ms 处理；`quality` 0..=100；`loop_count`
/// 0 表示无限循环。帧数超过 `limits.max_animation_frames` 报 `too_large`。
///
/// # Safety
/// 当 `frame_count > 0` 时，`frame_paths` 必须指向含 `frame_count` 个元素的可读指针数组，
/// 每个元素为空指针或以 NUL 结尾的可读 UTF-8 字符串；`delays_ms` 必须指向含 `frame_count`
/// 个 `u32` 的可读内存；`limits`/`cancel` 必须为空指针或指向有效对象；`out` 必须指向可写的
/// `CubbyImageBuffer`（可为未初始化内存）。若 `cancel` 非空，调用方必须保持该句柄存活
/// 直到本函数返回，且不得与本函数并发 `cubby_image_cancel_free`。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_ugoira_to_webp(
    frame_paths: *const *const c_char,
    frame_count: usize,
    delays_ms: *const u32,
    quality: f32,
    loop_count: i32,
    limits: *const CubbyImageLimits,
    cancel: *const CubbyImageCancel,
    out: *mut CubbyImageBuffer,
) -> i32 {
    let cancel_flag = unsafe { clone_cancel_flag(cancel) };
    if out.is_null() {
        return CUBBY_IMAGE_ERR_INVALID_ARGUMENT;
    }
    unsafe {
        clear_buffer(out);
    }
    match catch_unwind(AssertUnwindSafe(|| {
        ugoira_impl(
            frame_paths,
            frame_count,
            delays_ms,
            quality,
            loop_count,
            limits,
            cancel_flag.as_ref(),
        )
    })) {
        Ok(Ok(produced)) => {
            unsafe {
                store_output(out, produced);
            }
            CUBBY_IMAGE_OK
        }
        Ok(Err(code)) => code,
        Err(_) => CUBBY_IMAGE_ERR_INTERNAL,
    }
}

fn strips_impl(
    data: *const u8,
    len: usize,
    segments: u32,
    quality: u8,
    limits: *const CubbyImageLimits,
    cancel_flag: Option<&Arc<AtomicBool>>,
) -> Result<Produced, i32> {
    let limits = limits_from_c(limits)?;
    if data.is_null() || len == 0 {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    if segments > image_core::MAX_REORDER_SEGMENTS {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    if quality == 0 || quality > 100 {
        return Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT);
    }
    let slice = unsafe { std::slice::from_raw_parts(data, len) };
    let callback = cancel_callback(cancel_flag);
    let (encoded, width, height) = reorder_strips_jpeg_with_info_with_limits(
        slice,
        segments,
        quality,
        callback.as_ref(),
        &limits,
    )
    .map_err(map_image_error)?;
    Ok(Produced {
        data: encoded,
        width,
        height,
        frames: 1,
        format: CUBBY_IMAGE_FORMAT_JPEG,
        mime: c"image/jpeg",
    })
}

/// 漫画条带重排：任意受支持格式压缩字节 → 重排后的 JPEG 字节。
///
/// `segments` 0..=256（0/1 不重排）；`quality` 1..=100。输入字节可为 PNG/JPEG/WebP/GIF/BMP；
/// 解码前按文件头尺寸预检，`height < segments`（`base == 0`）按旧公式原样重排（等于原图）。
///
/// # Safety
/// 当 `len > 0` 时 `data` 必须指向至少 `len` 个可读字节；`limits`/`cancel` 必须为空指针
/// 或指向有效对象；`out` 必须指向可写的 `CubbyImageBuffer`（可为未初始化内存）。
/// 若 `cancel` 非空，调用方必须保持该句柄存活直到本函数返回，且不得与本函数并发
/// `cubby_image_cancel_free`。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn cubby_image_reorder_strips(
    data: *const u8,
    len: usize,
    segments: u32,
    quality: u8,
    limits: *const CubbyImageLimits,
    cancel: *const CubbyImageCancel,
    out: *mut CubbyImageBuffer,
) -> i32 {
    let cancel_flag = unsafe { clone_cancel_flag(cancel) };
    if out.is_null() {
        return CUBBY_IMAGE_ERR_INVALID_ARGUMENT;
    }
    unsafe {
        clear_buffer(out);
    }
    match catch_unwind(AssertUnwindSafe(|| {
        strips_impl(data, len, segments, quality, limits, cancel_flag.as_ref())
    })) {
        Ok(Ok(produced)) => {
            unsafe {
                store_output(out, produced);
            }
            CUBBY_IMAGE_OK
        }
        Ok(Err(code)) => code,
        Err(_) => CUBBY_IMAGE_ERR_INTERNAL,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::CString;

    #[cfg(windows)]
    #[test]
    fn path_from_c_rejects_windows_device_namespaces_and_normalizes_long_paths() {
        for bad in [
            r"\\.\pipe\cubby",
            r"\\.\PhysicalDrive0",
            r"\\?\GLOBALROOT\Device\Harddisk0",
            r"\\?\pipe\cubby",
        ] {
            let cstr = CString::new(bad).unwrap();
            assert_eq!(
                path_from_c(cstr.as_ptr()),
                Err(CUBBY_IMAGE_ERR_INVALID_ARGUMENT),
                "bad path {bad:?}"
            );
        }
        let short = CString::new(r"C:\images\sample.png").unwrap();
        assert_eq!(
            path_from_c(short.as_ptr()).unwrap(),
            PathBuf::from(r"C:\images\sample.png")
        );
        let long_raw = format!(r"C:\{}\sample.png", "a".repeat(260));
        let long_c = CString::new(long_raw.as_str()).unwrap();
        assert_eq!(
            path_from_c(long_c.as_ptr()).unwrap(),
            PathBuf::from(format!(r"\\?\{long_raw}"))
        );
        let long_unc = format!(r"\\server\share\{}\sample.png", "b".repeat(260));
        let long_unc_c = CString::new(long_unc.as_str()).unwrap();
        assert_eq!(
            path_from_c(long_unc_c.as_ptr()).unwrap(),
            PathBuf::from(format!(r"\\?\UNC\{}", &long_unc[2..]))
        );
    }
}
