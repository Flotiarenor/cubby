//! 协议错误码与内核错误类型。
//!
//! 错误码集合在协议 v1 冻结：`bad_request`、`not_found`、`not_a_file`、`io`、
//! `unsupported_format`、`parse_failed`、`decoder_unavailable`、`frame_unavailable`、
//! `too_large`、`unknown_method`、`cancelled`、`internal`。`timeout` 不属于内核错误码，
//! 由 Python 客户端承担。

use serde::Serialize;
use serde_json::{Map, Value};

/// 协议 v1 的错误码。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ErrorCode {
    BadRequest,
    NotFound,
    NotAFile,
    Io,
    UnsupportedFormat,
    ParseFailed,
    DecoderUnavailable,
    FrameUnavailable,
    TooLarge,
    UnknownMethod,
    Cancelled,
    Internal,
}

impl ErrorCode {
    /// 线协议里的 `error.code` 字符串。
    pub const fn as_str(self) -> &'static str {
        match self {
            ErrorCode::BadRequest => "bad_request",
            ErrorCode::NotFound => "not_found",
            ErrorCode::NotAFile => "not_a_file",
            ErrorCode::Io => "io",
            ErrorCode::UnsupportedFormat => "unsupported_format",
            ErrorCode::ParseFailed => "parse_failed",
            ErrorCode::DecoderUnavailable => "decoder_unavailable",
            ErrorCode::FrameUnavailable => "frame_unavailable",
            ErrorCode::TooLarge => "too_large",
            ErrorCode::UnknownMethod => "unknown_method",
            ErrorCode::Cancelled => "cancelled",
            ErrorCode::Internal => "internal",
        }
    }
}

/// 内核错误：错误码 + 人类可读消息 + 结构化细节（始终是 JSON 对象）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KernelError {
    pub code: ErrorCode,
    pub message: String,
    pub detail: Value,
}

impl KernelError {
    /// 新建错误，`detail` 为空对象。
    pub fn new(code: ErrorCode, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            detail: Value::Object(Map::new()),
        }
    }

    /// 附带一个细节字段；`detail` 保持对象形状。
    pub fn with_detail(mut self, key: &str, value: impl Into<Value>) -> Self {
        if let Value::Object(map) = &mut self.detail {
            map.insert(key.to_string(), value.into());
        }
        self
    }

    pub fn bad_request(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::BadRequest, message)
    }

    pub fn io(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::Io, message)
    }

    pub fn parse_failed(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::ParseFailed, message)
    }

    pub fn too_large(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::TooLarge, message)
    }

    pub fn cancelled() -> Self {
        Self::new(ErrorCode::Cancelled, "request cancelled")
    }

    pub fn internal(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::Internal, message)
    }

    /// 线协议错误信封里的 `error` 对象。
    pub fn payload(&self) -> ErrorPayload {
        ErrorPayload {
            code: self.code.as_str().to_string(),
            message: self.message.clone(),
            detail: self.detail.clone(),
        }
    }
}

/// 线协议 `error` 字段的序列化形状。
#[derive(Debug, Clone, Serialize)]
pub struct ErrorPayload {
    pub code: String,
    pub message: String,
    pub detail: Value,
}

impl std::fmt::Display for KernelError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.code.as_str(), self.message)
    }
}

impl std::error::Error for KernelError {}

/// 内核方法统一返回类型。
pub type KernelResult<T> = Result<T, KernelError>;

/// 把 `std::io::Error` 映射为内核错误：文件不存在与"某段路径不是目录"归 `not_found`。
pub fn map_io_error(context: &str, error: &std::io::Error) -> KernelError {
    use std::io::ErrorKind;

    match error.kind() {
        ErrorKind::NotFound | ErrorKind::NotADirectory => {
            KernelError::new(ErrorCode::NotFound, format!("{context}: file not found"))
        }
        ErrorKind::PermissionDenied => KernelError::io(format!("{context}: permission denied")),
        _ => KernelError::io(format!("{context}: {error}")),
    }
}
