//! Windows 平台视频抽帧解码器（S5）：Media Foundation 为主、Shell 缩略图为次级尝试。
//!
//! 两个解码器都在各自需要时做 COM 初始化：Media Foundation 在抽帧池的工作线程上按 MTA
//! 初始化，Shell 缩略图在独立 STA 线程上初始化（`IShellItemImageFactory` 要求 STA）。
//! 初始化或平台组件探测失败只会让对应解码器 `is_available() == false`：能力表不列出它、
//! `extract_frame` 仍可交给另一个解码器，解析与 `parse_audio` 不受影响。

mod media_foundation;
mod shell_thumbnail;

use std::os::windows::ffi::OsStrExt;
use std::path::Path;

use crate::decoder::DecoderRegistry;
use media_foundation::MediaFoundationDecoder;
use shell_thumbnail::ShellThumbnailDecoder;

/// NUL 结尾的 UTF-16 路径，供 Win32 宽字符 API 使用。
pub(super) fn wide_null(path: &Path) -> Vec<u16> {
    path.as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect()
}

/// 按优先级注册：Media Foundation 在前、Shell 缩略图在后（`extract_frame` 依次尝试）。
pub(crate) fn register(registry: &mut DecoderRegistry) {
    registry.register(Box::new(MediaFoundationDecoder::new()));
    registry.register(Box::new(ShellThumbnailDecoder::new()));
}

/// 测试用的确定性注册：跳过平台探测，直接指定两个解码器的可用性。
#[cfg(test)]
pub(crate) fn register_for_tests(
    registry: &mut DecoderRegistry,
    media_foundation_available: bool,
    shell_thumbnail_available: bool,
) {
    registry.register(Box::new(MediaFoundationDecoder::with_availability(
        media_foundation_available,
    )));
    registry.register(Box::new(ShellThumbnailDecoder::with_availability(
        shell_thumbnail_available,
    )));
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::decoder::VideoDecoder;

    #[test]
    fn platform_registry_lists_only_known_available_decoders() {
        let registry = DecoderRegistry::platform();
        let entries = registry.video_frame_entries();
        for entry in &entries {
            assert!(
                matches!(entry.name, "media_foundation" | "shell_thumbnail"),
                "unexpected decoder {}",
                entry.name
            );
            assert!(!entry.containers.is_empty());
            assert!(
                !entry.containers.contains(&".flv"),
                "FLV 是能力表声明的已知缺口，不应出现在 {} 的容器里",
                entry.name
            );
        }
        // 两者顺序固定：Media Foundation 在 Shell 缩略图之前。
        let names: Vec<&str> = entries.iter().map(|entry| entry.name).collect();
        if let (Some(mf), Some(shell)) = (
            names.iter().position(|name| *name == "media_foundation"),
            names.iter().position(|name| *name == "shell_thumbnail"),
        ) {
            assert!(mf < shell, "media_foundation must precede shell_thumbnail");
        }
        // 能力表与候选列表一致：每个列出的解码器都能按容器被选中。
        for entry in &entries {
            for container in &entry.containers {
                assert!(
                    registry
                        .candidates_for(container)
                        .iter()
                        .any(|decoder| decoder.name() == entry.name),
                    "{} 声明了 {container} 却不在候选里",
                    entry.name
                );
            }
        }
    }

    #[test]
    fn forced_availability_filters_entries_and_candidates() {
        let mut registry = DecoderRegistry::new();
        register_for_tests(&mut registry, false, true);
        let entries = registry.video_frame_entries();
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].name, "shell_thumbnail");
        assert!(entries[0].containers.contains(&".mp4"));
        assert_eq!(
            registry.find_for(".mp4").map(VideoDecoder::name),
            Some("shell_thumbnail")
        );
        assert!(registry.find_for(".flv").is_none());

        let mut registry = DecoderRegistry::new();
        register_for_tests(&mut registry, true, true);
        let entries = registry.video_frame_entries();
        assert_eq!(
            entries.iter().map(|entry| entry.name).collect::<Vec<_>>(),
            vec!["media_foundation", "shell_thumbnail"]
        );
        let candidates: Vec<&str> = registry
            .candidates_for(".mp4")
            .into_iter()
            .map(VideoDecoder::name)
            .collect();
        assert_eq!(candidates, vec!["media_foundation", "shell_thumbnail"]);
        assert_eq!(
            registry
                .candidates_for(".mkv")
                .into_iter()
                .map(VideoDecoder::name)
                .collect::<Vec<_>>(),
            vec!["shell_thumbnail"],
            "MKV / WebM 只由 Shell 缩略图尝试（依赖已安装的缩略图处理程序）"
        );
        assert!(registry.candidates_for(".flv").is_empty());
        for container in [".mp4", ".mov", ".wmv", ".avi"] {
            let names: Vec<&str> = registry
                .candidates_for(container)
                .into_iter()
                .map(VideoDecoder::name)
                .collect();
            assert_eq!(
                names,
                vec!["media_foundation", "shell_thumbnail"],
                "{container} 应由两个解码器依次尝试"
            );
        }
    }

    #[test]
    fn forced_unavailable_decoders_are_not_listed() {
        let mut registry = DecoderRegistry::new();
        register_for_tests(&mut registry, false, false);
        assert!(registry.video_frame_entries().is_empty());
        assert!(registry.candidates_for(".mp4").is_empty());
        assert!(!registry.has_available());
    }
}
