//! MP3（MPEG Audio Layer I/II/III）标签与时长。
//!
//! 标签优先 ID3v2（2.2 / 2.3 / 2.4），缺字段用文件末尾的 ID3v1 补齐；`album_artist`
//! 只来自 ID3v2 `TPE2`。时长优先 Xing / Info / VBRI 头里的帧数，否则按首帧码率与
//! 音频数据长度估算（CBR 估计）。没有任何标签也没有可用 MPEG 帧时返回 `parse_failed`。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::MAX_PARSE_ITERATIONS;
use crate::path_guard::OpenedFile;

use super::id3v2;
use super::{AudioProbe, AudioTags, CoverPolicy, EmbeddedCover};

const BITRATES_V1_L1: [u32; 15] = [
    0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448,
];
const BITRATES_V1_L2: [u32; 15] = [
    0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384,
];
const BITRATES_V1_L3: [u32; 15] = [
    0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320,
];
const BITRATES_V2_L1: [u32; 15] = [
    0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256,
];
const BITRATES_V2_L23: [u32; 15] = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160];

const SAMPLE_RATES_V1: [u32; 3] = [44_100, 48_000, 32_000];
const SAMPLE_RATES_V2: [u32; 3] = [22_050, 24_000, 16_000];
const SAMPLE_RATES_V2_5: [u32; 3] = [11_025, 12_000, 8_000];

/// 首帧探测窗口：允许标签或填充垃圾后出现第一帧。
const FIRST_FRAME_SCAN_WINDOW: u64 = 1024 * 1024;

#[derive(Debug, Clone, Copy)]
struct MpegHeader {
    version1: bool,
    layer: u8,
    bitrate_bps: u32,
    sample_rate: u32,
    channels: u8,
    frame_len: usize,
    samples_per_frame: u32,
}

fn parse_mpeg_header(bytes: [u8; 4]) -> Option<MpegHeader> {
    if bytes[0] != 0xFF || bytes[1] & 0xE0 != 0xE0 {
        return None;
    }
    let version_bits = (bytes[1] >> 3) & 0x03;
    let layer_bits = (bytes[1] >> 1) & 0x03;
    if version_bits == 1 || layer_bits == 0 {
        return None;
    }
    let version1 = version_bits == 3;
    let version2_5 = version_bits == 0;
    let layer = match layer_bits {
        1 => 3,
        2 => 2,
        _ => 1,
    };
    let bitrate_index = usize::from((bytes[2] >> 4) & 0x0F);
    let sample_rate_index = usize::from((bytes[2] >> 2) & 0x03);
    if bitrate_index == 0 || bitrate_index == 15 || sample_rate_index == 3 {
        return None;
    }
    let padding = u32::from((bytes[2] >> 1) & 0x01);
    let bitrate_kbps = match (version1, layer) {
        (true, 1) => BITRATES_V1_L1[bitrate_index],
        (true, 2) => BITRATES_V1_L2[bitrate_index],
        (true, _) => BITRATES_V1_L3[bitrate_index],
        (false, 1) => BITRATES_V2_L1[bitrate_index],
        (false, _) => BITRATES_V2_L23[bitrate_index],
    };
    let sample_rate = if version1 {
        SAMPLE_RATES_V1[sample_rate_index]
    } else if version2_5 {
        SAMPLE_RATES_V2_5[sample_rate_index]
    } else {
        SAMPLE_RATES_V2[sample_rate_index]
    };
    let bitrate_bps = bitrate_kbps * 1000;
    let samples_per_frame = match layer {
        1 => 384,
        2 => 1152,
        _ => {
            if version1 {
                1152
            } else {
                576
            }
        }
    };
    let frame_len = match layer {
        1 => ((12 * bitrate_bps / sample_rate) + padding) as usize * 4,
        2 => (144 * bitrate_bps / sample_rate + padding) as usize,
        _ => {
            let coefficient = if version1 { 144 } else { 72 };
            (coefficient * bitrate_bps / sample_rate + padding) as usize
        }
    };
    if frame_len < 4 {
        return None;
    }
    let channels = if (bytes[3] >> 6) & 0x03 == 3 { 1 } else { 2 };
    Some(MpegHeader {
        version1,
        layer,
        bitrate_bps,
        sample_rate,
        channels,
        frame_len,
        samples_per_frame,
    })
}

impl MpegHeader {
    /// Xing / Info 头相对帧起点（含 4 字节帧头）的偏移：4 字节帧头 + 边信息长度。
    fn xing_offset(self) -> Option<usize> {
        if self.layer != 3 {
            return None;
        }
        let side_info = if self.version1 {
            if self.channels == 1 { 17 } else { 32 }
        } else if self.channels == 1 {
            9
        } else {
            17
        };
        Some(4 + side_info)
    }
}

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let len = file.len();
    let id3v2_tag = id3v2::read_file_tag(file, CoverPolicy::Presence, cancel)?;
    let id3v1_tag = id3v2::read_id3v1(file)?;
    let audio_start = id3v2_tag
        .as_ref()
        .map(|tag| tag.total_size)
        .unwrap_or(0)
        .min(len);
    let audio_end = if id3v1_tag.is_some() {
        len.saturating_sub(128)
    } else {
        len
    };

    let mut tags = AudioTags::default();
    if let Some(tag) = &id3v2_tag {
        tags = tag.tags.clone();
    }
    if let Some(tag) = &id3v1_tag {
        if tags.title.is_none() {
            tags.title = tag.title.clone();
        }
        if tags.artist.is_none() {
            tags.artist = tag.artist.clone();
        }
        if tags.album.is_none() {
            tags.album = tag.album.clone();
        }
        if tags.track.is_none() {
            tags.track = tag.track;
        }
    }
    let duration = estimate_duration(file, audio_start, audio_end, cancel)?;
    let has_cover = id3v2_tag.as_ref().is_some_and(|tag| tag.cover.has_cover());
    if id3v2_tag.is_none() && id3v1_tag.is_none() && duration.is_none() {
        return Err(KernelError::parse_failed(
            "no ID3 tag or MPEG audio frame found",
        ));
    }
    Ok(AudioProbe {
        format: "mp3",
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

fn estimate_duration(
    file: &mut OpenedFile,
    audio_start: u64,
    audio_end: u64,
    cancel: &CancelToken,
) -> KernelResult<Option<f64>> {
    if audio_end <= audio_start {
        return Ok(None);
    }
    let window_len = (audio_end - audio_start).min(FIRST_FRAME_SCAN_WINDOW) as usize;
    let mut window = vec![0u8; window_len];
    let read = file.read_up_to_at(audio_start, &mut window)?;
    window.truncate(read);
    let mut found: Option<(usize, MpegHeader)> = None;
    let mut iterations = 0u32;
    for index in 0..window.len().saturating_sub(3) {
        if index % 4096 == 0 {
            cancel.check()?;
        }
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        if window[index] != 0xFF {
            continue;
        }
        let bytes = [
            window[index],
            window[index + 1],
            window[index + 2],
            window[index + 3],
        ];
        if let Some(header) = parse_mpeg_header(bytes) {
            found = Some((index, header));
            break;
        }
    }
    let Some((index, header)) = found else {
        return Ok(None);
    };
    let frame_position = audio_start + index as u64;
    let frame_len = header
        .frame_len
        .min((audio_end - frame_position).min(usize::MAX as u64) as usize);
    let mut frame = vec![0u8; frame_len];
    let read = file.read_up_to_at(frame_position, &mut frame)?;
    frame.truncate(read);
    if let Some(frames) = xing_frame_count(&frame, header) {
        let seconds =
            f64::from(frames) * f64::from(header.samples_per_frame) / f64::from(header.sample_rate);
        if seconds.is_finite() && seconds > 0.0 {
            return Ok(Some(seconds));
        }
    }
    if let Some(frames) = vbri_frame_count(&frame) {
        let seconds =
            f64::from(frames) * f64::from(header.samples_per_frame) / f64::from(header.sample_rate);
        if seconds.is_finite() && seconds > 0.0 {
            return Ok(Some(seconds));
        }
    }
    let audio_bytes = audio_end.saturating_sub(frame_position);
    if header.bitrate_bps == 0 {
        return Ok(None);
    }
    let seconds = audio_bytes as f64 * 8.0 / f64::from(header.bitrate_bps);
    if seconds.is_finite() && seconds > 0.0 {
        Ok(Some(seconds))
    } else {
        Ok(None)
    }
}

fn xing_frame_count(frame: &[u8], header: MpegHeader) -> Option<u32> {
    let offset = header.xing_offset()?;
    let tag = frame.get(offset..offset + 4)?;
    if tag != b"Xing" && tag != b"Info" {
        return None;
    }
    let flags = u32::from_be_bytes(frame.get(offset + 4..offset + 8)?.try_into().ok()?);
    if flags & 0x01 == 0 {
        return None;
    }
    let frames = u32::from_be_bytes(frame.get(offset + 8..offset + 12)?.try_into().ok()?);
    (frames > 0).then_some(frames)
}

fn vbri_frame_count(frame: &[u8]) -> Option<u32> {
    // VBRI 头固定在帧起点后 36 字节处：4 字节标识 + 版本/延迟/质量（6）+ 字节数（4）+ 帧数（4）。
    if frame.get(36..40) != Some(b"VBRI") {
        return None;
    }
    let frames = u32::from_be_bytes(frame.get(50..54)?.try_into().ok()?);
    (frames > 0).then_some(frames)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::path_guard::open_media;
    use std::io::Write;
    use std::path::PathBuf;

    fn syncsafe(value: u32) -> [u8; 4] {
        [
            ((value >> 21) & 0x7F) as u8,
            ((value >> 14) & 0x7F) as u8,
            ((value >> 7) & 0x7F) as u8,
            (value & 0x7F) as u8,
        ]
    }

    fn id3v23_frame(id: &[u8; 4], payload: &[u8]) -> Vec<u8> {
        let mut out = id.to_vec();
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

    fn text_frame(id: &[u8; 4], text: &str) -> Vec<u8> {
        let mut payload = vec![3u8];
        payload.extend_from_slice(text.as_bytes());
        id3v23_frame(id, &payload)
    }

    /// MPEG1 Layer III、128 kbps、44.1 kHz、立体声、无 CRC、无填充 → 每帧 417 字节。
    fn mpeg_frames(count: usize) -> Vec<u8> {
        let mut out = Vec::with_capacity(count * 417);
        for _ in 0..count {
            let mut frame = vec![0u8; 417];
            frame[..4].copy_from_slice(&[0xFF, 0xFB, 0x90, 0x00]);
            out.extend_from_slice(&frame);
        }
        out
    }

    fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
        let mut path = std::env::temp_dir();
        path.push(format!("cubby-kernel-mp3-{}-{name}", std::process::id()));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    #[test]
    fn parses_id3v23_tags_and_cbr_duration() {
        let mut audio = id3v23_tag(&[
            text_frame(b"TIT2", "Cubby Sample"),
            text_frame(b"TPE1", "Cubby"),
            text_frame(b"TALB", "Album"),
            text_frame(b"TPE2", "Cubby AA"),
            text_frame(b"TRCK", "3/12"),
        ]);
        let mut frame = b"APIC".to_vec();
        let mut payload = vec![
            0u8, b'i', b'm', b'a', b'g', b'e', b'/', b'p', b'n', b'g', 0, 3, 0,
        ];
        payload.extend_from_slice(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]);
        frame.extend_from_slice(&(payload.len() as u32).to_be_bytes());
        frame.extend_from_slice(&[0, 0]);
        frame.extend_from_slice(&payload);
        let mut tag_body = audio[10..].to_vec();
        tag_body.extend_from_slice(&frame);
        let mut tag = vec![b'I', b'D', b'3', 3, 0, 0];
        tag.extend_from_slice(&syncsafe(tag_body.len() as u32));
        tag.extend_from_slice(&tag_body);
        audio = tag;

        let bytes = [audio.as_slice(), &mpeg_frames(10)].concat();
        let path = write_temp("cbr.mp3", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "mp3");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.album.as_deref(), Some("Album"));
        assert_eq!(probe.tags.album_artist.as_deref(), Some("Cubby AA"));
        assert_eq!(probe.tags.track, Some(3));
        let expected = 10.0 * 417.0 * 8.0 / 128_000.0;
        assert!(
            (probe.duration.unwrap() - expected).abs() < 0.01,
            "duration {:?}",
            probe.duration
        );
        assert!(probe.has_cover);
        let cover = extract_cover(&mut file, &CancelToken::new())
            .unwrap()
            .unwrap();
        assert_eq!(cover.mime, "image/png");
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn xing_header_frame_count_wins_over_cbr_estimate() {
        let mut frames = mpeg_frames(2);
        // 首帧偏移 36 = 4 字节帧头 + 32 字节边信息（MPEG1 立体声）
        frames[36..40].copy_from_slice(b"Xing");
        frames[40..44].copy_from_slice(&1u32.to_be_bytes());
        frames[44..48].copy_from_slice(&100u32.to_be_bytes());
        let path = write_temp("xing.mp3", &frames);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        let expected = 100.0 * 1152.0 / 44_100.0;
        assert!((probe.duration.unwrap() - expected).abs() < 0.001);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn id3v1_fills_fields_missing_from_id3v2() {
        let mut bytes = id3v23_tag(&[text_frame(b"TIT2", "V2 Title")]);
        bytes.extend_from_slice(&mpeg_frames(2));
        let mut v1 = vec![0u8; 128];
        v1[..3].copy_from_slice(b"TAG");
        v1[3..11].copy_from_slice(b"V1 Title");
        v1[33..42].copy_from_slice(b"V1 Artist");
        v1[63..71].copy_from_slice(b"V1 Album");
        v1[97 + 28] = 0;
        v1[97 + 29] = 4;
        bytes.extend_from_slice(&v1);
        let path = write_temp("v1.mp3", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.title.as_deref(), Some("V2 Title"));
        assert_eq!(probe.tags.artist.as_deref(), Some("V1 Artist"));
        assert_eq!(probe.tags.album.as_deref(), Some("V1 Album"));
        assert_eq!(probe.tags.track, Some(4));
        assert!(!probe.has_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn garbage_without_tags_or_frames_fails_to_parse() {
        let path = write_temp("garbage.mp3", &[0u8; 512]);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, crate::error::ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn tag_only_file_returns_tags_without_duration() {
        let bytes = id3v23_tag(&[text_frame(b"TIT2", "Only Tags")]);
        let path = write_temp("tagsonly.mp3", &bytes);
        let mut file = open_media(&path.to_string_lossy(), 1024 * 1024).unwrap();
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.title.as_deref(), Some("Only Tags"));
        assert_eq!(probe.duration, None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn header_parser_accepts_mpeg1_layer3_and_rejects_reserved_bits() {
        let header = parse_mpeg_header([0xFF, 0xFB, 0x90, 0x00]).unwrap();
        assert_eq!(header.frame_len, 417);
        assert_eq!(header.sample_rate, 44_100);
        assert_eq!(header.channels, 2);
        assert_eq!(header.samples_per_frame, 1152);
        assert_eq!(header.xing_offset(), Some(36));
        assert!(parse_mpeg_header([0xFF, 0xFB, 0x90, 0xC0]).is_some());
        assert!(parse_mpeg_header([0xFF, 0xE9, 0x90, 0x00]).is_none());
        assert!(parse_mpeg_header([0xFF, 0xFB, 0xF0, 0x00]).is_none());
        assert!(parse_mpeg_header([0xFF, 0xFB, 0x9C, 0x00]).is_none());
    }

    #[test]
    fn vbri_header_contributes_frame_count() {
        let mut frame = vec![0u8; 417];
        frame[..4].copy_from_slice(&[0xFF, 0xFB, 0x90, 0x00]);
        frame[36..40].copy_from_slice(b"VBRI");
        frame[50..54].copy_from_slice(&50u32.to_be_bytes());
        assert_eq!(vbri_frame_count(&frame), Some(50));
    }
}
