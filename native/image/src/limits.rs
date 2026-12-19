//! 图像侧的集中资源上限：解码前按文件头尺寸拦截，避免解压炸弹占满内存。

use crate::error::{ImageError, ImageResult};

/// 单边像素上限（漫画长条图常超过 8192 高，因此不沿用抽帧的单边 8192）。
pub const MAX_IMAGE_SIDE: u32 = 32_768;

/// 解码像素总数上限（RGBA 约 400 MiB）。
pub const MAX_DECODE_PIXELS: u64 = 100_000_000;

/// 单张缩略图/重排结果的字节上限。
pub const MAX_THUMBNAIL_BYTES: usize = 8 * 1024 * 1024;

/// 动画帧数上限。
pub const MAX_ANIMATION_FRAMES: usize = 2000;

/// 动画累计像素上限（逐帧解码后累加）。
pub const MAX_ANIMATION_TOTAL_PIXELS: u64 = 400_000_000;

/// 校验尺寸：非零、单边与总像素都在上限内。
pub fn check_dimensions(width: u32, height: u32) -> ImageResult<()> {
    if width == 0 || height == 0 {
        return Err(ImageError::Decode(format!(
            "invalid image dimensions {width}x{height}"
        )));
    }
    if width > MAX_IMAGE_SIDE || height > MAX_IMAGE_SIDE {
        return Err(ImageError::TooLarge(format!(
            "image side {width}x{height} exceeds {MAX_IMAGE_SIDE}"
        )));
    }
    if u64::from(width) * u64::from(height) > MAX_DECODE_PIXELS {
        return Err(ImageError::TooLarge(format!(
            "image pixels {width}x{height} exceed {MAX_DECODE_PIXELS}"
        )));
    }
    Ok(())
}

/// 校验输出字节数。
pub fn check_output_size(len: usize) -> ImageResult<()> {
    if len > MAX_THUMBNAIL_BYTES {
        return Err(ImageError::TooLarge(format!(
            "encoded image is {len} bytes, exceeds {MAX_THUMBNAIL_BYTES}"
        )));
    }
    Ok(())
}
