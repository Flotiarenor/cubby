//! 缩略图：等比缩小到方形或非方形包围盒内（不放大），再按源格式编码（JPEG/PNG/GIF/BMP/WebP）。
//!
//! 解码按源格式选择最少拷贝的像素布局：JPEG 走 reduced-IDCT 缩放解码并直接产出 RGB；
//! BMP 产出 RGB；PNG 检测透明度后产出 RGB 或 RGBA；GIF/WebP 产出 RGBA。缩放通过
//! `ImageRef` 借用解码缓冲区，不再在交给 `fast_image_resize` 前整图复制。
//!
//! 可取消入口在每个阶段边界（解码前后、缩放前后、编码前后）调用取消回调；JPEG 还把
//! 回调交给 `zune-jpeg` 做协作取消。单次底层解码器/缩放/编码器调用内部不可抢占，
//! 阶段边界之外的取消要等该调用返回。

use std::borrow::Cow;
use std::path::Path;

use fast_image_resize::images::{Image, ImageRef};
use fast_image_resize::{FilterType, PixelType, ResizeAlg, ResizeOptions, Resizer};
use image::codecs::gif::GifEncoder;
use image::{Delay, Frame, ImageFormat};
use jpeg_encoder::{
    ChromaSubsamplingMethod, ColorType as JpegColorType, Encoder as JpegEncoder, SamplingFactor,
};

use crate::decode::{
    CancelCallback, RasterImage, RasterLayout, check_cancel, decode_image_with_layout_checked,
    decode_jpeg_for_thumbnail,
};
use crate::error::{ImageError, ImageResult};
use crate::limits::{ImageLimits, MAX_THUMBNAIL_DIMENSION};
use crate::png_thumb::thumbnail_png;

/// GIF 调色板量化/编码速度档位：1 最慢且压缩最好，30 最快。静态缩略图取最快档位。
pub(crate) const GIF_ENCODE_SPEED: i32 = 30;

fn round_aspect(number: f64, key: impl Fn(f64) -> f64) -> u32 {
    let floor = number.floor();
    let ceil = number.ceil();
    let chosen = if key(floor) <= key(ceil) { floor } else { ceil };
    chosen.max(1.0) as u32
}

/// 等比缩进 `max_width × max_height` 包围盒内；只缩小、不放大，结果至少 1 像素。
///
/// 取整规则与 Pillow `Image.thumbnail((max_width, max_height))` 的
/// `preserve_aspect_ratio` 一致（半值向取整误差小的一侧，平手取 floor）。
pub fn thumbnail_dimensions_in_box(
    width: u32,
    height: u32,
    max_width: u32,
    max_height: u32,
) -> (u32, u32) {
    if width == 0 || height == 0 || max_width == 0 || max_height == 0 {
        return (width.max(1), height.max(1));
    }
    if width <= max_width && height <= max_height {
        return (width, height);
    }
    let aspect = f64::from(width) / f64::from(height);
    let box_width = f64::from(max_width);
    let box_height = f64::from(max_height);
    if box_width / box_height >= aspect {
        let target = box_height * aspect;
        let x = round_aspect(target, |n| (aspect - n / box_height).abs());
        (x, max_height)
    } else {
        let target = box_width / aspect;
        let y = round_aspect(target, |n| {
            if n == 0.0 {
                0.0
            } else {
                (aspect - box_width / n).abs()
            }
        });
        (max_width, y)
    }
}

/// 等比缩到 `max_size` 的方形包围盒内；只缩小、不放大，结果至少 1 像素。
pub fn thumbnail_dimensions(width: u32, height: u32, max_size: u32) -> (u32, u32) {
    thumbnail_dimensions_in_box(width, height, max_size, max_size)
}

pub(crate) fn resize_pixels<'a>(
    source: &'a [u8],
    width: u32,
    height: u32,
    target_width: u32,
    target_height: u32,
    pixel_type: PixelType,
    filter: FilterType,
) -> ImageResult<Cow<'a, [u8]>> {
    if (width, height) == (target_width, target_height) {
        return Ok(Cow::Borrowed(source));
    }
    let source_image = ImageRef::new(width, height, source, pixel_type)?;
    let mut target_image = Image::new(target_width, target_height, pixel_type);
    let mut resizer = Resizer::new();
    let options = ResizeOptions::new().resize_alg(ResizeAlg::Convolution(filter));
    resizer.resize(&source_image, &mut target_image, Some(&options))?;
    Ok(Cow::Owned(target_image.into_vec()))
}

/// 缩放解码结果：尺寸已等于目标时直接交还解码缓冲区，零拷贝；缩放前后检查取消。
fn resize_raster(
    raster: RasterImage,
    target_width: u32,
    target_height: u32,
    filter: FilterType,
    cancel: Option<&CancelCallback>,
) -> ImageResult<Vec<u8>> {
    check_cancel(cancel)?;
    if (raster.width, raster.height) == (target_width, target_height) {
        check_cancel(cancel)?;
        return Ok(raster.into_pixels());
    }
    let pixel_type = match raster.layout() {
        RasterLayout::Rgb => PixelType::U8x3,
        RasterLayout::Rgba => PixelType::U8x4,
    };
    let resized = resize_pixels(
        raster.pixels(),
        raster.width,
        raster.height,
        target_width,
        target_height,
        pixel_type,
        filter,
    )?;
    check_cancel(cancel)?;
    Ok(resized.into_owned())
}

fn with_cancel<T>(
    cancel: Option<&CancelCallback>,
    operation: impl FnOnce() -> ImageResult<T>,
) -> ImageResult<T> {
    check_cancel(cancel)?;
    let value = operation()?;
    check_cancel(cancel)?;
    Ok(value)
}

/// 用 `filter` 把 RGB8 缩放到目标尺寸。
pub fn resize_rgb(
    source: &[u8],
    width: u32,
    height: u32,
    target_width: u32,
    target_height: u32,
    filter: FilterType,
) -> ImageResult<Vec<u8>> {
    resize_pixels(
        source,
        width,
        height,
        target_width,
        target_height,
        PixelType::U8x3,
        filter,
    )
    .map(Cow::into_owned)
}

/// 用 `filter` 把 RGBA8 缩放到目标尺寸（保留 alpha）。
pub fn resize_rgba(
    source: &[u8],
    width: u32,
    height: u32,
    target_width: u32,
    target_height: u32,
    filter: FilterType,
) -> ImageResult<Vec<u8>> {
    resize_pixels(
        source,
        width,
        height,
        target_width,
        target_height,
        PixelType::U8x4,
        filter,
    )
    .map(Cow::into_owned)
}

/// RGB8 编码为 JPEG（quality 1–100）。
pub(crate) fn encode_jpeg(
    rgb: &[u8],
    width: u32,
    height: u32,
    quality: u8,
) -> ImageResult<Vec<u8>> {
    let width = u16::try_from(width)
        .map_err(|_| ImageError::TooLarge(format!("jpeg width {width} exceeds 65535")))?;
    let height = u16::try_from(height)
        .map_err(|_| ImageError::TooLarge(format!("jpeg height {height} exceeds 65535")))?;
    let mut output = Vec::new();
    let mut encoder = JpegEncoder::new(&mut output, quality.clamp(1, 100));
    encoder.set_sampling_factor(SamplingFactor::F_2_2);
    encoder.set_chroma_subsampling_method(ChromaSubsamplingMethod::Average);
    encoder.set_optimized_huffman_tables(true);
    encoder
        .encode(rgb, width, height, JpegColorType::Rgb)
        .map_err(|error| ImageError::Encode(format!("jpeg encode failed: {error}")))?;
    Ok(output)
}

fn encode_gif(rgba: Vec<u8>, width: u32, height: u32) -> ImageResult<Vec<u8>> {
    let buffer = image::RgbaImage::from_raw(width, height, rgba)
        .ok_or_else(|| ImageError::Decode("cannot rebuild RGBA frame".to_string()))?;
    let frame = Frame::from_parts(buffer, 0, 0, Delay::from_numer_denom_ms(100, 1));
    let mut output = Vec::new();
    {
        let mut encoder = GifEncoder::new_with_speed(&mut output, GIF_ENCODE_SPEED);
        encoder
            .encode_frame(frame)
            .map_err(|error| ImageError::Encode(error.to_string()))?;
    }
    Ok(output)
}

fn encode_bmp(rgb: &[u8], width: u32, height: u32) -> ImageResult<Vec<u8>> {
    let mut output = Vec::new();
    image::codecs::bmp::BmpEncoder::new(&mut output).encode(
        rgb,
        width,
        height,
        image::ExtendedColorType::Rgb8,
    )?;
    Ok(output)
}

/// 单帧有损 WebP：直接调用 libwebp 的单图编码入口 `WebPEncodeRGBA`，质量 82 保持。
///
/// 不经 `webp-animation` 的动画编码器（动画路径仍由 `animation.rs` 使用它）；这里是
/// 唯一的 unsafe FFI 边界：先校验缓冲长度与尺寸，再把 libwebp 分配的输出复制到 `Vec`
/// 并立即 `WebPFree`；即使返回 0 长度，只要 libwebp 给出非空缓冲也先释放再报错。
fn encode_webp(rgba: &[u8], width: u32, height: u32, quality: f32) -> ImageResult<Vec<u8>> {
    let width_i32 = i32::try_from(width)
        .map_err(|_| ImageError::TooLarge(format!("webp width {width} overflows")))?;
    let height_i32 = i32::try_from(height)
        .map_err(|_| ImageError::TooLarge(format!("webp height {height} overflows")))?;
    if width_i32 <= 0 || height_i32 <= 0 {
        return Err(ImageError::Encode(
            "webp dimensions must be positive".to_string(),
        ));
    }
    if width_i32 > libwebp_sys::WEBP_MAX_DIMENSION || height_i32 > libwebp_sys::WEBP_MAX_DIMENSION {
        return Err(ImageError::TooLarge(format!(
            "webp dimensions {width}x{height} exceed {}",
            libwebp_sys::WEBP_MAX_DIMENSION
        )));
    }
    let expected = (width as usize)
        .checked_mul(height as usize)
        .and_then(|pixels| pixels.checked_mul(4))
        .ok_or_else(|| ImageError::TooLarge(format!("webp {width}x{height} overflows")))?;
    if rgba.len() < expected {
        return Err(ImageError::Encode(format!(
            "webp RGBA buffer is {} bytes, expected {expected}",
            rgba.len()
        )));
    }
    let stride = width_i32
        .checked_mul(4)
        .ok_or_else(|| ImageError::TooLarge(format!("webp stride {width} overflows")))?;
    let mut output: *mut u8 = std::ptr::null_mut();
    let len = unsafe {
        libwebp_sys::WebPEncodeRGBA(
            rgba.as_ptr(),
            width_i32,
            height_i32,
            stride,
            quality.clamp(0.0, 100.0),
            &mut output,
        )
    };
    if output.is_null() {
        return Err(ImageError::Encode(format!(
            "webp single-frame encode failed for {width}x{height} at quality {quality}"
        )));
    }
    let bytes = if len == 0 {
        None
    } else {
        Some(unsafe { std::slice::from_raw_parts(output, len) }.to_vec())
    };
    unsafe { libwebp_sys::WebPFree(output.cast()) };
    bytes.ok_or_else(|| {
        ImageError::Encode(format!(
            "webp single-frame encode failed for {width}x{height} at quality {quality}"
        ))
    })
}

fn detect_format(path: &Path) -> ImageResult<ImageFormat> {
    let reader = image::ImageReader::open(path)?.with_guessed_format()?;
    reader
        .format()
        .ok_or_else(|| ImageError::Unsupported("cannot determine image format".to_string()))
}

/// 生成缩略图（非方形包围盒，可取消）：解码首帧、等比缩小，并按源格式编码。
///
/// 返回 `(字节, mime, 宽, 高)`。取消检查点是阶段边界；JPEG 解码还会在
/// `zune-jpeg` 的 MCU 轮询点响应取消，单次底层解码/缩放/编码调用内部不可抢占。
pub fn thumbnail_with_dimensions_in_box_cancellable(
    path: &Path,
    max_width: u32,
    max_height: u32,
    quality: u8,
    cancel: Option<CancelCallback>,
) -> ImageResult<(Vec<u8>, &'static str, u32, u32)> {
    thumbnail_with_dimensions_in_box_cancellable_with_limits(
        path,
        max_width,
        max_height,
        quality,
        cancel,
        &ImageLimits::DESKTOP,
    )
}

/// 与 [`thumbnail_with_dimensions_in_box_cancellable`] 相同，但资源上限由调用方传入。
pub fn thumbnail_with_dimensions_in_box_cancellable_with_limits(
    path: &Path,
    max_width: u32,
    max_height: u32,
    quality: u8,
    cancel: Option<CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<(Vec<u8>, &'static str, u32, u32)> {
    limits.validate()?;
    if max_width == 0
        || max_height == 0
        || max_width > MAX_THUMBNAIL_DIMENSION
        || max_height > MAX_THUMBNAIL_DIMENSION
    {
        return Err(ImageError::InvalidArgument(format!(
            "thumbnail box {max_width}x{max_height} is outside 1..={MAX_THUMBNAIL_DIMENSION}"
        )));
    }
    if quality == 0 || quality > 100 {
        return Err(ImageError::InvalidArgument(format!(
            "thumbnail quality {quality} is outside 1..=100"
        )));
    }
    crate::limits::check_source_file_bytes(path, limits)?;
    check_cancel(cancel.as_ref())?;
    let format = detect_format(path)?;
    check_cancel(cancel.as_ref())?;
    let filter = FilterType::CatmullRom;
    let (encoded, mime, target_width, target_height) = match format {
        ImageFormat::Jpeg => {
            let (raster, target_width, target_height) =
                decode_jpeg_for_thumbnail(path, max_width, max_height, cancel.as_ref(), limits)?;
            let resized =
                resize_raster(raster, target_width, target_height, filter, cancel.as_ref())?;
            let encoded = with_cancel(cancel.as_ref(), || {
                encode_jpeg(&resized, target_width, target_height, quality)
            })?;
            (encoded, "image/jpeg", target_width, target_height)
        }
        ImageFormat::Png => {
            let (encoded, target_width, target_height) =
                thumbnail_png(path, max_width, max_height, cancel.as_ref(), limits)?;
            (encoded, "image/png", target_width, target_height)
        }
        ImageFormat::Gif => {
            let raster = decode_image_with_layout_checked(
                path,
                RasterLayout::Rgba,
                cancel.as_ref(),
                limits,
            )?;
            let (target_width, target_height) =
                thumbnail_dimensions_in_box(raster.width, raster.height, max_width, max_height);
            let resized =
                resize_raster(raster, target_width, target_height, filter, cancel.as_ref())?;
            let encoded = with_cancel(cancel.as_ref(), move || {
                encode_gif(resized, target_width, target_height)
            })?;
            (encoded, "image/gif", target_width, target_height)
        }
        ImageFormat::Bmp => {
            let raster =
                decode_image_with_layout_checked(path, RasterLayout::Rgb, cancel.as_ref(), limits)?;
            let (target_width, target_height) =
                thumbnail_dimensions_in_box(raster.width, raster.height, max_width, max_height);
            let resized =
                resize_raster(raster, target_width, target_height, filter, cancel.as_ref())?;
            let encoded = with_cancel(cancel.as_ref(), || {
                encode_bmp(&resized, target_width, target_height)
            })?;
            (encoded, "image/bmp", target_width, target_height)
        }
        ImageFormat::WebP => {
            let raster = decode_image_with_layout_checked(
                path,
                RasterLayout::Rgba,
                cancel.as_ref(),
                limits,
            )?;
            let (target_width, target_height) =
                thumbnail_dimensions_in_box(raster.width, raster.height, max_width, max_height);
            let resized =
                resize_raster(raster, target_width, target_height, filter, cancel.as_ref())?;
            let encoded = with_cancel(cancel.as_ref(), || {
                encode_webp(&resized, target_width, target_height, 82.0)
            })?;
            (encoded, "image/webp", target_width, target_height)
        }
        other => {
            return Err(ImageError::Unsupported(format!(
                "thumbnail output format {other:?} is not supported"
            )));
        }
    };
    limits.check_output_size(
        encoded.len(),
        limits.max_thumbnail_output_bytes,
        "thumbnail output",
    )?;
    check_cancel(cancel.as_ref())?;
    Ok((encoded, mime, target_width, target_height))
}

/// 生成缩略图（非方形包围盒）。
pub fn thumbnail_with_dimensions_in_box(
    path: &Path,
    max_width: u32,
    max_height: u32,
    quality: u8,
) -> ImageResult<(Vec<u8>, &'static str, u32, u32)> {
    thumbnail_with_dimensions_in_box_cancellable_with_limits(
        path,
        max_width,
        max_height,
        quality,
        None,
        &ImageLimits::DESKTOP,
    )
}

/// 生成缩略图（方形包围盒，可取消）。
pub fn thumbnail_with_dimensions_cancellable(
    path: &Path,
    max_size: u32,
    quality: u8,
    cancel: Option<CancelCallback>,
) -> ImageResult<(Vec<u8>, &'static str, u32, u32)> {
    thumbnail_with_dimensions_in_box_cancellable_with_limits(
        path,
        max_size,
        max_size,
        quality,
        cancel,
        &ImageLimits::DESKTOP,
    )
}

/// 生成缩略图：解码首帧、等比缩小到方形包围盒，并按源格式编码。
///
/// 与既有 Pillow 默认路径对齐：JPEG 用 `quality`（默认 85）并优先 reduced-IDCT 缩放解码，
/// WebP 用质量 82 的有损单帧编码，PNG/GIF 保留 alpha，BMP 输出 RGB；缩放核统一为
/// Catmull-Rom（近似 Pillow 的 BICUBIC 默认重采样）。
pub fn thumbnail_with_dimensions(
    path: &Path,
    max_size: u32,
    quality: u8,
) -> ImageResult<(Vec<u8>, &'static str, u32, u32)> {
    thumbnail_with_dimensions_in_box_cancellable_with_limits(
        path,
        max_size,
        max_size,
        quality,
        None,
        &ImageLimits::DESKTOP,
    )
}

/// 生成缩略图字节（格式见 `thumbnail_with_dimensions`）。
pub fn thumbnail(path: &Path, max_size: u32, quality: u8) -> ImageResult<Vec<u8>> {
    Ok(thumbnail_with_dimensions(path, max_size, quality)?.0)
}

/// 生成 JPEG 缩略图：解码首帧、丢弃 alpha、等比缩小、JPEG 编码。
pub fn thumbnail_jpeg(path: &Path, max_size: u32, quality: u8) -> ImageResult<Vec<u8>> {
    Ok(thumbnail_jpeg_with_dimensions(path, max_size, quality)?.0)
}

/// 与 `thumbnail_jpeg` 相同，同时返回输出图像的宽高。
pub fn thumbnail_jpeg_with_dimensions(
    path: &Path,
    max_size: u32,
    quality: u8,
) -> ImageResult<(Vec<u8>, u32, u32)> {
    if max_size == 0 || max_size > MAX_THUMBNAIL_DIMENSION {
        return Err(ImageError::InvalidArgument(format!(
            "thumbnail max_size {max_size} is outside 1..={MAX_THUMBNAIL_DIMENSION}"
        )));
    }
    if quality == 0 || quality > 100 {
        return Err(ImageError::InvalidArgument(format!(
            "thumbnail quality {quality} is outside 1..=100"
        )));
    }
    let limits = &ImageLimits::DESKTOP;
    crate::limits::check_source_file_bytes(path, limits)?;
    let format = detect_format(path)?;
    let (raster, target_width, target_height) = if format == ImageFormat::Jpeg {
        decode_jpeg_for_thumbnail(path, max_size, max_size, None, limits)?
    } else {
        let raster = decode_image_with_layout_checked(path, RasterLayout::Rgb, None, limits)?;
        let (target_width, target_height) =
            thumbnail_dimensions_in_box(raster.width, raster.height, max_size, max_size);
        (raster, target_width, target_height)
    };
    let resized = resize_raster(
        raster,
        target_width,
        target_height,
        FilterType::CatmullRom,
        None,
    )?;
    let encoded = encode_jpeg(&resized, target_width, target_height, quality)?;
    limits.check_output_size(
        encoded.len(),
        limits.max_thumbnail_output_bytes,
        "thumbnail output",
    )?;
    Ok((encoded, target_width, target_height))
}

#[cfg(test)]
mod encoder_tests {
    use super::*;
    use image::GenericImageView;

    #[test]
    fn jpeg_encoder_uses_420_and_optimized_huffman_tables() {
        let width = 160u32;
        let height = 120u32;
        let mut rgb = Vec::with_capacity(width as usize * height as usize * 3);
        for y in 0..height {
            for x in 0..width {
                rgb.push(((x * 5 + y * 3) % 256) as u8);
                rgb.push(((x * 2 + y * 7) % 256) as u8);
                rgb.push(((x * 11 + y * 13) % 256) as u8);
            }
        }
        let encoded = encode_jpeg(&rgb, width, height, 85).unwrap();
        let mut standard = Vec::new();
        let mut encoder = JpegEncoder::new(&mut standard, 85);
        encoder.set_sampling_factor(SamplingFactor::F_2_2);
        encoder.set_chroma_subsampling_method(ChromaSubsamplingMethod::Average);
        encoder
            .encode(&rgb, width as u16, height as u16, JpegColorType::Rgb)
            .unwrap();
        assert!(
            encoded.len() < standard.len(),
            "optimized Huffman should be smaller than standard tables: {} vs {}",
            encoded.len(),
            standard.len()
        );
        assert!(encoded.windows(2).any(|pair| pair == [0xFF, 0xC0]));
    }

    #[test]
    fn webp_single_frame_rejects_short_buffers_and_encodes_valid_input() {
        assert!(matches!(
            encode_webp(&[0u8; 16], 4, 2, 82.0),
            Err(ImageError::Encode(_))
        ));
        let rgba = vec![120u8; 8 * 8 * 4];
        let encoded = encode_webp(&rgba, 8, 8, 82.0).unwrap();
        assert_eq!(&encoded[..4], b"RIFF");
        assert_eq!(&encoded[8..12], b"WEBP");
        let decoded = image::load_from_memory(&encoded).unwrap();
        assert_eq!(decoded.dimensions(), (8, 8));
    }
}
