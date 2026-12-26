//! 64 位差异哈希（dHash）：灰度 → 9×8 → 每行相邻像素比较，共 64 位。
//!
//! 与 Pillow `convert('L').resize((9, 8))` 实现存在 1–4 bit 的已知差异
//! （见 `native/README.md` 的 M0 对拍记录）；Rust 实现是桌面与 Android 的唯一运行时算法，
//! 指纹缓存版本由 Python 侧负责递增。

use std::path::Path;

use fast_image_resize::images::Image;
use fast_image_resize::{FilterType, PixelType, ResizeAlg, ResizeOptions, Resizer};

use crate::decode::{CancelCallback, RasterLayout, check_cancel, decode_image_with_layout_checked};
use crate::error::{ImageError, ImageResult};
use crate::limits::ImageLimits;

/// 对文件解码并计算 dHash（桌面默认上限、不可取消）。
pub fn dhash(path: &Path) -> ImageResult<u64> {
    dhash_with_limits(path, None, &ImageLimits::DESKTOP)
}

/// 带资源上限与取消回调地计算 dHash；解码前后、缩放前后检查取消。
pub fn dhash_with_limits(
    path: &Path,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<u64> {
    limits.validate()?;
    crate::limits::check_source_file_bytes(path, limits)?;
    check_cancel(cancel)?;
    let raster = decode_image_with_layout_checked(path, RasterLayout::Rgba, cancel, limits)?;
    check_cancel(cancel)?;
    let rgba = raster.to_rgba_image()?;
    check_cancel(cancel)?;
    let gray = image::DynamicImage::ImageRgba8(rgba).grayscale().to_luma8();
    let source = Image::from_vec_u8(raster.width, raster.height, gray.into_raw(), PixelType::U8)?;
    check_cancel(cancel)?;
    let mut small = Image::new(9, 8, PixelType::U8);
    let mut resizer = Resizer::new();
    let options = ResizeOptions::new().resize_alg(ResizeAlg::Convolution(FilterType::CatmullRom));
    resizer.resize(&source, &mut small, Some(&options))?;
    check_cancel(cancel)?;
    let pixels = small.buffer();
    if pixels.len() != 72 {
        return Err(ImageError::Decode(format!(
            "dHash probe buffer is {} bytes, expected 72",
            pixels.len()
        )));
    }
    let mut value = 0u64;
    for row in 0..8 {
        for column in 0..8 {
            value <<= 1;
            if pixels[row * 9 + column] > pixels[row * 9 + column + 1] {
                value |= 1;
            }
        }
    }
    Ok(value)
}
