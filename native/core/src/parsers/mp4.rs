//! MP4 / M4A（ISO BMFF）解析：`mvhd` 时长、视频轨 `tkhd`/`stsd` 信息、`ilst` 标签与
//! `covr` 内嵌封面。
//!
//! 顶层只读 `ftyp` 与 `moov`，`mdat` 等大盒按声明长度跳过（不读内容）。`moov` 读入
//! 内存后有上限；嵌套解析只进入已知的元数据容器（`udta`/`meta`/`ilst`）与轨道结构。
//! 封面数据超过单块上限时只记 `too_large`，不复制。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::{
    MAX_COVER_BYTES, MAX_MP4_DEPTH, MAX_MP4_MOOV_BYTES, MAX_MP4_TOP_LEVEL_BOXES,
    MAX_PARSE_ITERATIONS,
};
use crate::path_guard::OpenedFile;

use super::{
    AudioProbe, AudioTags, CoverCollector, CoverPolicy, CoverState, EmbeddedCover, VideoProbe,
    clean_text,
};

struct VideoTrackInfo {
    width: Option<u32>,
    height: Option<u32>,
    codec: Option<String>,
}

struct Mp4Parsed {
    duration: Option<f64>,
    video: Option<VideoTrackInfo>,
    tags: AudioTags,
    cover: CoverState,
}

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let parsed = parse_mp4(file, CoverPolicy::Presence, cancel)?;
    Ok(AudioProbe {
        format: "m4a",
        tags: parsed.tags,
        duration: parsed.duration,
        has_cover: parsed.cover.has_cover(),
    })
}

pub fn probe_video(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<VideoProbe> {
    let parsed = parse_mp4(file, CoverPolicy::Presence, cancel)?;
    let video = parsed.video;
    Ok(VideoProbe {
        format: "mp4",
        duration: parsed.duration,
        width: video.as_ref().and_then(|track| track.width),
        height: video.as_ref().and_then(|track| track.height),
        container: "isobmff",
        video_codec: video.and_then(|track| track.codec),
        has_embedded_cover: parsed.cover.has_cover(),
    })
}

pub fn extract_cover(
    file: &mut OpenedFile,
    cancel: &CancelToken,
) -> KernelResult<Option<EmbeddedCover>> {
    parse_mp4(file, CoverPolicy::Extract, cancel)?
        .cover
        .into_extract()
}

/// QuickTime `.mov` 探测：与 MP4 同一套 ISO BMFF / QuickTime `moov` 解析，但允许
/// 没有 `ftyp` 盒（旧 QuickTime 文件直接从 `moov` / `mdat` 开始），且不解析内嵌封面
/// （`.mov` 不在 `parsers.embedded_cover` 里）。
pub fn probe_mov(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<VideoProbe> {
    let parsed = parse_mp4_internal(file, CoverPolicy::Ignore, false, cancel)?;
    let video = parsed.video;
    Ok(VideoProbe {
        format: "mov",
        duration: parsed.duration,
        width: video.as_ref().and_then(|track| track.width),
        height: video.as_ref().and_then(|track| track.height),
        container: "isobmff",
        video_codec: video.and_then(|track| track.codec),
        has_embedded_cover: false,
    })
}

fn parse_mp4(
    file: &mut OpenedFile,
    policy: CoverPolicy,
    cancel: &CancelToken,
) -> KernelResult<Mp4Parsed> {
    parse_mp4_internal(file, policy, true, cancel)
}

fn parse_mp4_internal(
    file: &mut OpenedFile,
    policy: CoverPolicy,
    require_ftyp: bool,
    cancel: &CancelToken,
) -> KernelResult<Mp4Parsed> {
    let top = scan_top_level(file, cancel)?;
    if require_ftyp && top.brand.is_none() {
        return Err(KernelError::parse_failed("missing ftyp box"));
    }
    let Some(moov) = top.moov else {
        return Err(KernelError::parse_failed("missing moov box"));
    };
    let mut context = Mp4Context {
        mvhd_duration: None,
        fallback_duration: None,
        video: None,
        tags: AudioTags::default(),
        covers: CoverCollector::new(policy),
    };
    parse_moov(&moov, &mut context, 0)?;
    Ok(Mp4Parsed {
        duration: context.mvhd_duration.or(context.fallback_duration),
        video: context.video,
        tags: context.tags,
        cover: context.covers.finish(),
    })
}

struct TopLevel {
    brand: Option<[u8; 4]>,
    moov: Option<Vec<u8>>,
}

fn scan_top_level(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<TopLevel> {
    let len = file.len();
    let mut pos = 0u64;
    let mut brand = None;
    let mut moov = None;
    let mut boxes = 0u32;
    while pos + 8 <= len {
        boxes += 1;
        if boxes > MAX_MP4_TOP_LEVEL_BOXES {
            return Err(KernelError::parse_failed("too many top-level MP4 boxes"));
        }
        cancel.check()?;
        let mut header = [0u8; 8];
        file.read_exact_at(pos, &mut header)?;
        let size32 = u64::from(u32::from_be_bytes([
            header[0], header[1], header[2], header[3],
        ]));
        let box_type = [header[4], header[5], header[6], header[7]];
        let (header_len, size) = if size32 == 1 {
            if pos + 16 > len {
                break;
            }
            let mut ext = [0u8; 8];
            file.read_exact_at(pos + 8, &mut ext)?;
            (16u64, u64::from_be_bytes(ext))
        } else if size32 == 0 {
            (8u64, len - pos)
        } else {
            (8u64, size32)
        };
        if size < header_len {
            break;
        }
        let Some(end) = pos.checked_add(size) else {
            break;
        };
        if end > len {
            // 顶层盒被截断（常见于被切断的 mdat）：停止扫描；moov 是否齐全由调用方判断。
            break;
        }
        match &box_type {
            b"ftyp" => {
                let payload_len = (size - header_len).min(4096);
                if payload_len >= 4 {
                    let mut payload = vec![0u8; payload_len as usize];
                    file.read_up_to_at(pos + header_len, &mut payload)?;
                    if payload.len() >= 4 {
                        brand = Some([payload[0], payload[1], payload[2], payload[3]]);
                    }
                }
            }
            b"moov" => {
                let payload_len = size - header_len;
                if payload_len > MAX_MP4_MOOV_BYTES {
                    return Err(KernelError::too_large(format!(
                        "MP4 moov box is {payload_len} bytes, exceeds the {MAX_MP4_MOOV_BYTES}-byte limit"
                    )));
                }
                let payload = file.read_range(
                    pos + header_len,
                    payload_len,
                    MAX_MP4_MOOV_BYTES,
                    "MP4 moov box",
                )?;
                moov = Some(payload);
            }
            _ => {}
        }
        pos = end;
    }
    Ok(TopLevel { brand, moov })
}

/// 把内存里的盒序列切成（类型, 负载）；畸形或截断的尾盒被忽略。
fn split_boxes(data: &[u8]) -> Vec<([u8; 4], &[u8])> {
    let mut out = Vec::new();
    let mut pos = 0usize;
    while pos + 8 <= data.len() {
        if out.len() as u32 >= MAX_PARSE_ITERATIONS {
            break;
        }
        let size32 =
            u32::from_be_bytes([data[pos], data[pos + 1], data[pos + 2], data[pos + 3]]) as u64;
        let box_type = [data[pos + 4], data[pos + 5], data[pos + 6], data[pos + 7]];
        let (header_len, size) = if size32 == 1 {
            if pos + 16 > data.len() {
                break;
            }
            let large = u64::from_be_bytes([
                data[pos + 8],
                data[pos + 9],
                data[pos + 10],
                data[pos + 11],
                data[pos + 12],
                data[pos + 13],
                data[pos + 14],
                data[pos + 15],
            ]);
            (16usize, large)
        } else if size32 == 0 {
            (8usize, (data.len() - pos) as u64)
        } else {
            (8usize, size32)
        };
        if size < header_len as u64 {
            break;
        }
        let Ok(size_usize) = usize::try_from(size) else {
            break;
        };
        let Some(end) = pos.checked_add(size_usize) else {
            break;
        };
        if end > data.len() {
            break;
        }
        out.push((box_type, &data[pos + header_len..end]));
        if end <= pos {
            break;
        }
        pos = end;
    }
    out
}

struct Mp4Context {
    mvhd_duration: Option<f64>,
    fallback_duration: Option<f64>,
    video: Option<VideoTrackInfo>,
    tags: AudioTags,
    covers: CoverCollector,
}

#[derive(Default)]
struct TrackBuilder {
    width: Option<u32>,
    height: Option<u32>,
    handler: Option<[u8; 4]>,
    timescale: Option<u32>,
    duration: Option<u64>,
    codec_fourcc: Option<[u8; 4]>,
}

fn parse_moov(data: &[u8], context: &mut Mp4Context, depth: u32) -> KernelResult<()> {
    if depth > MAX_MP4_DEPTH {
        return Ok(());
    }
    for (box_type, payload) in split_boxes(data) {
        match &box_type {
            b"mvhd" => {
                if context.mvhd_duration.is_none() {
                    context.mvhd_duration = parse_mvhd(payload);
                }
            }
            b"trak" => parse_trak(payload, context, depth + 1)?,
            b"udta" => parse_udta(payload, context, depth + 1)?,
            b"meta" => parse_meta(payload, context, depth + 1)?,
            b"ilst" => parse_ilst(payload, context)?,
            _ => {}
        }
    }
    Ok(())
}

fn u32_at(data: &[u8], start: usize) -> Option<u32> {
    let bytes = data.get(start..start.checked_add(4)?)?;
    Some(u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]))
}

fn u64_at(data: &[u8], start: usize) -> Option<u64> {
    let bytes = data.get(start..start.checked_add(8)?)?;
    Some(u64::from_be_bytes([
        bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
    ]))
}

fn seconds(timescale: u32, duration: u64) -> Option<f64> {
    if timescale == 0 || duration == 0 || duration == u64::from(u32::MAX) || duration == u64::MAX {
        return None;
    }
    let value = duration as f64 / f64::from(timescale);
    (value.is_finite() && value > 0.0).then_some(value)
}

fn parse_mvhd(data: &[u8]) -> Option<f64> {
    let version = *data.first()?;
    if version == 1 {
        seconds(u32_at(data, 20)?, u64_at(data, 24)?)
    } else {
        seconds(u32_at(data, 12)?, u64::from(u32_at(data, 16)?))
    }
}

fn parse_tkhd(data: &[u8]) -> (Option<u32>, Option<u32>) {
    let Some(&version) = data.first() else {
        return (None, None);
    };
    let offset = if version == 1 { 88 } else { 76 };
    let width = data
        .get(offset..offset + 4)
        .map(|bytes| u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]) >> 16)
        .filter(|value| *value > 0);
    let height = data
        .get(offset + 4..offset + 8)
        .map(|bytes| u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]) >> 16)
        .filter(|value| *value > 0);
    (width, height)
}

fn parse_trak(data: &[u8], context: &mut Mp4Context, depth: u32) -> KernelResult<()> {
    let mut track = TrackBuilder::default();
    for (box_type, payload) in split_boxes(data) {
        match &box_type {
            b"tkhd" => {
                let (width, height) = parse_tkhd(payload);
                track.width = width;
                track.height = height;
            }
            b"mdia" => parse_mdia(payload, &mut track, depth + 1)?,
            b"udta" => parse_udta(payload, context, depth + 1)?,
            b"meta" => parse_meta(payload, context, depth + 1)?,
            _ => {}
        }
    }
    if track.handler == Some(*b"vide") && context.video.is_none() {
        context.video = Some(VideoTrackInfo {
            width: track.width,
            height: track.height,
            codec: track.codec_fourcc.and_then(codec_name),
        });
    }
    if context.fallback_duration.is_none() {
        if let (Some(timescale), Some(duration)) = (track.timescale, track.duration) {
            context.fallback_duration = seconds(timescale, duration);
        }
    }
    Ok(())
}

fn parse_mdia(data: &[u8], track: &mut TrackBuilder, depth: u32) -> KernelResult<()> {
    for (box_type, payload) in split_boxes(data) {
        match &box_type {
            b"mdhd" => {
                let Some(&version) = payload.first() else {
                    continue;
                };
                let (timescale, duration) = if version == 1 {
                    (u32_at(payload, 20), u64_at(payload, 24))
                } else {
                    (u32_at(payload, 12), u32_at(payload, 16).map(u64::from))
                };
                if track.timescale.is_none() {
                    track.timescale = timescale;
                }
                if track.duration.is_none() {
                    track.duration = duration;
                }
            }
            b"hdlr" => {
                if track.handler.is_none() {
                    track.handler = payload
                        .get(8..12)
                        .map(|bytes| [bytes[0], bytes[1], bytes[2], bytes[3]]);
                }
            }
            b"minf" => parse_minf(payload, track, depth + 1)?,
            _ => {}
        }
    }
    Ok(())
}

fn parse_minf(data: &[u8], track: &mut TrackBuilder, depth: u32) -> KernelResult<()> {
    if depth > MAX_MP4_DEPTH {
        return Ok(());
    }
    for (box_type, payload) in split_boxes(data) {
        if &box_type == b"stbl" {
            for (child_type, child_payload) in split_boxes(payload) {
                if &child_type == b"stsd" {
                    parse_stsd(child_payload, track);
                }
            }
        }
    }
    Ok(())
}

fn is_visual_sample_entry(fourcc: [u8; 4]) -> bool {
    matches!(
        &fourcc,
        b"avc1"
            | b"avc3"
            | b"hvc1"
            | b"hev1"
            | b"dvh1"
            | b"dvhe"
            | b"av01"
            | b"vp08"
            | b"vp09"
            | b"mp4v"
            | b"mjpg"
            | b"mjpa"
            | b"jpeg"
            | b"apcn"
            | b"ap4h"
    )
}

/// `stsd` 负载：version/flags(4) + entry_count(4) + 第一个采样条目。
/// 视觉采样条目的宽高在条目起点 32 / 34 字节处（stsd 负载内为 40 / 42）。
fn parse_stsd(data: &[u8], track: &mut TrackBuilder) {
    let count = u32_at(data, 4).unwrap_or(0);
    if count == 0 {
        return;
    }
    let Some(format) = data
        .get(12..16)
        .map(|bytes| [bytes[0], bytes[1], bytes[2], bytes[3]])
    else {
        return;
    };
    if track.codec_fourcc.is_none() {
        track.codec_fourcc = Some(format);
    }
    if track.handler == Some(*b"vide") || is_visual_sample_entry(format) {
        let width = data
            .get(40..42)
            .map(|bytes| u32::from(u16::from_be_bytes([bytes[0], bytes[1]])))
            .filter(|value| *value > 0);
        let height = data
            .get(42..44)
            .map(|bytes| u32::from(u16::from_be_bytes([bytes[0], bytes[1]])))
            .filter(|value| *value > 0);
        if track.width.is_none() {
            track.width = width;
        }
        if track.height.is_none() {
            track.height = height;
        }
    }
}

fn codec_name(fourcc: [u8; 4]) -> Option<String> {
    let name = match &fourcc {
        b"avc1" | b"avc3" => "h264",
        b"hvc1" | b"hev1" | b"dvh1" | b"dvhe" => "hevc",
        b"av01" => "av1",
        b"apcn" | b"apch" | b"apcs" | b"apco" => "prores",
        b"jpeg" | b"mjpa" | b"mjpb" => "mjpeg",
        b"vp09" => "vp9",
        b"vp08" => "vp8",
        b"mp4v" => "mpeg4",
        _ => return None,
    };
    Some(name.to_string())
}

fn parse_udta(data: &[u8], context: &mut Mp4Context, depth: u32) -> KernelResult<()> {
    if depth > MAX_MP4_DEPTH {
        return Ok(());
    }
    for (box_type, payload) in split_boxes(data) {
        match &box_type {
            b"meta" => parse_meta(payload, context, depth + 1)?,
            b"ilst" => parse_ilst(payload, context)?,
            _ => {}
        }
    }
    Ok(())
}

/// `meta` 是 FullBox（4 字节 version/flags 后跟子盒）；少数 QuickTime 变体不带这 4 字节。
fn meta_children(data: &[u8]) -> &[u8] {
    if data.len() >= 8 && data[..4] == [0, 0, 0, 0] {
        return &data[4..];
    }
    if data.len() >= 8 {
        let size = u32::from_be_bytes([data[0], data[1], data[2], data[3]]) as usize;
        if size >= 8 && size <= data.len() {
            return data;
        }
    }
    if data.len() > 4 { &data[4..] } else { data }
}

fn parse_meta(data: &[u8], context: &mut Mp4Context, depth: u32) -> KernelResult<()> {
    if depth > MAX_MP4_DEPTH {
        return Ok(());
    }
    for (box_type, payload) in split_boxes(meta_children(data)) {
        if &box_type == b"ilst" {
            parse_ilst(payload, context)?;
        }
    }
    Ok(())
}

fn set_mp4_text(slot: &mut Option<String>, value: &[u8], type_indicator: u32) {
    if slot.is_some() {
        return;
    }
    let decoded = match type_indicator {
        0 | 1 => String::from_utf8_lossy(value).into_owned(),
        2 => {
            let mut units = Vec::with_capacity(value.len() / 2);
            let mut index = 0usize;
            while index + 1 < value.len() {
                units.push(u16::from_be_bytes([value[index], value[index + 1]]));
                index += 2;
            }
            String::from_utf16_lossy(&units)
        }
        _ => return,
    };
    *slot = clean_text(decoded);
}

fn parse_ilst(data: &[u8], context: &mut Mp4Context) -> KernelResult<()> {
    for (item_type, item_payload) in split_boxes(data) {
        for (child_type, child_payload) in split_boxes(item_payload) {
            if &child_type != b"data" || child_payload.len() < 8 {
                continue;
            }
            let type_indicator = u32::from_be_bytes([
                child_payload[0],
                child_payload[1],
                child_payload[2],
                child_payload[3],
            ]) & 0x00FF_FFFF;
            let value = &child_payload[8..];
            match &item_type {
                b"\xa9nam" => set_mp4_text(&mut context.tags.title, value, type_indicator),
                b"\xa9ART" => set_mp4_text(&mut context.tags.artist, value, type_indicator),
                b"\xa9alb" => set_mp4_text(&mut context.tags.album, value, type_indicator),
                b"aART" => set_mp4_text(&mut context.tags.album_artist, value, type_indicator),
                b"trkn" => {
                    if context.tags.track.is_none() && value.len() >= 4 {
                        context.tags.track =
                            Some(u32::from(u16::from_be_bytes([value[2], value[3]])));
                    }
                }
                b"covr" => {
                    if value.len() > MAX_COVER_BYTES {
                        context.covers.mark_too_large();
                    } else {
                        let declared = match type_indicator {
                            13 => Some("image/jpeg".to_string()),
                            14 => Some("image/png".to_string()),
                            _ => None,
                        };
                        context.covers.add(3, declared, value);
                    }
                }
                _ => {}
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;
    use crate::path_guard::open_media;
    use std::io::Write;
    use std::path::{Path, PathBuf};

    const PNG: [u8; 12] = [0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3, 4];

    fn boxed(box_type: &[u8; 4], payload: &[u8]) -> Vec<u8> {
        let mut out = Vec::with_capacity(8 + payload.len());
        out.extend_from_slice(&((8 + payload.len()) as u32).to_be_bytes());
        out.extend_from_slice(box_type);
        out.extend_from_slice(payload);
        out
    }

    fn ftyp(brand: &[u8; 4]) -> Vec<u8> {
        let mut payload = brand.to_vec();
        payload.extend_from_slice(&0u32.to_be_bytes());
        payload.extend_from_slice(b"mp42isom");
        boxed(b"ftyp", &payload)
    }

    fn mvhd(timescale: u32, duration: u32) -> Vec<u8> {
        let mut payload = vec![0u8; 100];
        payload[12..16].copy_from_slice(&timescale.to_be_bytes());
        payload[16..20].copy_from_slice(&duration.to_be_bytes());
        boxed(b"mvhd", &payload)
    }

    fn tkhd(width: u16, height: u16) -> Vec<u8> {
        let mut payload = vec![0u8; 84];
        payload[76..80].copy_from_slice(&(u32::from(width) << 16).to_be_bytes());
        payload[80..84].copy_from_slice(&(u32::from(height) << 16).to_be_bytes());
        boxed(b"tkhd", &payload)
    }

    fn mdhd(timescale: u32, duration: u32) -> Vec<u8> {
        let mut payload = vec![0u8; 24];
        payload[12..16].copy_from_slice(&timescale.to_be_bytes());
        payload[16..20].copy_from_slice(&duration.to_be_bytes());
        boxed(b"mdhd", &payload)
    }

    fn hdlr(handler: &[u8; 4]) -> Vec<u8> {
        let mut payload = vec![0u8; 25];
        payload[8..12].copy_from_slice(handler);
        boxed(b"hdlr", &payload)
    }

    fn stsd_visual(width: u16, height: u16) -> Vec<u8> {
        let mut entry = vec![0u8; 86];
        entry[0..4].copy_from_slice(&86u32.to_be_bytes());
        entry[4..8].copy_from_slice(b"avc1");
        entry[32..34].copy_from_slice(&width.to_be_bytes());
        entry[34..36].copy_from_slice(&height.to_be_bytes());
        let mut payload = vec![0u8; 8];
        payload[4..8].copy_from_slice(&1u32.to_be_bytes());
        payload.extend_from_slice(&entry);
        boxed(b"stsd", &payload)
    }

    fn video_track(width: u16, height: u16) -> Vec<u8> {
        let stbl = boxed(b"stbl", &stsd_visual(width, height));
        let minf = boxed(b"minf", &stbl);
        let mut mdia_payload = mdhd(1000, 5000);
        mdia_payload.extend_from_slice(&hdlr(b"vide"));
        mdia_payload.extend_from_slice(&minf);
        let mdia = boxed(b"mdia", &mdia_payload);
        let mut trak_payload = tkhd(width, height);
        trak_payload.extend_from_slice(&mdia);
        boxed(b"trak", &trak_payload)
    }

    fn data_atom(data_type: u32, value: &[u8]) -> Vec<u8> {
        let mut payload = Vec::new();
        payload.extend_from_slice(&data_type.to_be_bytes());
        payload.extend_from_slice(&0u32.to_be_bytes());
        payload.extend_from_slice(value);
        boxed(b"data", &payload)
    }

    fn text_item(name: &[u8; 4], text: &str) -> Vec<u8> {
        boxed(name, &data_atom(1, text.as_bytes()))
    }

    fn ilst() -> Vec<u8> {
        let mut items = Vec::new();
        items.extend(text_item(b"\xa9nam", "Cubby Sample M4A"));
        items.extend(text_item(b"\xa9ART", "Cubby"));
        items.extend(text_item(b"\xa9alb", "Cubby Album"));
        items.extend(text_item(b"aART", "Cubby AA"));
        items.extend(boxed(b"trkn", &data_atom(0, &[0, 0, 0, 5, 0, 10, 0, 0])));
        items.extend(boxed(b"covr", &data_atom(14, &PNG)));
        boxed(b"ilst", &items)
    }

    fn meta(ilst: &[u8]) -> Vec<u8> {
        let mut payload = vec![0, 0, 0, 0];
        payload.extend_from_slice(ilst);
        boxed(b"meta", &payload)
    }

    fn udta(ilst: &[u8]) -> Vec<u8> {
        boxed(b"udta", &meta(ilst))
    }

    fn build_mp4(brand: &[u8; 4], moov_payload: &[u8], mdat: &[u8]) -> Vec<u8> {
        let mut out = ftyp(brand);
        out.extend_from_slice(&boxed(b"moov", moov_payload));
        out.extend_from_slice(&boxed(b"mdat", mdat));
        out
    }

    fn m4a_bytes() -> Vec<u8> {
        let mut moov = mvhd(1000, 3000);
        moov.extend_from_slice(&udta(&ilst()));
        build_mp4(b"M4A ", &moov, &[0u8; 32])
    }

    fn mp4_bytes() -> Vec<u8> {
        let mut moov = mvhd(1000, 5000);
        moov.extend_from_slice(&video_track(1280, 720));
        moov.extend_from_slice(&udta(&ilst()));
        build_mp4(b"isom", &moov, &[0u8; 64])
    }

    fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
        let mut path = std::env::temp_dir();
        path.push(format!("cubby-kernel-mp4-{}-{name}", std::process::id()));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn open(path: &Path) -> OpenedFile {
        open_media(&path.to_string_lossy(), 512 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_m4a_tags_duration_and_cover() {
        let bytes = m4a_bytes();
        let path = write_temp("a.m4a", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "m4a");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample M4A"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.album.as_deref(), Some("Cubby Album"));
        assert_eq!(probe.tags.album_artist.as_deref(), Some("Cubby AA"));
        assert_eq!(probe.tags.track, Some(5));
        assert_eq!(probe.duration, Some(3.0));
        assert!(probe.has_cover);
        let cover = extract_cover(&mut file, &CancelToken::new())
            .unwrap()
            .unwrap();
        assert_eq!(cover.data, PNG);
        assert_eq!(cover.mime, "image/png");
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn probes_mp4_video_fields_and_cover() {
        let bytes = mp4_bytes();
        let path = write_temp("a.mp4", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "mp4");
        assert_eq!(probe.duration, Some(5.0));
        assert_eq!(probe.width, Some(1280));
        assert_eq!(probe.height, Some(720));
        assert_eq!(probe.container, "isobmff");
        assert_eq!(probe.video_codec.as_deref(), Some("h264"));
        assert!(probe.has_embedded_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn moov_at_end_after_mdat_is_found() {
        let mut moov = mvhd(1000, 2500);
        moov.extend_from_slice(&udta(&ilst()));
        let mut bytes = ftyp(b"isom");
        bytes.extend_from_slice(&boxed(b"mdat", &[0u8; 4096]));
        bytes.extend_from_slice(&boxed(b"moov", &moov));
        let path = write_temp("end.mp4", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, Some(2.5));
        assert_eq!(probe.width, None);
        assert_eq!(probe.video_codec, None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn meta_without_udta_still_yields_tags() {
        let mut moov = mvhd(1000, 1000);
        moov.extend_from_slice(&meta(&ilst()));
        let bytes = build_mp4(b"M4A ", &moov, &[]);
        let path = write_temp("meta.mp4", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample M4A"));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn missing_moov_or_ftyp_fails_to_parse() {
        let path = write_temp("nomoov.mp4", &ftyp(b"isom"));
        let mut file = open(&path);
        let error = probe_video(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);

        let path = write_temp("noftyp.mp4", &boxed(b"moov", &mvhd(1000, 1000)));
        let mut file = open(&path);
        let error = probe_video(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn oversized_covr_reports_too_large() {
        let cover = vec![0xFFu8; MAX_COVER_BYTES + 1];
        let items = boxed(b"covr", &data_atom(13, &cover));
        let ilst_box = boxed(b"ilst", &items);
        let mut moov = mvhd(1000, 1000);
        moov.extend_from_slice(&udta(&ilst_box));
        let bytes = build_mp4(b"M4A ", &moov, &[]);
        let path = write_temp("huge.m4a", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert!(!probe.has_cover);
        let error = extract_cover(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::TooLarge);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn unknown_video_codec_is_null_and_stsd_dimensions_fill_zero_tkhd() {
        let mut stsd_box = stsd_visual(640, 360);
        // 把 sample entry 的 fourcc 改成未识别编码：stsd 盒头 8 字节 + 负载头 8 字节
        // + 条目尺寸 4 字节之后是 4 字节格式名。
        let format_offset = 8 + 8 + 4;
        stsd_box[format_offset..format_offset + 4].copy_from_slice(b"zzzz");
        let stbl_stsd = stsd_box;
        let stbl = boxed(b"stbl", &stbl_stsd);
        let minf = boxed(b"minf", &stbl);
        let mut mdia_payload = mdhd(1000, 1000);
        mdia_payload.extend_from_slice(&hdlr(b"vide"));
        mdia_payload.extend_from_slice(&minf);
        let mdia = boxed(b"mdia", &mdia_payload);
        let mut trak_payload = tkhd(0, 0);
        trak_payload.extend_from_slice(&mdia);
        let trak = boxed(b"trak", &trak_payload);
        let mut moov = mvhd(1000, 1000);
        moov.extend_from_slice(&trak);
        let bytes = build_mp4(b"isom", &moov, &[]);
        let path = write_temp("codec.mp4", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.video_codec, None);
        assert_eq!(probe.width, Some(640));
        assert_eq!(probe.height, Some(360));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn mov_probe_uses_isobmff_parser_and_does_not_report_embedded_cover() {
        let mut moov = mvhd(1000, 3500);
        moov.extend_from_slice(&video_track(1920, 1080));
        moov.extend_from_slice(&udta(&ilst()));
        let bytes = build_mp4(b"qt  ", &moov, &[0u8; 16]);
        let path = write_temp("a.mov", &bytes);
        let mut file = open(&path);
        let probe = probe_mov(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "mov");
        assert_eq!(probe.duration, Some(3.5));
        assert_eq!(probe.width, Some(1920));
        assert_eq!(probe.height, Some(1080));
        assert_eq!(probe.container, "isobmff");
        assert_eq!(probe.video_codec.as_deref(), Some("h264"));
        assert!(!probe.has_embedded_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn mov_without_ftyp_and_with_prores_codec_is_supported() {
        let mut stsd_box = stsd_visual(1280, 720);
        let format_offset = 8 + 8 + 4;
        stsd_box[format_offset..format_offset + 4].copy_from_slice(b"apcn");
        let stbl = boxed(b"stbl", &stsd_box);
        let minf = boxed(b"minf", &stbl);
        let mut mdia_payload = mdhd(1000, 2000);
        mdia_payload.extend_from_slice(&hdlr(b"vide"));
        mdia_payload.extend_from_slice(&minf);
        let mdia = boxed(b"mdia", &mdia_payload);
        let mut trak_payload = tkhd(1280, 720);
        trak_payload.extend_from_slice(&mdia);
        let trak = boxed(b"trak", &trak_payload);
        let mut moov_payload = mvhd(1000, 2000);
        moov_payload.extend_from_slice(&trak);
        let mut bytes = boxed(b"moov", &moov_payload);
        bytes.extend_from_slice(&boxed(b"mdat", &[0u8; 8]));
        let path = write_temp("noftyp.mov", &bytes);
        let mut file = open(&path);
        let probe = probe_mov(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "mov");
        assert_eq!(probe.duration, Some(2.0));
        assert_eq!(probe.width, Some(1280));
        assert_eq!(probe.video_codec.as_deref(), Some("prores"));
        let _ = std::fs::remove_file(&path);
    }
}
