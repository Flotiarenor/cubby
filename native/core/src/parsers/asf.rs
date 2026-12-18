//! ASF（Advanced Systems Format）：`.wma` 的标签与时长、`.wmv` 的视频信息。
//!
//! 只按对象 GUID 读取需要的对象，其余按声明长度跳过：
//! - File Properties：Play Duration（100ns 单位）与 Preroll（毫秒）→ 时长 =
//!   `play_duration / 1e7 - preroll / 1000`（协议里 Play Duration 包含 preroll）；
//! - Stream Properties：视频轨的 `BITMAPINFOHEADER` → 宽 / 高 / 编码四字码；
//! - Content Description：Title / Author → 标题 / 艺术家；
//! - Extended Content Description、Header Extension 里的 Metadata / Metadata Library：
//!   `WM/AlbumTitle`、`WM/AlbumArtist`、`WM/TrackNumber`（另有 `WM/Track` 的 0 基值 +1）
//!   → 专辑 / 专辑艺术家 / 曲目号。
//!
//! 标签原语都是 UTF-16LE；`.wma` / `.wmv` 不在 `parsers.embedded_cover` 里，
//! `has_cover` / `has_embedded_cover` 恒为 `false`。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::{MAX_ASF_DEPTH, MAX_ASF_DESCRIPTOR_BYTES, MAX_PARSE_ITERATIONS};
use crate::path_guard::OpenedFile;

use super::{AudioProbe, AudioTags, VideoProbe, clean_text, parse_track_number};

const GUID_HEADER: [u8; 16] = [
    0x30, 0x26, 0xB2, 0x75, 0x8E, 0x66, 0xCF, 0x11, 0xA6, 0xD9, 0x00, 0xAA, 0x00, 0x62, 0xCE, 0x6C,
];
const GUID_FILE_PROPERTIES: [u8; 16] = [
    0xA1, 0xDC, 0xAB, 0x8C, 0x47, 0xA9, 0xCF, 0x11, 0x8E, 0xE4, 0x00, 0xC0, 0x0C, 0x20, 0x53, 0x65,
];
const GUID_STREAM_PROPERTIES: [u8; 16] = [
    0x91, 0x07, 0xDC, 0xB7, 0xB7, 0xA9, 0xCF, 0x11, 0x8E, 0xE6, 0x00, 0xC0, 0x0C, 0x20, 0x53, 0x65,
];
const GUID_CONTENT_DESCRIPTION: [u8; 16] = [
    0x33, 0x26, 0xB2, 0x75, 0x8E, 0x66, 0xCF, 0x11, 0xA6, 0xD9, 0x00, 0xAA, 0x00, 0x62, 0xCE, 0x6C,
];
const GUID_EXTENDED_CONTENT_DESCRIPTION: [u8; 16] = [
    0x40, 0xA4, 0xD0, 0xD2, 0x07, 0xE3, 0xD2, 0x11, 0x97, 0xF0, 0x00, 0xA0, 0xC9, 0x5E, 0xA8, 0x50,
];
const GUID_HEADER_EXTENSION: [u8; 16] = [
    0xB5, 0x03, 0xBF, 0x5F, 0x2E, 0xA9, 0xCF, 0x11, 0x8E, 0xE3, 0x00, 0xC0, 0x0C, 0x20, 0x53, 0x65,
];
const GUID_METADATA: [u8; 16] = [
    0xEA, 0xCB, 0xF8, 0xC5, 0xAF, 0x5B, 0x77, 0x48, 0x84, 0x67, 0xAA, 0x8C, 0x44, 0xFA, 0x4C, 0xCA,
];
const GUID_METADATA_LIBRARY: [u8; 16] = [
    0x94, 0x1C, 0x23, 0x44, 0x98, 0x94, 0xD1, 0x49, 0xA1, 0x41, 0x1D, 0x13, 0x4E, 0x45, 0x70, 0x54,
];
const GUID_VIDEO_MEDIA: [u8; 16] = [
    0xC0, 0xEF, 0x19, 0xBC, 0x4D, 0x5B, 0xCF, 0x11, 0xA8, 0xFD, 0x00, 0x80, 0x5F, 0x5C, 0x44, 0x2B,
];

struct AsfVideo {
    width: Option<u32>,
    height: Option<u32>,
    codec: Option<String>,
}

struct AsfInfo {
    duration: Option<f64>,
    video: Option<AsfVideo>,
    tags: AudioTags,
}

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let info = parse_asf(file, cancel)?;
    Ok(AudioProbe {
        format: "wma",
        tags: info.tags,
        duration: info.duration,
        has_cover: false,
    })
}

pub fn probe_video(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<VideoProbe> {
    let info = parse_asf(file, cancel)?;
    let video = info.video;
    Ok(VideoProbe {
        format: "wmv",
        duration: info.duration,
        width: video.as_ref().and_then(|stream| stream.width),
        height: video.as_ref().and_then(|stream| stream.height),
        container: "asf",
        video_codec: video.and_then(|stream| stream.codec),
        has_embedded_cover: false,
    })
}

fn parse_asf(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AsfInfo> {
    let len = file.len();
    if len < 30 {
        return Err(KernelError::parse_failed("truncated ASF header"));
    }
    let mut header = [0u8; 30];
    file.read_exact_at(0, &mut header)?;
    if !guid_eq(&header[..16], &GUID_HEADER) {
        return Err(KernelError::parse_failed("missing ASF header object"));
    }
    let header_size = u64::from_le_bytes([
        header[16], header[17], header[18], header[19], header[20], header[21], header[22],
        header[23],
    ]);
    if header_size < 30 || header_size > len {
        return Err(KernelError::parse_failed("invalid ASF header object size"));
    }
    let mut info = AsfInfo {
        duration: None,
        video: None,
        tags: AudioTags::default(),
    };
    parse_objects(file, 30, header_size, &mut info, 0, cancel)?;
    Ok(info)
}

fn guid_eq(guid: &[u8], expected: &[u8; 16]) -> bool {
    guid == expected.as_slice()
}

fn u16_at(data: &[u8], start: usize) -> Option<u16> {
    let bytes = data.get(start..start.checked_add(2)?)?;
    Some(u16::from_le_bytes([bytes[0], bytes[1]]))
}

fn u32_at(data: &[u8], start: usize) -> Option<u32> {
    let bytes = data.get(start..start.checked_add(4)?)?;
    Some(u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]))
}

fn u64_at(data: &[u8], start: usize) -> Option<u64> {
    let bytes = data.get(start..start.checked_add(8)?)?;
    Some(u64::from_le_bytes([
        bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
    ]))
}

fn decode_utf16le(bytes: &[u8]) -> Option<String> {
    let mut units = Vec::with_capacity(bytes.len() / 2);
    let mut index = 0usize;
    while index + 1 < bytes.len() {
        units.push(u16::from_le_bytes([bytes[index], bytes[index + 1]]));
        index += 2;
    }
    clean_text(String::from_utf16_lossy(&units))
}

fn parse_objects(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    info: &mut AsfInfo,
    depth: u32,
    cancel: &CancelToken,
) -> KernelResult<()> {
    if depth > MAX_ASF_DEPTH {
        return Ok(());
    }
    let mut pos = start;
    let mut iterations = 0u32;
    while pos + 24 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let mut object_header = [0u8; 24];
        if file.read_up_to_at(pos, &mut object_header)? < 24 {
            break;
        }
        let size = u64::from_le_bytes([
            object_header[16],
            object_header[17],
            object_header[18],
            object_header[19],
            object_header[20],
            object_header[21],
            object_header[22],
            object_header[23],
        ]);
        if size < 24 {
            break;
        }
        let Some(object_end) = pos.checked_add(size) else {
            break;
        };
        if object_end > end {
            break;
        }
        let payload_start = pos + 24;
        let payload_len = size - 24;
        let guid = &object_header[..16];
        if guid_eq(guid, &GUID_FILE_PROPERTIES) {
            parse_file_properties(file, payload_start, info)?;
        } else if guid_eq(guid, &GUID_STREAM_PROPERTIES) {
            parse_stream_properties(file, payload_start, payload_len, info)?;
        } else if guid_eq(guid, &GUID_CONTENT_DESCRIPTION) {
            if payload_len <= MAX_ASF_DESCRIPTOR_BYTES {
                let data = file.read_range(
                    payload_start,
                    payload_len,
                    MAX_ASF_DESCRIPTOR_BYTES,
                    "ASF content description",
                )?;
                parse_content_description(&data, &mut info.tags);
            }
        } else if guid_eq(guid, &GUID_EXTENDED_CONTENT_DESCRIPTION) {
            if payload_len <= MAX_ASF_DESCRIPTOR_BYTES {
                let data = file.read_range(
                    payload_start,
                    payload_len,
                    MAX_ASF_DESCRIPTOR_BYTES,
                    "ASF extended content description",
                )?;
                parse_extended_content_description(&data, &mut info.tags);
            }
        } else if guid_eq(guid, &GUID_HEADER_EXTENSION) {
            if payload_len >= 22 {
                let mut head = [0u8; 22];
                file.read_exact_at(payload_start, &mut head)?;
                let extension_size = u64::from(u32_at(&head, 18).unwrap_or(0));
                let extension_start = payload_start + 22;
                let extension_end = extension_start
                    .saturating_add(extension_size)
                    .min(object_end);
                parse_objects(
                    file,
                    extension_start,
                    extension_end,
                    info,
                    depth + 1,
                    cancel,
                )?;
            }
        } else if guid_eq(guid, &GUID_METADATA) {
            if payload_len <= MAX_ASF_DESCRIPTOR_BYTES {
                let data = file.read_range(
                    payload_start,
                    payload_len,
                    MAX_ASF_DESCRIPTOR_BYTES,
                    "ASF metadata object",
                )?;
                parse_metadata_object(&data, &mut info.tags);
            }
        } else if guid_eq(guid, &GUID_METADATA_LIBRARY) && payload_len <= MAX_ASF_DESCRIPTOR_BYTES {
            let data = file.read_range(
                payload_start,
                payload_len,
                MAX_ASF_DESCRIPTOR_BYTES,
                "ASF metadata library object",
            )?;
            parse_metadata_library_object(&data, &mut info.tags);
        }
        pos = object_end;
    }
    Ok(())
}

fn parse_file_properties(
    file: &mut OpenedFile,
    payload_start: u64,
    info: &mut AsfInfo,
) -> KernelResult<()> {
    let mut data = [0u8; 80];
    let read = file.read_up_to_at(payload_start, &mut data)?;
    if read < 64 {
        return Ok(());
    }
    let play_duration = u64_at(&data, 40).unwrap_or(0);
    let preroll = u64_at(&data, 56).unwrap_or(0);
    if play_duration == 0 {
        return Ok(());
    }
    let seconds = play_duration as f64 / 10_000_000.0 - preroll as f64 / 1000.0;
    if seconds.is_finite() && seconds > 0.0 {
        info.duration = Some(seconds);
    }
    Ok(())
}

fn codec_from_fourcc(fourcc: &[u8]) -> Option<String> {
    let mut lower = [0u8; 4];
    for (slot, byte) in lower.iter_mut().zip(fourcc.iter()) {
        *slot = byte.to_ascii_lowercase();
    }
    let name = match &lower {
        b"wmv3" => "wmv3",
        b"wvc1" => "vc1",
        b"wmv1" => "wmv1",
        b"wmv2" => "wmv2",
        b"mp43" | b"mp4s" | b"mp42" => "mpeg4",
        b"h264" | b"x264" | b"avc1" => "h264",
        b"hevc" | b"h265" => "hevc",
        b"mjpg" => "mjpeg",
        _ => return None,
    };
    Some(name.to_string())
}

fn parse_stream_properties(
    file: &mut OpenedFile,
    payload_start: u64,
    payload_len: u64,
    info: &mut AsfInfo,
) -> KernelResult<()> {
    if info.video.is_some() || payload_len < 54 {
        return Ok(());
    }
    let read_len = payload_len.min(54 + 256);
    let mut data = vec![0u8; read_len as usize];
    let read = file.read_up_to_at(payload_start, &mut data)?;
    data.truncate(read);
    if data.len() < 54 {
        return Ok(());
    }
    let mut stream_type = [0u8; 16];
    stream_type.copy_from_slice(&data[..16]);
    if !guid_eq(&stream_type, &GUID_VIDEO_MEDIA) {
        return Ok(());
    }
    let type_specific_len = u32_at(&data, 40).unwrap_or(0) as usize;
    let type_start = 54usize;
    if type_specific_len < 20 || data.len() < type_start + 20 {
        return Ok(());
    }
    let format = &data[type_start..type_start + 20];
    let width = i32::from_le_bytes([format[4], format[5], format[6], format[7]]);
    let height = i32::from_le_bytes([format[8], format[9], format[10], format[11]]);
    let codec = codec_from_fourcc(&format[16..20]);
    info.video = Some(AsfVideo {
        width: (width > 0).then_some(width as u32),
        height: (height != 0).then_some(height.unsigned_abs()),
        codec,
    });
    Ok(())
}

fn parse_content_description(data: &[u8], tags: &mut AudioTags) {
    let Some(title_len) = u16_at(data, 0).map(usize::from) else {
        return;
    };
    let Some(author_len) = u16_at(data, 2).map(usize::from) else {
        return;
    };
    let mut pos = 10usize;
    let Some(title_end) = pos.checked_add(title_len) else {
        return;
    };
    if let Some(title) = data.get(pos..title_end).and_then(decode_utf16le) {
        if tags.title.is_none() {
            tags.title = Some(title);
        }
    }
    pos = title_end;
    let Some(author_end) = pos.checked_add(author_len) else {
        return;
    };
    if let Some(author) = data.get(pos..author_end).and_then(decode_utf16le) {
        if tags.artist.is_none() {
            tags.artist = Some(author);
        }
    }
}

#[derive(Clone)]
enum AsfValue {
    Text(String),
    Number(u32),
}

fn assign_attribute(tags: &mut AudioTags, name: &str, value: AsfValue) {
    let name_upper = name.trim().to_ascii_uppercase();
    match name_upper.as_str() {
        "WM/ALBUMTITLE" => {
            if tags.album.is_none() {
                if let AsfValue::Text(text) = value {
                    tags.album = Some(text);
                }
            }
        }
        "WM/ALBUMARTIST" => {
            if tags.album_artist.is_none() {
                if let AsfValue::Text(text) = value {
                    tags.album_artist = Some(text);
                }
            }
        }
        "WM/TRACKNUMBER" => {
            if tags.track.is_none() {
                tags.track = match value {
                    AsfValue::Text(text) => parse_track_number(&text),
                    AsfValue::Number(number) => Some(number),
                };
            }
        }
        "WM/TRACK" if tags.track.is_none() => {
            if let AsfValue::Number(number) = value {
                tags.track = number.checked_add(1);
            }
        }
        _ => {}
    }
}

fn decode_attribute_value(data_type: u16, value: &[u8]) -> Option<AsfValue> {
    match data_type {
        0 => decode_utf16le(value).map(AsfValue::Text),
        2 | 3 => u32_at(value, 0).map(AsfValue::Number),
        5 => u16_at(value, 0).map(|number| AsfValue::Number(u32::from(number))),
        4 => u64_at(value, 0).map(|number| AsfValue::Number(number as u32)),
        _ => None,
    }
}

fn parse_extended_content_description(data: &[u8], tags: &mut AudioTags) {
    let Some(count) = u16_at(data, 0) else {
        return;
    };
    let mut pos = 2usize;
    for _ in 0..count {
        let Some(name_len) = u16_at(data, pos).map(usize::from) else {
            break;
        };
        pos += 2;
        let Some(name_end) = pos.checked_add(name_len) else {
            break;
        };
        let Some(name) = data.get(pos..name_end).and_then(decode_utf16le) else {
            break;
        };
        pos = name_end;
        let Some(data_type) = u16_at(data, pos) else {
            break;
        };
        let Some(value_len) = u16_at(data, pos + 2).map(usize::from) else {
            break;
        };
        pos += 4;
        let Some(value_end) = pos.checked_add(value_len) else {
            break;
        };
        let Some(value) = data.get(pos..value_end) else {
            break;
        };
        pos = value_end;
        if let Some(decoded) = decode_attribute_value(data_type, value) {
            assign_attribute(tags, &name, decoded);
        }
    }
}

fn parse_metadata_records(data: &[u8], tags: &mut AudioTags) {
    let Some(count) = u16_at(data, 0) else {
        return;
    };
    let mut pos = 2usize;
    for _ in 0..count {
        // Metadata Object：Reserved(2) + Stream Number(2)；
        // Metadata Library Object：Language List Index(2) + Stream Number(2)。
        pos += 2;
        if u16_at(data, pos).is_none() {
            break;
        }
        pos += 2;
        let Some(name_len) = u16_at(data, pos).map(usize::from) else {
            break;
        };
        let Some(data_type) = u16_at(data, pos + 2) else {
            break;
        };
        let Some(value_len) = u32_at(data, pos + 4).map(|value| value as usize) else {
            break;
        };
        pos += 8;
        let Some(name_end) = pos.checked_add(name_len) else {
            break;
        };
        let Some(name) = data.get(pos..name_end).and_then(decode_utf16le) else {
            break;
        };
        pos = name_end;
        let Some(value_end) = pos.checked_add(value_len) else {
            break;
        };
        let Some(value) = data.get(pos..value_end) else {
            break;
        };
        pos = value_end;
        if let Some(decoded) = decode_attribute_value(data_type, value) {
            assign_attribute(tags, &name, decoded);
        }
    }
}

fn parse_metadata_object(data: &[u8], tags: &mut AudioTags) {
    parse_metadata_records(data, tags);
}

fn parse_metadata_library_object(data: &[u8], tags: &mut AudioTags) {
    parse_metadata_records(data, tags);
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
            "cubby-kernel-asf-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn object(guid: &[u8; 16], payload: &[u8]) -> Vec<u8> {
        let mut out = guid.to_vec();
        out.extend_from_slice(&((24 + payload.len()) as u64).to_le_bytes());
        out.extend_from_slice(payload);
        out
    }

    fn header_object(children: &[Vec<u8>]) -> Vec<u8> {
        let body: Vec<u8> = children.iter().flatten().copied().collect();
        let mut payload = Vec::new();
        payload.extend_from_slice(&2u32.to_le_bytes()); // object count（解析不依赖，写实际数量）
        payload[..4].copy_from_slice(&(children.len() as u32).to_le_bytes());
        payload.extend_from_slice(&[0x01, 0x02]);
        payload.extend_from_slice(&body);
        object(&GUID_HEADER, &payload)
    }

    fn file_properties(play_duration: u64, preroll: u64) -> Vec<u8> {
        let mut payload = vec![0u8; 80];
        payload[40..48].copy_from_slice(&play_duration.to_le_bytes());
        payload[56..64].copy_from_slice(&preroll.to_le_bytes());
        object(&GUID_FILE_PROPERTIES, &payload)
    }

    fn utf16le(text: &str) -> Vec<u8> {
        let mut out = Vec::new();
        for unit in text.encode_utf16() {
            out.extend_from_slice(&unit.to_le_bytes());
        }
        out.push(0);
        out.push(0);
        out
    }

    fn content_description(title: &str, author: &str) -> Vec<u8> {
        let title_bytes = utf16le(title);
        let author_bytes = utf16le(author);
        let mut payload = Vec::new();
        payload.extend_from_slice(&(title_bytes.len() as u16).to_le_bytes());
        payload.extend_from_slice(&(author_bytes.len() as u16).to_le_bytes());
        payload.extend_from_slice(&0u16.to_le_bytes()); // copyright
        payload.extend_from_slice(&0u16.to_le_bytes()); // description
        payload.extend_from_slice(&0u16.to_le_bytes()); // rating
        payload.extend_from_slice(&title_bytes);
        payload.extend_from_slice(&author_bytes);
        object(&GUID_CONTENT_DESCRIPTION, &payload)
    }

    fn extended_content_description(entries: &[(&str, u16, Vec<u8>)]) -> Vec<u8> {
        let mut payload = Vec::new();
        payload.extend_from_slice(&(entries.len() as u16).to_le_bytes());
        for (name, data_type, value) in entries {
            let name_bytes = utf16le(name);
            payload.extend_from_slice(&(name_bytes.len() as u16).to_le_bytes());
            payload.extend_from_slice(&name_bytes);
            payload.extend_from_slice(&data_type.to_le_bytes());
            payload.extend_from_slice(&(value.len() as u16).to_le_bytes());
            payload.extend_from_slice(value);
        }
        object(&GUID_EXTENDED_CONTENT_DESCRIPTION, &payload)
    }

    fn video_stream_properties(width: i32, height: i32, fourcc: &[u8; 4]) -> Vec<u8> {
        let mut type_specific = vec![0u8; 40];
        type_specific[0..4].copy_from_slice(&40u32.to_le_bytes());
        type_specific[4..8].copy_from_slice(&width.to_le_bytes());
        type_specific[8..12].copy_from_slice(&height.to_le_bytes());
        type_specific[12..14].copy_from_slice(&1u16.to_le_bytes());
        type_specific[14..16].copy_from_slice(&24u16.to_le_bytes());
        type_specific[16..20].copy_from_slice(fourcc);
        let mut payload = Vec::new();
        payload.extend_from_slice(&GUID_VIDEO_MEDIA);
        payload.extend_from_slice(&[0u8; 16]); // error correction GUID
        payload.extend_from_slice(&0u64.to_le_bytes()); // time offset
        payload.extend_from_slice(&(type_specific.len() as u32).to_le_bytes());
        payload.extend_from_slice(&0u32.to_le_bytes()); // error correction data length
        payload.extend_from_slice(&0u16.to_le_bytes()); // flags
        payload.extend_from_slice(&0u32.to_le_bytes()); // reserved
        payload.extend_from_slice(&type_specific);
        object(&GUID_STREAM_PROPERTIES, &payload)
    }

    fn wma_bytes() -> Vec<u8> {
        let track = 11u32.to_le_bytes().to_vec();
        header_object(&[
            file_properties(35_000_000, 500),
            content_description("Cubby Sample WMA", "Cubby"),
            extended_content_description(&[
                ("WM/AlbumTitle", 0, utf16le("Cubby Album")),
                ("WM/AlbumArtist", 0, utf16le("Cubby")),
                ("WM/TrackNumber", 3, track),
            ]),
        ])
    }

    fn wmv_bytes() -> Vec<u8> {
        header_object(&[
            file_properties(85_000_000, 500),
            video_stream_properties(1280, 720, b"WMV3"),
        ])
    }

    fn open(path: &Path) -> OpenedFile {
        open_media(&path.to_string_lossy(), 64 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_wma_tags_duration_cover_flag_false() {
        let path = write_temp("a.wma", &wma_bytes());
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "wma");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample WMA"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.album.as_deref(), Some("Cubby Album"));
        assert_eq!(probe.tags.album_artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.track, Some(11));
        assert_eq!(probe.duration, Some(3.0));
        assert!(!probe.has_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn parses_wmv_video_stream() {
        let path = write_temp("a.wmv", &wmv_bytes());
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "wmv");
        assert_eq!(probe.duration, Some(8.0));
        assert_eq!(probe.width, Some(1280));
        assert_eq!(probe.height, Some(720));
        assert_eq!(probe.container, "asf");
        assert_eq!(probe.video_codec.as_deref(), Some("wmv3"));
        assert!(!probe.has_embedded_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn header_extension_metadata_object_is_read() {
        let mut record = Vec::new();
        record.extend_from_slice(&0u16.to_le_bytes()); // reserved
        record.extend_from_slice(&1u16.to_le_bytes()); // stream number
        let name_bytes = utf16le("WM/AlbumTitle");
        record.extend_from_slice(&(name_bytes.len() as u16).to_le_bytes());
        record.extend_from_slice(&0u16.to_le_bytes()); // Unicode string
        let value = utf16le("Nested Album");
        record.extend_from_slice(&(value.len() as u32).to_le_bytes());
        record.extend_from_slice(&name_bytes);
        record.extend_from_slice(&value);
        let mut metadata = Vec::new();
        metadata.extend_from_slice(&1u16.to_le_bytes());
        metadata.extend_from_slice(&record);
        let metadata_object = object(&GUID_METADATA, &metadata);
        let mut extension = vec![0u8; 16];
        extension.extend_from_slice(&6u16.to_le_bytes());
        extension.extend_from_slice(&(metadata_object.len() as u32).to_le_bytes());
        extension.extend_from_slice(&metadata_object);
        let header_extension = object(&GUID_HEADER_EXTENSION, &extension);
        let header = header_object(&[
            file_properties(10_000_000, 0),
            content_description("Title", "Artist"),
            header_extension,
        ]);
        let path = write_temp("nested.wma", &header);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.album.as_deref(), Some("Nested Album"));
        assert_eq!(probe.duration, Some(1.0));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn missing_attributes_stay_null() {
        let header = header_object(&[
            file_properties(10_000_000, 0),
            content_description("Only Title", ""),
        ]);
        let path = write_temp("minimal.wma", &header);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.title.as_deref(), Some("Only Title"));
        assert_eq!(probe.tags.artist, None);
        assert_eq!(probe.tags.album, None);
        assert_eq!(probe.tags.album_artist, None);
        assert_eq!(probe.tags.track, None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn non_asf_input_fails_to_parse() {
        let path = write_temp("bad.wma", b"RIFF not asf container data");
        let mut file = open(&path);
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
