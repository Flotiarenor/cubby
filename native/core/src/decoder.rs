//! 视频抽帧解码器 trait 与注册表。
//!
//! S2a/S2b 不注册任何解码器：`decoders.video_frame` 为空数组，`extract_frame` 在参数校验
//! 通过后返回 `decoder_unavailable`。S5 在 Windows 上注册 Media Foundation 与 Shell 缩略图
//! 两个解码器（`crate::windows_decoder`）；S6 再追加 Linux 的 GStreamer 实现。各平台实现
//! [`VideoDecoder`]：探测可用性、声明容器、按 seek 产出 RGB8 原始帧，并在内部用
//! [`DecodeContext::check_interrupt`] 处理取消与单 seek 时间检查点。缩放、JPEG 编码与
//! 像素/字节上限由 [`crate::frame::finalize_frame`] 统一完成。`extract_frame` 对同一容器
//! 按注册顺序逐个解码器尝试：前一个取不到可用帧时由后一个接着试（Windows 上是
//! Media Foundation 之后回落 Shell 缩略图）。

use std::path::Path;
use std::time::{Duration, Instant};

use crate::cancel::CancelToken;
use crate::capabilities::DecoderEntry;
use crate::error::{ErrorCode, KernelError, KernelResult};
use crate::limits::PER_SEEK_TIMEOUT;

/// 解码器产出的一帧 RGB8 原始像素（行优先、交错、无行填充）。
#[derive(Debug, Clone)]
pub struct RawFrame {
    pub pixels: Vec<u8>,
    pub width: u32,
    pub height: u32,
}

/// 抽帧公共路径编码后的结果，对应 `extract_frame` 的 `result` 字段形状。
#[derive(Debug, Clone)]
pub struct EncodedFrame {
    pub data: Vec<u8>,
    pub mime: &'static str,
    pub width: u32,
    pub height: u32,
    pub seek: f64,
    pub decoder: &'static str,
}

/// 单次 seek 调用的上下文：路径、输出参数、时间检查点与取消检查点。
pub struct DecodeContext<'a> {
    pub path: &'a Path,
    pub max_width: u32,
    pub quality: u8,
    /// 本次 seek 的截止时刻（调用开始后 [`PER_SEEK_TIMEOUT`]）。
    pub deadline: Instant,
    pub cancel: &'a CancelToken,
}

impl<'a> DecodeContext<'a> {
    /// 新建单次 seek 的上下文：时间检查点从此刻起算。
    pub fn new(path: &'a Path, max_width: u32, quality: u8, cancel: &'a CancelToken) -> Self {
        Self {
            path,
            max_width,
            quality,
            deadline: Instant::now() + PER_SEEK_TIMEOUT,
            cancel,
        }
    }

    /// 解码器内部循环的检查点：已取消返回 `cancelled`；超过单 seek 时间预算返回
    /// `frame_unavailable`（该 seek 视为未取到可用帧，外层继续尝试下一个 seek）。
    pub fn check_interrupt(&self) -> KernelResult<()> {
        self.cancel.check()?;
        if Instant::now() >= self.deadline {
            return Err(KernelError::new(
                ErrorCode::FrameUnavailable,
                "per-seek decode deadline exceeded",
            ));
        }
        Ok(())
    }

    /// 距本次 seek 截止还剩多少时间；已超时为 0。
    pub fn remaining(&self) -> Duration {
        self.deadline.saturating_duration_since(Instant::now())
    }
}

/// 平台视频解码器契约。实现必须 `Send + Sync`：`extract_frame` 在抽帧池的 worker 里执行。
pub trait VideoDecoder: Send + Sync {
    /// 能力表 `decoders.video_frame[].name` 里的解码器名（如 `media_foundation`、`gstreamer`）。
    fn name(&self) -> &'static str;

    /// 该解码器能处理的容器扩展名（带前导点、小写，如 `[".mp4", ".mov"]`）。
    fn containers(&self) -> &'static [&'static str];

    /// 运行期探测：平台库或插件缺失时返回 `false`，能力表不列出、抽帧走 `decoder_unavailable`。
    fn is_available(&self) -> bool;

    /// 按 seek（秒）取一帧 RGB8。取不到可用帧返回 `Ok(None)` 或 `frame_unavailable`；
    /// 取消返回 `cancelled`；尺寸超过像素上限返回 `too_large`。不得写媒体文件。
    fn decode_frame(
        &self,
        context: &DecodeContext<'_>,
        seek: f64,
    ) -> KernelResult<Option<RawFrame>>;
}

/// 解码器注册表。顺序即候选顺序：`candidates_for` 按注册顺序列出所有可用且声明该
/// 容器的解码器，`find_for` 取其中第一个。
#[derive(Default)]
pub struct DecoderRegistry {
    decoders: Vec<Box<dyn VideoDecoder>>,
}

impl DecoderRegistry {
    /// 空注册表（测试与无平台解码器的形态）。
    pub fn new() -> Self {
        Self::default()
    }

    /// 平台注册表：Windows 上依次注册 Media Foundation 与 Shell 缩略图；Linux 上注册
    /// 运行时动态加载的 GStreamer 解码器；其它平台为空。内核进程启动时用它构造唯一的
    /// 注册表。
    pub fn platform() -> Self {
        let mut registry = Self::new();
        register_platform_decoders(&mut registry);
        registry
    }

    /// 追加一个解码器；探测不可用的解码器也会保留（`capabilities` 每次重新调用其
    /// `is_available`），但不会进入能力表，也不会被 `candidates_for` 选中。
    pub fn register(&mut self, decoder: Box<dyn VideoDecoder>) {
        self.decoders.push(decoder);
    }

    /// 是否至少有一个当前可用的解码器。
    pub fn has_available(&self) -> bool {
        self.decoders.iter().any(|decoder| decoder.is_available())
    }

    /// 按注册顺序列出能处理该扩展名（带前导点）的全部可用解码器；`extract_frame` 依次
    /// 尝试，用于"主解码器取不到帧时回落次级实现"。
    pub fn candidates_for(&self, ext: &str) -> Vec<&dyn VideoDecoder> {
        self.decoders
            .iter()
            .filter(|decoder| decoder.is_available())
            .filter(|decoder| {
                decoder
                    .containers()
                    .iter()
                    .any(|container| container.eq_ignore_ascii_case(ext))
            })
            .map(|decoder| decoder.as_ref())
            .collect()
    }

    /// 找到能处理该扩展名（带前导点）的第一个可用解码器。
    pub fn find_for(&self, ext: &str) -> Option<&dyn VideoDecoder> {
        self.candidates_for(ext).into_iter().next()
    }

    /// `capabilities.decoders.video_frame` 的条目：只列当前可用的解码器。
    pub fn video_frame_entries(&self) -> Vec<DecoderEntry> {
        self.decoders
            .iter()
            .filter(|decoder| decoder.is_available())
            .map(|decoder| DecoderEntry {
                name: decoder.name(),
                containers: decoder.containers().to_vec(),
            })
            .collect()
    }
}

/// 注册当前平台的解码器实现：Windows 上注册 Media Foundation 与 Shell 缩略图；Linux 上
/// 注册运行时动态加载的 GStreamer；其它平台为空操作。
pub fn register_platform_decoders(registry: &mut DecoderRegistry) {
    #[cfg(target_os = "windows")]
    crate::windows_decoder::register(registry);
    #[cfg(target_os = "linux")]
    crate::linux_decoder::register(registry);
    #[cfg(not(any(target_os = "windows", target_os = "linux")))]
    let _ = registry;
}

/// 平台相关的进程环境准备。Linux 上把 GStreamer registry 指向临时目录并关闭更新；
/// 必须在创建线程与调用任何 GStreamer API 之前调用（CLI 在协议循环启动前调用一次，
/// 其它嵌入方在进程早期自行调用）；Windows 与其他平台为空操作。
pub fn prepare_platform_environment() {
    #[cfg(target_os = "linux")]
    crate::linux_decoder::prepare_environment();
}

/// 清理平台相关的进程级临时资源。Linux 上删除 `prepare_platform_environment` 决定的
/// GStreamer 临时 registry 文件；由 CLI 在协议循环返回后、进程退出前调用一次。Windows
/// 与其他平台为空操作。
pub fn cleanup_platform_environment() {
    #[cfg(target_os = "linux")]
    crate::linux_decoder::cleanup_environment();
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};

    struct FakeDecoder {
        name: &'static str,
        containers: &'static [&'static str],
        available: Arc<AtomicBool>,
    }

    impl VideoDecoder for FakeDecoder {
        fn name(&self) -> &'static str {
            self.name
        }

        fn containers(&self) -> &'static [&'static str] {
            self.containers
        }

        fn is_available(&self) -> bool {
            self.available.load(Ordering::SeqCst)
        }

        fn decode_frame(
            &self,
            context: &DecodeContext<'_>,
            _seek: f64,
        ) -> KernelResult<Option<RawFrame>> {
            context.check_interrupt()?;
            Ok(Some(RawFrame {
                pixels: vec![10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120],
                width: 2,
                height: 2,
            }))
        }
    }

    fn fake(
        name: &'static str,
        containers: &'static [&'static str],
        available: bool,
    ) -> Box<FakeDecoder> {
        Box::new(FakeDecoder {
            name,
            containers,
            available: Arc::new(AtomicBool::new(available)),
        })
    }

    #[test]
    fn empty_registry_reports_no_decoders() {
        let registry = DecoderRegistry::new();
        assert!(!registry.has_available());
        assert!(registry.video_frame_entries().is_empty());
        assert!(registry.find_for(".mp4").is_none());
    }

    #[test]
    fn only_available_decoders_are_listed_and_found() {
        let mut registry = DecoderRegistry::new();
        registry.register(fake("absent", &[".mp4"], false));
        registry.register(fake("present", &[".mp4", ".mov"], true));
        let entries = registry.video_frame_entries();
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].name, "present");
        assert_eq!(entries[0].containers, vec![".mp4", ".mov"]);
        assert_eq!(
            registry.find_for(".mp4").map(VideoDecoder::name),
            Some("present")
        );
        assert_eq!(
            registry.find_for(".MOV").map(VideoDecoder::name),
            Some("present")
        );
        assert!(registry.find_for(".mkv").is_none());
    }

    #[test]
    fn candidates_for_returns_available_matching_decoders_in_registration_order() {
        let mut registry = DecoderRegistry::new();
        registry.register(fake("absent", &[".mp4"], false));
        registry.register(fake("primary", &[".mp4", ".mov"], true));
        registry.register(fake("unrelated", &[".avi"], true));
        registry.register(fake("secondary", &[".mp4"], true));
        let names: Vec<&str> = registry
            .candidates_for(".MP4")
            .into_iter()
            .map(VideoDecoder::name)
            .collect();
        assert_eq!(names, vec!["primary", "secondary"]);
        assert_eq!(
            registry.candidates_for(".mkv").len(),
            0,
            "容器未声明时没有候选"
        );
        assert_eq!(
            registry.find_for(".mp4").map(VideoDecoder::name),
            Some("primary"),
            "find_for 取第一个候选"
        );
    }

    #[cfg(not(any(target_os = "windows", target_os = "linux")))]
    #[test]
    fn platform_registry_is_empty_on_other_platforms() {
        let registry = DecoderRegistry::platform();
        assert!(!registry.has_available());
        assert!(registry.video_frame_entries().is_empty());
        assert!(registry.find_for(".mp4").is_none());
    }

    #[test]
    fn decode_context_checks_cancel_and_deadline() {
        let token = CancelToken::new();
        let path = Path::new("D:\\media\\a.mp4");
        let context = DecodeContext::new(path, 640, 3, &token);
        assert!(context.check_interrupt().is_ok());
        token.cancel();
        let error = context.check_interrupt().unwrap_err();
        assert_eq!(error.code, ErrorCode::Cancelled);

        let token = CancelToken::new();
        let mut expired = DecodeContext::new(path, 640, 3, &token);
        expired.deadline = Instant::now() - Duration::from_millis(1);
        let error = expired.check_interrupt().unwrap_err();
        assert_eq!(error.code, ErrorCode::FrameUnavailable);
        assert_eq!(expired.remaining(), Duration::ZERO);
    }
}
