//! 内核侧的资源与负载上限。
//!
//! 所有阈值集中在这里，理由记在 `native/BENCHMARKS.md` 的阈值表。协议层、解析层与
//! 抽帧公共路径引用同一组常量，避免"文档一个数、代码另一个数"。

/// 控制请求行（stdin 上的一行）的字节上限。Python 侧在编码前就按同一数值拒绝。
pub const MAX_CONTROL_LINE_BYTES: usize = 1024 * 1024;

/// 响应行（stdout 上的一行，不含换行符）的字节上限。超过时改写为 `too_large` 错误行。
pub const MAX_RESPONSE_LINE_BYTES: usize = 24 * 1024 * 1024;

/// 内嵌封面解码后的字节上限（`extract_cover` 的 `data_b64` 解码后长度）。
pub const MAX_COVER_BYTES: usize = 16 * 1024 * 1024;

/// 抽帧结果编码后的字节上限（`extract_frame` 的 `data_b64` 解码后长度）。
pub const MAX_FRAME_BYTES: usize = 2 * 1024 * 1024;

/// 单边像素上限；超过视为 `too_large`。
pub const MAX_FRAME_DIMENSION: u32 = 8192;

/// 最大输出宽度的取值上限；取 0 表示保持原始尺寸。
pub const MAX_FRAME_WIDTH: u32 = 4096;

/// `extract_frame` 的默认最大宽度。
pub const DEFAULT_FRAME_WIDTH: u32 = 640;

/// `quality` 的上下界与默认值（对齐 ffmpeg `-q:v` 的 1–31 量纲，数值越小质量越高）。
pub const MIN_FRAME_QUALITY: u8 = 1;
pub const MAX_FRAME_QUALITY: u8 = 31;
pub const DEFAULT_FRAME_QUALITY: u8 = 3;

/// 单次 `extract_frame` 允许的 seek 个数上限。
pub const MAX_SEEKS: usize = 8;

/// 单个 seek 的时间预算；超出按"该 seek 未取到可用帧"处理。
pub const PER_SEEK_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(10);

/// 音频解析的单文件字节上限。
pub const MAX_AUDIO_FILE_BYTES: u64 = 256 * 1024 * 1024;

/// 视频解析（`probe_video` / MP4 封面）的单文件字节上限。
pub const MAX_VIDEO_FILE_BYTES: u64 = 8 * 1024 * 1024 * 1024;

/// 单个 ID3v2 标签的读取上限；超过返回 `too_large`。
pub const MAX_ID3V2_TAG_BYTES: u64 = 64 * 1024 * 1024;

/// 文本帧的读取上限；超过的文本帧被跳过（不会因此让整个文件失败）。
pub const MAX_TEXT_FRAME_BYTES: u64 = 1024 * 1024;

/// FLAC 单个元数据块的读取上限；PICTURE 超过时按超大封面处理，其它块超过返回 `too_large`。
pub const MAX_FLAC_BLOCK_BYTES: u64 = 32 * 1024 * 1024;

/// WAV `LIST` 块的读取上限；超过的部分不解析（标签只在开头）。
pub const MAX_WAV_LIST_BYTES: u64 = 4 * 1024 * 1024;

/// MP4 `moov` 盒的读取上限；超过返回 `too_large`。
pub const MAX_MP4_MOOV_BYTES: u64 = 64 * 1024 * 1024;

/// MP4 顶层盒个数上限，防止畸形文件把扫描拖成无限循环。
pub const MAX_MP4_TOP_LEVEL_BOXES: u32 = 4096;

/// MP4 盒嵌套深度上限。
pub const MAX_MP4_DEPTH: u32 = 12;

/// 解析器内循环（帧 / 块 / 盒）单文件迭代上限。
pub const MAX_PARSE_ITERATIONS: u32 = 100_000;

/// Ogg 单个包（Vorbis comment 包 / OpusTags 包）的读取上限；超过返回 `too_large`。
pub const MAX_OGG_PACKET_BYTES: u64 = 16 * 1024 * 1024;

/// APEv2 标签（`.ape` / `.wv` 末尾）的读取上限；超过时忽略该标签（时长仍可解析）。
/// 这两类格式不在 `parsers.embedded_cover` 里，不需要为超大封面图读入整段标签。
pub const MAX_APEV2_TAG_BYTES: u64 = 32 * 1024 * 1024;

/// ASF 描述类对象（Content Description / Extended Content Description / Metadata）的
/// 读取上限；超过时跳过该对象（其它对象里的字段仍解析）。
pub const MAX_ASF_DESCRIPTOR_BYTES: u64 = 16 * 1024 * 1024;

/// FLV `onMetaData` 脚本标签的读取上限；超过时忽略元数据（时长退回按标签时间戳估算）。
pub const MAX_FLV_SCRIPT_BYTES: u64 = 4 * 1024 * 1024;

/// EBML 字符串元素（如 CodecID）的读取上限；超过时按无法判定处理。
pub const MAX_EBML_STRING_BYTES: u64 = 1024;

/// ASF 对象嵌套深度上限（Header Extension 里的 Metadata / Extended Content Description）。
pub const MAX_ASF_DEPTH: u32 = 4;

/// Monkey's Audio 头部数据块（descriptor 之后的 header data）的读取上限。
pub const MAX_APE_HEADER_BYTES: u64 = 1024 * 1024;

/// 短请求池的 worker 数（`capabilities` / `parse_audio` / `probe_video` / `extract_cover`）。
pub const SHORT_POOL_WORKERS: usize = 4;

/// 抽帧池的 worker 数（`extract_frame`）。
pub const FRAME_POOL_WORKERS: usize = 2;

/// 图像缩略图池的 worker 数上限（`image_thumbnail`，独立于抽帧池与短请求池）。
/// 运行时还会被可用并行度收紧；低内存设备应下调该值或收紧 `cubby-image` 的
/// `MAX_DECODE_PIXELS`：单 worker 最坏可解 1 亿像素，6 并发瞬时内存可达数 GiB。
pub const IMAGE_POOL_WORKERS: usize = 6;

/// 图像缩略图（`image_thumbnail`）的单文件字节上限。
pub const MAX_IMAGE_FILE_BYTES: u64 = 512 * 1024 * 1024;

/// `image_thumbnail` 的尺寸与 JPEG 质量默认值和范围。
pub const DEFAULT_IMAGE_THUMBNAIL_MAX_SIZE: u32 = 600;
pub const MAX_IMAGE_THUMBNAIL_MAX_SIZE: u32 = 4096;
pub const MIN_IMAGE_THUMBNAIL_QUALITY: u8 = 1;
pub const MAX_IMAGE_THUMBNAIL_QUALITY: u8 = 100;
pub const DEFAULT_IMAGE_THUMBNAIL_QUALITY: u8 = 85;

/// 校验解码器输出的帧尺寸与像素缓冲长度；解码器实现必须在返回前调用。
pub fn validate_raw_frame(
    width: u32,
    height: u32,
    pixel_bytes: usize,
) -> Result<(), crate::error::KernelError> {
    use crate::error::{ErrorCode, KernelError};

    if width == 0 || height == 0 {
        return Err(KernelError::new(
            ErrorCode::BadRequest,
            "frame has zero width or height",
        ));
    }
    if width > MAX_FRAME_DIMENSION || height > MAX_FRAME_DIMENSION {
        return Err(KernelError::new(
            ErrorCode::TooLarge,
            format!(
                "frame dimensions {width}x{height} exceed the {MAX_FRAME_DIMENSION}px per-side limit"
            ),
        ));
    }
    let expected = (width as usize)
        .checked_mul(height as usize)
        .and_then(|pixels| pixels.checked_mul(3))
        .ok_or_else(|| KernelError::new(ErrorCode::TooLarge, "frame dimensions overflow"))?;
    if pixel_bytes != expected {
        return Err(KernelError::new(
            ErrorCode::Internal,
            format!("frame buffer is {pixel_bytes} bytes, expected {expected} (RGB8)"),
        ));
    }
    Ok(())
}
