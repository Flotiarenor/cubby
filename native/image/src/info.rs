//! 只读文件头的尺寸探测，不解码整图（对应图片相册的尺寸填充）。

use std::path::Path;

use crate::error::{ImageError, ImageResult};

/// 读取图像宽高，只解析文件头。
pub fn image_dimensions(path: &Path) -> ImageResult<(u32, u32)> {
    let size = imagesize::size(path)
        .map_err(|error| ImageError::Decode(format!("cannot probe image dimensions: {error}")))?;
    let width = u32::try_from(size.width)
        .map_err(|_| ImageError::TooLarge(format!("image width {} overflows", size.width)))?;
    let height = u32::try_from(size.height)
        .map_err(|_| ImageError::TooLarge(format!("image height {} overflows", size.height)))?;
    crate::limits::check_dimensions(width, height)?;
    Ok((width, height))
}
