//! Ogg 容器：`.ogg`（Vorbis 或 Opus 流）与 `.opus`（Opus 流）的标签与时长。
//!
//! 顺序扫描 Ogg 页：前两个逻辑包分别是识别头与注释头（Vorbis comment / OpusTags），
//! 支持跨页续传；随后只跳过页数据并记录最后一个有效 granule position。Vorbis 时长 =
//! 末 granule / 采样率；Opus 时长 = (末 granule - pre-skip) / 48000。`.ogg` 里的 Opus
//! 流按容器内容判定为 `opus`（`format` 只用于诊断）。
//!
//! `.ogg` / `.opus` 不在 `parsers.embedded_cover` 里（即使 Vorbis comment 带
//! `METADATA_BLOCK_PICTURE` 也不取），`has_cover` 恒为 `false`。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::{MAX_OGG_PACKET_BYTES, MAX_PARSE_ITERATIONS};
use crate::path_guard::OpenedFile;

use super::vorbis;
use super::{AudioProbe, AudioTags};

const PAGE_HEADER_BYTES: usize = 27;
const OPUS_SAMPLE_RATE: u32 = 48_000;

/// 解析 Ogg 页并收集前两个逻辑包；返回（识别头, 注释头, 末 granule）。
fn read_packets(
    file: &mut OpenedFile,
    cancel: &CancelToken,
) -> KernelResult<(Vec<u8>, Vec<u8>, Option<u64>)> {
    let len = file.len();
    let mut pos: u64 = 0;
    let mut packets: Vec<Vec<u8>> = Vec::new();
    let mut current: Vec<u8> = Vec::new();
    let mut last_granule: Option<u64> = None;
    let mut iterations = 0u32;
    let mut first_page = true;
    while pos + PAGE_HEADER_BYTES as u64 <= len {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let mut header = [0u8; PAGE_HEADER_BYTES];
        if file.read_up_to_at(pos, &mut header)? < PAGE_HEADER_BYTES {
            break;
        }
        if &header[..4] != b"OggS" || header[4] != 0 {
            if first_page {
                return Err(KernelError::parse_failed("not an Ogg page stream"));
            }
            break;
        }
        first_page = false;
        let granule = u64::from_le_bytes([
            header[6], header[7], header[8], header[9], header[10], header[11], header[12],
            header[13],
        ]);
        let segment_count = usize::from(header[26]);
        let segment_table_start = pos + PAGE_HEADER_BYTES as u64;
        if segment_table_start + segment_count as u64 > len {
            break;
        }
        let mut lacing = vec![0u8; segment_count];
        if segment_count > 0 {
            file.read_exact_at(segment_table_start, &mut lacing)?;
        }
        let data_start = segment_table_start + segment_count as u64;
        let data_len: u64 = lacing.iter().map(|&segment| u64::from(segment)).sum();
        let page_end = data_start.saturating_add(data_len);
        if page_end > len {
            break;
        }
        if packets.len() < 2 && !lacing.is_empty() {
            let mut payload = vec![0u8; data_len as usize];
            file.read_exact_at(data_start, &mut payload)?;
            let mut cursor = 0usize;
            for &segment in &lacing {
                let segment = usize::from(segment);
                let Some(chunk) = payload.get(cursor..cursor + segment) else {
                    break;
                };
                cursor += segment;
                let Some(size) = current.len().checked_add(segment) else {
                    return Err(KernelError::too_large("Ogg packet size overflow"));
                };
                if size as u64 > MAX_OGG_PACKET_BYTES {
                    return Err(KernelError::too_large(format!(
                        "Ogg packet is larger than the {MAX_OGG_PACKET_BYTES}-byte limit"
                    )));
                }
                current.extend_from_slice(chunk);
                if segment < 255 {
                    packets.push(std::mem::take(&mut current));
                    if packets.len() == 2 {
                        break;
                    }
                }
            }
        }
        if granule != u64::MAX {
            last_granule = Some(granule);
        }
        if page_end <= pos {
            break;
        }
        pos = page_end;
    }
    if packets.len() < 2 {
        return Err(KernelError::parse_failed(
            "Ogg stream is missing its identification or comment packet",
        ));
    }
    let mut iterator = packets.into_iter();
    let identification = iterator.next().unwrap_or_default();
    let comment = iterator.next().unwrap_or_default();
    Ok((identification, comment, last_granule))
}

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let (identification, comment, last_granule) = read_packets(file, cancel)?;
    let mut tags = AudioTags::default();
    if identification.starts_with(b"\x01vorbis") {
        if identification.len() < 16 {
            return Err(KernelError::parse_failed(
                "truncated Vorbis identification header",
            ));
        }
        let sample_rate = u32::from_le_bytes([
            identification[12],
            identification[13],
            identification[14],
            identification[15],
        ]);
        let Some(body) = comment.strip_prefix(b"\x03vorbis") else {
            return Err(KernelError::parse_failed("invalid Vorbis comment header"));
        };
        vorbis::parse_comment_block(body, &mut tags, cancel)?;
        let duration = match last_granule {
            Some(granule) if sample_rate > 0 && granule > 0 => {
                let seconds = granule as f64 / f64::from(sample_rate);
                (seconds.is_finite() && seconds > 0.0).then_some(seconds)
            }
            _ => None,
        };
        return Ok(AudioProbe {
            format: "ogg",
            tags,
            duration,
            has_cover: false,
        });
    }
    if identification.starts_with(b"OpusHead") {
        if identification.len() < 12 {
            return Err(KernelError::parse_failed("truncated OpusHead header"));
        }
        let pre_skip = u64::from(u16::from_le_bytes([identification[10], identification[11]]));
        let Some(body) = comment.strip_prefix(b"OpusTags") else {
            return Err(KernelError::parse_failed("invalid OpusTags header"));
        };
        vorbis::parse_comment_block(body, &mut tags, cancel)?;
        let duration = match last_granule {
            Some(granule) if granule > pre_skip => {
                let seconds = (granule - pre_skip) as f64 / f64::from(OPUS_SAMPLE_RATE);
                (seconds.is_finite() && seconds > 0.0).then_some(seconds)
            }
            _ => None,
        };
        return Ok(AudioProbe {
            format: "opus",
            tags,
            duration,
            has_cover: false,
        });
    }
    Err(KernelError::parse_failed(
        "Ogg stream is neither Vorbis nor Opus",
    ))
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
            "cubby-kernel-ogg-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn ogg_page_with_lacing(
        header_type: u8,
        granule: u64,
        sequence: u32,
        lacing: &[u8],
        body: &[u8],
    ) -> Vec<u8> {
        let mut page = Vec::new();
        page.extend_from_slice(b"OggS");
        page.push(0);
        page.push(header_type);
        page.extend_from_slice(&granule.to_le_bytes());
        page.extend_from_slice(&1u32.to_le_bytes()); // serial
        page.extend_from_slice(&sequence.to_le_bytes());
        page.extend_from_slice(&0u32.to_le_bytes()); // checksum（解析器不校验）
        page.push(lacing.len() as u8);
        page.extend_from_slice(lacing);
        page.extend_from_slice(body);
        page
    }

    fn ogg_page(header_type: u8, granule: u64, sequence: u32, segments: &[&[u8]]) -> Vec<u8> {
        let mut lacing: Vec<u8> = Vec::new();
        let mut body: Vec<u8> = Vec::new();
        for segment in segments {
            let mut remaining = segment.len();
            loop {
                if remaining >= 255 {
                    lacing.push(255);
                    remaining -= 255;
                } else {
                    lacing.push(remaining as u8);
                    break;
                }
            }
            body.extend_from_slice(segment);
        }
        ogg_page_with_lacing(header_type, granule, sequence, &lacing, &body)
    }

    fn vorbis_identification(sample_rate: u32) -> Vec<u8> {
        let mut packet = b"\x01vorbis".to_vec();
        packet.extend_from_slice(&0u32.to_le_bytes());
        packet.push(2); // channels
        packet.extend_from_slice(&sample_rate.to_le_bytes());
        packet.extend_from_slice(&[0u8; 12]); // bitrates
        packet.push(0xB8);
        packet.push(1); // framing
        packet
    }

    fn vorbis_comment(entries: &[(&str, &str)]) -> Vec<u8> {
        let mut packet = b"\x03vorbis".to_vec();
        let vendor = b"cubby test";
        packet.extend_from_slice(&(vendor.len() as u32).to_le_bytes());
        packet.extend_from_slice(vendor);
        packet.extend_from_slice(&(entries.len() as u32).to_le_bytes());
        for (key, value) in entries {
            let entry = format!("{key}={value}");
            packet.extend_from_slice(&(entry.len() as u32).to_le_bytes());
            packet.extend_from_slice(entry.as_bytes());
        }
        packet.push(1); // framing
        packet
    }

    fn opus_head(pre_skip: u16) -> Vec<u8> {
        let mut packet = b"OpusHead".to_vec();
        packet.push(1);
        packet.push(2);
        packet.extend_from_slice(&pre_skip.to_le_bytes());
        packet.extend_from_slice(&48_000u32.to_le_bytes());
        packet.extend_from_slice(&[0u8; 2]);
        packet.push(0);
        packet
    }

    fn opus_tags(entries: &[(&str, &str)]) -> Vec<u8> {
        let mut packet = b"OpusTags".to_vec();
        let vendor = b"cubby test";
        packet.extend_from_slice(&(vendor.len() as u32).to_le_bytes());
        packet.extend_from_slice(vendor);
        packet.extend_from_slice(&(entries.len() as u32).to_le_bytes());
        for (key, value) in entries {
            let entry = format!("{key}={value}");
            packet.extend_from_slice(&(entry.len() as u32).to_le_bytes());
            packet.extend_from_slice(entry.as_bytes());
        }
        packet
    }

    fn build_vorbis(comment_payload: &[u8], granule: u64) -> Vec<u8> {
        let mut out = ogg_page(0x02, 0, 0, &[&vorbis_identification(44_100)]);
        out.extend(ogg_page(0x00, 0, 1, &[comment_payload]));
        out.extend(ogg_page(0x00, 0, 2, &[b"\x05vorbissetup"]));
        out.extend(ogg_page(0x04, granule, 3, &[b"audio"]));
        out
    }

    fn build_opus(comment_payload: &[u8], granule: u64) -> Vec<u8> {
        let mut out = ogg_page(0x02, 0, 0, &[&opus_head(312)]);
        out.extend(ogg_page(0x00, 0, 1, &[comment_payload]));
        out.extend(ogg_page(0x04, granule, 2, &[b"audio"]));
        out
    }

    fn open(path: &Path) -> OpenedFile {
        open_media(&path.to_string_lossy(), 64 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_vorbis_tags_and_granule_duration() {
        let comment = vorbis_comment(&[
            ("TITLE", "Cubby Sample OGG"),
            ("ARTIST", "Cubby"),
            ("ALBUM", "Cubby Album"),
            ("ALBUMARTIST", "Cubby"),
            ("TRACKNUMBER", "6/12"),
        ]);
        let bytes = build_vorbis(&comment, 88_200);
        let path = write_temp("a.ogg", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "ogg");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample OGG"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.album.as_deref(), Some("Cubby Album"));
        assert_eq!(probe.tags.album_artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.track, Some(6));
        assert_eq!(probe.duration, Some(2.0));
        assert!(!probe.has_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn vorbis_comment_spanning_pages_is_reassembled() {
        let padding = "x".repeat(300);
        let comment = vorbis_comment(&[
            ("COMMENT", padding.as_str()),
            ("TITLE", "Spanning Title"),
            ("ARTIST", "Cubby"),
        ]);
        let mut out = ogg_page(0x02, 0, 0, &[&vorbis_identification(48_000)]);
        // 注释包超过 255 字节：第一页只有续传段 [255]（不结束包），第二页放余下部分。
        out.extend(ogg_page_with_lacing(0x00, 0, 1, &[255], &comment[..255]));
        out.extend(ogg_page_with_lacing(
            0x01,
            0,
            2,
            &[(comment.len() - 255) as u8],
            &comment[255..],
        ));
        out.extend(ogg_page(0x04, 96_000, 3, &[b"audio"]));
        let path = write_temp("span.ogg", &out);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.title.as_deref(), Some("Spanning Title"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.duration, Some(2.0));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn parses_opus_with_pre_skip() {
        let tags = opus_tags(&[
            ("TITLE", "Cubby Sample OPUS"),
            ("ARTIST", "Cubby"),
            ("ALBUM", "Cubby Album"),
            ("ALBUMARTIST", "Cubby"),
            ("TRACKNUMBER", "9"),
        ]);
        let bytes = build_opus(&tags, 96_312);
        let path = write_temp("a.opus", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "opus");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample OPUS"));
        assert_eq!(probe.tags.track, Some(9));
        assert_eq!(probe.duration, Some(2.0));
        assert!(!probe.has_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn opus_stream_inside_ogg_reports_opus_format() {
        let bytes = build_opus(&opus_tags(&[("TITLE", "Ogg Opus")]), 48_312);
        let path = write_temp("ogginner.ogg", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "opus");
        assert_eq!(probe.duration, Some(1.0));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn missing_granule_leaves_duration_null() {
        let comment = vorbis_comment(&[("TITLE", "No Granule")]);
        let mut out = ogg_page(0x02, 0, 0, &[&vorbis_identification(44_100)]);
        out.extend(ogg_page(0x00, 0, 1, &[&comment]));
        out.extend(ogg_page(0x00, u64::MAX, 2, &[b"audio"]));
        let path = write_temp("nogranule.ogg", &out);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.title.as_deref(), Some("No Granule"));
        assert_eq!(probe.duration, None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn unknown_ogg_codec_fails_to_parse() {
        let mut bytes = ogg_page(0x02, 0, 0, &[b"not a known codec"]);
        bytes.extend(ogg_page(0x04, 0, 1, &[b"x"]));
        let path = write_temp("unknown.ogg", &bytes);
        let mut file = open(&path);
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn non_ogg_input_fails_to_parse() {
        let path = write_temp("bad.ogg", b"RIFF not an ogg page stream at all");
        let mut file = open(&path);
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
