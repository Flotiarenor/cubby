//! 解码适配：按需产出紧排 RGB8 或 RGBA8 原始像素，供缩略图、dHash 与其他变换复用。
//!
//! JPEG 缩略图走 `zune-jpeg` 的 reduced-IDCT 缩放解码：按目标尺寸选择最强的缩放比例，
//! 使解码后的宽高仍不小于目标，再交给 `fast_image_resize` 缩到精确尺寸。其余格式用
//! `image` 解码，并在转换时直接产出目标布局（RGB 或 RGBA），避免 RGBA 与 RGB 之间整图往返。

use std::io::Cursor;
use std::path::Path;
use std::sync::Arc;

use image::{DynamicImage, ImageDecoder, ImageReader, RgbaImage};
use zune_jpeg::JpegDecoder;
use zune_jpeg::zune_core::bytestream::{ZByteReaderTrait, ZCursor};
use zune_jpeg::zune_core::colorspace::ColorSpace;
use zune_jpeg::zune_core::options::{DecoderOptions, JpegScale};

use crate::error::{ImageError, ImageResult};
use crate::limits::ImageLimits;

/// 取消检查回调：返回 `true` 表示调用方已请求取消。
pub type CancelCallback = Arc<dyn Fn() -> bool + Send + Sync>;

/// 阶段边界取消检查：回调为 `None` 或返回 `false` 时继续。
pub(crate) fn check_cancel(cancel: Option<&CancelCallback>) -> ImageResult<()> {
    if let Some(cancel) = cancel {
        if cancel() {
            return Err(ImageError::Cancelled);
        }
    }
    Ok(())
}

/// 解码后的像素布局。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RasterLayout {
    Rgb,
    Rgba,
}

impl RasterLayout {
    /// 每个像素的字节数。
    pub fn channels(self) -> usize {
        match self {
            Self::Rgb => 3,
            Self::Rgba => 4,
        }
    }
}

#[derive(Debug, Clone)]
enum RasterPixels {
    Rgb(Vec<u8>),
    Rgba(Vec<u8>),
}

impl RasterPixels {
    fn layout(&self) -> RasterLayout {
        match self {
            Self::Rgb(_) => RasterLayout::Rgb,
            Self::Rgba(_) => RasterLayout::Rgba,
        }
    }

    fn as_slice(&self) -> &[u8] {
        match self {
            Self::Rgb(bytes) | Self::Rgba(bytes) => bytes,
        }
    }

    fn into_vec(self) -> Vec<u8> {
        match self {
            Self::Rgb(bytes) | Self::Rgba(bytes) => bytes,
        }
    }
}

/// 解码后的原始像素（行优先、交错紧排 RGB8 或 RGBA8、无行填充）。
#[derive(Debug, Clone)]
pub struct RasterImage {
    pub width: u32,
    pub height: u32,
    pixels: RasterPixels,
}

impl RasterImage {
    fn from_pixels(
        width: u32,
        height: u32,
        pixels: RasterPixels,
        limits: &ImageLimits,
    ) -> ImageResult<Self> {
        limits.check_dimensions(width, height)?;
        let layout = pixels.layout();
        let channels = layout.channels();
        let expected = (width as usize)
            .checked_mul(height as usize)
            .and_then(|count| count.checked_mul(channels))
            .ok_or_else(|| ImageError::TooLarge(format!("image {width}x{height} overflows")))?;
        let actual = pixels.as_slice().len();
        if actual != expected {
            let name = match layout {
                RasterLayout::Rgb => "RGB",
                RasterLayout::Rgba => "RGBA",
            };
            return Err(ImageError::Decode(format!(
                "{name} buffer is {actual} bytes, expected {expected}"
            )));
        }
        Ok(Self {
            width,
            height,
            pixels,
        })
    }

    /// 由 RGBA8 像素缓冲区构造并校验尺寸与长度。
    pub fn new(width: u32, height: u32, rgba: Vec<u8>) -> ImageResult<Self> {
        Self::from_pixels(
            width,
            height,
            RasterPixels::Rgba(rgba),
            &ImageLimits::DESKTOP,
        )
    }

    /// 由 RGB8 像素缓冲区构造并校验尺寸与长度。
    pub fn new_rgb(width: u32, height: u32, rgb: Vec<u8>) -> ImageResult<Self> {
        Self::from_pixels(width, height, RasterPixels::Rgb(rgb), &ImageLimits::DESKTOP)
    }

    /// 由 RGBA8 像素缓冲区构造并校验尺寸与长度。
    pub fn new_rgba(width: u32, height: u32, rgba: Vec<u8>) -> ImageResult<Self> {
        Self::from_pixels(
            width,
            height,
            RasterPixels::Rgba(rgba),
            &ImageLimits::DESKTOP,
        )
    }

    pub(crate) fn new_rgb_with_limits(
        width: u32,
        height: u32,
        rgb: Vec<u8>,
        limits: &ImageLimits,
    ) -> ImageResult<Self> {
        Self::from_pixels(width, height, RasterPixels::Rgb(rgb), limits)
    }

    pub(crate) fn new_rgba_with_limits(
        width: u32,
        height: u32,
        rgba: Vec<u8>,
        limits: &ImageLimits,
    ) -> ImageResult<Self> {
        Self::from_pixels(width, height, RasterPixels::Rgba(rgba), limits)
    }

    /// 当前像素布局。
    pub fn layout(&self) -> RasterLayout {
        self.pixels.layout()
    }

    /// 紧排像素字节（长度 = 宽 × 高 × 通道数）。
    pub fn pixels(&self) -> &[u8] {
        self.pixels.as_slice()
    }

    /// 取出底层像素缓冲区。
    pub fn into_pixels(self) -> Vec<u8> {
        self.pixels.into_vec()
    }

    /// 转成 `image` 的 RGBA 缓冲。
    pub fn to_rgba_image(&self) -> ImageResult<RgbaImage> {
        let rgba = match &self.pixels {
            RasterPixels::Rgba(bytes) => bytes.clone(),
            RasterPixels::Rgb(bytes) => rgb_to_rgba(bytes),
        };
        RgbaImage::from_raw(self.width, self.height, rgba)
            .ok_or_else(|| ImageError::Decode("failed to build RGBA image buffer".to_string()))
    }

    /// 丢弃 alpha 通道（不混合），得到紧排 RGB8；已经是 RGB 时返回副本。
    pub fn to_rgb(&self) -> Vec<u8> {
        match &self.pixels {
            RasterPixels::Rgb(bytes) => bytes.clone(),
            RasterPixels::Rgba(bytes) => rgba_to_rgb(bytes),
        }
    }

    /// 消费自身得到紧排 RGB8；已经是 RGB 时零拷贝返回。
    pub fn into_rgb(self) -> Vec<u8> {
        match self.pixels {
            RasterPixels::Rgb(bytes) => bytes,
            RasterPixels::Rgba(bytes) => rgba_to_rgb(&bytes),
        }
    }

    /// 消费自身得到紧排 RGBA8；已经是 RGBA 时零拷贝返回。
    pub fn into_rgba(self) -> Vec<u8> {
        match self.pixels {
            RasterPixels::Rgba(bytes) => bytes,
            RasterPixels::Rgb(bytes) => rgb_to_rgba(&bytes),
        }
    }
}

fn rgba_to_rgb(rgba: &[u8]) -> Vec<u8> {
    let mut rgb = Vec::with_capacity(rgba.len() / 4 * 3);
    for pixel in rgba.chunks_exact(4) {
        rgb.extend_from_slice(&pixel[..3]);
    }
    rgb
}

fn rgb_to_rgba(rgb: &[u8]) -> Vec<u8> {
    let mut rgba = Vec::with_capacity(rgb.len() / 3 * 4);
    for pixel in rgb.chunks_exact(3) {
        rgba.extend_from_slice(pixel);
        rgba.push(255);
    }
    rgba
}

fn dynamic_to_raster(
    image: DynamicImage,
    layout: RasterLayout,
    limits: &ImageLimits,
) -> ImageResult<RasterImage> {
    let (width, height) = (image.width(), image.height());
    match layout {
        RasterLayout::Rgb => {
            let rgb = image.into_rgb8();
            RasterImage::new_rgb_with_limits(width, height, rgb.into_raw(), limits)
        }
        RasterLayout::Rgba => {
            let rgba = image.into_rgba8();
            RasterImage::new_rgba_with_limits(width, height, rgba.into_raw(), limits)
        }
    }
}

fn decode_dynamic_image(path: &Path, limits: &ImageLimits) -> ImageResult<DynamicImage> {
    let reader = ImageReader::open(path)?.with_guessed_format()?;
    let decoder = reader.into_decoder()?;
    let (width, height) = decoder.dimensions();
    limits.check_dimensions(width, height)?;
    Ok(DynamicImage::from_decoder(decoder)?)
}

fn decode_dynamic_from_memory(
    data: &[u8],
    limits: &ImageLimits,
    cancel: Option<&CancelCallback>,
) -> ImageResult<DynamicImage> {
    check_cancel(cancel)?;
    let reader = ImageReader::new(Cursor::new(data)).with_guessed_format()?;
    let decoder = reader.into_decoder()?;
    let (width, height) = decoder.dimensions();
    limits.check_dimensions(width, height)?;
    let image = DynamicImage::from_decoder(decoder)?;
    check_cancel(cancel)?;
    Ok(image)
}

/// 从文件解码第一帧（动画格式取首帧），按指定布局产出 RGB8 或 RGBA8。
pub fn decode_image_with_layout(path: &Path, layout: RasterLayout) -> ImageResult<RasterImage> {
    decode_image_with_layout_checked(path, layout, None, &ImageLimits::DESKTOP)
}

pub(crate) fn decode_image_with_layout_checked(
    path: &Path,
    layout: RasterLayout,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<RasterImage> {
    check_cancel(cancel)?;
    let image = decode_dynamic_image(path, limits)?;
    check_cancel(cancel)?;
    let raster = dynamic_to_raster(image, layout, limits)?;
    check_cancel(cancel)?;
    Ok(raster)
}

/// 从文件解码第一帧：有 alpha 通道且存在非不透明像素时产出 RGBA8，否则产出 RGB8。
///
/// 与缩略图的 PNG 语义对齐：全不透明的 RGBA PNG 输出 RGB PNG，带透明度的 PNG 保留 alpha。
pub fn decode_image_with_detected_alpha(path: &Path) -> ImageResult<RasterImage> {
    decode_image_with_detected_alpha_checked(path, None, &ImageLimits::DESKTOP)
}

pub(crate) fn decode_image_with_detected_alpha_checked(
    path: &Path,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<RasterImage> {
    check_cancel(cancel)?;
    let image = decode_dynamic_image(path, limits)?;
    check_cancel(cancel)?;
    let (width, height) = (image.width(), image.height());
    if !image.color().has_alpha() {
        let rgb = image.into_rgb8();
        let raster = RasterImage::new_rgb_with_limits(width, height, rgb.into_raw(), limits)?;
        check_cancel(cancel)?;
        return Ok(raster);
    }
    let rgba = match image {
        DynamicImage::ImageRgba8(buffer) => buffer,
        other => other.to_rgba8(),
    };
    let non_opaque = rgba.as_raw().chunks_exact(4).any(|pixel| pixel[3] != 255);
    let raster = if non_opaque {
        RasterImage::new_rgba_with_limits(width, height, rgba.into_raw(), limits)
    } else {
        let raw = rgba.into_raw();
        let rgb = rgba_to_rgb(&raw);
        RasterImage::new_rgb_with_limits(width, height, rgb, limits)
    }?;
    check_cancel(cancel)?;
    Ok(raster)
}

/// 从文件解码第一帧（动画格式取首帧），按文件头尺寸先做资源上限校验，产出 RGBA8。
pub fn decode_image(path: &Path) -> ImageResult<RasterImage> {
    decode_image_with_limits(path, &ImageLimits::DESKTOP)
}

/// 带资源上限与取消回调地从文件解码第一帧，产出 RGBA8。
pub fn decode_image_with_limits(path: &Path, limits: &ImageLimits) -> ImageResult<RasterImage> {
    decode_image_with_layout_checked(path, RasterLayout::Rgba, None, limits)
}

/// 从内存中的图像字节解码第一帧，产出 RGBA8。
pub fn decode_from_memory(data: &[u8]) -> ImageResult<RasterImage> {
    decode_from_memory_with_limits(data, &ImageLimits::DESKTOP)
}

/// 带资源上限地从内存图像字节解码第一帧，产出 RGBA8。
pub fn decode_from_memory_with_limits(
    data: &[u8],
    limits: &ImageLimits,
) -> ImageResult<RasterImage> {
    let image = decode_dynamic_from_memory(data, limits, None)?;
    dynamic_to_raster(image, RasterLayout::Rgba, limits)
}

/// 从内存压缩图像字节解码首帧为紧排 RGB8（丢弃 alpha，不做合成），返回 `(rgb, width, height)`。
/// 文件头尺寸先按 `limits` 校验再解码；取消在解码前后检查。
pub(crate) fn decode_rgb8_from_memory_checked(
    data: &[u8],
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<(Vec<u8>, u32, u32)> {
    let image = decode_dynamic_from_memory(data, limits, cancel)?;
    let (width, height) = (image.width(), image.height());
    let rgb = image.into_rgb8();
    check_cancel(cancel)?;
    Ok((rgb.into_raw(), width, height))
}

/// 从内存压缩图像字节解码首帧为不透明 RGBA8（丢弃 alpha 像素值并写回 255，与 Pillow
/// `convert("RGB")` 的 RGB 值一致），返回 `(rgba, width, height)`。
pub(crate) fn decode_opaque_rgba_from_memory_checked(
    data: &[u8],
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<(Vec<u8>, u32, u32)> {
    let image = decode_dynamic_from_memory(data, limits, cancel)?;
    let (width, height) = (image.width(), image.height());
    let mut rgba = image.into_rgba8();
    for pixel in rgba.as_mut().chunks_exact_mut(4) {
        pixel[3] = 255;
    }
    check_cancel(cancel)?;
    Ok((rgba.into_raw(), width, height))
}

/// reduced-IDCT 缩放档位：只保留 2 的幂（1/8、1/4、1/2），按缩小由强到弱排列。
/// 分数档位（3/8、5/8、3/4、7/8）速度收益有限但会柔化画面，不再使用。
/// 输出宽高为编码尺寸乘以比例后向上取整。
const JPEG_REDUCED_SCALES: [JpegScale; 3] =
    [JpegScale::Eighth, JpegScale::Quarter, JpegScale::Half];

/// 选择 JPEG reduced-IDCT 比例。
///
/// 只在 1/8、1/4、1/2 三个 2 的幂档位中取缩小最强、且缩放后宽高仍都不小于目标的档位；
/// 这样缩放解码没有把画面缩到目标以下，后续只需一次轻度缩小而不会放大发糊，也不使用
/// 质量损失不划算的分数档位。目标不小于原图，或连 1/2 都覆盖不了目标时返回 `None`
/// （全尺寸解码）。
pub(crate) fn select_jpeg_scale(
    width: u32,
    height: u32,
    target_width: u32,
    target_height: u32,
) -> Option<JpegScale> {
    if width <= target_width && height <= target_height {
        return None;
    }
    for scale in JPEG_REDUCED_SCALES {
        let numerator = scale.numerator() as u64;
        let denominator = scale.denominator() as u64;
        let scaled_width = (u64::from(width) * numerator).div_ceil(denominator);
        let scaled_height = (u64::from(height) * numerator).div_ceil(denominator);
        if scaled_width >= u64::from(target_width) && scaled_height >= u64::from(target_height) {
            return Some(scale);
        }
    }
    None
}

fn jpeg_error(error: zune_jpeg::errors::DecodeErrors) -> ImageError {
    if matches!(error, zune_jpeg::errors::DecodeErrors::Cancelled) {
        ImageError::Cancelled
    } else {
        ImageError::Decode(format!("jpeg decode failed: {error}"))
    }
}

fn decode_jpeg_pixels<T: ZByteReaderTrait>(
    decoder: &mut JpegDecoder<T>,
    scale: Option<JpegScale>,
    width: u32,
    height: u32,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<RasterImage> {
    check_cancel(cancel)?;
    let buffer_size = match scale {
        Some(scale) => decoder.scaled_output_buffer_size(scale),
        None => decoder.output_buffer_size(),
    }
    .ok_or_else(|| ImageError::Decode("jpeg output buffer size is unavailable".to_string()))?;
    let mut pixels = vec![0u8; buffer_size];
    match scale {
        Some(scale) => decoder.decode_scaled_into(scale, &mut pixels),
        None => decoder.decode_into(&mut pixels),
    }
    .map_err(jpeg_error)?;
    check_cancel(cancel)?;
    RasterImage::new_rgb_with_limits(width, height, pixels, limits)
}

/// 解码 JPEG 缩略图源图：输出恒为 RGB8，同时返回按包围盒计算的目标尺寸。
///
/// 缩放档位由 [`select_jpeg_scale`] 选出后走 `JpegDecoder::decode_scaled_into`；需要全尺寸
/// 时走 `decode_into`。reduced-IDCT 组合不受支持或解码失败时回退到通用全尺寸解码，保持
/// 与既有 `image` 路径一致的兼容范围。`cancel` 会交给 `zune-jpeg` 的协作取消检查，
/// 在头部解析与 MCU 轮询点响应取消。
pub(crate) fn decode_jpeg_for_thumbnail(
    path: &Path,
    max_width: u32,
    max_height: u32,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<(RasterImage, u32, u32)> {
    check_cancel(cancel)?;
    let data = std::fs::read(path)?;
    check_cancel(cancel)?;
    let options = DecoderOptions::default()
        .set_strict_mode(false)
        .set_max_width(usize::MAX)
        .set_max_height(usize::MAX)
        .jpeg_set_out_colorspace(ColorSpace::RGB);
    let mut decoder = JpegDecoder::new_with_options(ZCursor::new(data.as_slice()), options);
    if let Some(cancel) = cancel {
        let cancel = Arc::clone(cancel);
        decoder.set_cancel(move || cancel());
    }
    decoder.decode_headers().map_err(jpeg_error)?;
    check_cancel(cancel)?;
    let (width, height) = decoder
        .dimensions()
        .ok_or_else(|| ImageError::Decode("jpeg header has no dimensions".to_string()))?;
    let width = u32::try_from(width)
        .map_err(|_| ImageError::TooLarge(format!("image width {width} overflows")))?;
    let height = u32::try_from(height)
        .map_err(|_| ImageError::TooLarge(format!("image height {height} overflows")))?;
    limits.check_dimensions(width, height)?;
    let (target_width, target_height) =
        crate::thumb::thumbnail_dimensions_in_box(width, height, max_width, max_height);
    let chosen = select_jpeg_scale(width, height, target_width, target_height)
        .and_then(|scale| decoder.scaled_dimensions(scale).map(|(w, h)| (scale, w, h)));
    let (scale, decoded_width, decoded_height) = match chosen {
        Some((scale, scaled_width, scaled_height)) => {
            let scaled_width = u32::try_from(scaled_width).map_err(|_| {
                ImageError::TooLarge(format!("scaled image width {scaled_width} overflows"))
            })?;
            let scaled_height = u32::try_from(scaled_height).map_err(|_| {
                ImageError::TooLarge(format!("scaled image height {scaled_height} overflows"))
            })?;
            (Some(scale), scaled_width, scaled_height)
        }
        None => (None, width, height),
    };
    match decode_jpeg_pixels(
        &mut decoder,
        scale,
        decoded_width,
        decoded_height,
        cancel,
        limits,
    ) {
        Ok(raster) => {
            check_cancel(cancel)?;
            Ok((raster, target_width, target_height))
        }
        Err(ImageError::Cancelled) => Err(ImageError::Cancelled),
        Err(_) => {
            let raster = decode_image_with_layout_checked(path, RasterLayout::Rgb, cancel, limits)?;
            check_cancel(cancel)?;
            Ok((raster, target_width, target_height))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn jpeg_scale_tracks_target_without_shrinking_below_it() {
        // 4000x3000 → 300x225：1/8 为 500x375（仍 ≥ 目标），更强的缩小不存在，选 1/8。
        assert_eq!(
            select_jpeg_scale(4000, 3000, 300, 225),
            Some(JpegScale::Eighth)
        );
        // 4000x3000 → 600x450：1/8 为 500x375（高度不足），1/4 为 1000x750，选 1/4。
        assert_eq!(
            select_jpeg_scale(4000, 3000, 600, 450),
            Some(JpegScale::Quarter)
        );
        // 4000x3000 → 1200x900：1/4 高度 750 不足，1/2 为 2000x1500，选 1/2。
        assert_eq!(
            select_jpeg_scale(4000, 3000, 1200, 900),
            Some(JpegScale::Half)
        );
        // 4000x3000 → 3000x2250：连 1/2 都低于目标，回退全尺寸解码。
        assert_eq!(select_jpeg_scale(4000, 3000, 3000, 2250), None);
        // 目标大于或等于原图，或 1/2 仍低于目标：全尺寸解码。
        assert_eq!(select_jpeg_scale(300, 200, 300, 200), None);
        assert_eq!(select_jpeg_scale(400, 300, 390, 293), None);
        // 只允许 2 的幂档位。
        assert_eq!(
            JPEG_REDUCED_SCALES,
            [JpegScale::Eighth, JpegScale::Quarter, JpegScale::Half]
        );
    }

    #[test]
    fn raster_image_keeps_layout_and_converts_on_demand() {
        let rgb = RasterImage::new_rgb(1, 1, vec![10, 20, 30]).unwrap();
        assert_eq!(rgb.layout(), RasterLayout::Rgb);
        assert_eq!(rgb.pixels(), &[10, 20, 30]);
        assert_eq!(rgb.to_rgb(), vec![10, 20, 30]);
        let rgba = rgb.into_rgba();
        assert_eq!(rgba, vec![10, 20, 30, 255]);

        let image = RasterImage::new_rgba(1, 1, vec![10, 20, 30, 128]).unwrap();
        assert_eq!(image.layout(), RasterLayout::Rgba);
        assert_eq!(image.to_rgb(), vec![10, 20, 30]);
        assert_eq!(image.into_rgb(), vec![10, 20, 30]);
        assert!(RasterImage::new_rgb(1, 1, vec![1, 2]).is_err());
        assert!(RasterImage::new_rgba(1, 1, vec![1, 2, 3, 4, 5]).is_err());
    }
}
