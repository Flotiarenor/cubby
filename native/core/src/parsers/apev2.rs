//! APEv2 标签读取（`.ape` / `.wv` 末尾），缺失字段用文件末尾的 ID3v1 补齐。
//!
//! APEv2 布局：条目区（逐条 `value_size u32 + item_flags u32 + key\0 + value`）后接
//! 32 字节页脚（`APETAGEX`、版本、tag_size、item_count、flags、保留）。`tag_size`
//! 含页脚、不含可选页头；标签可能出现在 ID3v1 之前（`audio + APEv2 + ID3v1`），
//! 因此页脚先看文件末尾、再看末尾 128 字节 ID3v1 之前。超过读取上限的标签整段忽略
//! （`.ape` / `.wv` 不在 `parsers.embedded_cover` 里，不需要为超大封面图读入整段标签）。

use crate::cancel::CancelToken;
use crate::error::KernelResult;
use crate::limits::{MAX_APEV2_TAG_BYTES, MAX_PARSE_ITERATIONS};
use crate::path_guard::OpenedFile;

use super::id3v2;
use super::{AudioTags, clean_text, parse_track_number};

const FOOTER_BYTES: u64 = 32;
const APEV2_VERSION: u32 = 2000;
const APEV1_VERSION: u32 = 1000;

/// 读取 APEv2 标签并补 ID3v1 缺失字段；两种标签都没有时返回空字段。
pub(crate) fn read_tags(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioTags> {
    let mut tags = read_apev2(file, cancel)?;
    if let Some(id3v1) = id3v2::read_id3v1(file)? {
        if tags.title.is_none() {
            tags.title = id3v1.title;
        }
        if tags.artist.is_none() {
            tags.artist = id3v1.artist;
        }
        if tags.album.is_none() {
            tags.album = id3v1.album;
        }
        if tags.track.is_none() {
            tags.track = id3v1.track;
        }
    }
    Ok(tags)
}

fn read_u32_le(data: &[u8], pos: &mut usize) -> Option<u32> {
    let bytes = data.get(*pos..pos.checked_add(4)?)?;
    *pos += 4;
    Some(u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]))
}

fn locate_footer(file: &mut OpenedFile) -> KernelResult<Option<u64>> {
    let len = file.len();
    if len < FOOTER_BYTES {
        return Ok(None);
    }
    let mut magic = [0u8; 8];
    let candidate = len - FOOTER_BYTES;
    file.read_up_to_at(candidate, &mut magic)?;
    if &magic == b"APETAGEX" {
        return Ok(Some(candidate));
    }
    if len >= FOOTER_BYTES + 128 {
        let mut id3v1 = [0u8; 3];
        file.read_up_to_at(len - 128, &mut id3v1)?;
        if &id3v1 == b"TAG" {
            let candidate = len - 128 - FOOTER_BYTES;
            file.read_up_to_at(candidate, &mut magic)?;
            if &magic == b"APETAGEX" {
                return Ok(Some(candidate));
            }
        }
    }
    Ok(None)
}

fn read_apev2(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioTags> {
    let mut tags = AudioTags::default();
    let len = file.len();
    let Some(footer_offset) = locate_footer(file)? else {
        return Ok(tags);
    };
    let mut footer = [0u8; FOOTER_BYTES as usize];
    file.read_exact_at(footer_offset, &mut footer)?;
    let version = u32::from_le_bytes([footer[8], footer[9], footer[10], footer[11]]);
    if version != APEV2_VERSION && version != APEV1_VERSION {
        return Ok(tags);
    }
    let tag_size = u64::from(u32::from_le_bytes([
        footer[12], footer[13], footer[14], footer[15],
    ]));
    let item_count = u32::from_le_bytes([footer[16], footer[17], footer[18], footer[19]]);
    if !(FOOTER_BYTES..=MAX_APEV2_TAG_BYTES).contains(&tag_size) {
        return Ok(tags);
    }
    let items_len = tag_size - FOOTER_BYTES;
    let Some(items_start) = footer_offset.checked_sub(items_len) else {
        return Ok(tags);
    };
    if items_start + items_len > len {
        return Ok(tags);
    }
    let items = if items_len > 0 {
        file.read_range(items_start, items_len, MAX_APEV2_TAG_BYTES, "APEv2 tag")?
    } else {
        Vec::new()
    };
    parse_items(&items, version, item_count, &mut tags, cancel);
    Ok(tags)
}

fn text_value(value: &[u8]) -> Option<String> {
    let end = value
        .iter()
        .position(|&byte| byte == 0)
        .unwrap_or(value.len());
    clean_text(String::from_utf8_lossy(&value[..end]).into_owned())
}

fn parse_items(
    data: &[u8],
    version: u32,
    item_count: u32,
    tags: &mut AudioTags,
    cancel: &CancelToken,
) {
    let mut pos = 0usize;
    let mut iterations = 0u32;
    for _ in 0..item_count {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        if cancel.is_cancelled() {
            break;
        }
        let Some(value_size) = read_u32_le(data, &mut pos) else {
            break;
        };
        if version >= APEV2_VERSION {
            // item_flags：数据类型位（文本 / 二进制 / 外链）只影响非标签键的解读；
            // 这里只取认识的文本键，因此读完标志后不按类型过滤。
            let Some(_item_flags) = read_u32_le(data, &mut pos) else {
                break;
            };
        }
        let Some(key_end) = data
            .get(pos..)
            .and_then(|rest| rest.iter().position(|&byte| byte == 0))
            .map(|offset| pos + offset)
        else {
            break;
        };
        let key = data.get(pos..key_end).unwrap_or_default().to_vec();
        pos = key_end + 1;
        let Some(value_end) = pos.checked_add(value_size as usize) else {
            break;
        };
        if value_end > data.len() {
            break;
        }
        let value = &data[pos..value_end];
        pos = value_end;
        let Ok(key) = std::str::from_utf8(&key) else {
            continue;
        };
        let Some(text) = text_value(value) else {
            continue;
        };
        match key.trim().to_ascii_uppercase().as_str() {
            "TITLE" if tags.title.is_none() => tags.title = Some(text),
            "ARTIST" if tags.artist.is_none() => tags.artist = Some(text),
            "ALBUM" if tags.album.is_none() => tags.album = Some(text),
            "ALBUM ARTIST" | "ALBUMARTIST" | "ALBUM_ARTIST" if tags.album_artist.is_none() => {
                tags.album_artist = Some(text);
            }
            "TRACK" | "TRACKNUMBER" if tags.track.is_none() => {
                tags.track = parse_track_number(&text);
            }
            _ => {}
        }
    }
}
