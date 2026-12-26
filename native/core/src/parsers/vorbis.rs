//! Vorbis comment 块：FLAC 的 `VORBIS_COMMENT`、Ogg Vorbis 的 comment 包头与
//! Opus 的 `OpusTags` 包头共用同一套结构（调用方先剥掉各自的包头 / 签名）。
//!
//! 结构：vendor 长度（u32 LE）+ vendor + 条目数（u32 LE）+ 逐条（长度 u32 LE + `KEY=value`）。
//! 只采信本内核声明支持的字段（标题 / 艺术家 / 专辑 / 专辑艺术家 / 曲目号），键名大小写
//! 不敏感，缺失返回 `null`。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::MAX_PARSE_ITERATIONS;

use super::{AudioTags, clean_text, parse_track_number};

fn read_u32_le(data: &[u8], pos: &mut usize) -> Option<u32> {
    let bytes = data.get(*pos..pos.checked_add(4)?)?;
    *pos += 4;
    Some(u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]))
}

fn skip(data: &[u8], pos: &mut usize, count: usize) -> Option<()> {
    let end = pos.checked_add(count)?;
    if end > data.len() {
        return None;
    }
    *pos = end;
    Some(())
}

/// 解析 `data` 开头的 Vorbis comment 结构并填入 `tags`（已有的字段不覆盖）。
pub(crate) fn parse_comment_block(
    data: &[u8],
    tags: &mut AudioTags,
    cancel: &CancelToken,
) -> KernelResult<()> {
    let mut pos = 0usize;
    let vendor_len = read_u32_le(data, &mut pos)
        .ok_or_else(|| KernelError::parse_failed("truncated Vorbis comment vendor length"))?;
    skip(data, &mut pos, vendor_len as usize)
        .ok_or_else(|| KernelError::parse_failed("truncated Vorbis comment vendor string"))?;
    let count = read_u32_le(data, &mut pos)
        .ok_or_else(|| KernelError::parse_failed("truncated Vorbis comment count"))?;
    let mut iterations = 0u32;
    for _ in 0..count {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let Some(length) = read_u32_le(data, &mut pos) else {
            break;
        };
        let Some(end) = pos.checked_add(length as usize) else {
            break;
        };
        let Some(entry) = data.get(pos..end) else {
            break;
        };
        pos = end;
        let Ok(text) = std::str::from_utf8(entry) else {
            continue;
        };
        let Some((key, value)) = text.split_once('=') else {
            continue;
        };
        let Some(value) = clean_text(value.to_string()) else {
            continue;
        };
        match key.trim().to_ascii_uppercase().as_str() {
            "TITLE" if tags.title.is_none() => tags.title = Some(value),
            "ARTIST" if tags.artist.is_none() => tags.artist = Some(value),
            "ALBUM" if tags.album.is_none() => tags.album = Some(value),
            "ALBUMARTIST" | "ALBUM ARTIST" | "ALBUM_ARTIST" if tags.album_artist.is_none() => {
                tags.album_artist = Some(value);
            }
            "TRACKNUMBER" if tags.track.is_none() => tags.track = parse_track_number(&value),
            _ => {}
        }
    }
    Ok(())
}
