//! Linux 平台视频抽帧解码器（S6）：`gstreamer`。
//!
//! 只做运行时动态探测与加载：编译不依赖 GStreamer 开发包，二进制没有 GStreamer 的
//! `DT_NEEDED`（`gstreamer.rs` 用 `dlopen` 加载 `libgstreamer-1.0.so.0` 与
//! `libgstapp-1.0.so.0`）。没有 GStreamer、缺核心元素或容器解复用器时 `is_available()`
//! 为 `false`：能力表不列出 `gstreamer`，`extract_frame` 返回 `decoder_unavailable`，
//! 解析与 `parse_audio` / `probe_video` 不受影响。
//!
//! 容器表按探测到的解复用器工厂动态生成（`Runtime::containers`），解码器名固定为
//! `gstreamer`。其它平台（Windows 的 Media Foundation + Shell、非 Windows/Linux 的空
//! 注册表）由各自的平台模块注册，这里只追加 Linux 的一项。

mod dl;
mod gstreamer;

use std::sync::OnceLock;

use crate::decoder::{DecodeContext, DecoderRegistry, RawFrame, VideoDecoder};
use crate::error::KernelResult;

use gstreamer::Runtime;

/// 注册 Linux 平台解码器（GStreamer；运行期探测失败时能力表自动为空）。
pub(crate) fn register(registry: &mut DecoderRegistry) {
    registry.register(Box::new(GStreamerDecoder::new()));
}

/// 在进程早期设置 GStreamer registry 环境变量（临时目录 + 关闭更新），必须在创建线程与
/// 任何 GStreamer 调用之前调用；由 `decoder::prepare_platform_environment` 转发。
pub(crate) fn prepare_environment() {
    gstreamer::prepare_environment();
}

/// 退出前删除本进程生成的临时 registry 文件；由 `decoder::cleanup_platform_environment`
/// 转发。不是正确性所必需，只是不在临时目录积累文件。
pub(crate) fn cleanup_environment() {
    gstreamer::cleanup_environment();
}

/// GStreamer 解码器。探测结果（含容器矩阵）在每个实例内用 `OnceLock` 缓存：探测成功后
/// GStreamer 库常驻进程，能力表与抽帧共用同一份函数表。
pub(crate) struct GStreamerDecoder {
    runtime: OnceLock<Option<Runtime>>,
    /// 测试专用的可用性覆盖（只用于验证“不可用时能力为空”的路径，不参与真实探测）。
    forced: Option<bool>,
}

impl GStreamerDecoder {
    pub(crate) fn new() -> Self {
        Self {
            runtime: OnceLock::new(),
            forced: None,
        }
    }

    #[cfg(test)]
    pub(crate) fn with_availability(available: bool) -> Self {
        Self {
            runtime: OnceLock::new(),
            forced: Some(available),
        }
    }

    fn runtime(&self) -> Option<&Runtime> {
        self.runtime.get_or_init(gstreamer::probe).as_ref()
    }

    fn available(&self) -> bool {
        match self.forced {
            Some(forced) => forced,
            None => self.runtime().is_some(),
        }
    }
}

impl VideoDecoder for GStreamerDecoder {
    fn name(&self) -> &'static str {
        "gstreamer"
    }

    fn containers(&self) -> &'static [&'static str] {
        if self.forced == Some(false) {
            return &[];
        }
        self.runtime().map_or(&[], Runtime::containers)
    }

    fn is_available(&self) -> bool {
        self.available()
    }

    fn decode_frame(
        &self,
        context: &DecodeContext<'_>,
        seek: f64,
    ) -> KernelResult<Option<RawFrame>> {
        context.check_interrupt()?;
        if !self.available() {
            return Ok(None);
        }
        match self.runtime() {
            Some(runtime) => runtime.decode_frame(context, seek),
            None => Ok(None),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cancel::CancelToken;
    use crate::decoder::DecoderRegistry;
    use crate::error::ErrorCode;
    use std::path::Path;

    fn allowed_container(container: &str) -> bool {
        matches!(
            container,
            ".mp4" | ".mov" | ".mkv" | ".webm" | ".avi" | ".flv" | ".wmv"
        )
    }

    #[test]
    fn decoder_name_and_containers_follow_the_runtime_probe() {
        let decoder = GStreamerDecoder::new();
        assert_eq!(decoder.name(), "gstreamer");
        if decoder.is_available() {
            assert!(!decoder.containers().is_empty(), "可用时至少声明一个容器");
            for container in decoder.containers() {
                assert!(
                    allowed_container(container),
                    "{container} 不在协议的视频扩展名里"
                );
            }
            // 核心元素与 qtdemux 存在时 mp4 必须声明（H.264 MP4 是基准样本）。
            assert!(decoder.containers().contains(&".mp4"));
        } else {
            // 无 GStreamer（或核心元素不全）时能力为空，解析路径不受影响（由协议会话验证）。
            assert!(decoder.containers().is_empty());
        }
    }

    #[test]
    fn forced_unavailable_decoder_is_not_listed_and_returns_no_frame() {
        let decoder = GStreamerDecoder::with_availability(false);
        assert!(!decoder.is_available());
        assert!(decoder.containers().is_empty());
        let token = CancelToken::new();
        let context = DecodeContext::new(Path::new("/tmp/cubby-missing.mp4"), 640, 3, &token);
        assert!(matches!(decoder.decode_frame(&context, 1.0), Ok(None)));
    }

    #[test]
    fn cancelled_decode_stops_before_touching_gstreamer() {
        let token = CancelToken::new();
        token.cancel();
        let decoder = GStreamerDecoder::with_availability(false);
        let context = DecodeContext::new(Path::new("/tmp/cubby-missing.mp4"), 640, 3, &token);
        let error = decoder.decode_frame(&context, 1.0).unwrap_err();
        assert_eq!(error.code, ErrorCode::Cancelled);
    }

    #[test]
    fn missing_file_with_available_decoder_yields_no_frame() {
        let decoder = GStreamerDecoder::new();
        if !decoder.is_available() {
            // 无 GStreamer 环境由上面的不可用用例覆盖；这里只在真实可用的环境验证失败路径。
            return;
        }
        let token = CancelToken::new();
        let context =
            DecodeContext::new(Path::new("/tmp/cubby-does-not-exist.mp4"), 640, 3, &token);
        // playbin 打开失败 → 状态切换失败 / EOS → 该 seek 取不到帧，而不是错误。
        assert!(matches!(decoder.decode_frame(&context, 1.0), Ok(None)));
    }

    #[test]
    fn platform_registry_lists_only_gstreamer_on_linux() {
        let registry = DecoderRegistry::platform();
        for entry in registry.video_frame_entries() {
            assert_eq!(entry.name, "gstreamer");
            assert!(!entry.containers.is_empty());
            for container in &entry.containers {
                assert!(
                    allowed_container(container),
                    "{container} 不在协议的视频扩展名里"
                );
            }
        }
        for entry in registry.video_frame_entries() {
            for container in &entry.containers {
                assert!(
                    registry
                        .candidates_for(container)
                        .iter()
                        .any(|decoder| decoder.name() == "gstreamer"),
                    "能力表声明 {container} 但候选里没有 gstreamer"
                );
            }
        }
    }
}
