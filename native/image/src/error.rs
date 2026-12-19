//! 图像能力的错误类型：调用方按类别决定是跳过、记录诊断还是返回失败。

use std::fmt;

/// 图像库的错误。不向调用方抛 panic；底层库错误统一转成可读文本。
#[derive(Debug)]
pub enum ImageError {
    /// 读文件失败（不存在、权限、I/O）。
    Io(std::io::Error),
    /// 格式不受支持或内容无法解码。
    Decode(String),
    /// 尺寸、像素数或动画帧数超过本库的资源上限。
    TooLarge(String),
    /// 编码输出失败或超过输出上限。
    Encode(String),
    /// 调用方的取消回调在阶段检查点返回已取消。
    Cancelled,
}

impl fmt::Display for ImageError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(error) => write!(formatter, "image I/O error: {error}"),
            Self::Decode(message) => write!(formatter, "image decode error: {message}"),
            Self::TooLarge(message) => write!(formatter, "image too large: {message}"),
            Self::Encode(message) => write!(formatter, "image encode error: {message}"),
            Self::Cancelled => write!(formatter, "image operation cancelled"),
        }
    }
}

impl std::error::Error for ImageError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Io(error) => Some(error),
            _ => None,
        }
    }
}

impl From<std::io::Error> for ImageError {
    fn from(error: std::io::Error) -> Self {
        Self::Io(error)
    }
}

impl From<image::ImageError> for ImageError {
    fn from(error: image::ImageError) -> Self {
        match error {
            image::ImageError::IoError(error) => Self::Io(error),
            image::ImageError::Limits(_) => Self::TooLarge(error.to_string()),
            other => Self::Decode(other.to_string()),
        }
    }
}

impl From<fast_image_resize::ResizeError> for ImageError {
    fn from(error: fast_image_resize::ResizeError) -> Self {
        Self::Decode(format!("resize failed: {error}"))
    }
}

impl From<fast_image_resize::ImageBufferError> for ImageError {
    fn from(error: fast_image_resize::ImageBufferError) -> Self {
        Self::Decode(format!("image buffer error: {error}"))
    }
}

/// 图像库统一的结果类型。
pub type ImageResult<T> = Result<T, ImageError>;
