//! WebP 编码：GIF 转无损 WebP（多帧为动画容器、单帧为静态 VP8L），ugoira 帧序列转有损动画 WebP。
//!
//! 两条路径都是**流式逐帧**的：每解出一帧就立即送入 `webp_animation::Encoder`，帧缓冲区在
//! 本轮循环结束即释放，不收集也不克隆全部 RGBA 帧。帧数、累计像素、尺寸一致性与取消都在
//! 逐帧检查点校验；输出上限使用独立的动画上限（默认桌面 16 MiB、移动端 8 MiB），不与缩略图
//! 的 8 MiB 共用。该输出上限是 `Encoder::finalize` 之后的**编码后检查**（且随后
//! `data.to_vec()` 再复制一份），不是峰值内存上限：编码器内部会累计已编码帧数据，输出接近
//! 上限时瞬时内存可明显高于上限本身。
//!
//! ugoira 的 alpha 语义与旧 Pillow 路径对齐：旧代码 `convert("RGB")` 丢弃 alpha，不做合成；
//! 这里解码为 RGBA 后把每个像素的 alpha 写回 255（RGB 值原样保留），输出动画不带透明通道。
//!
//! GIF 单帧输入由 `webp-animation`/libwebp 输出静态无损 WebP（VP8L，不含 VP8X/ANIM/ANMF，
//! 没有 loop/duration 语义）；只有多帧输入才生成带 ANIM 块的动画容器并保留循环次数。

use std::fs::File;
use std::io::BufReader;
use std::path::{Path, PathBuf};

use image::codecs::gif::GifDecoder;
use image::metadata::LoopCount;
use image::{AnimationDecoder, ImageDecoder};
use webp_animation::{AnimParams, Encoder, EncoderOptions, EncodingConfig, EncodingType};

use crate::decode::{CancelCallback, check_cancel, decode_opaque_rgba_from_memory_checked};
use crate::error::{ImageError, ImageResult};
use crate::limits::ImageLimits;

fn webp_error(error: webp_animation::Error) -> ImageError {
    ImageError::Encode(format!("webp animation encoder failed: {error:?}"))
}

fn gif_decode_error(error: image::ImageError) -> ImageError {
    ImageError::Decode(format!("gif decode failed: {error}"))
}

fn frame_delay_ms(frame: &image::Frame) -> i32 {
    let (numerator, denominator) = frame.delay().numer_denom_ms();
    if denominator == 0 {
        return 100;
    }
    let ms = (u64::from(numerator) + u64::from(denominator) / 2) / u64::from(denominator);
    if ms == 0 {
        100
    } else {
        i32::try_from(ms).unwrap_or(i32::MAX)
    }
}

fn ugoira_delay_ms(delay: u32) -> i32 {
    if delay == 0 {
        100
    } else {
        i32::try_from(delay).unwrap_or(i32::MAX)
    }
}

/// 动画 WebP 编码结果及其元数据（供 FFI 输出结构填充，避免再次解析容器）。
#[derive(Debug, Clone)]
pub struct AnimationWebp {
    pub data: Vec<u8>,
    pub width: u32,
    pub height: u32,
    pub frames: u32,
}

/// 单帧像素缓冲；测试构建下可挂 Drop 计数验证编码器不会同时保留多帧。
struct FrameBuffer {
    rgba: Vec<u8>,
    #[cfg(test)]
    drop_counter: Option<std::sync::Arc<std::sync::atomic::AtomicUsize>>,
}

impl FrameBuffer {
    fn new(rgba: Vec<u8>) -> Self {
        Self {
            rgba,
            #[cfg(test)]
            drop_counter: None,
        }
    }

    #[cfg(test)]
    fn tracked(
        rgba: Vec<u8>,
        drop_counter: std::sync::Arc<std::sync::atomic::AtomicUsize>,
    ) -> Self {
        Self {
            rgba,
            drop_counter: Some(drop_counter),
        }
    }
}

impl Drop for FrameBuffer {
    fn drop(&mut self) {
        #[cfg(test)]
        if let Some(counter) = &self.drop_counter {
            counter.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        }
    }
}

/// 单帧输入：紧排 RGBA8（宽×高×4）、宽、高、帧时长（毫秒）。
struct StreamFrame {
    buffer: FrameBuffer,
    width: u32,
    height: u32,
    delay_ms: i32,
}

/// 流式编码一张动画 WebP：逐帧消费 `frames`，任一时刻只保留当前帧缓冲区。
fn encode_stream<I>(
    frames: I,
    options: EncoderOptions,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<AnimationWebp>
where
    I: Iterator<Item = ImageResult<StreamFrame>>,
{
    limits.validate()?;
    check_cancel(cancel)?;
    let mut encoder: Option<Encoder> = None;
    let mut pending_options = Some(options);
    let mut expected_dimensions: Option<(u32, u32)> = None;
    let mut output_dimensions = (0u32, 0u32);
    let mut frame_count = 0usize;
    let mut total_pixels = 0u64;
    let mut timestamp: i64 = 0;

    for frame in frames {
        check_cancel(cancel)?;
        let StreamFrame {
            buffer,
            width,
            height,
            delay_ms,
        } = frame?;
        if frame_count >= limits.max_animation_frames {
            return Err(ImageError::TooLarge(format!(
                "animation has more than {} frames",
                limits.max_animation_frames
            )));
        }
        limits.check_dimensions(width, height)?;
        match expected_dimensions {
            None => {
                expected_dimensions = Some((width, height));
                output_dimensions = (width, height);
            }
            Some(expected) if expected != (width, height) => {
                return Err(ImageError::Decode(format!(
                    "animation frames have inconsistent dimensions: {width}x{height} vs {}x{}",
                    expected.0, expected.1
                )));
            }
            Some(_) => {}
        }
        total_pixels = total_pixels
            .checked_add(u64::from(width) * u64::from(height))
            .ok_or_else(|| {
                ImageError::TooLarge("animation cumulative pixels overflow".to_string())
            })?;
        if total_pixels > limits.max_animation_total_pixels {
            return Err(ImageError::TooLarge(format!(
                "animation cumulative pixels {total_pixels} exceed {}",
                limits.max_animation_total_pixels
            )));
        }
        let expected_len = (width as usize)
            .checked_mul(height as usize)
            .and_then(|pixels| pixels.checked_mul(4))
            .ok_or_else(|| ImageError::TooLarge("animation frame buffer overflow".to_string()))?;
        if buffer.rgba.len() != expected_len {
            return Err(ImageError::Decode(format!(
                "animation frame buffer is {} bytes, expected {expected_len}",
                buffer.rgba.len()
            )));
        }
        if encoder.is_none() {
            let options = pending_options.take().ok_or_else(|| {
                ImageError::Encode("animation encoder options missing".to_string())
            })?;
            encoder =
                Some(Encoder::new_with_options((width, height), options).map_err(webp_error)?);
        }
        let timestamp_ms = i32::try_from(timestamp)
            .map_err(|_| ImageError::TooLarge("animation duration overflow".to_string()))?;
        encoder
            .as_mut()
            .expect("encoder initialized on first frame")
            .add_frame(&buffer.rgba, timestamp_ms)
            .map_err(webp_error)?;
        // 当前帧像素送入编码器后立即释放，不进入任何跨帧集合。
        drop(buffer);
        frame_count += 1;
        let step = i64::from(delay_ms.max(1));
        timestamp = timestamp
            .checked_add(step)
            .filter(|value| *value <= i64::from(i32::MAX))
            .ok_or_else(|| ImageError::TooLarge("animation duration overflow".to_string()))?;
        check_cancel(cancel)?;
    }

    if frame_count == 0 {
        return Err(ImageError::Decode("animation has no frames".to_string()));
    }
    let encoder =
        encoder.ok_or_else(|| ImageError::Decode("animation has no frames".to_string()))?;
    let end_timestamp = i32::try_from(timestamp)
        .map_err(|_| ImageError::TooLarge("animation duration overflow".to_string()))?;
    check_cancel(cancel)?;
    let data = encoder.finalize(end_timestamp).map_err(webp_error)?;
    // 动画输出上限是编码后检查，不是峰值内存上限：编码器已经累计帧数据，下面还会再复制一次。
    let bytes = data.to_vec();
    limits.check_output_size(
        bytes.len(),
        limits.max_animation_output_bytes,
        "animation output",
    )?;
    check_cancel(cancel)?;
    Ok(AnimationWebp {
        data: bytes,
        width: output_dimensions.0,
        height: output_dimensions.1,
        frames: frame_count as u32,
    })
}

fn lossless_options(loop_count: i32) -> EncoderOptions {
    EncoderOptions {
        anim_params: AnimParams { loop_count },
        encoding_config: Some(EncodingConfig {
            encoding_type: EncodingType::Lossless,
            quality: 100.0,
            method: 4,
        }),
        ..Default::default()
    }
}

fn lossy_options(loop_count: i32, quality: f32) -> EncoderOptions {
    EncoderOptions {
        anim_params: AnimParams { loop_count },
        encoding_config: Some(EncodingConfig::new_lossy(quality)),
        ..Default::default()
    }
}

/// GIF 全部帧（含 disposal 合成结果）编码为无损 WebP：多帧保留 GIF 的循环次数语义
/// （`0` 为无限循环，有限次数原样传给 WebP 动画参数）；单帧为静态无损 WebP（无 ANIM/loop
/// 语义）。这是桌面默认上限的兼容入口。
pub fn gif_to_webp_lossless(path: &Path) -> ImageResult<Vec<u8>> {
    gif_to_webp_lossless_with_limits(path, None, &ImageLimits::DESKTOP)
}

/// 带资源上限与取消回调的 GIF→无损动画 WebP；流式逐帧解码并立即送入编码器。
pub fn gif_to_webp_lossless_with_limits(
    path: &Path,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<Vec<u8>> {
    gif_to_webp_lossless_with_info(path, cancel, limits).map(|output| output.data)
}

/// 与 [`gif_to_webp_lossless_with_limits`] 相同，同时返回宽高与帧数。
pub fn gif_to_webp_lossless_with_info(
    path: &Path,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<AnimationWebp> {
    limits.validate()?;
    check_cancel(cancel)?;
    let metadata = std::fs::metadata(path)?;
    if !metadata.is_file() {
        return Err(ImageError::Io(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "path is not a regular file",
        )));
    }
    if metadata.len() > limits.max_file_bytes {
        return Err(ImageError::TooLarge(format!(
            "gif file is {} bytes, exceeds the {}-byte limit",
            metadata.len(),
            limits.max_file_bytes
        )));
    }
    let file = File::open(path)?;
    let decoder = GifDecoder::new(BufReader::new(file)).map_err(gif_decode_error)?;
    let (canvas_width, canvas_height) = decoder.dimensions();
    limits.check_dimensions(canvas_width, canvas_height)?;
    let loop_count = match decoder.loop_count() {
        LoopCount::Finite(count) => i32::try_from(count.get()).unwrap_or(i32::MAX),
        LoopCount::Infinite => 0,
    };
    let cancel_ref = cancel;
    let frames = decoder.into_frames().map(move |frame| {
        check_cancel(cancel_ref)?;
        let frame = frame.map_err(gif_decode_error)?;
        let delay_ms = frame_delay_ms(&frame);
        let buffer = frame.into_buffer();
        let (width, height) = buffer.dimensions();
        Ok(StreamFrame {
            buffer: FrameBuffer::new(buffer.into_raw()),
            width,
            height,
            delay_ms,
        })
    });
    encode_stream(frames, lossless_options(loop_count), cancel, limits)
}

fn validate_animation_args(
    frame_count: usize,
    delay_count: usize,
    quality: f32,
    loop_count: i32,
    limits: &ImageLimits,
) -> ImageResult<()> {
    limits.validate()?;
    if frame_count == 0 || frame_count != delay_count {
        return Err(ImageError::InvalidArgument(
            "animation frames and delays must be non-empty and have the same length".to_string(),
        ));
    }
    if frame_count > limits.max_animation_frames {
        return Err(ImageError::TooLarge(format!(
            "animation has {frame_count} frames, exceeds {}",
            limits.max_animation_frames
        )));
    }
    if !quality.is_finite() || !(0.0..=100.0).contains(&quality) {
        return Err(ImageError::InvalidArgument(format!(
            "animation quality {quality} is outside 0..=100"
        )));
    }
    if loop_count < 0 {
        return Err(ImageError::InvalidArgument(format!(
            "animation loop_count {loop_count} must be non-negative"
        )));
    }
    Ok(())
}

/// 已编码的多帧图像字节（如 PNG 帧）流式解码并编码为有损动画 WebP（桌面默认上限兼容入口）。
///
/// `delays_ms` 与 `frames` 一一对应；0 按 100 ms 处理。`loop_count` 为 0 表示无限循环。
pub fn frames_to_webp_lossy(
    frames: &[Vec<u8>],
    delays_ms: &[u32],
    quality: f32,
    loop_count: i32,
) -> ImageResult<Vec<u8>> {
    frames_to_webp_lossy_with_limits(
        frames,
        delays_ms,
        quality,
        loop_count,
        None,
        &ImageLimits::DESKTOP,
    )
}

/// 与 [`frames_to_webp_lossy`] 相同，但可指定取消回调与资源上限；逐帧解码、编码并丢弃帧缓冲。
pub fn frames_to_webp_lossy_with_limits(
    frames: &[Vec<u8>],
    delays_ms: &[u32],
    quality: f32,
    loop_count: i32,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<Vec<u8>> {
    frames_to_webp_lossy_with_info(frames, delays_ms, quality, loop_count, cancel, limits)
        .map(|output| output.data)
}

/// 与 [`frames_to_webp_lossy_with_limits`] 相同，同时返回宽高与帧数。
pub fn frames_to_webp_lossy_with_info(
    frames: &[Vec<u8>],
    delays_ms: &[u32],
    quality: f32,
    loop_count: i32,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<AnimationWebp> {
    validate_animation_args(frames.len(), delays_ms.len(), quality, loop_count, limits)?;
    check_cancel(cancel)?;
    let items = frames.iter().zip(delays_ms.iter()).map(|(data, &delay)| {
        check_cancel(cancel)?;
        if data.len() as u64 > limits.max_animation_frame_bytes {
            return Err(ImageError::TooLarge(format!(
                "animation frame is {} bytes, exceeds the {}-byte limit",
                data.len(),
                limits.max_animation_frame_bytes
            )));
        }
        let (rgba, width, height) = decode_opaque_rgba_from_memory_checked(data, cancel, limits)?;
        Ok(StreamFrame {
            buffer: FrameBuffer::new(rgba),
            width,
            height,
            delay_ms: ugoira_delay_ms(delay),
        })
    });
    encode_stream(items, lossy_options(loop_count, quality), cancel, limits)
}

/// 从路径数组逐帧读取压缩帧（如 ugoira zip 解出的 PNG），流式编码为有损动画 WebP。
///
/// 每帧先检查文件大小上限 `limits.max_animation_frame_bytes`，再解码为不透明 RGBA 并立即送入
/// 编码器；一次只保留当前帧。默认丢 alpha（RGB 值保留、alpha 写 255），与旧 Pillow
/// `convert("RGB")` 语义一致。`delays_ms` 中 0 按 100 ms 处理。
pub fn frames_to_webp_lossy_paths(
    paths: &[PathBuf],
    delays_ms: &[u32],
    quality: f32,
    loop_count: i32,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<Vec<u8>> {
    frames_to_webp_lossy_paths_with_info(paths, delays_ms, quality, loop_count, cancel, limits)
        .map(|output| output.data)
}

/// 与 [`frames_to_webp_lossy_paths`] 相同，同时返回宽高与帧数。
pub fn frames_to_webp_lossy_paths_with_info(
    paths: &[PathBuf],
    delays_ms: &[u32],
    quality: f32,
    loop_count: i32,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<AnimationWebp> {
    validate_animation_args(paths.len(), delays_ms.len(), quality, loop_count, limits)?;
    check_cancel(cancel)?;
    let items = paths.iter().zip(delays_ms.iter()).map(|(path, &delay)| {
        check_cancel(cancel)?;
        let metadata = std::fs::metadata(path)?;
        if !metadata.is_file() {
            return Err(ImageError::Io(std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                format!("frame path is not a regular file: {}", path.display()),
            )));
        }
        if metadata.len() > limits.max_animation_frame_bytes {
            return Err(ImageError::TooLarge(format!(
                "animation frame is {} bytes, exceeds the {}-byte limit",
                metadata.len(),
                limits.max_animation_frame_bytes
            )));
        }
        let data = std::fs::read(path)?;
        let (rgba, width, height) = decode_opaque_rgba_from_memory_checked(&data, cancel, limits)?;
        drop(data);
        Ok(StreamFrame {
            buffer: FrameBuffer::new(rgba),
            width,
            height,
            delay_ms: ugoira_delay_ms(delay),
        })
    });
    encode_stream(items, lossy_options(loop_count, quality), cancel, limits)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use std::sync::atomic::{AtomicUsize, Ordering};

    struct TrackingFrames {
        next_index: usize,
        total: usize,
        created: usize,
        dropped: Arc<AtomicUsize>,
        max_live: Arc<AtomicUsize>,
        width: u32,
        height: u32,
    }

    impl Iterator for TrackingFrames {
        type Item = ImageResult<StreamFrame>;

        fn next(&mut self) -> Option<Self::Item> {
            if self.next_index >= self.total {
                return None;
            }
            self.created += 1;
            let dropped = self.dropped.load(Ordering::SeqCst);
            let live = self.created.saturating_sub(dropped);
            assert!(
                live <= 1,
                "previous frame buffer must be dropped before the next frame is pulled (live={live})"
            );
            self.max_live.fetch_max(live, Ordering::SeqCst);
            self.next_index += 1;
            let rgba = vec![40u8; (self.width * self.height * 4) as usize];
            Some(Ok(StreamFrame {
                buffer: FrameBuffer::tracked(rgba, Arc::clone(&self.dropped)),
                width: self.width,
                height: self.height,
                delay_ms: 40,
            }))
        }
    }

    #[test]
    fn encoding_keeps_at_most_the_current_frame_buffer_alive() {
        let dropped = Arc::new(AtomicUsize::new(0));
        let max_live = Arc::new(AtomicUsize::new(0));
        let total = 8usize;
        let frames = TrackingFrames {
            next_index: 0,
            total,
            created: 0,
            dropped: Arc::clone(&dropped),
            max_live: Arc::clone(&max_live),
            width: 8,
            height: 6,
        };
        let output = encode_stream(frames, lossy_options(0, 60.0), None, &ImageLimits::DESKTOP)
            .expect("streaming encode");
        assert_eq!(output.frames, total as u32);
        assert_eq!((output.width, output.height), (8, 6));
        assert_eq!(
            dropped.load(Ordering::SeqCst),
            total,
            "every frame buffer must be dropped after encoding"
        );
        assert_eq!(
            max_live.load(Ordering::SeqCst),
            1,
            "only the current frame buffer may be alive at any time"
        );
    }
}
