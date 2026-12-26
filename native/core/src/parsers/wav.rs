//! WAV（RIFF/WAVE）标签与时长。
//!
//! 标签来自 `LIST`/`INFO` 子块（`INAM`/`IART`/`IPRD`/`ITRK`），可选的 `id3 ` 块只用来
//! 补 `INFO` 缺的字段（如 `TPE2` 专辑艺术家）与曲目号。`has_cover` 恒为 `false`：
//! 能力表的内嵌封面覆盖不含 `.wav`，`extract_cover` 不对 WAV 声明（见 `native/README.md`）。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::{MAX_ID3V2_TAG_BYTES, MAX_PARSE_ITERATIONS, MAX_WAV_LIST_BYTES};
use crate::path_guard::OpenedFile;

use super::id3v2;
use super::{AudioProbe, AudioTags, CoverPolicy, decode_legacy_text, parse_track_number};

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let len = file.len();
    let mut header = [0u8; 12];
    if file.read_up_to_at(0, &mut header)? < 12
        || &header[..4] != b"RIFF"
        || &header[8..12] != b"WAVE"
    {
        return Err(KernelError::parse_failed("not a RIFF/WAVE file"));
    }
    let mut tags = AudioTags::default();
    let mut extra_id3_tags: Option<AudioTags> = None;
    let mut byte_rate: Option<u64> = None;
    let mut data_len: Option<u64> = None;
    let mut pos: u64 = 12;
    let mut iterations = 0u32;
    while pos + 8 <= len {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let mut chunk_header = [0u8; 8];
        file.read_exact_at(pos, &mut chunk_header)?;
        let chunk_id = [
            chunk_header[0],
            chunk_header[1],
            chunk_header[2],
            chunk_header[3],
        ];
        let size = u64::from(u32::from_le_bytes([
            chunk_header[4],
            chunk_header[5],
            chunk_header[6],
            chunk_header[7],
        ]));
        let data_start = pos + 8;
        let actual_end = data_start.saturating_add(size).min(len);
        match &chunk_id {
            b"fmt " => {
                let available = actual_end.saturating_sub(data_start);
                if available >= 16 {
                    let mut fmt = [0u8; 16];
                    file.read_exact_at(data_start, &mut fmt)?;
                    let channels = u64::from(u16::from_le_bytes([fmt[2], fmt[3]]));
                    let sample_rate =
                        u64::from(u32::from_le_bytes([fmt[4], fmt[5], fmt[6], fmt[7]]));
                    let declared_rate =
                        u64::from(u32::from_le_bytes([fmt[8], fmt[9], fmt[10], fmt[11]]));
                    let block_align = u64::from(u16::from_le_bytes([fmt[12], fmt[13]]));
                    let bits = u64::from(u16::from_le_bytes([fmt[14], fmt[15]]));
                    let rate = if declared_rate > 0 {
                        declared_rate
                    } else if sample_rate > 0 {
                        if block_align > 0 {
                            sample_rate * block_align
                        } else {
                            sample_rate * channels * bits / 8
                        }
                    } else {
                        0
                    };
                    if rate > 0 {
                        byte_rate = Some(rate);
                    }
                }
            }
            b"data" => {
                data_len = Some(actual_end.saturating_sub(data_start));
            }
            b"LIST" => {
                let list_len = actual_end
                    .saturating_sub(data_start)
                    .min(MAX_WAV_LIST_BYTES) as usize;
                if list_len >= 4 {
                    let mut list = vec![0u8; list_len];
                    let read = file.read_up_to_at(data_start, &mut list)?;
                    list.truncate(read);
                    if list.len() >= 4 && &list[..4] == b"INFO" {
                        parse_info(&list[4..], &mut tags, cancel);
                    }
                }
            }
            b"id3 " | b"ID3 " => {
                let chunk_len = actual_end.saturating_sub(data_start);
                if chunk_len > 0 && chunk_len <= MAX_ID3V2_TAG_BYTES && extra_id3_tags.is_none() {
                    let mut chunk = vec![0u8; chunk_len as usize];
                    let read = file.read_up_to_at(data_start, &mut chunk)?;
                    chunk.truncate(read);
                    if let Some(parsed) =
                        id3v2::read_from_slice(&chunk, CoverPolicy::Ignore, cancel)?
                    {
                        extra_id3_tags = Some(parsed.tags);
                    }
                }
            }
            _ => {}
        }
        let next = data_start.saturating_add(size).saturating_add(size & 1);
        if next <= pos {
            break;
        }
        pos = next;
    }
    if let Some(extra) = extra_id3_tags {
        if tags.title.is_none() {
            tags.title = extra.title;
        }
        if tags.artist.is_none() {
            tags.artist = extra.artist;
        }
        if tags.album.is_none() {
            tags.album = extra.album;
        }
        if tags.album_artist.is_none() {
            tags.album_artist = extra.album_artist;
        }
        if tags.track.is_none() {
            tags.track = extra.track;
        }
    }
    let duration = match (byte_rate, data_len) {
        (Some(rate), Some(bytes)) if rate > 0 => {
            let seconds = bytes as f64 / rate as f64;
            if seconds.is_finite() && seconds > 0.0 {
                Some(seconds)
            } else {
                None
            }
        }
        _ => None,
    };
    Ok(AudioProbe {
        format: "wav",
        tags,
        duration,
        has_cover: false,
    })
}

/// `LIST`/`INFO` 子块：`INAM` 标题、`IART` 艺术家、`IPRD` 专辑、`ITRK` 曲目号。
fn parse_info(data: &[u8], tags: &mut AudioTags, cancel: &CancelToken) {
    let mut pos = 0usize;
    let mut iterations = 0u32;
    while pos + 8 <= data.len() {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        if cancel.is_cancelled() {
            break;
        }
        let id = &data[pos..pos + 4];
        let size = u32::from_le_bytes([data[pos + 4], data[pos + 5], data[pos + 6], data[pos + 7]])
            as usize;
        let value_start = pos + 8;
        let value_end = value_start.saturating_add(size).min(data.len());
        let value = &data[value_start..value_end];
        match id {
            b"INAM" => {
                if tags.title.is_none() {
                    tags.title = decode_legacy_text(value);
                }
            }
            b"IART" => {
                if tags.artist.is_none() {
                    tags.artist = decode_legacy_text(value);
                }
            }
            b"IPRD" => {
                if tags.album.is_none() {
                    tags.album = decode_legacy_text(value);
                }
            }
            b"ITRK" if tags.track.is_none() => {
                tags.track = decode_legacy_text(value).and_then(|text| parse_track_number(&text));
            }
            _ => {}
        }
        let next = value_start.saturating_add(size).saturating_add(size & 1);
        if next <= pos {
            break;
        }
        pos = next;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::path::{Path, PathBuf};

    use crate::parsers::AudioProbe;

    fn riff_chunk(id: &[u8; 4], payload: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        out.extend_from_slice(id);
        out.extend_from_slice(&(payload.len() as u32).to_le_bytes());
        out.extend_from_slice(payload);
        if payload.len() % 2 == 1 {
            out.push(0);
        }
        out
    }

    fn info_chunk(entries: &[(&[u8; 4], &str)]) -> Vec<u8> {
        let mut body = b"INFO".to_vec();
        for (id, value) in entries {
            body.extend(riff_chunk(id, value.as_bytes()));
        }
        riff_chunk(b"LIST", &body)
    }

    fn build_wav(chunks: &[Vec<u8>]) -> Vec<u8> {
        let body: Vec<u8> = chunks.iter().flatten().copied().collect();
        let mut out = b"RIFF".to_vec();
        out.extend_from_slice(&((body.len() + 4) as u32).to_le_bytes());
        out.extend_from_slice(b"WAVE");
        out.extend_from_slice(&body);
        out
    }

    fn fmt_chunk() -> Vec<u8> {
        let mut fmt = Vec::new();
        fmt.extend_from_slice(&1u16.to_le_bytes()); // PCM
        fmt.extend_from_slice(&1u16.to_le_bytes()); // mono
        fmt.extend_from_slice(&8000u32.to_le_bytes()); // sample rate
        fmt.extend_from_slice(&16000u32.to_le_bytes()); // byte rate
        fmt.extend_from_slice(&2u16.to_le_bytes()); // block align
        fmt.extend_from_slice(&16u16.to_le_bytes()); // bits
        riff_chunk(b"fmt ", &fmt)
    }

    fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
        use std::sync::atomic::{AtomicU64, Ordering};
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let sequence = COUNTER.fetch_add(1, Ordering::SeqCst);
        let mut path = std::env::temp_dir();
        path.push(format!(
            "cubby-kernel-wav-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn open(path: &Path) -> OpenedFile {
        crate::path_guard::open_media(&path.to_string_lossy(), 64 * 1024 * 1024).unwrap()
    }

    fn probe(wav: &[u8]) -> AudioProbe {
        let path = write_temp("a.wav", wav);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        let _ = std::fs::remove_file(&path);
        probe
    }

    #[test]
    fn parses_info_tags_and_duration() {
        let data = vec![0u8; 8000];
        let wav = build_wav(&[
            fmt_chunk(),
            info_chunk(&[
                (b"INAM", "Cubby Sample"),
                (b"IART", "Cubby"),
                (b"IPRD", "Album"),
                (b"ITRK", "7"),
            ]),
            riff_chunk(b"data", &data),
        ]);
        let probe = probe(&wav);
        assert_eq!(probe.format, "wav");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.album.as_deref(), Some("Album"));
        assert_eq!(probe.tags.track, Some(7));
        assert_eq!(probe.tags.album_artist, None);
        assert_eq!(probe.duration, Some(0.5));
        assert!(!probe.has_cover);
    }

    #[test]
    fn data_chunk_extending_past_eof_is_clamped() {
        let mut wav = build_wav(&[fmt_chunk()]);
        wav.extend_from_slice(b"data");
        wav.extend_from_slice(&1_000_000u32.to_le_bytes());
        wav.extend_from_slice(&[0u8; 1600]);
        let probe = probe(&wav);
        assert_eq!(probe.duration, Some(0.1));
    }

    #[test]
    fn missing_info_tags_stay_none_and_id3_chunk_fills_fields() {
        let mut frame = b"TPE2".to_vec();
        frame.extend_from_slice(&8u32.to_be_bytes());
        frame.extend_from_slice(&[0, 0, 3]);
        frame.extend_from_slice(b"CubbyAA");
        let mut id3 = vec![b'I', b'D', b'3', 3, 0, 0];
        id3.extend_from_slice(&[0, 0, 0, 18]);
        id3.extend_from_slice(&frame);
        let wav = build_wav(&[
            fmt_chunk(),
            riff_chunk(b"id3 ", &id3),
            riff_chunk(b"data", &[0u8; 160]),
        ]);
        let probe = probe(&wav);
        assert_eq!(probe.tags.album_artist.as_deref(), Some("CubbyAA"));
        assert_eq!(probe.tags.title, None);
        assert_eq!(probe.tags.artist, None);
        assert_eq!(probe.duration, Some(0.01));
    }

    #[test]
    fn rejects_non_wave_input() {
        let path = write_temp("bad.wav", b"not a wave file at all");
        let mut file = open(&path);
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, crate::error::ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
