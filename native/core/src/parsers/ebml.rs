//! EBML / Matroska（`.mkv`）与 WebM（`.webm`）：只读 Segment 里的 Info（时长）与
//! Tracks（第一条视频轨的宽高与编码）。Cluster、Cues 等大元素按声明长度跳过；
//! Segment 长度未知（直播录制常见）时一直读到文件末尾或读齐 Info 与 Tracks 为止。
//!
//! 时长 = Info 的 `Duration`（浮点）× `TimestampScale`（纳秒，默认 1,000,000）/ 1e9。
//! 编码取 `CodecID` 的已知映射，其余为 `null`。EBML 元素读取带深度无关的顺序扫描与
//! 迭代上限；未知长度的非容器元素直接停止扫描。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::{MAX_EBML_STRING_BYTES, MAX_PARSE_ITERATIONS};
use crate::path_guard::OpenedFile;

use super::VideoProbe;

const ID_EBML: u32 = 0x1A45_DFA3;
const ID_SEGMENT: u32 = 0x1853_8067;
const ID_INFO: u32 = 0x1549_A966;
const ID_TIMESTAMP_SCALE: u32 = 0x002A_D7B1;
const ID_DURATION: u32 = 0x4489;
const ID_TRACKS: u32 = 0x1654_AE6B;
const ID_TRACK_ENTRY: u32 = 0xAE;
const ID_TRACK_TYPE: u32 = 0x83;
const ID_CODEC_ID: u32 = 0x86;
const ID_VIDEO: u32 = 0xE0;
const ID_PIXEL_WIDTH: u32 = 0xB0;
const ID_PIXEL_HEIGHT: u32 = 0xBA;

const DEFAULT_TIMESTAMP_SCALE: u64 = 1_000_000;
const TRACK_TYPE_VIDEO: u64 = 1;

struct ElementHeader {
    id: u32,
    /// `None` 表示未知长度（size 域全 1）。
    size: Option<u64>,
    header_len: u64,
}

#[derive(Default)]
struct MkvInfo {
    duration: Option<f64>,
    width: Option<u32>,
    height: Option<u32>,
    codec: Option<String>,
    video_seen: bool,
}

pub fn probe_video(
    file: &mut OpenedFile,
    format: &'static str,
    cancel: &CancelToken,
) -> KernelResult<VideoProbe> {
    let len = file.len();
    if len < 2 {
        return Err(KernelError::parse_failed("truncated EBML file"));
    }
    let first = read_element_header(file, 0, len)?
        .ok_or_else(|| KernelError::parse_failed("missing EBML header"))?;
    if first.id != ID_EBML {
        return Err(KernelError::parse_failed("missing EBML header"));
    }
    let Some(ebml_size) = first.size else {
        return Err(KernelError::parse_failed("EBML header has unknown size"));
    };
    let mut pos = first.header_len.saturating_add(ebml_size);
    let mut segment: Option<(u64, u64)> = None;
    let mut iterations = 0u32;
    while pos + 2 <= len {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let Some(element) = read_element_header(file, pos, len)? else {
            break;
        };
        let payload_start = pos + element.header_len;
        let payload_end = match element.size {
            Some(size) => payload_start.saturating_add(size).min(len),
            None => len,
        };
        if element.id == ID_SEGMENT {
            segment = Some((payload_start, payload_end));
            break;
        }
        if payload_end <= pos {
            break;
        }
        pos = payload_end;
    }
    let Some((segment_start, segment_end)) = segment else {
        return Err(KernelError::parse_failed("missing EBML Segment element"));
    };
    let mut info = MkvInfo::default();
    parse_segment(file, segment_start, segment_end, &mut info, cancel)?;
    Ok(VideoProbe {
        format,
        duration: info.duration,
        width: info.width,
        height: info.height,
        container: "ebml",
        video_codec: info.codec,
        has_embedded_cover: false,
    })
}

fn parse_id(bytes: &[u8]) -> Option<(u32, usize)> {
    let first = *bytes.first()?;
    let len = if first & 0x80 != 0 {
        1
    } else if first & 0x40 != 0 {
        2
    } else if first & 0x20 != 0 {
        3
    } else if first & 0x10 != 0 {
        4
    } else {
        return None;
    };
    if bytes.len() < len {
        return None;
    }
    let mut value = 0u32;
    for &byte in &bytes[..len] {
        value = (value << 8) | u32::from(byte);
    }
    Some((value, len))
}

/// 返回（大小, 长度）；大小为 `None` 表示未知长度（数据位全 1）。
fn parse_size(bytes: &[u8]) -> Option<(Option<u64>, usize)> {
    let first = *bytes.first()?;
    let mut len = 1usize;
    let mut mask = 0x80u8;
    while len <= 8 && first & mask == 0 {
        mask >>= 1;
        len += 1;
    }
    if len > 8 || bytes.len() < len {
        return None;
    }
    let marker = 1u8 << (8 - len);
    let mut value = u64::from(first & (marker - 1));
    for &byte in &bytes[1..len] {
        value = (value << 8) | u64::from(byte);
    }
    let all_ones = (1u64 << (7 * len)) - 1;
    if value == all_ones {
        Some((None, len))
    } else {
        Some((Some(value), len))
    }
}

fn read_element_header(
    file: &mut OpenedFile,
    pos: u64,
    end: u64,
) -> KernelResult<Option<ElementHeader>> {
    if end.saturating_sub(pos) < 2 {
        return Ok(None);
    }
    let available = (end - pos).min(12) as usize;
    let mut buffer = [0u8; 12];
    let read = file.read_up_to_at(pos, &mut buffer[..available])?;
    let buffer = &buffer[..read];
    let (id, id_len) = parse_id(buffer)
        .ok_or_else(|| KernelError::parse_failed("invalid or truncated EBML element id"))?;
    let (size, size_len) = parse_size(&buffer[id_len..])
        .ok_or_else(|| KernelError::parse_failed("invalid or truncated EBML element size"))?;
    Ok(Some(ElementHeader {
        id,
        size,
        header_len: (id_len + size_len) as u64,
    }))
}

fn read_uint(file: &mut OpenedFile, start: u64, size: u64) -> KernelResult<Option<u64>> {
    if size == 0 || size > 8 {
        return Ok(None);
    }
    let mut buffer = [0u8; 8];
    let read = file.read_up_to_at(start, &mut buffer[..size as usize])?;
    if read < size as usize {
        return Ok(None);
    }
    let mut value = 0u64;
    for &byte in &buffer[..size as usize] {
        value = (value << 8) | u64::from(byte);
    }
    Ok(Some(value))
}

fn read_float(file: &mut OpenedFile, start: u64, size: u64) -> KernelResult<Option<f64>> {
    match size {
        4 => {
            let mut buffer = [0u8; 4];
            if file.read_up_to_at(start, &mut buffer)? < 4 {
                return Ok(None);
            }
            let value = f64::from(f32::from_be_bytes(buffer));
            Ok(value.is_finite().then_some(value))
        }
        8 => {
            let mut buffer = [0u8; 8];
            if file.read_up_to_at(start, &mut buffer)? < 8 {
                return Ok(None);
            }
            let value = f64::from_be_bytes(buffer);
            Ok(value.is_finite().then_some(value))
        }
        _ => Ok(None),
    }
}

fn read_string(file: &mut OpenedFile, start: u64, size: u64) -> KernelResult<Option<String>> {
    if size == 0 || size > MAX_EBML_STRING_BYTES {
        return Ok(None);
    }
    let mut buffer = vec![0u8; size as usize];
    let read = file.read_up_to_at(start, &mut buffer)?;
    buffer.truncate(read);
    let text = String::from_utf8_lossy(&buffer);
    let trimmed = text.trim_matches('\0').trim();
    if trimmed.is_empty() {
        Ok(None)
    } else {
        Ok(Some(trimmed.to_string()))
    }
}

fn parse_segment(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    info: &mut MkvInfo,
    cancel: &CancelToken,
) -> KernelResult<()> {
    let mut pos = start;
    let mut saw_info = false;
    let mut saw_tracks = false;
    let mut iterations = 0u32;
    while pos + 2 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let Some(element) = read_element_header(file, pos, end)? else {
            break;
        };
        let payload_start = pos + element.header_len;
        match element.size {
            Some(size) => {
                let Some(payload_end) = payload_start.checked_add(size) else {
                    break;
                };
                if payload_end > end {
                    break;
                }
                match element.id {
                    ID_INFO => {
                        parse_info(file, payload_start, payload_end, info, cancel)?;
                        saw_info = true;
                    }
                    ID_TRACKS => {
                        parse_tracks(file, payload_start, payload_end, info, cancel)?;
                        saw_tracks = true;
                    }
                    _ => {}
                }
                if saw_info && saw_tracks {
                    break;
                }
                if payload_end <= pos {
                    break;
                }
                pos = payload_end;
            }
            None => {
                // 未知长度元素：只对 Info / Tracks 尝试按边界读到已知终点（Segment 的终点），
                // 其它（直播中的 Cluster 等）无法可靠跳过，停止扫描并保留已读到的字段。
                match element.id {
                    ID_INFO if !saw_info => {
                        parse_info(file, payload_start, end, info, cancel)?;
                    }
                    ID_TRACKS if !saw_tracks => {
                        parse_tracks(file, payload_start, end, info, cancel)?;
                    }
                    _ => {}
                }
                break;
            }
        }
    }
    Ok(())
}

fn parse_info(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    info: &mut MkvInfo,
    cancel: &CancelToken,
) -> KernelResult<()> {
    let mut pos = start;
    let mut timestamp_scale = DEFAULT_TIMESTAMP_SCALE;
    let mut raw_duration: Option<f64> = None;
    let mut iterations = 0u32;
    while pos + 2 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let Some(element) = read_element_header(file, pos, end)? else {
            break;
        };
        let payload_start = pos + element.header_len;
        let Some(size) = element.size else {
            break;
        };
        let Some(payload_end) = payload_start.checked_add(size) else {
            break;
        };
        if payload_end > end {
            break;
        }
        match element.id {
            ID_TIMESTAMP_SCALE => {
                if let Some(value) = read_uint(file, payload_start, size)? {
                    timestamp_scale = value;
                }
            }
            ID_DURATION => {
                raw_duration = read_float(file, payload_start, size)?;
            }
            _ => {}
        }
        if payload_end <= pos {
            break;
        }
        pos = payload_end;
    }
    if info.duration.is_none() {
        if let Some(raw) = raw_duration {
            if raw > 0.0 && timestamp_scale > 0 {
                let seconds = raw * timestamp_scale as f64 / 1_000_000_000.0;
                if seconds.is_finite() && seconds > 0.0 {
                    info.duration = Some(seconds);
                }
            }
        }
    }
    Ok(())
}

fn parse_tracks(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    info: &mut MkvInfo,
    cancel: &CancelToken,
) -> KernelResult<()> {
    let mut pos = start;
    let mut iterations = 0u32;
    while pos + 2 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let Some(element) = read_element_header(file, pos, end)? else {
            break;
        };
        let payload_start = pos + element.header_len;
        let Some(size) = element.size else {
            break;
        };
        let Some(payload_end) = payload_start.checked_add(size) else {
            break;
        };
        if payload_end > end {
            break;
        }
        if element.id == ID_TRACK_ENTRY && !info.video_seen {
            parse_track_entry(file, payload_start, payload_end, info, cancel)?;
        }
        if info.video_seen {
            break;
        }
        if payload_end <= pos {
            break;
        }
        pos = payload_end;
    }
    Ok(())
}

fn parse_track_entry(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    info: &mut MkvInfo,
    cancel: &CancelToken,
) -> KernelResult<()> {
    let mut pos = start;
    let mut track_type: Option<u64> = None;
    let mut codec_id: Option<String> = None;
    let mut width: Option<u32> = None;
    let mut height: Option<u32> = None;
    let mut iterations = 0u32;
    while pos + 2 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let Some(element) = read_element_header(file, pos, end)? else {
            break;
        };
        let payload_start = pos + element.header_len;
        let Some(size) = element.size else {
            break;
        };
        let Some(payload_end) = payload_start.checked_add(size) else {
            break;
        };
        if payload_end > end {
            break;
        }
        match element.id {
            ID_TRACK_TYPE => {
                track_type = read_uint(file, payload_start, size)?;
            }
            ID_CODEC_ID => {
                codec_id = read_string(file, payload_start, size)?;
            }
            ID_VIDEO => {
                parse_video_element(
                    file,
                    payload_start,
                    payload_end,
                    &mut width,
                    &mut height,
                    cancel,
                )?;
            }
            _ => {}
        }
        if payload_end <= pos {
            break;
        }
        pos = payload_end;
    }
    if track_type == Some(TRACK_TYPE_VIDEO) {
        info.video_seen = true;
        info.width = width;
        info.height = height;
        info.codec = codec_id.as_deref().and_then(codec_from_id);
    }
    Ok(())
}

fn parse_video_element(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    width: &mut Option<u32>,
    height: &mut Option<u32>,
    cancel: &CancelToken,
) -> KernelResult<()> {
    let mut pos = start;
    let mut iterations = 0u32;
    while pos + 2 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let Some(element) = read_element_header(file, pos, end)? else {
            break;
        };
        let payload_start = pos + element.header_len;
        let Some(size) = element.size else {
            break;
        };
        let Some(payload_end) = payload_start.checked_add(size) else {
            break;
        };
        if payload_end > end {
            break;
        }
        match element.id {
            ID_PIXEL_WIDTH => {
                if let Some(value) = read_uint(file, payload_start, size)? {
                    if value > 0 && value <= u64::from(u32::MAX) {
                        *width = Some(value as u32);
                    }
                }
            }
            ID_PIXEL_HEIGHT => {
                if let Some(value) = read_uint(file, payload_start, size)? {
                    if value > 0 && value <= u64::from(u32::MAX) {
                        *height = Some(value as u32);
                    }
                }
            }
            _ => {}
        }
        if payload_end <= pos {
            break;
        }
        pos = payload_end;
    }
    Ok(())
}

fn codec_from_id(codec_id: &str) -> Option<String> {
    let name = match codec_id {
        "V_MPEG4/ISO/AVC" => "h264",
        "V_MPEGH/ISO/HEVC" => "hevc",
        "V_VP8" => "vp8",
        "V_VP9" => "vp9",
        "V_AV1" => "av1",
        "V_MPEG4/ISO/ASP" | "V_MPEG4/ISO/SP" | "V_MPEG4/ISO/AP" => "mpeg4",
        "V_MPEG2" => "mpeg2",
        "V_MPEG1" => "mpeg1",
        "V_THEORA" => "theora",
        _ => return None,
    };
    Some(name.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;
    use crate::path_guard::open_media;
    use std::io::Write;
    use std::path::{Path, PathBuf};

    fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
        use std::sync::atomic::{AtomicU64, Ordering};
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let sequence = COUNTER.fetch_add(1, Ordering::SeqCst);
        let mut path = std::env::temp_dir();
        path.push(format!(
            "cubby-kernel-ebml-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn size_vint(value: u64) -> Vec<u8> {
        for len in 1..=8usize {
            let max = (1u64 << (7 * len)) - 1;
            if value < max {
                let marker = 1u64 << (7 * len);
                let encoded = marker | value;
                let bytes = encoded.to_be_bytes();
                return bytes[8 - len..].to_vec();
            }
        }
        panic!("size too large");
    }

    fn element(id: &[u8], payload: &[u8]) -> Vec<u8> {
        let mut out = id.to_vec();
        out.extend_from_slice(&size_vint(payload.len() as u64));
        out.extend_from_slice(payload);
        out
    }

    fn uint_element(id: &[u8], value: u64) -> Vec<u8> {
        let bytes = value.to_be_bytes();
        let start = bytes.iter().position(|&byte| byte != 0).unwrap_or(7);
        element(id, &bytes[start..])
    }

    fn float_element(id: &[u8], value: f64) -> Vec<u8> {
        element(id, &value.to_be_bytes())
    }

    fn string_element(id: &[u8], value: &str) -> Vec<u8> {
        element(id, value.as_bytes())
    }

    fn ebml_header(doc_type: &str) -> Vec<u8> {
        let mut payload = uint_element(&[0x42, 0x86], 1);
        payload.extend(uint_element(&[0x42, 0xF7], 1));
        payload.extend(uint_element(&[0x42, 0xF2], 4));
        payload.extend(uint_element(&[0x42, 0xF3], 8));
        payload.extend(string_element(&[0x42, 0x82], doc_type));
        payload.extend(uint_element(&[0x42, 0x87], 4));
        payload.extend(uint_element(&[0x42, 0x85], 2));
        element(&[0x1A, 0x45, 0xDF, 0xA3], &payload)
    }

    fn info_element(duration_ns_units: Option<f64>) -> Vec<u8> {
        let mut payload = uint_element(&[0x2A, 0xD7, 0xB1], 1_000_000);
        if let Some(duration) = duration_ns_units {
            payload.extend(float_element(&[0x44, 0x89], duration));
        }
        payload.extend(uint_element(&[0x73, 0xC5], 1));
        element(&[0x15, 0x49, 0xA9, 0x66], &payload)
    }

    fn video_track_entry(codec_id: &str, width: u64, height: u64) -> Vec<u8> {
        let video = [uint_element(&[0xB0], width), uint_element(&[0xBA], height)].concat();
        let mut payload = uint_element(&[0xD7], 1);
        payload.extend(uint_element(&[0x83], 1));
        payload.extend(string_element(&[0x86], codec_id));
        payload.extend(element(&[0xE0], &video));
        element(&[0xAE], &payload)
    }

    fn segment(children: &[Vec<u8>]) -> Vec<u8> {
        let body: Vec<u8> = children.iter().flatten().copied().collect();
        element(&[0x18, 0x53, 0x80, 0x67], &body)
    }

    fn build(
        doc_type: &str,
        duration: Option<f64>,
        codec: &str,
        width: u64,
        height: u64,
    ) -> Vec<u8> {
        let mut out = ebml_header(doc_type);
        let tracks = element(
            &[0x16, 0x54, 0xAE, 0x6B],
            &video_track_entry(codec, width, height),
        );
        out.extend(segment(&[info_element(duration), tracks]));
        out
    }

    fn open(path: &Path) -> OpenedFile {
        open_media(&path.to_string_lossy(), 64 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_mkv_video_fields() {
        let bytes = build("matroska", Some(5000.0), "V_MPEG4/ISO/AVC", 1280, 720);
        let path = write_temp("a.mkv", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, "mkv", &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "mkv");
        assert_eq!(probe.duration, Some(5.0));
        assert_eq!(probe.width, Some(1280));
        assert_eq!(probe.height, Some(720));
        assert_eq!(probe.container, "ebml");
        assert_eq!(probe.video_codec.as_deref(), Some("h264"));
        assert!(!probe.has_embedded_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn parses_webm_vp9() {
        let bytes = build("webm", Some(4000.0), "V_VP9", 640, 360);
        let path = write_temp("a.webm", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, "webm", &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "webm");
        assert_eq!(probe.duration, Some(4.0));
        assert_eq!(probe.width, Some(640));
        assert_eq!(probe.height, Some(360));
        assert_eq!(probe.video_codec.as_deref(), Some("vp9"));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn missing_duration_or_video_track_stays_null() {
        let mut out = ebml_header("matroska");
        out.extend(segment(&[info_element(None)]));
        let path = write_temp("noduration.mkv", &out);
        let mut file = open(&path);
        let probe = probe_video(&mut file, "mkv", &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, None);
        assert_eq!(probe.width, None);
        assert_eq!(probe.video_codec, None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn cluster_is_skipped_and_unknown_codec_is_null() {
        let mut out = ebml_header("matroska");
        let tracks = element(
            &[0x16, 0x54, 0xAE, 0x6B],
            &video_track_entry("V_UNKNOWN", 320, 240),
        );
        let cluster = element(&[0x1F, 0x43, 0xB6, 0x75], &vec![0u8; 2048]);
        // Cluster 放在 Info 与 Tracks 之间：解析器必须按声明长度跳过它再读 Tracks。
        out.extend(segment(&[info_element(Some(1000.0)), cluster, tracks]));
        let path = write_temp("cluster.mkv", &out);
        let mut file = open(&path);
        let probe = probe_video(&mut file, "mkv", &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, Some(1.0));
        assert_eq!(probe.width, Some(320));
        assert_eq!(probe.video_codec, None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn missing_ebml_header_fails_to_parse() {
        let path = write_temp("bad.mkv", b"not an ebml file");
        let mut file = open(&path);
        let error = probe_video(&mut file, "mkv", &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
