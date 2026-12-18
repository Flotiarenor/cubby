//! ID3v2（2.2 / 2.3 / 2.4）标签读取：文本帧、APIC 封面与 ID3v1 回退。
//!
//! 只处理需要的帧（`TIT2`/`TPE1`/`TALB`/`TPE2`/`TRCK`/`APIC` 及 v2.2 三字母名），
//! 文本解码覆盖 ISO-8859-1、UTF-16（带 BOM）、UTF-16BE、UTF-8。标签体读取上限见
//! `limits`；超过封面单块上限的 APIC 不复制像素，按"封面过大"记录，不阻塞标签解析。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::{
    MAX_COVER_BYTES, MAX_ID3V2_TAG_BYTES, MAX_PARSE_ITERATIONS, MAX_TEXT_FRAME_BYTES,
};
use crate::path_guard::OpenedFile;

use super::{AudioTags, CoverCollector, CoverPolicy, CoverState, clean_text};

/// ID3v2 标签头（10 字节）。
#[derive(Debug, Clone, Copy)]
struct TagHeader {
    major: u8,
    flags: u8,
    size: u32,
}

impl TagHeader {
    fn parse(bytes: &[u8]) -> Option<Self> {
        if bytes.len() < 10 || &bytes[..3] != b"ID3" {
            return None;
        }
        let size_bytes = &bytes[6..10];
        if size_bytes.iter().any(|byte| byte & 0x80 != 0) {
            return None;
        }
        let size = u32::from(size_bytes[0]) << 21
            | u32::from(size_bytes[1]) << 14
            | u32::from(size_bytes[2]) << 7
            | u32::from(size_bytes[3]);
        Some(Self {
            major: bytes[3],
            flags: bytes[5],
            size,
        })
    }

    fn footer_size(self) -> u64 {
        if self.major == 4 && self.flags & 0x10 != 0 {
            10
        } else {
            0
        }
    }

    /// 标签总字节数（头 + 体 + 尾部），用于定位音频数据起点。
    fn total_size(self) -> u64 {
        10 + u64::from(self.size) + self.footer_size()
    }
}

/// 一个 ID3v2 标签的解析结果。
pub struct Id3v2Result {
    pub tags: AudioTags,
    pub cover: CoverState,
    /// 标签在文件开头占用的字节数（含头与 v2.4 尾部）。
    pub total_size: u64,
}

fn ensure_supported_version(major: u8) -> KernelResult<()> {
    if (2..=4).contains(&major) {
        return Ok(());
    }
    Err(KernelError::parse_failed(format!(
        "unsupported ID3v2 major version {major}"
    )))
}

/// 读取文件偏移 0 处的 ID3v2 标签；文件不以 `ID3` 开头时返回 `Ok(None)`。
pub fn read_file_tag(
    file: &mut OpenedFile,
    policy: CoverPolicy,
    cancel: &CancelToken,
) -> KernelResult<Option<Id3v2Result>> {
    let mut header_bytes = [0u8; 10];
    let read = file.read_up_to_at(0, &mut header_bytes)?;
    if read < 10 || &header_bytes[..3] != b"ID3" {
        return Ok(None);
    }
    let header = TagHeader::parse(&header_bytes)
        .ok_or_else(|| KernelError::parse_failed("invalid ID3v2 header"))?;
    ensure_supported_version(header.major)?;
    if u64::from(header.size) > MAX_ID3V2_TAG_BYTES {
        return Err(KernelError::too_large(format!(
            "ID3v2 tag is {} bytes, exceeds the {MAX_ID3V2_TAG_BYTES}-byte limit",
            header.size
        )));
    }
    let total = header.total_size();
    let available = total.min(file.len());
    let body_len = available.saturating_sub(10);
    let body = if body_len > 0 {
        file.read_range(10, body_len, MAX_ID3V2_TAG_BYTES, "ID3v2 tag")?
    } else {
        Vec::new()
    };
    let parsed = parse_tag_body(header.major, header.flags, &body, policy, cancel)?;
    Ok(Some(Id3v2Result {
        tags: parsed.tags,
        cover: parsed.cover,
        total_size: total,
    }))
}

/// 从一段内存里的标签字节解析（WAV 的 `id3 ` 块等）。同样要求以 `ID3` 开头。
pub fn read_from_slice(
    bytes: &[u8],
    policy: CoverPolicy,
    cancel: &CancelToken,
) -> KernelResult<Option<Id3v2Result>> {
    let Some(header) = TagHeader::parse(bytes) else {
        return Ok(None);
    };
    ensure_supported_version(header.major)?;
    if u64::from(header.size) > MAX_ID3V2_TAG_BYTES {
        return Err(KernelError::too_large(format!(
            "ID3v2 tag is {} bytes, exceeds the {MAX_ID3V2_TAG_BYTES}-byte limit",
            header.size
        )));
    }
    let total = header.total_size();
    let body_end = (10usize.saturating_add(header.size as usize)).min(bytes.len());
    let body = &bytes[10.min(bytes.len())..body_end.max(10.min(bytes.len()))];
    let parsed = parse_tag_body(header.major, header.flags, body, policy, cancel)?;
    Ok(Some(Id3v2Result {
        tags: parsed.tags,
        cover: parsed.cover,
        total_size: total,
    }))
}

struct ParsedTag {
    tags: AudioTags,
    cover: CoverState,
}

struct CoverFrame<'a> {
    picture_type: u8,
    declared_mime: Option<String>,
    data: CoverBytes<'a>,
}

enum CoverBytes<'a> {
    Data(&'a [u8]),
    TooLarge,
}

fn parse_tag_body(
    major: u8,
    flags: u8,
    body: &[u8],
    policy: CoverPolicy,
    cancel: &CancelToken,
) -> KernelResult<ParsedTag> {
    if major == 2 && flags & 0x40 != 0 {
        return Err(KernelError::parse_failed(
            "compressed ID3v2.2 tags are not supported",
        ));
    }
    let tag_unsync = flags & 0x80 != 0;
    let mut offset = 0usize;
    if major == 3 && flags & 0x40 != 0 {
        if body.len() < 4 {
            return Err(KernelError::parse_failed(
                "truncated ID3v2.3 extended header",
            ));
        }
        let ext_size = u32::from_be_bytes([body[0], body[1], body[2], body[3]]) as usize;
        offset = 4usize + ext_size;
        if offset > body.len() {
            return Err(KernelError::parse_failed(
                "ID3v2.3 extended header exceeds the tag",
            ));
        }
    } else if major == 4 && flags & 0x40 != 0 {
        if body.len() < 4 {
            return Err(KernelError::parse_failed(
                "truncated ID3v2.4 extended header",
            ));
        }
        let ext_size = syncsafe_u32(&body[..4]) as usize;
        if ext_size < 4 || ext_size > body.len() {
            return Err(KernelError::parse_failed(
                "ID3v2.4 extended header exceeds the tag",
            ));
        }
        offset = ext_size;
    }

    let mut tags = AudioTags::default();
    let mut covers = CoverCollector::new(policy);
    let header_len = if major == 2 { 6 } else { 10 };
    let mut iterations = 0u32;
    while offset + header_len <= body.len() {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let (frame_id, frame_size, format_flags, data_start) = if major == 2 {
            let id = &body[offset..offset + 3];
            if id == [0, 0, 0]
                || !id
                    .iter()
                    .all(|byte| byte.is_ascii_uppercase() || byte.is_ascii_digit())
            {
                break;
            }
            let size = u32::from(body[offset + 3]) << 16
                | u32::from(body[offset + 4]) << 8
                | u32::from(body[offset + 5]);
            ([id[0], id[1], id[2], 0], size, 0u16, offset + 6)
        } else {
            let id = &body[offset..offset + 4];
            if id == [0, 0, 0, 0]
                || !id
                    .iter()
                    .all(|byte| byte.is_ascii_uppercase() || byte.is_ascii_digit())
            {
                break;
            }
            let size = if major == 4 {
                syncsafe_u32(&body[offset + 4..offset + 8])
            } else {
                u32::from_be_bytes([
                    body[offset + 4],
                    body[offset + 5],
                    body[offset + 6],
                    body[offset + 7],
                ])
            };
            let format_flags = u16::from_be_bytes([body[offset + 8], body[offset + 9]]);
            (
                [id[0], id[1], id[2], id[3]],
                size,
                format_flags,
                offset + 10,
            )
        };
        let frame_len = frame_size as usize;
        let Some(data_end) = data_start.checked_add(frame_len) else {
            break;
        };
        if data_end > body.len() {
            break;
        }
        offset = data_end;

        let mut payload = &body[data_start..data_end];
        let mut de_unsynced: Option<Vec<u8>> = None;
        if major == 2 {
            if tag_unsync {
                de_unsynced = Some(de_unsync(payload));
            }
        } else {
            let format = (format_flags & 0xFF) as u8;
            if major == 3 {
                if format & 0x80 != 0 || format & 0x40 != 0 {
                    continue;
                }
                if format & 0x20 != 0 {
                    let Some(rest) = payload.get(1..) else {
                        continue;
                    };
                    payload = rest;
                }
                if tag_unsync {
                    de_unsynced = Some(de_unsync(payload));
                }
            } else {
                if format & 0x08 != 0 || format & 0x04 != 0 {
                    continue;
                }
                if format & 0x40 != 0 {
                    let Some(rest) = payload.get(1..) else {
                        continue;
                    };
                    payload = rest;
                }
                if format & 0x01 != 0 {
                    let Some(rest) = payload.get(4..) else {
                        continue;
                    };
                    payload = rest;
                }
                if format & 0x02 != 0 || tag_unsync {
                    de_unsynced = Some(de_unsync(payload));
                }
            }
        }
        let payload = match &de_unsynced {
            Some(bytes) => bytes.as_slice(),
            None => payload,
        };
        apply_frame(&mut tags, &mut covers, frame_id, major, payload);
    }
    Ok(ParsedTag {
        tags,
        cover: covers.finish(),
    })
}

fn apply_frame(
    tags: &mut AudioTags,
    covers: &mut CoverCollector,
    frame_id: [u8; 4],
    major: u8,
    payload: &[u8],
) {
    match frame_kind(frame_id) {
        Some(FrameKind::Title) => set_text(&mut tags.title, payload),
        Some(FrameKind::Artist) => set_text(&mut tags.artist, payload),
        Some(FrameKind::Album) => set_text(&mut tags.album, payload),
        Some(FrameKind::AlbumArtist) => set_text(&mut tags.album_artist, payload),
        Some(FrameKind::Track) => {
            if tags.track.is_none() {
                if let Some(text) = decode_text_payload(payload) {
                    tags.track = super::parse_track_number(&text);
                }
            }
        }
        Some(FrameKind::Cover) => {
            if let Some(frame) = parse_cover_frame(payload, major) {
                match frame.data {
                    CoverBytes::Data(bytes) => {
                        covers.add(frame.picture_type, frame.declared_mime, bytes);
                    }
                    CoverBytes::TooLarge => covers.mark_too_large(),
                }
            }
        }
        None => {}
    }
}

enum FrameKind {
    Title,
    Artist,
    Album,
    AlbumArtist,
    Track,
    Cover,
}

fn frame_kind(frame_id: [u8; 4]) -> Option<FrameKind> {
    match &frame_id {
        b"TIT2" | b"TT2\0" => Some(FrameKind::Title),
        b"TPE1" | b"TP1\0" => Some(FrameKind::Artist),
        b"TALB" | b"TAL\0" => Some(FrameKind::Album),
        b"TPE2" | b"TP2\0" => Some(FrameKind::AlbumArtist),
        b"TRCK" | b"TRK\0" => Some(FrameKind::Track),
        b"APIC" | b"PIC\0" => Some(FrameKind::Cover),
        _ => None,
    }
}

fn set_text(slot: &mut Option<String>, payload: &[u8]) {
    if slot.is_some() || payload.is_empty() {
        return;
    }
    if payload.len() as u64 > MAX_TEXT_FRAME_BYTES {
        return;
    }
    if let Some(text) = decode_text_payload(payload) {
        *slot = clean_text(text);
    }
}

fn syncsafe_u32(bytes: &[u8]) -> u32 {
    u32::from(bytes[0] & 0x7F) << 21
        | u32::from(bytes[1] & 0x7F) << 14
        | u32::from(bytes[2] & 0x7F) << 7
        | u32::from(bytes[3] & 0x7F)
}

fn de_unsync(bytes: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(bytes.len());
    let mut index = 0usize;
    while index < bytes.len() {
        out.push(bytes[index]);
        if bytes[index] == 0xFF && bytes.get(index + 1) == Some(&0x00) {
            index += 1;
        }
        index += 1;
    }
    out
}

fn latin1(bytes: &[u8]) -> String {
    bytes.iter().map(|&byte| char::from(byte)).collect()
}

fn utf16(bytes: &[u8], big_endian: bool) -> String {
    let mut units = Vec::with_capacity(bytes.len() / 2);
    let mut index = 0usize;
    while index + 1 < bytes.len() {
        let unit = if big_endian {
            u16::from_be_bytes([bytes[index], bytes[index + 1]])
        } else {
            u16::from_le_bytes([bytes[index], bytes[index + 1]])
        };
        units.push(unit);
        index += 2;
    }
    String::from_utf16_lossy(&units)
}

fn decode_text_payload(payload: &[u8]) -> Option<String> {
    let encoding = *payload.first()?;
    let data = &payload[1..];
    let decoded = match encoding {
        0 => latin1(data),
        1 => {
            if data.starts_with(&[0xFF, 0xFE]) {
                utf16(&data[2..], false)
            } else if data.starts_with(&[0xFE, 0xFF]) {
                utf16(&data[2..], true)
            } else {
                utf16(data, false)
            }
        }
        2 => utf16(data, true),
        3 => String::from_utf8_lossy(data).into_owned(),
        _ => return None,
    };
    let parts: Vec<String> = decoded
        .split('\0')
        .map(|part| part.trim().trim_matches('\u{feff}').to_string())
        .filter(|part| !part.is_empty())
        .collect();
    if parts.is_empty() {
        return None;
    }
    Some(parts.join("/"))
}

/// 解析描述字段，返回（描述原文, 消耗的字节数，含终止符）。
fn decode_description(data: &[u8], encoding: u8) -> (String, usize) {
    match encoding {
        0 | 3 => {
            if let Some(index) = data.iter().position(|&byte| byte == 0) {
                let text = if encoding == 0 {
                    latin1(&data[..index])
                } else {
                    String::from_utf8_lossy(&data[..index]).into_owned()
                };
                (text, index + 1)
            } else {
                let text = if encoding == 0 {
                    latin1(data)
                } else {
                    String::from_utf8_lossy(data).into_owned()
                };
                (text, data.len())
            }
        }
        1 | 2 => {
            let (start, big_endian) = if encoding == 1 {
                if data.starts_with(&[0xFF, 0xFE]) {
                    (2usize, false)
                } else if data.starts_with(&[0xFE, 0xFF]) {
                    (2usize, true)
                } else {
                    (0usize, false)
                }
            } else {
                (0usize, true)
            };
            let mut end = data.len();
            let mut index = start;
            while index + 1 < data.len() {
                let unit = if big_endian {
                    u16::from_be_bytes([data[index], data[index + 1]])
                } else {
                    u16::from_le_bytes([data[index], data[index + 1]])
                };
                if unit == 0 {
                    end = index;
                    break;
                }
                index += 2;
            }
            let text = utf16(&data[start..end], big_endian);
            (text, (end + 2).min(data.len()))
        }
        _ => (String::new(), data.len()),
    }
}

/// APIC / PIC 帧：返回（图片类型, 声明 MIME, 图片数据或超限标记）。
fn parse_cover_frame(payload: &[u8], major: u8) -> Option<CoverFrame<'_>> {
    let encoding = *payload.first()?;
    let mut index = 1usize;
    let declared_mime;
    if major == 2 {
        let format = payload.get(index..index + 3)?;
        index += 3;
        declared_mime = match format {
            b"JPG" => Some("image/jpeg".to_string()),
            b"PNG" => Some("image/png".to_string()),
            b"BMP" => Some("image/bmp".to_string()),
            b"GIF" => Some("image/gif".to_string()),
            _ => None,
        };
    } else {
        let end = payload[index..].iter().position(|&byte| byte == 0)? + index;
        let mime = latin1(&payload[index..end]).trim().to_string();
        declared_mime = if mime.is_empty() { None } else { Some(mime) };
        index = end + 1;
    }
    let picture_type = *payload.get(index)?;
    index += 1;
    let (_, consumed) = decode_description(&payload[index..], encoding);
    let data_start = index.checked_add(consumed)?;
    let data = payload.get(data_start..)?;
    if data.is_empty() {
        return None;
    }
    let data = if data.len() > MAX_COVER_BYTES {
        CoverBytes::TooLarge
    } else {
        CoverBytes::Data(data)
    };
    Some(CoverFrame {
        picture_type,
        declared_mime,
        data,
    })
}

/// ID3v1 标签（文件末尾 128 字节，以 `TAG` 开头）。
pub struct Id3v1Tag {
    pub title: Option<String>,
    pub artist: Option<String>,
    pub album: Option<String>,
    pub track: Option<u32>,
}

fn id3v1_text(bytes: &[u8]) -> Option<String> {
    let end = bytes
        .iter()
        .position(|&byte| byte == 0)
        .unwrap_or(bytes.len());
    clean_text(latin1(&bytes[..end]))
}

/// 读取文件末尾的 ID3v1 标签；没有时返回 `Ok(None)`。
pub fn read_id3v1(file: &mut OpenedFile) -> KernelResult<Option<Id3v1Tag>> {
    if file.len() < 128 {
        return Ok(None);
    }
    let mut buf = [0u8; 128];
    file.read_exact_at(file.len() - 128, &mut buf)?;
    if &buf[..3] != b"TAG" {
        return Ok(None);
    }
    let comment = &buf[97..127];
    let track = if comment[28] == 0 && comment[29] != 0 {
        Some(u32::from(comment[29]))
    } else {
        None
    };
    Ok(Some(Id3v1Tag {
        title: id3v1_text(&buf[3..33]),
        artist: id3v1_text(&buf[33..63]),
        album: id3v1_text(&buf[63..93]),
        track,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;
    use crate::parsers::{CoverPolicy, parse_track_number};
    use std::io::Write;
    use std::path::{Path, PathBuf};

    fn syncsafe(value: u32) -> [u8; 4] {
        [
            ((value >> 21) & 0x7F) as u8,
            ((value >> 14) & 0x7F) as u8,
            ((value >> 7) & 0x7F) as u8,
            (value & 0x7F) as u8,
        ]
    }

    fn id3v23_frame(id: &[u8; 4], payload: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        out.extend_from_slice(id);
        out.extend_from_slice(&(payload.len() as u32).to_be_bytes());
        out.extend_from_slice(&[0, 0]);
        out.extend_from_slice(payload);
        out
    }

    fn id3v23_tag(frames: &[Vec<u8>]) -> Vec<u8> {
        let body: Vec<u8> = frames.iter().flatten().copied().collect();
        let mut out = vec![b'I', b'D', b'3', 3, 0, 0];
        out.extend_from_slice(&syncsafe(body.len() as u32));
        out.extend_from_slice(&body);
        out
    }

    fn text_frame(id: &[u8; 4], encoding: u8, text: &str) -> Vec<u8> {
        let mut payload = vec![encoding];
        match encoding {
            0 => payload.extend(text.chars().map(|ch| ch as u8)),
            1 => {
                payload.extend_from_slice(&[0xFF, 0xFE]);
                for unit in text.encode_utf16() {
                    payload.extend_from_slice(&unit.to_le_bytes());
                }
            }
            3 => payload.extend_from_slice(text.as_bytes()),
            _ => unreachable!(),
        }
        id3v23_frame(id, &payload)
    }

    fn apic_frame(picture_type: u8, mime: &str, data: &[u8]) -> Vec<u8> {
        let mut payload = vec![0u8];
        payload.extend_from_slice(mime.as_bytes());
        payload.push(0);
        payload.push(picture_type);
        payload.push(0);
        payload.extend_from_slice(data);
        id3v23_frame(b"APIC", &payload)
    }

    fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
        let mut path = std::env::temp_dir();
        path.push(format!("cubby-kernel-id3-{}-{name}", std::process::id()));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn open(path: &Path) -> OpenedFile {
        crate::path_guard::open_media(&path.to_string_lossy(), 512 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_v23_text_frames_and_cover() {
        let png = [0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3];
        let tag = id3v23_tag(&[
            text_frame(b"TIT2", 3, "Title"),
            text_frame(b"TPE1", 1, "Artist"),
            text_frame(b"TALB", 0, "Album"),
            text_frame(b"TPE2", 3, "Album Artist"),
            text_frame(b"TRCK", 3, "3/12"),
            apic_frame(3, "image/png", &png),
        ]);
        let path = write_temp("v23.mp3", &tag);
        let mut file = open(&path);
        let result = read_file_tag(&mut file, CoverPolicy::Extract, &CancelToken::new())
            .unwrap()
            .unwrap();
        assert_eq!(result.tags.title.as_deref(), Some("Title"));
        assert_eq!(result.tags.artist.as_deref(), Some("Artist"));
        assert_eq!(result.tags.album.as_deref(), Some("Album"));
        assert_eq!(result.tags.album_artist.as_deref(), Some("Album Artist"));
        assert_eq!(result.tags.track, Some(3));
        let cover = result.cover.data.expect("cover bytes");
        assert_eq!(cover.data, png);
        assert_eq!(cover.mime, "image/png");
        assert_eq!(result.total_size, tag.len() as u64);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn presence_policy_reports_cover_without_keeping_bytes() {
        let tag = id3v23_tag(&[apic_frame(3, "image/jpeg", &[0xFF, 0xD8, 0xFF, 0xD9])]);
        let path = write_temp("presence.mp3", &tag);
        let mut file = open(&path);
        let result = read_file_tag(&mut file, CoverPolicy::Presence, &CancelToken::new())
            .unwrap()
            .unwrap();
        assert!(result.cover.present);
        assert!(result.cover.data.is_none());
        assert!(!result.cover.too_large);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn prefers_front_cover_and_reports_oversized_covers() {
        let tag = id3v23_tag(&[
            apic_frame(0, "image/png", &[1, 2, 3]),
            apic_frame(3, "image/png", &[4, 5, 6]),
        ]);
        let path = write_temp("prefer.mp3", &tag);
        let mut file = open(&path);
        let result = read_file_tag(&mut file, CoverPolicy::Extract, &CancelToken::new())
            .unwrap()
            .unwrap();
        let cover = result.cover.data.expect("cover");
        assert_eq!(cover.data, vec![4, 5, 6]);
        assert_eq!(cover.mime, "image/png");
        let _ = std::fs::remove_file(&path);

        let mut huge = vec![0u8; MAX_COVER_BYTES + 1];
        huge[..4].copy_from_slice(&[0xFF, 0xD8, 0xFF, 0xD9]);
        let tag = id3v23_tag(&[apic_frame(3, "image/jpeg", &huge)]);
        let path = write_temp("huge.mp3", &tag);
        let mut file = open(&path);
        let result = read_file_tag(&mut file, CoverPolicy::Extract, &CancelToken::new())
            .unwrap()
            .unwrap();
        assert!(result.cover.too_large);
        assert!(!result.cover.present);
        assert!(result.cover.data.is_none());
        let error = result.cover.into_extract().unwrap_err();
        assert_eq!(error.code, ErrorCode::TooLarge);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn decodes_utf16_and_splits_multiple_values() {
        let mut payload = vec![1u8, 0xFF, 0xFE];
        for unit in "One\0Two".encode_utf16() {
            payload.extend_from_slice(&unit.to_le_bytes());
        }
        assert_eq!(decode_text_payload(&payload).as_deref(), Some("One/Two"));
        assert_eq!(
            decode_text_payload(&[0, b'A', 0, b'B']).as_deref(),
            Some("A/B")
        );
        assert_eq!(decode_text_payload(&[0, b'A', b'B']).as_deref(), Some("AB"));
        assert_eq!(parse_track_number("3/12"), Some(3));
        assert_eq!(parse_track_number("x"), None);
    }

    #[test]
    fn reads_id3v1_track_and_text() {
        let mut bytes = vec![0u8; 128];
        bytes[..3].copy_from_slice(b"TAG");
        bytes[3..8].copy_from_slice(b"Title");
        bytes[33..39].copy_from_slice(b"Artist");
        bytes[63..68].copy_from_slice(b"Album");
        bytes[97 + 28] = 0;
        bytes[97 + 29] = 9;
        let path = write_temp("v1.mp3", &bytes);
        let mut file = open(&path);
        let tag = read_id3v1(&mut file).unwrap().unwrap();
        assert_eq!(tag.title.as_deref(), Some("Title"));
        assert_eq!(tag.artist.as_deref(), Some("Artist"));
        assert_eq!(tag.album.as_deref(), Some("Album"));
        assert_eq!(tag.track, Some(9));
        let _ = std::fs::remove_file(&path);
    }
}
