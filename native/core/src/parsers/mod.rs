//! 格式解析器：S2a 的 WAV / MP3 / FLAC / M4A / MP4 与 S2b 补齐的 AAC、Ogg / Opus、
//! WMA、APE、WavPack 音频标签与时长、MKV / WebM / AVI / MOV / FLV / WMV 视频容器探测，
//! 以及 MP3 / FLAC / M4A / MP4 / AAC 内嵌封面。
//!
//! 扩展名决定是否收录与是否走内核：模块的分派函数按能力表声明的扩展名选择解析器，
//! 未声明的扩展名返回 `unsupported_format`。缺失的标签一律是 `None`，由 Python 适配层
//! 填默认值。真实媒体样本不入仓，测试用合成的最小容器。

pub mod aac;
pub mod ape;
pub mod apev2;
pub mod asf;
pub mod avi;
pub mod ebml;
pub mod flac;
pub mod flv;
pub mod id3v2;
pub mod mp3;
pub mod mp4;
pub mod ogg;
#[cfg(test)]
pub(crate) mod test_support;
pub mod vorbis;
pub mod wav;
pub mod wavpack;

use std::path::Path;

use crate::cancel::CancelToken;
use crate::error::{ErrorCode, KernelError, KernelResult};
use crate::limits::MAX_COVER_BYTES;
use crate::path_guard::OpenedFile;

/// 音频标签的原始字段；缺失为 `None`。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct AudioTags {
    pub title: Option<String>,
    pub artist: Option<String>,
    pub album: Option<String>,
    pub album_artist: Option<String>,
    pub track: Option<u32>,
}

/// 内嵌封面：原始字节与嗅探 / 声明得到的 MIME。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EmbeddedCover {
    pub data: Vec<u8>,
    pub mime: String,
}

/// 调用方要封面做什么：
/// - `Ignore`：不解析封面（WAV 标签解析、FLAC 的 ID3 前缀跳过）；
/// - `Presence`：只判断"负载上限内能否取到封面"，不保留像素；
/// - `Extract`：保留像素，供 `extract_cover` 返回。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CoverPolicy {
    Ignore,
    Presence,
    Extract,
}

/// 一次封面判定的结果。`present` 表示负载上限内有可返回字节的封面，
/// `too_large` 表示找到了封面但全部超过单块上限；两者互斥。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct CoverState {
    pub present: bool,
    pub too_large: bool,
    pub data: Option<EmbeddedCover>,
}

impl CoverState {
    pub fn missing() -> Self {
        Self::default()
    }

    pub fn too_large() -> Self {
        Self {
            present: false,
            too_large: true,
            data: None,
        }
    }

    pub fn found(cover: EmbeddedCover) -> Self {
        Self {
            present: true,
            too_large: false,
            data: Some(cover),
        }
    }

    pub fn present_without_data() -> Self {
        Self {
            present: true,
            too_large: false,
            data: None,
        }
    }

    /// `parse_audio` 的 `has_cover`：与 `extract_cover` 同一判据（上限内可取字节）。
    pub fn has_cover(&self) -> bool {
        self.present
    }

    /// 转为 `extract_cover` 的结果：无封面返回 `Ok(None)`，超限返回 `too_large`。
    pub fn into_extract(self) -> KernelResult<Option<EmbeddedCover>> {
        if self.present {
            return match self.data {
                Some(cover) => Ok(Some(cover)),
                None => Err(KernelError::internal(
                    "cover data was not loaded; extract with CoverPolicy::Extract",
                )),
            };
        }
        if self.too_large {
            return Err(KernelError::too_large(format!(
                "embedded cover exceeds the {MAX_COVER_BYTES}-byte limit"
            )));
        }
        Ok(None)
    }
}

/// 音频 `parse_audio` 的解析结果。
#[derive(Debug, Clone)]
pub struct AudioProbe {
    pub format: &'static str,
    pub tags: AudioTags,
    pub duration: Option<f64>,
    pub has_cover: bool,
}

/// 视频 `probe_video` 的解析结果。
#[derive(Debug, Clone)]
pub struct VideoProbe {
    pub format: &'static str,
    pub duration: Option<f64>,
    pub width: Option<u32>,
    pub height: Option<u32>,
    pub container: &'static str,
    pub video_codec: Option<String>,
    pub has_embedded_cover: bool,
}

/// 多个封面候选的收集器：按图片类型选优（优先 3 = front cover），并处理超限标记。
pub(crate) struct CoverCollector {
    policy: CoverPolicy,
    candidates: Vec<CoverCandidate>,
    too_large: bool,
}

struct CoverCandidate {
    picture_type: u8,
    declared_mime: Option<String>,
    data: Option<Vec<u8>>,
}

impl CoverCollector {
    pub(crate) fn new(policy: CoverPolicy) -> Self {
        Self {
            policy,
            candidates: Vec::new(),
            too_large: false,
        }
    }

    pub(crate) fn mark_too_large(&mut self) {
        self.too_large = true;
    }

    /// 加入一个上限内的封面候选；超过封面单块上限时只记 `too_large`。
    pub(crate) fn add(&mut self, picture_type: u8, declared_mime: Option<String>, data: &[u8]) {
        if self.policy == CoverPolicy::Ignore {
            return;
        }
        if data.len() > MAX_COVER_BYTES {
            self.too_large = true;
            return;
        }
        self.candidates.push(CoverCandidate {
            picture_type,
            declared_mime,
            data: (self.policy == CoverPolicy::Extract).then(|| data.to_vec()),
        });
    }

    pub(crate) fn finish(self) -> CoverState {
        if self.policy == CoverPolicy::Ignore {
            return CoverState::missing();
        }
        let Some(index) = pick_cover(self.candidates.iter().map(|item| item.picture_type)) else {
            return if self.too_large {
                CoverState::too_large()
            } else {
                CoverState::missing()
            };
        };
        let candidate = &self.candidates[index];
        if self.policy == CoverPolicy::Extract {
            let Some(data) = candidate.data.clone() else {
                return CoverState::too_large();
            };
            let mime = sniff_mime(&data, candidate.declared_mime.as_deref());
            CoverState::found(EmbeddedCover { data, mime })
        } else {
            CoverState::present_without_data()
        }
    }
}

/// 挑选封面候选：优先图片类型 3（front cover），否则取第一个。
pub(crate) fn pick_cover(types: impl Iterator<Item = u8>) -> Option<usize> {
    let types: Vec<u8> = types.collect();
    if types.is_empty() {
        return None;
    }
    Some(types.iter().position(|&kind| kind == 3).unwrap_or(0))
}

/// MIME 判定：先按图片魔数嗅探，再采信容器声明的 MIME，最后落到
/// `application/octet-stream`。
pub(crate) fn sniff_mime(data: &[u8], declared: Option<&str>) -> String {
    let sniffed = if data.starts_with(&[0xFF, 0xD8, 0xFF]) {
        Some("image/jpeg")
    } else if data.starts_with(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]) {
        Some("image/png")
    } else if data.starts_with(b"GIF87a") || data.starts_with(b"GIF89a") {
        Some("image/gif")
    } else if data.starts_with(b"BM") && data.len() > 2 {
        Some("image/bmp")
    } else if data.len() >= 12 && data.starts_with(b"RIFF") && &data[8..12] == b"WEBP" {
        Some("image/webp")
    } else {
        None
    };
    if let Some(mime) = sniffed {
        return mime.to_string();
    }
    if let Some(declared) = declared {
        let declared = declared.trim();
        if !declared.is_empty()
            && declared.contains('/')
            && !declared.chars().any(char::is_whitespace)
        {
            return declared.to_ascii_lowercase();
        }
    }
    "application/octet-stream".to_string()
}

/// 去除首尾空白、NUL 与 BOM；空串归一为 `None`。
pub(crate) fn clean_text(text: String) -> Option<String> {
    let trimmed =
        text.trim_matches(|ch: char| ch == '\0' || ch == '\u{feff}' || ch.is_whitespace());
    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed.to_string())
    }
}

/// 旧式文本（WAV `LIST/INFO` 等）：在第一个 NUL 处截断，优先按 UTF-8 解码，
/// 失败时按 ISO-8859-1 解。
pub(crate) fn decode_legacy_text(bytes: &[u8]) -> Option<String> {
    let end = bytes
        .iter()
        .position(|&byte| byte == 0)
        .unwrap_or(bytes.len());
    let slice = &bytes[..end];
    match std::str::from_utf8(slice) {
        Ok(text) => clean_text(text.to_string()),
        Err(_) => clean_text(slice.iter().map(|&byte| char::from(byte)).collect()),
    }
}

/// 把 `"3/12"` 这类曲目号归一为非负整数；非数字返回 `None`。
pub(crate) fn parse_track_number(text: &str) -> Option<u32> {
    let head = text.split('/').next()?.trim();
    if head.is_empty() {
        return None;
    }
    head.parse::<u32>().ok()
}

/// 路径的小写扩展名（带前导点）。路径契约只接受 UTF-8 字符串，因此这里不会遇到
/// 不可无损编码的文件名。
pub fn extension_of(path: &str) -> Option<String> {
    let extension = Path::new(path).extension()?.to_str()?;
    if extension.is_empty() {
        return None;
    }
    Some(format!(".{}", extension.to_ascii_lowercase()))
}

fn unsupported(operation: &str, ext: &str) -> KernelError {
    KernelError::new(
        ErrorCode::UnsupportedFormat,
        format!("{operation} is not declared for extension {ext:?}"),
    )
}

/// `parse_audio` 分派：S2b 覆盖 10 种音频扩展名。
pub fn parse_audio(
    file: &mut OpenedFile,
    ext: &str,
    cancel: &CancelToken,
) -> KernelResult<AudioProbe> {
    match ext {
        ".wav" => wav::parse_audio(file, cancel),
        ".mp3" => mp3::parse_audio(file, cancel),
        ".flac" => flac::parse_audio(file, cancel),
        ".m4a" => mp4::parse_audio(file, cancel),
        ".aac" => aac::parse_audio(file, cancel),
        ".ogg" | ".opus" => ogg::parse_audio(file, cancel),
        ".wma" => asf::parse_audio(file, cancel),
        ".ape" => ape::parse_audio(file, cancel),
        ".wv" => wavpack::parse_audio(file, cancel),
        _ => Err(unsupported("parse_audio", ext)),
    }
}

/// `probe_video` 分派：S2b 覆盖 7 种视频扩展名。
pub fn probe_video(
    file: &mut OpenedFile,
    ext: &str,
    cancel: &CancelToken,
) -> KernelResult<VideoProbe> {
    match ext {
        ".mp4" => mp4::probe_video(file, cancel),
        ".mov" => mp4::probe_mov(file, cancel),
        ".mkv" => ebml::probe_video(file, "mkv", cancel),
        ".webm" => ebml::probe_video(file, "webm", cancel),
        ".avi" => avi::probe_video(file, cancel),
        ".flv" => flv::probe_video(file, cancel),
        ".wmv" => asf::probe_video(file, cancel),
        _ => Err(unsupported("probe_video", ext)),
    }
}

/// `extract_cover` 分派：覆盖 `.mp3`、`.flac`、`.m4a`、`.mp4`、`.aac`。
pub fn extract_cover(
    file: &mut OpenedFile,
    ext: &str,
    cancel: &CancelToken,
) -> KernelResult<Option<EmbeddedCover>> {
    match ext {
        ".mp3" => mp3::extract_cover(file, cancel),
        ".flac" => flac::extract_cover(file, cancel),
        ".m4a" | ".mp4" => mp4::extract_cover(file, cancel),
        ".aac" => aac::extract_cover(file, cancel),
        _ => Err(unsupported("extract_cover", ext)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extension_matching_is_lowercased_and_dot_prefixed() {
        assert_eq!(extension_of("D:\\media\\a.MP3").as_deref(), Some(".mp3"));
        assert_eq!(extension_of("/media/a.Flac").as_deref(), Some(".flac"));
        assert_eq!(extension_of("D:\\media\\no-extension"), None);
        assert_eq!(extension_of("D:\\media\\a."), None);
    }

    #[test]
    fn track_numbers_accept_fractions_and_reject_garbage() {
        assert_eq!(parse_track_number("3/12"), Some(3));
        assert_eq!(parse_track_number(" 07 "), Some(7));
        assert_eq!(parse_track_number("0"), Some(0));
        assert_eq!(parse_track_number(""), None);
        assert_eq!(parse_track_number("a/b"), None);
        assert_eq!(parse_track_number("-1"), None);
    }

    #[test]
    fn mime_sniffing_prefers_magic_bytes() {
        assert_eq!(
            sniff_mime(&[0xFF, 0xD8, 0xFF, 0xE0], Some("image/png")),
            "image/jpeg"
        );
        assert_eq!(
            sniff_mime(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A], None),
            "image/png"
        );
        assert_eq!(sniff_mime(&[1, 2, 3], Some("image/webp")), "image/webp");
        assert_eq!(
            sniff_mime(&[1, 2, 3], Some("not a mime")),
            "application/octet-stream"
        );
        assert_eq!(sniff_mime(&[1, 2, 3], None), "application/octet-stream");
    }

    #[test]
    fn cover_collector_prefers_front_cover_and_marks_oversize() {
        let mut collector = CoverCollector::new(CoverPolicy::Extract);
        collector.add(0, Some("image/png".into()), &[1, 2, 3]);
        collector.add(3, Some("image/png".into()), &[9, 9]);
        let state = collector.finish();
        assert!(state.present);
        assert_eq!(state.data.as_ref().unwrap().data, vec![9, 9]);
        assert_eq!(state.into_extract().unwrap().unwrap().mime, "image/png");

        let mut collector = CoverCollector::new(CoverPolicy::Extract);
        collector.mark_too_large();
        let state = collector.finish();
        assert!(!state.present);
        assert!(state.too_large);
        let error = state.into_extract().unwrap_err();
        assert_eq!(error.code, ErrorCode::TooLarge);

        let mut collector = CoverCollector::new(CoverPolicy::Presence);
        collector.add(3, None, &[0xFF, 0xD8, 0xFF, 0xD9]);
        let state = collector.finish();
        assert!(state.has_cover());
        assert!(state.data.is_none());
    }

    #[test]
    fn unsupported_dispatch_returns_unsupported_format() {
        let mut path = std::env::temp_dir();
        path.push(format!(
            "cubby-kernel-parsers-{}-empty.mp3",
            std::process::id()
        ));
        std::fs::File::create(&path).unwrap();
        let mut file = crate::path_guard::open_media(&path.to_string_lossy(), 1024).unwrap();
        let error = parse_audio(&mut file, ".txt", &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::UnsupportedFormat);
        let error = probe_video(&mut file, ".ts", &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::UnsupportedFormat);
        let error = extract_cover(&mut file, ".wav", &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::UnsupportedFormat);
        let _ = std::fs::remove_file(&path);
    }
}
