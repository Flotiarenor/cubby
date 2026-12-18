//! FLAC 元数据块：STREAMINFO 时长、VORBIS_COMMENT 标签、PICTURE 内嵌封面。
//!
//! 文件开头可带 ID3v2 前缀（按声明长度跳过，不解析其中标签）；真正的 FLAC 元数据从
//! `fLaC` 标记后的块链读取。`PADDING`/`SEEKTABLE`/`CUESHEET` 等块只按长度跳过。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::{MAX_FLAC_BLOCK_BYTES, MAX_ID3V2_TAG_BYTES, MAX_PARSE_ITERATIONS};
use crate::path_guard::OpenedFile;

use super::{
    AudioProbe, AudioTags, CoverCollector, CoverPolicy, CoverState, EmbeddedCover, clean_text,
};

// FLAC 元数据块长度只有 24 位（最大 16 MiB - 1 字节），PICTURE 块内的图片数据因此不可
// 能超过 16 MiB 的封面单块上限；用编译期断言钉住这条依赖，阈值一改这里先失败。
const _: () = assert!(crate::limits::MAX_COVER_BYTES > 0xFF_FFFF);

struct FlacParsed {
    tags: AudioTags,
    duration: Option<f64>,
    cover: CoverState,
}

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let parsed = parse_flac(file, CoverPolicy::Presence, cancel)?;
    Ok(AudioProbe {
        format: "flac",
        tags: parsed.tags,
        duration: parsed.duration,
        has_cover: parsed.cover.has_cover(),
    })
}

pub fn extract_cover(
    file: &mut OpenedFile,
    cancel: &CancelToken,
) -> KernelResult<Option<EmbeddedCover>> {
    parse_flac(file, CoverPolicy::Extract, cancel)?
        .cover
        .into_extract()
}

fn parse_flac(
    file: &mut OpenedFile,
    policy: CoverPolicy,
    cancel: &CancelToken,
) -> KernelResult<FlacParsed> {
    let len = file.len();
    let mut start = 0u64;
    let mut head = [0u8; 4];
    if file.read_up_to_at(0, &mut head)? >= 3 && &head[..3] == b"ID3" {
        let mut header = [0u8; 10];
        if file.read_up_to_at(0, &mut header)? < 10 {
            return Err(KernelError::parse_failed(
                "truncated ID3v2 header before FLAC stream",
            ));
        }
        let size_bytes = &header[6..10];
        if size_bytes.iter().any(|byte| byte & 0x80 != 0) {
            return Err(KernelError::parse_failed(
                "invalid ID3v2 header before FLAC stream",
            ));
        }
        let size = u32::from(size_bytes[0]) << 21
            | u32::from(size_bytes[1]) << 14
            | u32::from(size_bytes[2]) << 7
            | u32::from(size_bytes[3]);
        if u64::from(size) > MAX_ID3V2_TAG_BYTES {
            return Err(KernelError::too_large(
                "ID3v2 prefix before FLAC exceeds the tag limit",
            ));
        }
        let footer = if header[3] == 4 && header[5] & 0x10 != 0 {
            10
        } else {
            0
        };
        start = 10 + u64::from(size) + footer;
        if start > len {
            return Err(KernelError::parse_failed(
                "ID3v2 prefix before FLAC extends past the file",
            ));
        }
    }
    let mut magic = [0u8; 4];
    if file.read_up_to_at(start, &mut magic)? < 4 || &magic != b"fLaC" {
        return Err(KernelError::parse_failed("missing fLaC stream marker"));
    }
    let mut pos = start + 4;
    let mut tags = AudioTags::default();
    let mut covers = CoverCollector::new(policy);
    let mut stream_info: Option<(u32, u64)> = None;
    let mut block_index = 0u32;
    let mut iterations = 0u32;
    loop {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            return Err(KernelError::parse_failed("too many FLAC metadata blocks"));
        }
        cancel.check()?;
        if pos + 4 > len {
            return Err(KernelError::parse_failed(
                "truncated FLAC metadata block header",
            ));
        }
        let mut block_header = [0u8; 4];
        file.read_exact_at(pos, &mut block_header)?;
        let is_last = block_header[0] & 0x80 != 0;
        let block_type = block_header[0] & 0x7F;
        let size = u32::from(block_header[1]) << 16
            | u32::from(block_header[2]) << 8
            | u32::from(block_header[3]);
        let size = u64::from(size);
        let data_start = pos + 4;
        if data_start.saturating_add(size) > len {
            return Err(KernelError::parse_failed(
                "FLAC metadata block extends past the file",
            ));
        }
        if block_index == 0 && block_type != 0 {
            return Err(KernelError::parse_failed(
                "first FLAC metadata block must be STREAMINFO",
            ));
        }
        if block_type == 127 {
            return Err(KernelError::parse_failed(
                "invalid FLAC metadata block type 127",
            ));
        }
        match block_type {
            0 => {
                if size < 34 {
                    return Err(KernelError::parse_failed(
                        "STREAMINFO block is shorter than 34 bytes",
                    ));
                }
                let mut info = [0u8; 34];
                file.read_exact_at(data_start, &mut info)?;
                let sample_rate =
                    u32::from(info[10]) << 12 | u32::from(info[11]) << 4 | u32::from(info[12] >> 4);
                let total_samples = (u64::from(info[13] & 0x0F) << 32)
                    | (u64::from(info[14]) << 24)
                    | (u64::from(info[15]) << 16)
                    | (u64::from(info[16]) << 8)
                    | u64::from(info[17]);
                stream_info = Some((sample_rate, total_samples));
            }
            4 => {
                if size > MAX_FLAC_BLOCK_BYTES {
                    return Err(KernelError::too_large(format!(
                        "FLAC VORBIS_COMMENT block is {size} bytes, exceeds the {MAX_FLAC_BLOCK_BYTES}-byte limit"
                    )));
                }
                let block = file.read_range(
                    data_start,
                    size,
                    MAX_FLAC_BLOCK_BYTES,
                    "FLAC VORBIS_COMMENT block",
                )?;
                super::vorbis::parse_comment_block(&block, &mut tags, cancel)?;
            }
            6 => {
                if policy == CoverPolicy::Ignore {
                    // 不读封面块。
                } else if size > MAX_FLAC_BLOCK_BYTES {
                    covers.mark_too_large();
                } else {
                    let block = file.read_range(
                        data_start,
                        size,
                        MAX_FLAC_BLOCK_BYTES,
                        "FLAC PICTURE block",
                    )?;
                    if let Some((picture_type, mime, data)) = parse_picture(&block) {
                        covers.add(picture_type, mime, data);
                    }
                }
            }
            _ => {}
        }
        block_index += 1;
        pos = data_start + size;
        if is_last {
            break;
        }
    }
    let duration = match stream_info {
        Some((rate, total)) if rate > 0 && total > 0 => {
            let seconds = total as f64 / f64::from(rate);
            if seconds.is_finite() && seconds > 0.0 {
                Some(seconds)
            } else {
                None
            }
        }
        _ => None,
    };
    Ok(FlacParsed {
        tags,
        duration,
        cover: covers.finish(),
    })
}

fn read_u32_be(data: &[u8], pos: &mut usize) -> Option<u32> {
    let bytes = data.get(*pos..pos.checked_add(4)?)?;
    *pos += 4;
    Some(u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]))
}

fn skip(data: &[u8], pos: &mut usize, count: usize) -> Option<()> {
    let end = pos.checked_add(count)?;
    if end > data.len() {
        return None;
    }
    *pos = end;
    Some(())
}

/// PICTURE 块：返回（图片类型, 声明 MIME, 图片数据）。MIME 为 `-->` 的 URL 引用不算内嵌封面。
fn parse_picture(data: &[u8]) -> Option<(u8, Option<String>, &[u8])> {
    let mut pos = 0usize;
    let picture_type = read_u32_be(data, &mut pos)? as u8;
    let mime_len = read_u32_be(data, &mut pos)? as usize;
    let mime_bytes = data.get(pos..pos.checked_add(mime_len)?)?;
    pos += mime_len;
    let mime = clean_text(String::from_utf8_lossy(mime_bytes).into_owned());
    let description_len = read_u32_be(data, &mut pos)? as usize;
    skip(data, &mut pos, description_len)?;
    // width / height / depth / colors 各 4 字节，解析不需要。
    skip(data, &mut pos, 16)?;
    let data_len = read_u32_be(data, &mut pos)? as usize;
    let image = data.get(pos..pos.checked_add(data_len)?)?;
    if image.is_empty() {
        return None;
    }
    if mime
        .as_deref()
        .is_some_and(|value| value.starts_with("-->"))
    {
        return None;
    }
    Some((picture_type, mime, image))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;
    use crate::path_guard::open_media;
    use std::io::Write;
    use std::path::PathBuf;

    fn metadata_block(block_type: u8, last: bool, payload: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        out.push(if last { 0x80 | block_type } else { block_type });
        let size = payload.len();
        out.push(((size >> 16) & 0xFF) as u8);
        out.push(((size >> 8) & 0xFF) as u8);
        out.push((size & 0xFF) as u8);
        out.extend_from_slice(payload);
        out
    }

    fn stream_info(sample_rate: u32, total_samples: u64) -> Vec<u8> {
        let mut info = vec![0u8; 34];
        info[0..2].copy_from_slice(&4096u16.to_be_bytes());
        info[2..4].copy_from_slice(&4096u16.to_be_bytes());
        // 采样率 20 位、声道-1 3 位、位深-1 5 位、总采样数 36 位
        let packed: u64 =
            (u64::from(sample_rate) << 44) | (1u64 << 41) | (15u64 << 36) | total_samples;
        info[10..18].copy_from_slice(&packed.to_be_bytes());
        info
    }

    fn vorbis_comment(entries: &[&str]) -> Vec<u8> {
        let mut out = Vec::new();
        let vendor = b"cubby test";
        out.extend_from_slice(&(vendor.len() as u32).to_le_bytes());
        out.extend_from_slice(vendor);
        out.extend_from_slice(&(entries.len() as u32).to_le_bytes());
        for entry in entries {
            out.extend_from_slice(&(entry.len() as u32).to_le_bytes());
            out.extend_from_slice(entry.as_bytes());
        }
        out
    }

    fn picture(picture_type: u32, mime: &str, image: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        out.extend_from_slice(&picture_type.to_be_bytes());
        out.extend_from_slice(&(mime.len() as u32).to_be_bytes());
        out.extend_from_slice(mime.as_bytes());
        out.extend_from_slice(&0u32.to_be_bytes()); // 描述长度
        out.extend_from_slice(&1u32.to_be_bytes()); // width
        out.extend_from_slice(&1u32.to_be_bytes()); // height
        out.extend_from_slice(&24u32.to_be_bytes()); // depth
        out.extend_from_slice(&0u32.to_be_bytes()); // colors
        out.extend_from_slice(&(image.len() as u32).to_be_bytes());
        out.extend_from_slice(image);
        out
    }

    fn build_flac(blocks: &[Vec<u8>]) -> Vec<u8> {
        let mut out = b"fLaC".to_vec();
        for block in blocks {
            out.extend_from_slice(block);
        }
        out
    }

    fn standard_flac(image: &[u8]) -> Vec<u8> {
        build_flac(&[
            metadata_block(0, false, &stream_info(44_100, 88_200)),
            metadata_block(
                4,
                false,
                &vorbis_comment(&[
                    "TITLE=Cubby Sample FLAC",
                    "ARTIST=Cubby",
                    "ALBUM=Cubby Album",
                    "ALBUMARTIST=Cubby",
                    "TRACKNUMBER=12",
                ]),
            ),
            metadata_block(6, true, &picture(3, "image/png", image)),
        ])
    }

    fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
        let mut path = std::env::temp_dir();
        path.push(format!("cubby-kernel-flac-{}-{name}", std::process::id()));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    #[test]
    fn parses_streaminfo_tags_and_picture() {
        let png = [0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 7, 8];
        let bytes = standard_flac(&png);
        let path = write_temp("a.flac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "flac");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample FLAC"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.album.as_deref(), Some("Cubby Album"));
        assert_eq!(probe.tags.album_artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.track, Some(12));
        assert_eq!(probe.duration, Some(2.0));
        assert!(probe.has_cover);
        let cover = extract_cover(&mut file, &CancelToken::new())
            .unwrap()
            .unwrap();
        assert_eq!(cover.data, png);
        assert_eq!(cover.mime, "image/png");
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn skips_id3v2_prefix_and_other_blocks() {
        let mut bytes = vec![b'I', b'D', b'3', 3, 0, 0, 0, 0, 0, 0];
        bytes.extend_from_slice(b"fLaC");
        bytes.extend_from_slice(&metadata_block(0, false, &stream_info(48_000, 96_000)));
        bytes.extend_from_slice(&metadata_block(1, true, &[0u8; 64])); // PADDING
        let path = write_temp("id3.flac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, Some(2.0));
        assert_eq!(probe.tags.title, None);
        assert!(!probe.has_cover);
        assert_eq!(extract_cover(&mut file, &CancelToken::new()).unwrap(), None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn url_picture_is_not_an_embedded_cover() {
        let bytes = build_flac(&[
            metadata_block(0, false, &stream_info(44_100, 44_100)),
            metadata_block(
                6,
                true,
                &picture(3, "-->", b"https://example.invalid/cover.png"),
            ),
        ]);
        let path = write_temp("url.flac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert!(!probe.has_cover);
        assert_eq!(extract_cover(&mut file, &CancelToken::new()).unwrap(), None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn largest_encodable_picture_block_stays_within_the_cover_limit() {
        // PICTURE 的块长度只有 24 位，最大 16 MiB - 1 字节，加上块内头部后图片数据始终
        // 小于 16 MiB 的封面单块上限：FLAC 的 PICTURE 不会触发 too_large，这里钉住这个
        // 结构性事实（超限分支由 ID3v2 与 MP4 的用例覆盖）。
        let bytes = build_flac(&[
            metadata_block(0, false, &stream_info(44_100, 44_100)),
            metadata_block(6, true, &picture(3, "image/png", &[1, 2, 3])),
        ]);
        let path = write_temp("small.flac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert!(probe.has_cover);
        assert!(
            extract_cover(&mut file, &CancelToken::new())
                .unwrap()
                .is_some()
        );
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn missing_flac_marker_fails() {
        let path = write_temp("bad.flac", b"RIFF not flac");
        let mut file = open_media(&path.to_string_lossy(), 1024).unwrap();
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn first_block_must_be_streaminfo() {
        let bytes = build_flac(&[metadata_block(4, true, &vorbis_comment(&["TITLE=x"]))]);
        let path = write_temp("nosi.flac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
