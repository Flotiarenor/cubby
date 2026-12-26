//! Media Foundation 取帧解码器（`media_foundation`）。
//!
//! 取帧路径：`MFCreateSourceReaderFromURL` 打开文件，把首条视频流协商成
//! `MFVideoFormat_RGB32`（由 Media Foundation 的视频处理转成 BGRA），`SetCurrentPosition`
//! 定位到请求的 seek，读取样本并按行拷贝成 RGB8 原始帧。任一 MF 调用失败都视为该 seek
//! 取不到帧（`Ok(None)`），由上层继续下一个 seek 或回落 Shell 缩略图；取消与单 seek 时间
//! 检查点走 [`DecodeContext`]。
//!
//! 线程与 COM：`decode_frame` 在抽帧池的 worker 线程上执行，每个线程首次使用时按 MTA
//! 调用 `CoInitializeEx`，之后不再反初始化（线程随进程存活）；`MFStartup` 每个进程只
//! 调用一次。初始化失败只会让 `is_available()` 返回 `false`，不影响解析与 `parse_audio`。
//!
//! 容器覆盖：`.mp4` / `.mov` / `.wmv` / `.avi`。MKV / WebM 在 Windows 上依赖可选的
//! "Web Media Extensions"，FLV 不在 Media Foundation 支持范围；这类容器不在此解码器的
//! 能力列表里（`.mkv` / `.webm` 只由 Shell 缩略图尝试，`.flv` 是能力表声明的缺口）。
//! HEVC / AV1 需要系统装有对应扩展，缺扩展时协商或读取失败即 `frame_unavailable`。

use std::cell::Cell;
use std::mem::ManuallyDrop;
use std::path::Path;
use std::ptr::null_mut;
use std::sync::OnceLock;

use windows::Win32::Foundation::RPC_E_CHANGED_MODE;
use windows::Win32::Media::MediaFoundation::{
    IMFAttributes, IMFMediaType, IMFSample, IMFSourceReader, MF_MT_DEFAULT_STRIDE,
    MF_MT_FRAME_SIZE, MF_MT_MAJOR_TYPE, MF_MT_SUBTYPE,
    MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING, MF_SOURCE_READER_FIRST_VIDEO_STREAM,
    MF_SOURCE_READERF_ENDOFSTREAM, MF_SOURCE_READERF_ERROR, MF_VERSION, MFCreateAttributes,
    MFCreateMediaType, MFCreateSourceReaderFromURL, MFMediaType_Video, MFSTARTUP_LITE, MFStartup,
    MFVideoFormat_RGB32,
};
use windows::Win32::System::Com::StructuredStorage::{
    PROPVARIANT, PROPVARIANT_0, PROPVARIANT_0_0, PROPVARIANT_0_0_0,
};
use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoInitializeEx};
use windows::Win32::System::Variant::VT_I8;
use windows::core::{GUID, PCWSTR};

use crate::decoder::{DecodeContext, RawFrame, VideoDecoder};
use crate::error::{ErrorCode, KernelError, KernelResult};
use crate::limits::MAX_FRAME_DIMENSION;

use super::wide_null;

const CONTAINERS: &[&str] = &[".mp4", ".mov", ".wmv", ".avi"];
/// 单个 seek 最多读取的样本数：Media Foundation 定位到关键帧后要逐帧解到目标时间，
/// 这段缓冲要容纳常见长 GOP；同时防止畸形文件拖成死循环。
const MAX_SAMPLES_PER_SEEK: usize = 4096;

thread_local! {
    static COM_READY: Cell<bool> = const { Cell::new(false) };
}

/// 当前线程首次使用时按 MTA 初始化 COM；成功（含已是其它套间模式）后记住结果，不反初始化。
fn ensure_com() -> bool {
    COM_READY.with(|ready| {
        if ready.get() {
            return true;
        }
        // SAFETY: pvreserved 传 None 是 CoInitializeEx 允许的用法；套间由本进程的抽帧线程决定。
        let hr = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
        let ok = hr.0 >= 0 || hr == RPC_E_CHANGED_MODE;
        if ok {
            ready.set(true);
        }
        ok
    })
}

/// 每个进程只调用一次 `MFStartup`；失败结果也缓存（本进程不再有 MF 能力）。
fn mf_startup() -> bool {
    static STARTED: OnceLock<bool> = OnceLock::new();
    *STARTED.get_or_init(|| {
        // SAFETY: 调用前 ensure_com 已在本线程完成 COM 初始化；MFStartup 要求成对调用
        // MFShutdown，本进程不关闭 MF（随进程退出），因此只调用一次。
        unsafe { MFStartup(MF_VERSION, MFSTARTUP_LITE).is_ok() }
    })
}

fn media_foundation_available() -> bool {
    ensure_com() && mf_startup()
}

pub(crate) struct MediaFoundationDecoder {
    availability: OnceLock<bool>,
    forced: Option<bool>,
}

impl MediaFoundationDecoder {
    pub(crate) fn new() -> Self {
        Self {
            availability: OnceLock::new(),
            forced: None,
        }
    }

    #[cfg(test)]
    pub(crate) fn with_availability(available: bool) -> Self {
        Self {
            availability: OnceLock::new(),
            forced: Some(available),
        }
    }

    fn available(&self) -> bool {
        if let Some(forced) = self.forced {
            return forced;
        }
        *self.availability.get_or_init(media_foundation_available)
    }
}

impl VideoDecoder for MediaFoundationDecoder {
    fn name(&self) -> &'static str {
        "media_foundation"
    }

    fn containers(&self) -> &'static [&'static str] {
        CONTAINERS
    }

    fn is_available(&self) -> bool {
        self.available()
    }

    fn decode_frame(
        &self,
        context: &DecodeContext<'_>,
        seek: f64,
    ) -> KernelResult<Option<RawFrame>> {
        context.check_interrupt()?;
        if !self.available() {
            return Ok(None);
        }
        if !ensure_com() || !mf_startup() {
            return Ok(None);
        }
        let Some(reader) = open_reader(context.path) else {
            return Ok(None);
        };
        context.check_interrupt()?;
        if configure_rgb32(&reader).is_none() {
            return Ok(None);
        }
        context.check_interrupt()?;
        // MP4 的编辑列表 / 负 DTS 会让 Media Foundation 的时间线从非零时间开始（例如首帧
        // 时间戳为 0.3 秒），而调用方的 seek 是相对视频起点的。先取首帧时间戳把它换算到
        // MF 时间线；否则带首部偏移的文件会整体落早 1–2 帧。读不到首帧时间戳时按 0 处理。
        let timeline_start = first_sample_timestamp(&reader, context)?;
        let position = target_on_timeline(seek_position(seek), timeline_start);
        let variant = propvariant_i64(position);
        // SAFETY: 全零 GUID 表示位置以 100 纳秒为单位；variant 由本函数按 VT_I8 构造。
        if unsafe { reader.SetCurrentPosition(&GUID::zeroed(), &variant) }.is_err() {
            return Ok(None);
        }
        context.check_interrupt()?;
        let Ok(media_type) = (unsafe { reader.GetCurrentMediaType(stream_index()) }) else {
            return Ok(None);
        };
        let Some((width, height, stride)) = frame_geometry(&media_type) else {
            return Ok(None);
        };
        if width > MAX_FRAME_DIMENSION || height > MAX_FRAME_DIMENSION {
            return Err(KernelError::new(
                ErrorCode::TooLarge,
                "decoded frame exceeds the pixel limit",
            ));
        }
        let Some(sample) = read_frame_sample(&reader, context, position)? else {
            return Ok(None);
        };
        context.check_interrupt()?;
        Ok(sample_to_frame(&sample, width, height, stride))
    }
}

/// 视频流索引：`MF_SOURCE_READER_FIRST_VIDEO_STREAM`（-4）换算成 `ReadSample` 的 u32 形式。
fn stream_index() -> u32 {
    MF_SOURCE_READER_FIRST_VIDEO_STREAM.0 as u32
}

/// seek（秒）换算成 100 纳秒单位；负值归零，极大值饱和到 i64 上限。
fn seek_position(seconds: f64) -> i64 {
    (seconds.max(0.0) * 10_000_000.0).clamp(0.0, i64::MAX as f64) as i64
}

/// 把相对视频起点的 seek 换算到 Media Foundation 的媒体时间线：带编辑列表 / 负 DTS
/// 的文件首帧时间戳不在 0，直接拿相对时间当 MF 时间会整体偏移；叠加首帧时间戳后，
/// 按目标时间取帧才会落在正确的画面上。饱和加法防止极端输入溢出。
fn target_on_timeline(request: i64, timeline_start: i64) -> i64 {
    request.saturating_add(timeline_start)
}

/// 构造装 64 位整数的 PROPVARIANT（VT_I8），供 `SetCurrentPosition` 使用；不分配资源。
fn propvariant_i64(value: i64) -> PROPVARIANT {
    PROPVARIANT {
        Anonymous: PROPVARIANT_0 {
            Anonymous: ManuallyDrop::new(PROPVARIANT_0_0 {
                vt: VT_I8,
                wReserved1: 0,
                wReserved2: 0,
                wReserved3: 0,
                Anonymous: PROPVARIANT_0_0_0 { hVal: value },
            }),
        },
    }
}

/// 打开源：优先启用高级视频处理（格式 / 色彩转换更宽容）；属性创建或打开失败时退回
/// 不带属性的源读取器。文件不存在、容器 / 编码不支持等都表现为 `None`。
fn open_reader(path: &Path) -> Option<IMFSourceReader> {
    let wide = wide_null(path);
    let url = PCWSTR(wide.as_ptr());
    let mut attributes: Option<IMFAttributes> = None;
    if unsafe { MFCreateAttributes(&mut attributes, 1) }.is_ok() {
        if let Some(attributes) = &attributes {
            let _ = unsafe {
                attributes.SetUINT32(&MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING, 1)
            };
            // SAFETY: url 指向本函数持有的 NUL 结尾宽字符串；attributes 是有效的 IMFAttributes。
            if let Ok(reader) = unsafe { MFCreateSourceReaderFromURL(url, attributes) } {
                return Some(reader);
            }
        }
    }
    // SAFETY: 同上；第二个参数为 None 表示默认源读取器属性。
    unsafe { MFCreateSourceReaderFromURL(url, None::<&IMFAttributes>) }.ok()
}

/// 把首条视频流协商成 RGB32（BGRA、内存行）；失败表示该容器 / 编码在当前机器上无法
/// 由 Media Foundation 转出帧。
fn configure_rgb32(reader: &IMFSourceReader) -> Option<()> {
    let media_type = unsafe { MFCreateMediaType() }.ok()?;
    // SAFETY: media_type 是有效接口；GUID 常量与参数均有效。
    unsafe {
        media_type
            .SetGUID(&MF_MT_MAJOR_TYPE, &MFMediaType_Video)
            .ok()?;
        media_type
            .SetGUID(&MF_MT_SUBTYPE, &MFVideoFormat_RGB32)
            .ok()?;
        reader
            .SetCurrentMediaType(stream_index(), None, &media_type)
            .ok()?;
    }
    Some(())
}

/// 从当前媒体类型读宽、高与默认行跨度（负值表示自底向上存储）。
fn frame_geometry(media_type: &IMFMediaType) -> Option<(u32, u32, i32)> {
    let size = unsafe { media_type.GetUINT64(&MF_MT_FRAME_SIZE) }.ok()?;
    let width = (size >> 32) as u32;
    let height = (size & 0xFFFF_FFFF) as u32;
    if width == 0 || height == 0 {
        return None;
    }
    let stride = unsafe { media_type.GetUINT32(&MF_MT_DEFAULT_STRIDE) }
        .ok()
        .map_or_else(|| (width as i32).saturating_mul(4), |value| value as i32);
    Some((width, height, stride))
}

/// 样本时间戳是否早于目标时间；缺失时间戳的样本不跳过（宁可返回最近的可用帧）。
fn timestamp_before_target(timestamp: Option<i64>, target: i64) -> bool {
    matches!(timestamp, Some(time) if time < target)
}

/// 视频流起点在 MF 时间线上的时间戳；读不到时返回 0。只读首个样本，不参与抽帧结果。
fn first_sample_timestamp(
    reader: &IMFSourceReader,
    context: &DecodeContext<'_>,
) -> KernelResult<i64> {
    for _ in 0..MAX_SAMPLES_PER_SEEK {
        context.check_interrupt()?;
        let mut flags: u32 = 0;
        let mut sample: Option<IMFSample> = None;
        let read = unsafe {
            reader.ReadSample(
                stream_index(),
                0,
                None,
                Some(&mut flags),
                None,
                Some(&mut sample),
            )
        };
        if read.is_err() {
            return Ok(0);
        }
        if flags & (MF_SOURCE_READERF_ENDOFSTREAM.0 as u32) != 0
            || flags & (MF_SOURCE_READERF_ERROR.0 as u32) != 0
        {
            return Ok(0);
        }
        if let Some(sample) = sample {
            if let Ok(timestamp) = unsafe { sample.GetSampleTime() } {
                return Ok(timestamp.max(0));
            }
            return Ok(0);
        }
    }
    Ok(0)
}

/// 读取定位之后的第一个不早于目标时间的帧。`SetCurrentPosition` 对视频只保证从目标前
/// 最近的关键帧开始出帧，直接返回首个样本会拿到关键帧（偏移可达数秒）；这里跳过时间戳
/// 早于目标的样本，直到拿到目标时刻或之后的帧。空样本（流 tick / 类型切换）继续读，
/// 遇到流结束或错误返回 `None`。每个读取都过取消 / 时间检查点。
fn read_frame_sample(
    reader: &IMFSourceReader,
    context: &DecodeContext<'_>,
    target: i64,
) -> KernelResult<Option<IMFSample>> {
    for _ in 0..MAX_SAMPLES_PER_SEEK {
        context.check_interrupt()?;
        let mut flags: u32 = 0;
        let mut sample: Option<IMFSample> = None;
        // SAFETY: 所有输出参数都是本函数持有的有效指针；stream_index 是 MF 的视频流常量。
        let read = unsafe {
            reader.ReadSample(
                stream_index(),
                0,
                None,
                Some(&mut flags),
                None,
                Some(&mut sample),
            )
        };
        if read.is_err() {
            return Ok(None);
        }
        if flags & (MF_SOURCE_READERF_ENDOFSTREAM.0 as u32) != 0
            || flags & (MF_SOURCE_READERF_ERROR.0 as u32) != 0
        {
            return Ok(None);
        }
        let Some(sample) = sample else {
            continue;
        };
        let timestamp = unsafe { sample.GetSampleTime() }.ok();
        if timestamp_before_target(timestamp, target) {
            continue;
        }
        return Ok(Some(sample));
    }
    Ok(None)
}

/// 把样本的连续缓冲区转成 RGB8 原始帧；缓冲区锁失败 / 长度不足视为取不到帧。
fn sample_to_frame(sample: &IMFSample, width: u32, height: u32, stride: i32) -> Option<RawFrame> {
    let buffer = unsafe { sample.ConvertToContiguousBuffer() }.ok()?;
    let mut data: *mut u8 = null_mut();
    let mut length: u32 = 0;
    // SAFETY: data / length 是本函数持有的有效输出指针；成功后必须配对 Unlock。
    unsafe { buffer.Lock(&mut data, None, Some(&mut length)) }.ok()?;
    // SAFETY: Lock 成功后 data 指向 length 字节的有效缓冲区，直到 Unlock 前有效。
    let frame = unsafe { copy_rgb32(data, length, width, height, stride) };
    // SAFETY: 与上面的 Lock 配对；结果不影响已拷贝的像素。
    let unlocked = unsafe { buffer.Unlock() };
    if unlocked.is_err() {
        return None;
    }
    frame
}

/// 按行把 RGB32（BGRA 字节序）拷成 RGB8；`stride` 为负时源数据自底向上。
///
/// # Safety
/// `data` 必须指向至少 `length` 字节、在调用期间有效的可读缓冲区。
unsafe fn copy_rgb32(
    data: *const u8,
    length: u32,
    width: u32,
    height: u32,
    stride: i32,
) -> Option<RawFrame> {
    if data.is_null() {
        return None;
    }
    let row_bytes = usize::try_from(width).ok()?.checked_mul(4)?;
    let height = usize::try_from(height).ok()?;
    let abs_stride = usize::try_from(stride.unsigned_abs()).ok()?;
    if abs_stride < row_bytes {
        return None;
    }
    let length = usize::try_from(length).ok()?;
    let pixel_count = usize::try_from(width).ok()?.checked_mul(height)?;
    let mut pixels = Vec::with_capacity(pixel_count.checked_mul(3)?);
    for row in 0..height {
        let source_row = if stride >= 0 { row } else { (height - 1) - row };
        let start = source_row.checked_mul(abs_stride)?;
        if start.checked_add(row_bytes)? > length {
            return None;
        }
        // SAFETY: 由上面的边界检查保证 [start, start + row_bytes) 落在 [0, length) 内，
        // 且 data 的缓冲区在调用期间有效；row_bytes 是 4 的倍数，按 4 字节分块安全。
        let row_slice = unsafe { std::slice::from_raw_parts(data.add(start), row_bytes) };
        for pixel in row_slice.chunks_exact(4) {
            pixels.extend_from_slice(&[pixel[2], pixel[1], pixel[0]]);
        }
    }
    Some(RawFrame {
        pixels,
        width,
        height: u32::try_from(height).ok()?,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cancel::CancelToken;

    #[test]
    fn decoder_declares_expected_containers_and_forced_availability() {
        let decoder = MediaFoundationDecoder::new();
        assert_eq!(decoder.name(), "media_foundation");
        assert_eq!(decoder.containers(), &[".mp4", ".mov", ".wmv", ".avi"]);
        assert!(
            !decoder.containers().contains(&".mkv"),
            "MKV / WebM 只由 Shell 缩略图尝试"
        );
        assert!(
            !decoder.containers().contains(&".flv"),
            "FLV 是能力表声明的已知缺口"
        );
        assert!(!MediaFoundationDecoder::with_availability(false).is_available());
        assert!(MediaFoundationDecoder::with_availability(true).is_available());
    }

    #[test]
    fn unavailable_or_missing_file_yields_no_frame_without_error() {
        let path = Path::new("D:\\cubby-does-not-exist\\clip.mp4");
        let token = CancelToken::new();
        let context = DecodeContext::new(path, 640, 3, &token);
        let unavailable = MediaFoundationDecoder::with_availability(false);
        assert!(matches!(unavailable.decode_frame(&context, 1.0), Ok(None)));
        // 强制可用时走真实 MF 调用链：文件不存在只会打开失败，返回 Ok(None)。
        let missing = MediaFoundationDecoder::with_availability(true);
        assert!(matches!(missing.decode_frame(&context, 1.0), Ok(None)));
    }

    #[test]
    fn cancelled_decode_stops_before_opening_anything() {
        let path = Path::new("D:\\cubby-does-not-exist\\clip.mp4");
        let token = CancelToken::new();
        token.cancel();
        let context = DecodeContext::new(path, 640, 3, &token);
        let decoder = MediaFoundationDecoder::with_availability(true);
        let error = decoder.decode_frame(&context, 1.0).unwrap_err();
        assert_eq!(error.code, ErrorCode::Cancelled);
    }

    #[test]
    fn seek_position_converts_seconds_to_100ns_and_clamps() {
        assert_eq!(seek_position(0.0), 0);
        assert_eq!(seek_position(1.5), 15_000_000);
        assert_eq!(seek_position(10.0), 100_000_000);
        assert_eq!(seek_position(-5.0), 0);
        let huge = seek_position(f64::INFINITY);
        assert_eq!(huge, i64::MAX);
    }

    #[test]
    fn propvariant_i64_sets_vt_i8_and_value() {
        let variant = propvariant_i64(42);
        // SAFETY: 变体由本函数按 VT_I8 构造，按同一字段读取。
        let (vt, value) = unsafe {
            (
                variant.Anonymous.Anonymous.vt,
                variant.Anonymous.Anonymous.Anonymous.hVal,
            )
        };
        assert_eq!(vt, VT_I8);
        assert_eq!(value, 42);
    }

    #[test]
    fn target_on_timeline_adds_leading_timestamp_and_saturates() {
        assert_eq!(target_on_timeline(100, 0), 100);
        assert_eq!(target_on_timeline(100, 30), 130);
        assert_eq!(target_on_timeline(i64::MAX, 30), i64::MAX);
    }

    #[test]
    fn timestamp_before_target_skips_only_older_samples() {
        assert!(timestamp_before_target(Some(99), 100));
        assert!(!timestamp_before_target(Some(100), 100));
        assert!(!timestamp_before_target(Some(101), 100));
        assert!(!timestamp_before_target(None, 100));
    }

    #[test]
    fn copy_rgb32_reorders_bgra_and_handles_bottom_up_rows() {
        // 2×2 顶行像素 (R,G,B) = (10,20,30)、(40,50,60)，底行 (70,80,90)、(100,110,120)。
        let top = [[10u8, 20, 30], [40, 50, 60]];
        let bottom = [[70u8, 80, 90], [100, 110, 120]];
        let bgra_row = |row: &[[u8; 3]; 2]| -> Vec<u8> {
            let mut out = Vec::new();
            for [r, g, b] in row {
                out.extend_from_slice(&[*b, *g, *r, 0xFF]);
            }
            out
        };
        let top_bgra = bgra_row(&top);
        let bottom_bgra = bgra_row(&bottom);
        // 正 stride、自顶向下：两行连续存放。
        let mut top_down = top_bgra.clone();
        top_down.extend_from_slice(&bottom_bgra);
        // SAFETY: 指针与长度都来自同一 Vec。
        let frame = unsafe { copy_rgb32(top_down.as_ptr(), top_down.len() as u32, 2, 2, 8) }
            .expect("top-down frame");
        assert_eq!((frame.width, frame.height), (2, 2));
        assert_eq!(
            frame.pixels,
            vec![10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120]
        );

        // 负 stride、自底向上：内存里先放底行，再放顶行。
        let mut bottom_up = bottom_bgra.clone();
        bottom_up.extend_from_slice(&top_bgra);
        // SAFETY: 同上。
        let frame = unsafe { copy_rgb32(bottom_up.as_ptr(), bottom_up.len() as u32, 2, 2, -8) }
            .expect("bottom-up frame");
        assert_eq!(
            frame.pixels,
            vec![10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120]
        );
    }

    #[test]
    fn copy_rgb32_rejects_short_or_misaligned_buffers() {
        let pixels = [0u8; 8];
        // SAFETY: 指针与长度来自同一数组，长度不足以容纳一行 2 像素（8 字节）或 stride 小于行宽。
        let short = unsafe { copy_rgb32(pixels.as_ptr(), 4, 2, 1, 8) };
        assert!(short.is_none());
        // SAFETY: 同上；stride 小于一行的 8 字节。
        let misaligned = unsafe { copy_rgb32(pixels.as_ptr(), 8, 2, 1, 4) };
        assert!(misaligned.is_none());
        // SAFETY: 空指针必须被拒绝。
        let null = unsafe { copy_rgb32(std::ptr::null(), 8, 2, 1, 8) };
        assert!(null.is_none());
    }
}
