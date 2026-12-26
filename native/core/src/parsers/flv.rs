//! FLV：时长来自 `onMetaData` 脚本标签（`duration` / `width` / `height` /
//! `videocodecid`），没有可用元数据时退回"最后一个音视频标签的时间戳 / 1000"。
//! 编码优先取第一条视频标签的 codec id，其次取元数据 `videocodecid`；宽高只来自元数据
//! （不解析 AVC/HEVC 的 SPS），缺失为 `null`。容器族名记为 `flv`。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::{MAX_FLV_SCRIPT_BYTES, MAX_PARSE_ITERATIONS};
use crate::path_guard::OpenedFile;

use super::VideoProbe;

const TAG_AUDIO: u8 = 8;
const TAG_VIDEO: u8 = 9;
const TAG_SCRIPT: u8 = 18;

#[derive(Default)]
struct FlvMetadata {
    duration: Option<f64>,
    width: Option<u32>,
    height: Option<u32>,
    videocodecid: Option<u32>,
}

pub fn probe_video(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<VideoProbe> {
    let len = file.len();
    let mut header = [0u8; 9];
    if file.read_up_to_at(0, &mut header)? < 9 || &header[..3] != b"FLV" {
        return Err(KernelError::parse_failed("missing FLV header"));
    }
    if header[3] != 1 {
        return Err(KernelError::parse_failed(format!(
            "unsupported FLV version {}",
            header[3]
        )));
    }
    let data_offset = u64::from(u32::from_be_bytes([
        header[5], header[6], header[7], header[8],
    ]));
    if data_offset < 9 || data_offset + 4 > len {
        return Err(KernelError::parse_failed("invalid FLV header size"));
    }
    // FLV 头之后先有一个 PreviousTagSize0（4 字节）。
    let mut pos = data_offset + 4;
    let mut metadata = FlvMetadata::default();
    let mut metadata_seen = false;
    let mut first_video_codec: Option<u32> = None;
    let mut max_timestamp: u32 = 0;
    let mut iterations = 0u32;
    while pos + 11 <= len {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let mut tag_header = [0u8; 11];
        if file.read_up_to_at(pos, &mut tag_header)? < 11 {
            break;
        }
        let tag_type = tag_header[0];
        let data_size = u64::from(u32::from_be_bytes([
            0,
            tag_header[1],
            tag_header[2],
            tag_header[3],
        ]));
        let timestamp = (u32::from(tag_header[7]) << 24)
            | (u32::from(tag_header[4]) << 16)
            | (u32::from(tag_header[5]) << 8)
            | u32::from(tag_header[6]);
        let data_start = pos + 11;
        let Some(data_end) = data_start.checked_add(data_size) else {
            break;
        };
        if data_end > len {
            break;
        }
        if tag_type == TAG_AUDIO || tag_type == TAG_VIDEO {
            max_timestamp = max_timestamp.max(timestamp);
        }
        if tag_type == TAG_SCRIPT
            && !metadata_seen
            && data_size > 0
            && data_size <= MAX_FLV_SCRIPT_BYTES
        {
            let mut data = vec![0u8; data_size as usize];
            let read = file.read_up_to_at(data_start, &mut data)?;
            data.truncate(read);
            if let Some(parsed) = parse_script_data(&data) {
                metadata = parsed;
                metadata_seen = true;
            }
        } else if tag_type == TAG_VIDEO && first_video_codec.is_none() && data_size > 0 {
            let mut first = [0u8; 1];
            if file.read_up_to_at(data_start, &mut first)? == 1 {
                first_video_codec = Some(u32::from(first[0] & 0x0F));
            }
        }
        let complete = metadata_seen
            && metadata.duration.is_some()
            && metadata.width.is_some()
            && metadata.height.is_some()
            && (metadata.videocodecid.is_some() || first_video_codec.is_some());
        if complete {
            break;
        }
        let Some(next) = data_end.checked_add(4) else {
            break;
        };
        if next <= pos || next > len {
            break;
        }
        pos = next;
    }
    let duration = metadata
        .duration
        .filter(|value| value.is_finite() && *value > 0.0)
        .or_else(|| (max_timestamp > 0).then(|| f64::from(max_timestamp) / 1000.0));
    let width = metadata.width.filter(|value| *value > 0);
    let height = metadata.height.filter(|value| *value > 0);
    let video_codec = first_video_codec
        .or(metadata.videocodecid)
        .and_then(codec_from_id);
    Ok(VideoProbe {
        format: "flv",
        duration,
        width,
        height,
        container: "flv",
        video_codec,
        has_embedded_cover: false,
    })
}

fn codec_from_id(codec_id: u32) -> Option<String> {
    let name = match codec_id {
        1 => "jpeg",
        2 => "h263",
        3 => "screen",
        4 => "vp6",
        5 => "vp6a",
        6 => "screen2",
        7 => "h264",
        12 => "hevc",
        _ => return None,
    };
    Some(name.to_string())
}

fn amf0_read_string(data: &[u8], pos: &mut usize) -> Option<String> {
    let length_bytes = data.get(*pos..pos.checked_add(2)?)?;
    let length = usize::from(u16::from_be_bytes([length_bytes[0], length_bytes[1]]));
    *pos += 2;
    let bytes = data.get(*pos..pos.checked_add(length)?)?;
    *pos += length;
    Some(String::from_utf8_lossy(bytes).into_owned())
}

fn amf0_read_f64(data: &[u8], pos: &mut usize) -> Option<f64> {
    let bytes = data.get(*pos..pos.checked_add(8)?)?;
    *pos += 8;
    Some(f64::from_be_bytes([
        bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
    ]))
}

fn skip_bytes(data: &[u8], pos: &mut usize, count: usize) -> Option<()> {
    let end = pos.checked_add(count)?;
    if end > data.len() {
        return None;
    }
    *pos = end;
    Some(())
}

fn amf0_skip_value(data: &[u8], pos: &mut usize, depth: u32) -> Option<()> {
    let marker = *data.get(*pos)?;
    *pos += 1;
    amf0_skip_payload(data, pos, marker, depth)
}

fn amf0_skip_payload(data: &[u8], pos: &mut usize, marker: u8, depth: u32) -> Option<()> {
    if depth > 8 {
        return None;
    }
    match marker {
        0 => skip_bytes(data, pos, 8),
        1 => skip_bytes(data, pos, 1),
        2 => {
            amf0_read_string(data, pos)?;
            Some(())
        }
        3 => amf0_read_pairs(data, pos, None, depth + 1),
        5 | 6 => Some(()),
        8 => {
            skip_bytes(data, pos, 4)?;
            amf0_read_pairs(data, pos, None, depth + 1)
        }
        10 => {
            let count = read_u32(data, pos)? as usize;
            if count > 4096 {
                return None;
            }
            for _ in 0..count {
                amf0_skip_value(data, pos, depth + 1)?;
            }
            Some(())
        }
        11 => skip_bytes(data, pos, 10),
        12 => {
            let length = read_u32(data, pos)? as usize;
            skip_bytes(data, pos, length)
        }
        _ => None,
    }
}

fn read_u32(data: &[u8], pos: &mut usize) -> Option<u32> {
    let bytes = data.get(*pos..pos.checked_add(4)?)?;
    *pos += 4;
    Some(u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]))
}

fn amf0_read_pairs(
    data: &[u8],
    pos: &mut usize,
    mut metadata: Option<&mut FlvMetadata>,
    depth: u32,
) -> Option<()> {
    if depth > 8 {
        return None;
    }
    loop {
        let marker_bytes = data.get(*pos..pos.checked_add(3)?)?;
        if marker_bytes == [0, 0, 9] {
            *pos += 3;
            return Some(());
        }
        let key = amf0_read_string(data, pos)?;
        let marker = *data.get(*pos)?;
        if marker == 0 {
            *pos += 1;
            let number = amf0_read_f64(data, pos)?;
            if let Some(meta) = metadata.as_deref_mut() {
                match key.as_str() {
                    "duration" => meta.duration = Some(number),
                    "width" if number > 0.0 && number <= 100_000.0 => {
                        meta.width = Some(number as u32);
                    }
                    "height" if number > 0.0 && number <= 100_000.0 => {
                        meta.height = Some(number as u32);
                    }
                    "videocodecid" if number >= 0.0 && number <= f64::from(u32::MAX) => {
                        meta.videocodecid = Some(number as u32);
                    }
                    _ => {}
                }
            }
        } else {
            amf0_skip_payload(data, pos, marker, depth + 1)?;
        }
    }
}

/// 解析 `onMetaData` 脚本标签的数据区；不是 `onMetaData` 或结构不完整时返回 `None`。
fn parse_script_data(data: &[u8]) -> Option<FlvMetadata> {
    let mut pos = 0usize;
    let marker = *data.get(pos)?;
    if marker != 2 {
        return None;
    }
    pos += 1;
    let name = amf0_read_string(data, &mut pos)?;
    if name != "onMetaData" {
        return None;
    }
    let marker = *data.get(pos)?;
    pos += 1;
    if marker == 8 {
        skip_bytes(data, &mut pos, 4)?;
    } else if marker != 3 {
        return None;
    }
    let mut metadata = FlvMetadata::default();
    amf0_read_pairs(data, &mut pos, Some(&mut metadata), 0)?;
    Some(metadata)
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
            "cubby-kernel-flv-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn amf_string(text: &str) -> Vec<u8> {
        let mut out = (text.len() as u16).to_be_bytes().to_vec();
        out.extend_from_slice(text.as_bytes());
        out
    }

    fn amf_number(value: f64) -> Vec<u8> {
        let mut out = vec![0u8];
        out.extend_from_slice(&value.to_be_bytes());
        out
    }

    fn on_metadata(entries: &[(&str, f64)]) -> Vec<u8> {
        let mut out = vec![2u8];
        out.extend_from_slice(&amf_string("onMetaData"));
        out.push(8); // ECMA array
        out.extend_from_slice(&(entries.len() as u32).to_be_bytes());
        for (key, value) in entries {
            out.extend_from_slice(&amf_string(key));
            out.extend_from_slice(&amf_number(*value));
        }
        out.extend_from_slice(&[0, 0, 9]);
        out
    }

    fn tag(tag_type: u8, timestamp: u32, data: &[u8]) -> Vec<u8> {
        let mut out = vec![tag_type];
        out.extend_from_slice(&(data.len() as u32).to_be_bytes()[1..]);
        out.push(((timestamp >> 16) & 0xFF) as u8);
        out.push(((timestamp >> 8) & 0xFF) as u8);
        out.push((timestamp & 0xFF) as u8);
        out.push(((timestamp >> 24) & 0xFF) as u8);
        out.extend_from_slice(&[0, 0, 0]); // stream id
        out.extend_from_slice(data);
        out.extend_from_slice(&((11 + data.len()) as u32).to_be_bytes());
        out
    }

    fn flv(tags: &[Vec<u8>]) -> Vec<u8> {
        let mut out = b"FLV".to_vec();
        out.push(1);
        out.push(0x05); // audio + video
        out.extend_from_slice(&9u32.to_be_bytes());
        out.extend_from_slice(&0u32.to_be_bytes()); // PreviousTagSize0
        for item in tags {
            out.extend_from_slice(item);
        }
        out
    }

    fn open(path: &Path) -> OpenedFile {
        open_media(&path.to_string_lossy(), 64 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_metadata_width_height_and_codec() {
        let metadata = on_metadata(&[
            ("duration", 6.0),
            ("width", 1920.0),
            ("height", 1080.0),
            ("videocodecid", 7.0),
        ]);
        let bytes = flv(&[
            tag(TAG_SCRIPT, 0, &metadata),
            tag(TAG_VIDEO, 0, &[0x17, 0x00, 0x00, 0x00, 0x00]),
            tag(TAG_AUDIO, 40, &[0xAF, 0x00]),
        ]);
        let path = write_temp("meta.flv", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "flv");
        assert_eq!(probe.duration, Some(6.0));
        assert_eq!(probe.width, Some(1920));
        assert_eq!(probe.height, Some(1080));
        assert_eq!(probe.container, "flv");
        assert_eq!(probe.video_codec.as_deref(), Some("h264"));
        assert!(!probe.has_embedded_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn missing_metadata_falls_back_to_tag_timestamps_and_first_video_codec() {
        let bytes = flv(&[
            tag(TAG_VIDEO, 0, &[0x12, 0x00, 0x00]),
            tag(TAG_AUDIO, 2500, &[0xAF, 0x00]),
        ]);
        let path = write_temp("notags.flv", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, Some(2.5));
        assert_eq!(probe.width, None);
        assert_eq!(probe.height, None);
        assert_eq!(probe.video_codec.as_deref(), Some("h263"));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn script_tag_that_is_not_on_metadata_is_ignored() {
        let mut other = vec![2u8];
        other.extend_from_slice(&amf_string("onTextData"));
        other.push(3);
        other.extend_from_slice(&[0, 0, 9]);
        let bytes = flv(&[tag(TAG_SCRIPT, 0, &other), tag(TAG_VIDEO, 1000, &[0x17])]);
        let path = write_temp("other.flv", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, Some(1.0));
        assert_eq!(probe.video_codec.as_deref(), Some("h264"));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn non_flv_input_fails_to_parse() {
        let path = write_temp("bad.flv", b"not an flv file");
        let mut file = open(&path);
        let error = probe_video(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
