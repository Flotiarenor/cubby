//! 图像能力的错误类型：调用方按类别决定是跳过、记录诊断还是返回失败。
//!
//! 分类不依赖错误字符串：
//!
//! - `Io`：文件打开/读取/写入失败；
//! - `Unsupported`：格式不受支持或无法识别（底层 `image::ImageError::Unsupported`、无可用格式）；
//! - `Decode`：内容损坏或无法解码（对应 FFI 的 `invalid_image`）；
//! - `TooLarge`：尺寸、像素数、帧数、源文件或编码输出超过 [`crate::ImageLimits`]；
//! - `Encode`：编码器失败或编码输出异常（对应 FFI 的 `internal`）；
//! - `InvalidArgument`：调用参数非法或越界（FFI 的 `invalid_argument`）；
//! - `Cancelled`：调用方取消。

use std::fmt;

/// 图像库的错误。不向调用方抛 panic；底层库错误按类别转换。
#[derive(Debug)]
pub enum ImageError {
    /// 读文件失败（不存在、权限、I/O）。
    Io(std::io::Error),
    /// 格式不受支持或无法识别。
    Unsupported(String),
    /// 内容无法解码或图像数据损坏。
    Decode(String),
    /// 尺寸、像素数、动画帧数/输出、重排输出或源文件超过资源上限。
    TooLarge(String),
    /// 编码输出失败。
    Encode(String),
    /// 调用方传入的参数非法或越界。
    InvalidArgument(String),
    /// 调用方的取消回调在阶段检查点返回已取消。
    Cancelled,
}

impl fmt::Display for ImageError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(error) => write!(formatter, "image I/O error: {error}"),
            Self::Unsupported(message) => write!(formatter, "unsupported image format: {message}"),
            Self::Decode(message) => write!(formatter, "image decode error: {message}"),
            Self::TooLarge(message) => write!(formatter, "image too large: {message}"),
            Self::Encode(message) => write!(formatter, "image encode error: {message}"),
            Self::InvalidArgument(message) => {
                write!(formatter, "invalid image argument: {message}")
            }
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
            image::ImageError::IoError(error) => match error.kind() {
                std::io::ErrorKind::UnexpectedEof | std::io::ErrorKind::InvalidData => {
                    Self::Decode(format!("truncated or invalid image data: {error}"))
                }
                _ => Self::Io(error),
            },
            image::ImageError::Limits(error) => Self::TooLarge(error.to_string()),
            image::ImageError::Unsupported(error) => Self::Unsupported(error.to_string()),
            image::ImageError::Parameter(error) => Self::InvalidArgument(error.to_string()),
            image::ImageError::Encoding(error) => Self::Encode(error.to_string()),
            image::ImageError::Decoding(error) => Self::Decode(error.to_string()),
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
