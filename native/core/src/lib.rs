//! `cubby-kernel-core`：Cubby 原生内核的库形态。
//!
//! 协议 v1 的数据结构、错误码、能力表、路径契约、格式解析（S2b 覆盖全部 10 种音频与
//! 7 种视频扩展名）、抽帧公共路径与解码器注册表都在这里；`native/cli` 只负责 stdin/stdout
//! 协议循环与线程调度，后续移动端可把本库编成 cdylib 经 JNI 复用同一套语义。S5 起
//! Windows 构建在库内注册 Media Foundation 与 Shell 缩略图两个平台解码器；S6 起 Linux
//! 构建在运行时动态加载 GStreamer（`gstreamer` 解码器）。
//!
//! 库代码不向 stdout 打印任何内容：人类日志由 sidecar 的协议循环写 stderr。

pub mod api;
pub mod cancel;
pub mod capabilities;
pub mod decoder;
pub mod error;
pub mod frame;
pub mod jpeg;
pub mod limits;
pub mod parsers;
pub mod path_guard;
pub mod protocol;

#[cfg(target_os = "linux")]
mod linux_decoder;
#[cfg(target_os = "windows")]
mod windows_decoder;

pub use api::handle_request;
pub use cancel::CancelToken;
pub use decoder::DecoderRegistry;
pub use error::{ErrorCode, KernelError, KernelResult};
pub use protocol::{
    Request, RequestError, Response, ResponseBody, encode_response_line, parse_request_line,
};

#[cfg(test)]
mod matrix_tests;

/// 内核语义版本；`cubby-kernel --version` 与 `hello` 的 `version` 使用同一常量。
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

/// 协议主版本。主版本不匹配在握手阶段判不可用，不做半兼容。
pub const PROTOCOL_MAJOR: u32 = 1;

/// 协议次版本。只在新增方法、字段或能力枚举时递增。
pub const PROTOCOL_MINOR: u32 = 0;

/// 当前构建的平台键，与 `shell/backend/native_platform.py` 的映射一致。
pub fn platform_key() -> &'static str {
    if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
        "windows-x86_64"
    } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        "linux-x86_64"
    } else {
        "unsupported"
    }
}

/// `--version` 的整行输出：`<semver> (protocol <major>.<minor>)`。
pub fn version_line() -> String {
    format!("{VERSION} (protocol {PROTOCOL_MAJOR}.{PROTOCOL_MINOR})")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn version_line_matches_the_frozen_format() {
        let line = version_line();
        assert_eq!(line, format!("{VERSION} (protocol 1.0)"));
        let mut parts = line.split(' ');
        assert!(
            parts
                .next()
                .is_some_and(|version| version.split('.').count() == 3)
        );
        assert_eq!(parts.next(), Some("(protocol"));
        assert_eq!(parts.next(), Some("1.0)"));
    }

    #[test]
    fn platform_key_matches_the_build_target() {
        let key = platform_key();
        if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
            assert_eq!(key, "windows-x86_64");
        } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
            assert_eq!(key, "linux-x86_64");
        }
        assert!(!key.is_empty());
    }
}
