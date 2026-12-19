//! 能力表与启动事件 `hello`。
//!
//! `methods`、`features` 与实际实现保持一一对应；`parsers` 按 S2b 的实际覆盖填写完整
//! 矩阵（10 种音频扩展名、7 种视频扩展名），逐扩展名声明操作所需字段，不预先申报尚未
//! 实现的格式。`decoders.video_frame` 只列运行期探测为可用的解码器：S5 起 Windows 上
//! 可能是 Media Foundation 与 Shell 缩略图；S6 起 Linux 上可能是运行时动态加载的
//! GStreamer；其它平台为空数组。

use serde::Serialize;
use serde_json::{Map, Value};

use crate::decoder::DecoderRegistry;
use crate::{PROTOCOL_MAJOR, PROTOCOL_MINOR, VERSION, platform_key};

/// 可调用的请求方法（`hello` 是事件，不进入此列表）。
pub const METHODS: &[&str] = &[
    "capabilities",
    "parse_audio",
    "probe_video",
    "extract_cover",
    "extract_frame",
    "image_thumbnail",
    "cancel",
    "shutdown",
];

/// 协商特性名。二进制帧属于后续特性，不改变 v1 信封。
pub const FEATURES: &[&str] = &["base64_payload_v1", "cancel_v1"];

/// S2b 声明可解析标签与时长的音频扩展名（与 `metadata.SUPPORTED_EXTS` 的 10 种对应）。
pub const AUDIO_EXTS: &[&str] = &[
    ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".ape", ".wv",
];

/// 音频标签操作采用判据要求的完整字段集（7 项）。
pub const AUDIO_FIELDS: &[&str] = &[
    "title",
    "artist",
    "album",
    "album_artist",
    "track",
    "duration",
    "has_cover",
];

/// S2b 声明可探测的视频扩展名（与 `scanner.VIDEO_EXTS` 的 7 种对应）。
pub const VIDEO_EXTS: &[&str] = &[".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv"];

/// 视频探测结果里除 `format` 外的字段集（`format` 只用于诊断）。
pub const VIDEO_FIELDS: &[&str] = &[
    "duration",
    "width",
    "height",
    "container",
    "video_codec",
    "has_embedded_cover",
];

/// 内嵌封面覆盖范围（冻结为五种扩展名）。
pub const EMBEDDED_COVER_EXTS: &[&str] = &[".mp3", ".flac", ".m4a", ".mp4", ".aac"];

/// `image_thumbnail` 接受的静态图像扩展名（与媒体目录的图片类型一致）。
pub const IMAGE_EXTS: &[&str] = &[".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"];

/// 单个扩展名的解析器声明。
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ParserEntry {
    pub ext: &'static str,
    pub fields: Vec<&'static str>,
}

/// `parsers` 能力段。
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Parsers {
    pub audio: Vec<ParserEntry>,
    pub video: Vec<ParserEntry>,
    pub embedded_cover: Vec<&'static str>,
}

/// 解码器能力条目。
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct DecoderEntry {
    pub name: &'static str,
    pub containers: Vec<&'static str>,
}

/// `decoders` 能力段。
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Decoders {
    pub video_frame: Vec<DecoderEntry>,
}

/// 能力表的 `capabilities` 负载。
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CapabilityTable {
    pub parsers: Parsers,
    pub decoders: Decoders,
}

#[derive(Serialize)]
struct Envelope {
    protocol: u32,
    protocol_minor: u32,
    version: &'static str,
    platform: &'static str,
    methods: &'static [&'static str],
    features: &'static [&'static str],
    capabilities: CapabilityTable,
}

fn parser_entries(exts: &[&'static str], fields: &[&'static str]) -> Vec<ParserEntry> {
    exts.iter()
        .map(|ext| ParserEntry {
            ext,
            fields: fields.to_vec(),
        })
        .collect()
}

/// 当前能力表。解析器部分是编译期常量；解码器部分来自注册表的运行期探测。
pub fn capability_table(registry: &DecoderRegistry) -> CapabilityTable {
    CapabilityTable {
        parsers: Parsers {
            audio: parser_entries(AUDIO_EXTS, AUDIO_FIELDS),
            video: parser_entries(VIDEO_EXTS, VIDEO_FIELDS),
            embedded_cover: EMBEDDED_COVER_EXTS.to_vec(),
        },
        decoders: Decoders {
            video_frame: registry.video_frame_entries(),
        },
    }
}

fn envelope(registry: &DecoderRegistry) -> Envelope {
    Envelope {
        protocol: PROTOCOL_MAJOR,
        protocol_minor: PROTOCOL_MINOR,
        version: VERSION,
        platform: platform_key(),
        methods: METHODS,
        features: FEATURES,
        capabilities: capability_table(registry),
    }
}

/// `capabilities` 请求的 `result`：与 `hello` 去掉 `event` 同构。
pub fn capabilities_payload(registry: &DecoderRegistry) -> Value {
    serde_json::to_value(envelope(registry)).unwrap_or_else(|_| Value::Object(Map::new()))
}

/// 启动事件 `hello`：进程就绪后的第一行，不带 `id`、不期待响应。
pub fn hello_payload(registry: &DecoderRegistry) -> Value {
    let mut map = Map::new();
    map.insert("event".to_string(), Value::String("hello".to_string()));
    if let Value::Object(rest) = capabilities_payload(registry) {
        for (key, value) in rest {
            map.insert(key, value);
        }
    }
    Value::Object(map)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn methods_and_features_are_frozen_v1() {
        assert_eq!(
            METHODS,
            &[
                "capabilities",
                "parse_audio",
                "probe_video",
                "extract_cover",
                "extract_frame",
                "image_thumbnail",
                "cancel",
                "shutdown",
            ]
        );
        assert!(
            !METHODS.contains(&"hello"),
            "hello is an event, not a method"
        );
        assert_eq!(FEATURES, &["base64_payload_v1", "cancel_v1"]);
        assert_eq!(PROTOCOL_MAJOR, 1);
        assert_eq!(PROTOCOL_MINOR, 2);
    }

    #[test]
    fn s2b_matrix_matches_the_known_extensions() {
        assert_eq!(
            AUDIO_EXTS,
            &[
                ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".ape", ".wv"
            ]
        );
        assert_eq!(
            VIDEO_EXTS,
            &[".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv"]
        );
        assert_eq!(AUDIO_EXTS.len(), 10);
        assert_eq!(VIDEO_EXTS.len(), 7);
        assert_eq!(
            EMBEDDED_COVER_EXTS,
            &[".mp3", ".flac", ".m4a", ".mp4", ".aac"]
        );
        assert_eq!(AUDIO_FIELDS.len(), 7);
        assert_eq!(VIDEO_FIELDS.len(), 6);
    }

    #[test]
    fn hello_is_capabilities_plus_event() {
        let registry = DecoderRegistry::new();
        let hello = hello_payload(&registry);
        let caps = capabilities_payload(&registry);
        assert_eq!(hello["event"], "hello");
        assert_eq!(hello["protocol"], 1);
        assert_eq!(hello["protocol_minor"], 2);
        assert_eq!(hello["version"], VERSION);
        assert_eq!(hello["platform"], platform_key());
        assert_eq!(hello["methods"], caps["methods"]);
        assert_eq!(hello["features"], caps["features"]);
        assert_eq!(hello["capabilities"], caps["capabilities"]);
        assert_eq!(
            caps["capabilities"]["decoders"]["video_frame"],
            Value::Array(vec![])
        );
        assert_eq!(
            hello["capabilities"]["parsers"]["embedded_cover"]
                .as_array()
                .unwrap()
                .len(),
            5
        );
        assert_eq!(hello["capabilities"]["parsers"]["audio"][0]["ext"], ".wav");
        assert_eq!(hello["capabilities"]["parsers"]["video"][0]["ext"], ".mp4");
        assert!(
            caps.get("event").is_none(),
            "capabilities result has no event field"
        );
        assert!(!hello.to_string().contains("NaN"));
    }
}
