//! 抽帧公共路径：像素上限校验、按 `max_width` 缩放、JPEG 编码与输出字节上限。
//!
//! S5/S6 的平台解码器只负责"按 seek 产出 RGB8 原始帧"；缩放、编码、上限检查统一
//! 走 [`finalize_frame`]，避免各平台各写一份 JPEG 参数。

use crate::decoder::{EncodedFrame, RawFrame};
use crate::error::{KernelError, KernelResult};
use crate::jpeg;
use crate::limits::{
    MAX_FRAME_BYTES, MAX_FRAME_QUALITY, MAX_FRAME_WIDTH, MIN_FRAME_QUALITY, validate_raw_frame,
};

/// `quality`（1–31，越小质量越高）到 JPEG 质量（1–100）的映射。
///
/// 默认值 3 映射到 94；该映射是内核自己的量纲，与 ffmpeg `-q:v` 只在"数值越小质量
/// 越高、默认 3"上对齐，不承诺逐字节一致。
pub fn jpeg_quality_for(quality: u8) -> u8 {
    let quality = i32::from(quality.clamp(MIN_FRAME_QUALITY, MAX_FRAME_QUALITY));
    (100 - (quality - 1) * 3).clamp(10, 100) as u8
}

/// 输出上限的独立检查点（编码后、写出前）。
pub fn check_frame_size(len: usize) -> KernelResult<()> {
    if len > MAX_FRAME_BYTES {
        return Err(KernelError::too_large(format!(
            "encoded frame is {len} bytes, exceeds the {MAX_FRAME_BYTES}-byte limit"
        )));
    }
    Ok(())
}

/// 双线性缩放到 `max_width`（只缩小、不改宽高比；高度按比例取整且至少为 1）。
fn resize_bilinear(rgb: &[u8], width: u32, height: u32, target_width: u32) -> Vec<u8> {
    let target_height = ((u64::from(height) * u64::from(target_width) + u64::from(width) / 2)
        / u64::from(width))
    .max(1) as u32;
    let src_w = width as usize;
    let src_h = height as usize;
    let dst_w = target_width as usize;
    let dst_h = target_height as usize;
    let mut out = vec![0u8; dst_w * dst_h * 3];
    let scale_x = src_w as f64 / dst_w as f64;
    let scale_y = src_h as f64 / dst_h as f64;
    for dy in 0..dst_h {
        let sy = ((dy as f64 + 0.5) * scale_y - 0.5).clamp(0.0, (src_h - 1) as f64);
        let y0 = sy.floor() as usize;
        let y1 = (y0 + 1).min(src_h - 1);
        let fy = sy - y0 as f64;
        for dx in 0..dst_w {
            let sx = ((dx as f64 + 0.5) * scale_x - 0.5).clamp(0.0, (src_w - 1) as f64);
            let x0 = sx.floor() as usize;
            let x1 = (x0 + 1).min(src_w - 1);
            let fx = sx - x0 as f64;
            let out_offset = (dy * dst_w + dx) * 3;
            for channel in 0..3 {
                let top_left = f64::from(rgb[(y0 * src_w + x0) * 3 + channel]);
                let top_right = f64::from(rgb[(y0 * src_w + x1) * 3 + channel]);
                let bottom_left = f64::from(rgb[(y1 * src_w + x0) * 3 + channel]);
                let bottom_right = f64::from(rgb[(y1 * src_w + x1) * 3 + channel]);
                let top = top_left + (top_right - top_left) * fx;
                let bottom = bottom_left + (bottom_right - bottom_left) * fx;
                let value = top + (bottom - top) * fy;
                out[out_offset + channel] = value.round().clamp(0.0, 255.0) as u8;
            }
        }
    }
    out
}

/// 把解码器返回的原始帧变成协议可写出的 JPEG 结果。
///
/// - `max_width == 0` 表示保持原始尺寸；`max_width > 0` 且原始宽度更大时等比缩小；
/// - 单边像素超 [`MAX_FRAME_DIMENSION`] 返回 `too_large`；
/// - 编码后超过 [`MAX_FRAME_BYTES`] 返回 `too_large`；
/// - `max_width` 超过 [`MAX_FRAME_WIDTH`] 视为调用方校验遗漏，按 `bad_request` 拒绝。
pub fn finalize_frame(
    raw: RawFrame,
    seek: f64,
    decoder: &'static str,
    max_width: u32,
    quality: u8,
) -> KernelResult<EncodedFrame> {
    validate_raw_frame(raw.width, raw.height, raw.pixels.len())?;
    if max_width > MAX_FRAME_WIDTH {
        return Err(KernelError::bad_request(format!(
            "max_width {max_width} exceeds the {MAX_FRAME_WIDTH} limit"
        )));
    }
    let (pixels, width, height) = if max_width > 0 && raw.width > max_width {
        let target_height = ((u64::from(raw.height) * u64::from(max_width)
            + u64::from(raw.width) / 2)
            / u64::from(raw.width))
        .max(1) as u32;
        let resized = resize_bilinear(&raw.pixels, raw.width, raw.height, max_width);
        (resized, max_width, target_height)
    } else {
        (raw.pixels, raw.width, raw.height)
    };
    let encoded = jpeg::encode_rgb(&pixels, width, height, jpeg_quality_for(quality))?;
    check_frame_size(encoded.len())?;
    Ok(EncodedFrame {
        data: encoded,
        mime: "image/jpeg",
        width,
        height,
        seek,
        decoder,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;
    use crate::limits::MAX_FRAME_DIMENSION;

    fn solid_frame(width: u32, height: u32, rgb: [u8; 3]) -> RawFrame {
        let mut pixels = Vec::with_capacity((width * height * 3) as usize);
        for _ in 0..width * height {
            pixels.extend_from_slice(&rgb);
        }
        RawFrame {
            pixels,
            width,
            height,
        }
    }

    #[test]
    fn quality_maps_to_jpeg_quality() {
        assert_eq!(jpeg_quality_for(1), 100);
        assert_eq!(jpeg_quality_for(3), 94);
        assert_eq!(jpeg_quality_for(31), 10);
        assert_eq!(jpeg_quality_for(0), 100);
        assert_eq!(jpeg_quality_for(200), 10);
    }

    #[test]
    fn keeps_original_size_when_max_width_is_zero_or_larger() {
        let frame = finalize_frame(solid_frame(32, 16, [10, 20, 30]), 1.5, "test", 0, 3).unwrap();
        assert_eq!((frame.width, frame.height), (32, 16));
        assert_eq!(frame.mime, "image/jpeg");
        assert_eq!(frame.seek, 1.5);
        assert_eq!(frame.decoder, "test");
        assert_eq!(&frame.data[..2], &[0xFF, 0xD8]);
        let frame = finalize_frame(solid_frame(32, 16, [10, 20, 30]), 1.5, "test", 64, 3).unwrap();
        assert_eq!((frame.width, frame.height), (32, 16));
    }

    #[test]
    fn scales_down_to_max_width_keeping_aspect_ratio() {
        let frame = finalize_frame(solid_frame(40, 20, [200, 20, 30]), 2.0, "test", 10, 3).unwrap();
        assert_eq!((frame.width, frame.height), (10, 5));
        let frame = finalize_frame(solid_frame(40, 30, [200, 20, 30]), 2.0, "test", 13, 3).unwrap();
        assert_eq!((frame.width, frame.height), (13, 10));
        assert_eq!(frame.mime, "image/jpeg");
    }

    #[test]
    fn rejects_bad_buffers_and_oversized_dimensions() {
        let mut frame = solid_frame(4, 4, [0, 0, 0]);
        frame.pixels.pop();
        let error = finalize_frame(frame, 0.0, "test", 0, 3).unwrap_err();
        assert_eq!(error.code, ErrorCode::Internal);

        let error = finalize_frame(solid_frame(2, 2, [0, 0, 0]), 0.0, "test", 5000, 3).unwrap_err();
        assert_eq!(error.code, ErrorCode::BadRequest);
    }

    #[test]
    fn oversized_raw_dimensions_return_too_large() {
        let width = MAX_FRAME_DIMENSION + 1;
        let frame = RawFrame {
            pixels: vec![0u8; 3],
            width,
            height: 1,
        };
        let error = finalize_frame(frame, 0.0, "test", 640, 3).unwrap_err();
        assert_eq!(error.code, ErrorCode::TooLarge);
    }

    #[test]
    fn output_size_limit_is_enforced() {
        assert!(check_frame_size(MAX_FRAME_BYTES).is_ok());
        let error = check_frame_size(MAX_FRAME_BYTES + 1).unwrap_err();
        assert_eq!(error.code, ErrorCode::TooLarge);
    }
}
