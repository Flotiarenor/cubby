//! 图像侧的集中资源上限：解码前按文件头尺寸拦截，避免解压炸弹占满内存。
//!
//! 默认值分两档：
//!
//! - [`ImageLimits::DESKTOP`]：桌面 sidecar 默认预算。单边 32768、解码 1 亿像素、缩略图与
//!   条带输出各 8 MiB、源文件 512 MiB、动画 2000 帧 / 4 亿累计像素与旧行为一致；动画输出
//!   上限从旧实现复用缩略图 8 MiB **有意改为独立 64 MiB**，覆盖旧 Pillow 桌面路径可转换的
//!   大型 GIF/ugoira（例如 4400×4000 随机调色板 GIF 无损输出约 17.6 MB），同时仍为输出体积
//!   上限而非峰值内存上限（桌面 JSON 协议只暴露 `image_thumbnail`，不暴露动画路径，协议行为不变）。
//! - [`ImageLimits::MOBILE`]：Android/移动端建议预算（缩略图 4 MiB、条带 6 MiB、动画输出
//!   8 MiB、单边 16384、解码 4000 万像素、动画 1000 帧 / 1.2 亿累计像素、源文件与单帧各
//!   256 MiB / 32 MiB），用于内存更紧的进程内调用。
//!
//! 所有上限通过 [`ImageLimits`] 显式传入，不使用全局可变状态；旧的无 limits 参数函数
//! 继续等价于桌面默认值。

use crate::error::{ImageError, ImageResult};

/// 桌面默认单边像素上限（漫画长条图常超过 8192 高，因此不沿用抽帧的单边 8192）。
pub const MAX_IMAGE_SIDE: u32 = 32_768;

/// 桌面默认解码像素总数上限（RGBA 约 400 MiB）。
pub const MAX_DECODE_PIXELS: u64 = 100_000_000;

/// 桌面默认单张缩略图输出字节上限。
pub const MAX_THUMBNAIL_BYTES: usize = 8 * 1024 * 1024;

/// 桌面默认单张漫画条带重排输出字节上限（与缩略图同值，但语义独立）。
pub const MAX_STRIP_OUTPUT_BYTES: usize = 8 * 1024 * 1024;

/// 桌面默认动画帧数上限。
pub const MAX_ANIMATION_FRAMES: usize = 2000;

/// 桌面默认动画累计像素上限（逐帧解码后累加）。
pub const MAX_ANIMATION_TOTAL_PIXELS: u64 = 400_000_000;

/// 桌面默认动画 WebP 输出字节上限（独立预算，不复用缩略图 8 MiB；覆盖旧 Pillow 可转换的
/// 大型 GIF/ugoira，同时仍是编码后检查而非峰值内存上限）。
pub const MAX_ANIMATION_OUTPUT_BYTES: usize = 64 * 1024 * 1024;

/// 单个动画帧压缩文件的大小上限（ugoira 路径输入每帧预检）。
pub const MAX_ANIMATION_FRAME_BYTES: u64 = 64 * 1024 * 1024;

/// 单个图像源文件大小上限（路径输入预检）。
pub const MAX_SOURCE_FILE_BYTES: u64 = 512 * 1024 * 1024;

/// 缩略图包围盒单边允许的最大值（与桌面协议 1–4096 对齐）。
pub const MAX_THUMBNAIL_DIMENSION: u32 = 4096;

/// `ImageLimits::validate` 允许的单边像素绝对上限，防止极端值在下游尺寸计算中溢出。
pub const MAX_VALID_IMAGE_SIDE: u32 = 131_072;

/// 条带重排允许的最大分割数（漫画站点实际最多 20，留出余量）。
pub const MAX_REORDER_SEGMENTS: u32 = 256;

/// 一次图像操作使用的全部资源上限；纯值类型、可跨线程复制，无全局状态。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ImageLimits {
    /// 单边像素上限。
    pub max_side: u32,
    /// 解码像素总数上限。
    pub max_decode_pixels: u64,
    /// 单个输入文件/字节缓冲的最大字节数。
    /// 适用于缩略图/dHash/文件头尺寸/条带字节输入与 GIF 文件；ugoira 帧路径是例外，只用
    /// `max_animation_frame_bytes` 逐帧约束，不看此字段。
    pub max_file_bytes: u64,
    /// 单张缩略图编码输出上限。
    pub max_thumbnail_output_bytes: usize,
    /// 单张条带重排 JPEG 输出上限。
    pub max_strip_output_bytes: usize,
    /// 动画帧数上限。
    pub max_animation_frames: usize,
    /// 动画累计解码像素上限。
    pub max_animation_total_pixels: u64,
    /// 动画 WebP 编码输出上限（独立于缩略图）。这是 `Encoder::finalize` 之后的编码后检查，
    /// 不是峰值内存上限：编码器内部会累计已编码帧数据，随后还会 `to_vec()` 再复制一次。
    pub max_animation_output_bytes: usize,
    /// 动画单帧压缩输入字节上限。
    pub max_animation_frame_bytes: u64,
}

impl ImageLimits {
    /// 桌面 sidecar 默认值：缩略图协议行为与既有阈值不变；动画输出上限有意设为独立
    /// 64 MiB（旧实现复用缩略图的 8 MiB，16 MiB 曾导致旧 Pillow 可转换的大型 GIF 失败）。
    pub const DESKTOP: Self = Self {
        max_side: MAX_IMAGE_SIDE,
        max_decode_pixels: MAX_DECODE_PIXELS,
        max_file_bytes: MAX_SOURCE_FILE_BYTES,
        max_thumbnail_output_bytes: MAX_THUMBNAIL_BYTES,
        max_strip_output_bytes: MAX_STRIP_OUTPUT_BYTES,
        max_animation_frames: MAX_ANIMATION_FRAMES,
        max_animation_total_pixels: MAX_ANIMATION_TOTAL_PIXELS,
        max_animation_output_bytes: MAX_ANIMATION_OUTPUT_BYTES,
        max_animation_frame_bytes: MAX_ANIMATION_FRAME_BYTES,
    };

    /// Android/移动端建议的保守预算；调用方也可按设备内存自行传入更小值。
    pub const MOBILE: Self = Self {
        max_side: 16_384,
        max_decode_pixels: 40_000_000,
        max_file_bytes: 256 * 1024 * 1024,
        max_thumbnail_output_bytes: 4 * 1024 * 1024,
        max_strip_output_bytes: 6 * 1024 * 1024,
        max_animation_frames: 1000,
        max_animation_total_pixels: 120_000_000,
        max_animation_output_bytes: 8 * 1024 * 1024,
        max_animation_frame_bytes: 32 * 1024 * 1024,
    };

    /// 当前目标的默认预算：`target_os = "android"` 用 [`Self::MOBILE`]，其余用 [`Self::DESKTOP`]。
    pub const fn platform_default() -> Self {
        if cfg!(target_os = "android") {
            Self::MOBILE
        } else {
            Self::DESKTOP
        }
    }

    /// 校验上限本身是否有效（全部字段必须非零且单边不超过绝对上限）。
    pub fn validate(&self) -> ImageResult<()> {
        if self.max_side == 0
            || self.max_decode_pixels == 0
            || self.max_file_bytes == 0
            || self.max_thumbnail_output_bytes == 0
            || self.max_strip_output_bytes == 0
            || self.max_animation_frames == 0
            || self.max_animation_total_pixels == 0
            || self.max_animation_output_bytes == 0
            || self.max_animation_frame_bytes == 0
        {
            return Err(ImageError::InvalidArgument(
                "limits fields must all be greater than zero".to_string(),
            ));
        }
        if self.max_side > MAX_VALID_IMAGE_SIDE {
            return Err(ImageError::InvalidArgument(format!(
                "limits max_side {} exceeds maximum {}",
                self.max_side, MAX_VALID_IMAGE_SIDE
            )));
        }
        Ok(())
    }

    /// 校验尺寸：非零、单边与总像素都在上限内。
    pub fn check_dimensions(&self, width: u32, height: u32) -> ImageResult<()> {
        if width == 0 || height == 0 {
            return Err(ImageError::Decode(format!(
                "invalid image dimensions {width}x{height}"
            )));
        }
        if width > self.max_side || height > self.max_side {
            return Err(ImageError::TooLarge(format!(
                "image side {width}x{height} exceeds {}",
                self.max_side
            )));
        }
        let pixels = u64::from(width).saturating_mul(u64::from(height));
        if pixels > self.max_decode_pixels {
            return Err(ImageError::TooLarge(format!(
                "image pixels {width}x{height} exceeds {}",
                self.max_decode_pixels
            )));
        }
        Ok(())
    }

    /// 校验某个输出字节数是否不超过指定上限。
    pub fn check_output_size(&self, len: usize, limit: usize, what: &str) -> ImageResult<()> {
        if len > limit {
            return Err(ImageError::TooLarge(format!(
                "{what} is {len} bytes, exceeds the {limit}-byte limit"
            )));
        }
        Ok(())
    }
}

impl Default for ImageLimits {
    fn default() -> Self {
        Self::DESKTOP
    }
}

/// 路径型源文件的公共预检：必须是普通文件且字节数不超过 `limits.max_file_bytes`。
///
/// 缩略图、dHash、文件头尺寸与 GIF 路径入口共用；ugoira 帧序列使用
/// `max_animation_frame_bytes`，不调用本函数。
pub(crate) fn check_source_file_bytes(
    path: &std::path::Path,
    limits: &ImageLimits,
) -> ImageResult<()> {
    let metadata = std::fs::metadata(path)?;
    if !metadata.is_file() {
        return Err(ImageError::Io(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "path is not a regular file",
        )));
    }
    if metadata.len() > limits.max_file_bytes {
        return Err(ImageError::TooLarge(format!(
            "source file is {} bytes, exceeds the {}-byte limit",
            metadata.len(),
            limits.max_file_bytes
        )));
    }
    Ok(())
}

/// 用桌面默认预算校验尺寸（兼容旧调用点）。
pub fn check_dimensions(width: u32, height: u32) -> ImageResult<()> {
    ImageLimits::DESKTOP.check_dimensions(width, height)
}

/// 用桌面默认缩略图上限校验输出字节数（兼容旧调用点）。
pub fn check_output_size(len: usize) -> ImageResult<()> {
    ImageLimits::DESKTOP.check_output_size(
        len,
        ImageLimits::DESKTOP.max_thumbnail_output_bytes,
        "encoded image",
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_match_the_documented_budgets() {
        assert_eq!(ImageLimits::DESKTOP.max_side, 32_768);
        assert_eq!(ImageLimits::DESKTOP.max_decode_pixels, 100_000_000);
        assert_eq!(
            ImageLimits::DESKTOP.max_thumbnail_output_bytes,
            8 * 1024 * 1024
        );
        assert_eq!(ImageLimits::DESKTOP.max_strip_output_bytes, 8 * 1024 * 1024);
        assert_eq!(ImageLimits::DESKTOP.max_animation_frames, 2000);
        assert_eq!(ImageLimits::DESKTOP.max_animation_total_pixels, 400_000_000);
        assert_eq!(
            ImageLimits::DESKTOP.max_animation_output_bytes,
            64 * 1024 * 1024
        );
        assert_eq!(
            ImageLimits::MOBILE.max_animation_output_bytes,
            8 * 1024 * 1024
        );
        assert_eq!(ImageLimits::MOBILE.max_decode_pixels, 40_000_000);
        assert_eq!(ImageLimits::DESKTOP.max_decode_pixels, 100_000_000);
        assert!(ImageLimits::MOBILE.validate().is_ok());
        assert!(ImageLimits::DESKTOP.validate().is_ok());
    }

    #[test]
    fn dimensions_and_output_limits_are_enforced_per_value() {
        let tight = ImageLimits {
            max_side: 10,
            max_decode_pixels: 50,
            ..ImageLimits::DESKTOP
        };
        assert!(matches!(
            tight.check_dimensions(11, 1),
            Err(ImageError::TooLarge(_))
        ));
        assert!(matches!(
            tight.check_dimensions(8, 7),
            Err(ImageError::TooLarge(_))
        ));
        assert!(tight.check_dimensions(5, 5).is_ok());
        assert!(matches!(
            tight.check_dimensions(0, 5),
            Err(ImageError::Decode(_))
        ));
        assert!(
            ImageLimits::DESKTOP
                .check_output_size(17, 16, "animation")
                .is_err()
        );
        assert!(
            ImageLimits::DESKTOP
                .check_output_size(16, 16, "animation")
                .is_ok()
        );
        assert!(ImageLimits::DESKTOP.validate().is_ok());
        assert!(
            ImageLimits {
                max_file_bytes: 0,
                ..ImageLimits::DESKTOP
            }
            .validate()
            .is_err()
        );
        assert!(
            ImageLimits {
                max_side: MAX_VALID_IMAGE_SIDE,
                ..ImageLimits::DESKTOP
            }
            .validate()
            .is_ok()
        );
        assert!(matches!(
            ImageLimits {
                max_side: MAX_VALID_IMAGE_SIDE + 1,
                ..ImageLimits::DESKTOP
            }
            .validate(),
            Err(ImageError::InvalidArgument(_))
        ));
    }
}
