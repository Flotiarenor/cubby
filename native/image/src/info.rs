//! 只读文件头的尺寸探测，不解码整图（对应图片相册的尺寸填充）。

use std::path::Path;

use image::ImageFormat;

use crate::error::{ImageError, ImageResult};
use crate::limits::ImageLimits;

/// 受支持的静态图像格式（与桌面相册/缩略图格式一致）。
pub fn is_supported_format(format: ImageFormat) -> bool {
    matches!(
        format,
        ImageFormat::Jpeg
            | ImageFormat::Png
            | ImageFormat::Gif
            | ImageFormat::Bmp
            | ImageFormat::WebP
    )
}

/// 探测并校验受支持格式：`ImageReader::open` 以扩展名作提示，`with_guessed_format`
/// 在内容魔数可识别时优先采用内容格式；内容无法识别时沿用扩展名提示。两者都无可用
/// 解码器时返回 `Unsupported`。随后只构造解码器读取头部（不完整解码），受支持扩展名但
/// 内容为垃圾/截断时由解码器返回 `Decode`（FFI `invalid_image`）。
pub fn detect_supported_format(path: &Path) -> ImageResult<ImageFormat> {
    let reader = image::ImageReader::open(path)?.with_guessed_format()?;
    let format = match reader.format() {
        Some(format) if is_supported_format(format) => format,
        Some(other) => Err(ImageError::Unsupported(format!(
            "image format {other:?} is not supported"
        )))?,
        None => {
            return Err(ImageError::Unsupported(
                "unrecognized image format".to_string(),
            ));
        }
    };
    // 真正构造解码器（只读文件头，不解码像素）以拒绝截断/损坏的头部，把“损坏的图像”
    // 归到 invalid_image，而不是让文件头探测把垃圾字节当成巨大尺寸报 too_large。
    let _decoder = reader.into_decoder()?;
    Ok(format)
}

/// 读取图像宽高，只解析文件头（桌面默认上限）。
pub fn image_dimensions(path: &Path) -> ImageResult<(u32, u32)> {
    image_dimensions_with_limits(path, &ImageLimits::DESKTOP)
}

/// 读取图像宽高：先校验受支持格式，再只解析文件头并应用资源上限。
pub fn image_dimensions_with_limits(path: &Path, limits: &ImageLimits) -> ImageResult<(u32, u32)> {
    limits.validate()?;
    crate::limits::check_source_file_bytes(path, limits)?;
    let _format = detect_supported_format(path)?;
    let size = imagesize::size(path)
        .map_err(|error| ImageError::Decode(format!("cannot probe image dimensions: {error}")))?;
    let width = u32::try_from(size.width)
        .map_err(|_| ImageError::TooLarge(format!("image width {} overflows", size.width)))?;
    let height = u32::try_from(size.height)
        .map_err(|_| ImageError::TooLarge(format!("image height {} overflows", size.height)))?;
    limits.check_dimensions(width, height)?;
    Ok((width, height))
}
