//! 动画 WebP 编码：GIF 转无损动画 WebP，多帧图像转有损动画 WebP。

use std::fs::File;
use std::io::BufReader;
use std::path::Path;

use image::codecs::gif::GifDecoder;
use image::{AnimationDecoder, Frame, RgbaImage};
use webp_animation::{AnimParams, Encoder, EncoderOptions, EncodingConfig, EncodingType};

use crate::error::{ImageError, ImageResult};
use crate::limits::{
    MAX_ANIMATION_FRAMES, MAX_ANIMATION_TOTAL_PIXELS, check_dimensions, check_output_size,
};

fn webp_error(error: webp_animation::Error) -> ImageError {
    ImageError::Encode(format!("webp animation encoder failed: {error:?}"))
}

fn frame_delay_ms(frame: &Frame) -> i32 {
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

fn add_frames(
    options: EncoderOptions,
    width: u32,
    height: u32,
    frames: &[RgbaImage],
    delays_ms: &[i32],
) -> ImageResult<Vec<u8>> {
    let mut encoder = Encoder::new_with_options((width, height), options).map_err(webp_error)?;
    let mut timestamp = 0i32;
    for (frame, delay) in frames.iter().zip(delays_ms.iter()) {
        encoder
            .add_frame(frame.as_raw(), timestamp)
            .map_err(webp_error)?;
        timestamp = timestamp
            .checked_add((*delay).max(1))
            .ok_or_else(|| ImageError::TooLarge("animation duration overflow".to_string()))?;
    }
    let data = encoder.finalize(timestamp).map_err(webp_error)?;
    let bytes = data.to_vec();
    check_output_size(bytes.len())?;
    Ok(bytes)
}

/// GIF 全部帧（含 disposal 合成结果）编码为无损动画 WebP；循环次数沿用 GIF 的无限循环语义。
pub fn gif_to_webp_lossless(path: &Path) -> ImageResult<Vec<u8>> {
    let file = File::open(path)?;
    let decoder = GifDecoder::new(BufReader::new(file))
        .map_err(|error| ImageError::Decode(error.to_string()))?;
    let decoded = decoder
        .into_frames()
        .collect_frames()
        .map_err(|error| ImageError::Decode(error.to_string()))?;
    if decoded.is_empty() {
        return Err(ImageError::Decode("gif contains no frames".to_string()));
    }
    if decoded.len() > MAX_ANIMATION_FRAMES {
        return Err(ImageError::TooLarge(format!(
            "gif has {} frames, exceeds {MAX_ANIMATION_FRAMES}",
            decoded.len()
        )));
    }
    let (width, height) = decoded[0].buffer().dimensions();
    check_dimensions(width, height)?;
    let mut frames: Vec<RgbaImage> = Vec::with_capacity(decoded.len());
    let mut delays: Vec<i32> = Vec::with_capacity(decoded.len());
    let mut total_pixels = 0u64;
    for frame in &decoded {
        if frame.buffer().dimensions() != (width, height) {
            return Err(ImageError::Decode(
                "gif frames have inconsistent dimensions".to_string(),
            ));
        }
        total_pixels = total_pixels.saturating_add(u64::from(width) * u64::from(height));
        if total_pixels > MAX_ANIMATION_TOTAL_PIXELS {
            return Err(ImageError::TooLarge(format!(
                "gif cumulative pixels exceed {MAX_ANIMATION_TOTAL_PIXELS}"
            )));
        }
        delays.push(frame_delay_ms(frame));
        frames.push(frame.buffer().clone());
    }
    let options = EncoderOptions {
        anim_params: AnimParams { loop_count: 0 },
        encoding_config: Some(EncodingConfig {
            encoding_type: EncodingType::Lossless,
            quality: 100.0,
            method: 4,
        }),
        ..Default::default()
    };
    add_frames(options, width, height, &frames, &delays)
}

/// 已编码的多帧图像字节（如 PNG 帧）解码后编码为有损动画 WebP。
///
/// `delays_ms` 与 `frames` 一一对应；0 按 100 ms 处理。`loop_count` 为 0 表示无限循环。
pub fn frames_to_webp_lossy(
    frames: &[Vec<u8>],
    delays_ms: &[u32],
    quality: f32,
    loop_count: i32,
) -> ImageResult<Vec<u8>> {
    if frames.is_empty() || frames.len() != delays_ms.len() {
        return Err(ImageError::Decode(
            "animation frames and delays must be non-empty and have the same length".to_string(),
        ));
    }
    if frames.len() > MAX_ANIMATION_FRAMES {
        return Err(ImageError::TooLarge(format!(
            "animation has {} frames, exceeds {MAX_ANIMATION_FRAMES}",
            frames.len()
        )));
    }
    let mut decoded: Vec<RgbaImage> = Vec::with_capacity(frames.len());
    let mut dimensions: Option<(u32, u32)> = None;
    let mut total_pixels = 0u64;
    for data in frames {
        let image =
            image::load_from_memory(data).map_err(|error| ImageError::Decode(error.to_string()))?;
        let (width, height) = (image.width(), image.height());
        check_dimensions(width, height)?;
        total_pixels = total_pixels.saturating_add(u64::from(width) * u64::from(height));
        if total_pixels > MAX_ANIMATION_TOTAL_PIXELS {
            return Err(ImageError::TooLarge(format!(
                "animation cumulative pixels exceed {MAX_ANIMATION_TOTAL_PIXELS}"
            )));
        }
        match dimensions {
            None => dimensions = Some((width, height)),
            Some(expected) if expected != (width, height) => {
                return Err(ImageError::Decode(
                    "animation frames have inconsistent dimensions".to_string(),
                ));
            }
            Some(_) => {}
        }
        decoded.push(image.to_rgba8());
    }
    let (width, height) =
        dimensions.ok_or_else(|| ImageError::Decode("animation has no frames".to_string()))?;
    let delays: Vec<i32> = delays_ms
        .iter()
        .map(|delay| {
            if *delay == 0 {
                100
            } else {
                i32::try_from(*delay).unwrap_or(i32::MAX)
            }
        })
        .collect();
    let options = EncoderOptions {
        anim_params: AnimParams { loop_count },
        encoding_config: Some(EncodingConfig::new_lossy(quality.clamp(0.0, 100.0))),
        ..Default::default()
    };
    add_frames(options, width, height, &decoded, &delays)
}
