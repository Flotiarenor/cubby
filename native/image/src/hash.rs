//! 64 位差异哈希（dHash）：灰度 → 9×8 → 每行相邻像素比较，共 64 位。

use std::path::Path;

use fast_image_resize::images::Image;
use fast_image_resize::{FilterType, PixelType, ResizeAlg, ResizeOptions, Resizer};

use crate::decode::decode_image;
use crate::error::{ImageError, ImageResult};

/// 对文件解码并计算 dHash。
pub fn dhash(path: &Path) -> ImageResult<u64> {
    let raster = decode_image(path)?;
    let rgba = raster.to_rgba_image()?;
    let gray = image::DynamicImage::ImageRgba8(rgba).grayscale().to_luma8();
    let source = Image::from_vec_u8(raster.width, raster.height, gray.into_raw(), PixelType::U8)?;
    let mut small = Image::new(9, 8, PixelType::U8);
    let mut resizer = Resizer::new();
    let options = ResizeOptions::new().resize_alg(ResizeAlg::Convolution(FilterType::CatmullRom));
    resizer.resize(&source, &mut small, Some(&options))?;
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
