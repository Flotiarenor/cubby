//! AAC（raw ADTS）：标签与内嵌封面来自文件开头的 ID3v2 标签，时长由 ADTS 帧头累计。
//!
//! 原始 ADTS 流没有标题 / 艺术家等标签原语；没有 ID3v2 时这些字段为 `null`。ADTS
//! 每个同步帧贡献 `1024 × (raw_data_blocks + 1)` 个采样，时长 = 总采样 / 采样率。
//! `extract_cover` 是 S2a 起的最小路径：只取开头 ID3v2 的 `APIC`。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::MAX_PARSE_ITERATIONS;
use crate::path_guard::OpenedFile;

use super::id3v2;
use super::{AudioProbe, CoverPolicy, EmbeddedCover};

/// ADTS `sampling_frequency_index` → 采样率（索引 13/14 保留，15 为显式采样率，均不支持）。
const ADTS_SAMPLE_RATES: [u32; 13] = [
    96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350,
];

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let len = file.len();
    let tag = id3v2::read_file_tag(file, CoverPolicy::Presence, cancel)?;
    let audio_start = tag.as_ref().map(|tag| tag.total_size).unwrap_or(0).min(len);
    let tags = tag.as_ref().map(|tag| tag.tags.clone()).unwrap_or_default();
    let has_cover = tag.as_ref().is_some_and(|tag| tag.cover.has_cover());
    let duration = adts_duration(file, audio_start, len, cancel)?;
    if tag.is_none() && duration.is_none() {
        return Err(KernelError::parse_failed(
            "no ID3v2 tag or ADTS frame found",
        ));
    }
    Ok(AudioProbe {
        format: "aac",
        tags,
        duration,
        has_cover,
    })
}

pub fn extract_cover(
    file: &mut OpenedFile,
    cancel: &CancelToken,
) -> KernelResult<Option<EmbeddedCover>> {
    match id3v2::read_file_tag(file, CoverPolicy::Extract, cancel)? {
        Some(tag) => tag.cover.into_extract(),
        None => Ok(None),
    }
}

/// 顺序扫描 ADTS 帧；第一帧不合法即视为没有 ADTS 流，中途遇到不合法 / 截断帧则停在那里。
fn adts_duration(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    cancel: &CancelToken,
) -> KernelResult<Option<f64>> {
    let mut pos = start;
    let mut total_samples: u64 = 0;
    let mut sample_rate: Option<u32> = None;
    let mut frames: u32 = 0;
    let mut iterations = 0u32;
    let mut header = [0u8; 7];
    while pos + 7 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        if file.read_up_to_at(pos, &mut header)? < 7 {
            break;
        }
        // 同步字 12 位全 1、layer 为 0；ID 与 protection_absent 位不参与掩码。
        if header[0] != 0xFF || (header[1] & 0xF6) != 0xF0 {
            if frames == 0 {
                return Ok(None);
            }
            break;
        }
        let rate_index = usize::from((header[2] >> 2) & 0x0F);
        let Some(&rate) = ADTS_SAMPLE_RATES.get(rate_index) else {
            if frames == 0 {
                return Ok(None);
            }
            break;
        };
        let frame_length = u64::from(
            (u32::from(header[3] & 0x03) << 11)
                | (u32::from(header[4]) << 3)
                | u32::from((header[5] >> 5) & 0x07),
        );
        if frame_length < 7 || pos.saturating_add(frame_length) > end {
            if frames == 0 {
                return Ok(None);
            }
            break;
        }
        if sample_rate.is_none() {
            sample_rate = Some(rate);
        }
        let raw_blocks = u32::from(header[6] & 0x03);
        total_samples = total_samples.saturating_add(u64::from(1024 * (raw_blocks + 1)));
        frames += 1;
        pos += frame_length;
    }
    if frames == 0 {
        return Ok(None);
    }
    match sample_rate {
        Some(rate) if rate > 0 => {
            let seconds = total_samples as f64 / f64::from(rate);
            if seconds.is_finite() && seconds > 0.0 {
                Ok(Some(seconds))
            } else {
                Ok(None)
            }
        }
        _ => Ok(None),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;
    use crate::path_guard::open_media;
    use std::io::Write;
    use std::path::PathBuf;

    fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
        use std::sync::atomic::{AtomicU64, Ordering};
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let sequence = COUNTER.fetch_add(1, Ordering::SeqCst);
        let mut path = std::env::temp_dir();
        path.push(format!(
            "cubby-kernel-aac-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn id3v23_with_apic(image: &[u8], title: &str) -> Vec<u8> {
        let mut apic_payload = vec![
            0u8, b'i', b'm', b'a', b'g', b'e', b'/', b'j', b'p', b'e', b'g', 0, 3, 0,
        ];
        apic_payload.extend_from_slice(image);
        let mut apic = b"APIC".to_vec();
        apic.extend_from_slice(&(apic_payload.len() as u32).to_be_bytes());
        apic.extend_from_slice(&[0, 0]);
        apic.extend_from_slice(&apic_payload);

        let mut text_payload = vec![3u8];
        text_payload.extend_from_slice(title.as_bytes());
        let mut tit2 = b"TIT2".to_vec();
        tit2.extend_from_slice(&(text_payload.len() as u32).to_be_bytes());
        tit2.extend_from_slice(&[0, 0]);
        tit2.extend_from_slice(&text_payload);

        let body = [tit2, apic].concat();
        let size = body.len() as u32;
        let mut out = vec![b'I', b'D', b'3', 3, 0, 0];
        out.extend_from_slice(&[
            ((size >> 21) & 0x7F) as u8,
            ((size >> 14) & 0x7F) as u8,
            ((size >> 7) & 0x7F) as u8,
            (size & 0x7F) as u8,
        ]);
        out.extend_from_slice(&body);
        out
    }

    /// 10 个 AAC-LC、44.1 kHz、立体声、每帧 100 字节的 ADTS 帧。
    fn adts_frames(count: usize) -> Vec<u8> {
        let mut out = Vec::new();
        for _ in 0..count {
            let frame_length: u32 = 100;
            let mut frame = vec![0u8; frame_length as usize];
            frame[0] = 0xFF;
            frame[1] = 0xF1; // MPEG-4、layer 0、无 CRC
            frame[2] = 0x50; // profile 1（AAC-LC）、采样率索引 4（44100）、声道高 1 位
            frame[3] = 0x80; // 声道低 2 位 = 2、帧长高 2 位
            frame[4] = ((frame_length >> 3) & 0xFF) as u8;
            frame[5] = (((frame_length & 0x07) << 5) | 0x1F) as u8;
            frame[6] = 0xFC; // 缓冲区满度低位 + raw_data_blocks = 0
            out.extend_from_slice(&frame);
        }
        out
    }

    #[test]
    fn reads_apic_from_id3v2_prefix() {
        let jpeg = [0xFF, 0xD8, 0xFF, 0xE0, 1, 2, 3];
        let bytes = id3v23_with_apic(&jpeg, "Title");
        let path = write_temp("cover.aac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let cover = extract_cover(&mut file, &CancelToken::new())
            .unwrap()
            .unwrap();
        assert_eq!(cover.data, jpeg);
        assert_eq!(cover.mime, "image/jpeg");
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn parses_id3_tags_cover_and_adts_duration() {
        let png = [0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 1, 2];
        let mut bytes = id3v23_with_apic(&png, "Cubby AAC");
        bytes.extend_from_slice(&adts_frames(10));
        let path = write_temp("tagged.aac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "aac");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby AAC"));
        assert!(probe.has_cover);
        let expected = 10.0 * 1024.0 / 44_100.0;
        assert!((probe.duration.unwrap() - expected).abs() < 1e-9);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn raw_adts_without_tags_has_null_tags_and_no_cover() {
        let bytes = adts_frames(4);
        let path = write_temp("raw.aac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "aac");
        assert_eq!(probe.tags.title, None);
        assert!(!probe.has_cover);
        let expected = 4.0 * 1024.0 / 44_100.0;
        assert!((probe.duration.unwrap() - expected).abs() < 1e-9);
        assert_eq!(extract_cover(&mut file, &CancelToken::new()).unwrap(), None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn garbage_without_tags_or_frames_fails_to_parse() {
        let path = write_temp("garbage.aac", &[0u8; 64]);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn truncated_trailing_frame_stops_counting() {
        let mut bytes = adts_frames(3);
        bytes.extend_from_slice(&[0xFF, 0xF1, 0x50, 0x80]);
        let path = write_temp("truncated.aac", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        let expected = 3.0 * 1024.0 / 44_100.0;
        assert!((probe.duration.unwrap() - expected).abs() < 1e-9);
        let _ = std::fs::remove_file(&path);
    }
}
