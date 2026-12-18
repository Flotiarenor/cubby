//! Monkey's Audio（`.ape`）：时长来自 MAC 头部，标签来自文件末尾的 APEv2 / ID3v1。
//!
//! 3.98+（`version >= 3980`）头部由 descriptor 与紧随其后的 header data 组成：descriptor
//! 的 `descriptor_bytes` 给出 header data 的起始偏移（标准 52 字节），`header_bytes` 给出
//! header data 长度，header data 里是 `blocks_per_frame`、`final_frame_blocks`、
//! `total_frames`、`sample_rate` 等；总采样数 = `(total_frames - 1) * blocks_per_frame +
//! final_frame_blocks`。更早的版本没有 descriptor，按旧头部的 `total_frames` /
//! `final_frame_blocks` 估算（旧版本很少见，字段偏移按公开头部布局取）。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::MAX_APE_HEADER_BYTES;
use crate::path_guard::OpenedFile;

use super::AudioProbe;
use super::apev2;

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let len = file.len();
    let mut header = [0u8; 8];
    if file.read_up_to_at(0, &mut header)? < 8 || &header[..4] != b"MAC " {
        return Err(KernelError::parse_failed("missing Monkey's Audio header"));
    }
    let version = u16::from_le_bytes([header[4], header[5]]);
    let duration = mac_duration(file, len, version, cancel)?;
    let tags = apev2::read_tags(file, cancel)?;
    Ok(AudioProbe {
        format: "ape",
        tags,
        duration,
        has_cover: false,
    })
}

fn seconds(samples: u64, sample_rate: u32) -> Option<f64> {
    if sample_rate == 0 || samples == 0 {
        return None;
    }
    let value = samples as f64 / f64::from(sample_rate);
    (value.is_finite() && value > 0.0).then_some(value)
}

fn mac_duration(
    file: &mut OpenedFile,
    len: u64,
    version: u16,
    cancel: &CancelToken,
) -> KernelResult<Option<f64>> {
    cancel.check()?;
    if version >= 3980 {
        // descriptor 从偏移 8 起：descriptor_bytes（4）、header_bytes（4）……
        let mut descriptor = [0u8; 8];
        if file.read_up_to_at(8, &mut descriptor)? < 8 {
            return Err(KernelError::parse_failed(
                "truncated Monkey's Audio descriptor",
            ));
        }
        let descriptor_bytes = u64::from(u32::from_le_bytes([
            descriptor[0],
            descriptor[1],
            descriptor[2],
            descriptor[3],
        ]));
        let header_bytes = u64::from(u32::from_le_bytes([
            descriptor[4],
            descriptor[5],
            descriptor[6],
            descriptor[7],
        ]));
        if descriptor_bytes < 52 {
            return Err(KernelError::parse_failed(
                "invalid Monkey's Audio descriptor size",
            ));
        }
        if !(24..=MAX_APE_HEADER_BYTES).contains(&header_bytes) {
            return Err(KernelError::parse_failed(
                "invalid Monkey's Audio header data size",
            ));
        }
        // descriptor 从文件头起算（含 magic 与 MD5，标准长度为 52），header data 紧随其后。
        let header_start = descriptor_bytes;
        if header_start.saturating_add(24) > len {
            return Err(KernelError::parse_failed(
                "Monkey's Audio header data extends past the file",
            ));
        }
        let mut data = [0u8; 24];
        file.read_exact_at(header_start, &mut data)?;
        let blocks_per_frame = u32::from_le_bytes([data[4], data[5], data[6], data[7]]);
        let final_frame_blocks = u32::from_le_bytes([data[8], data[9], data[10], data[11]]);
        let total_frames = u32::from_le_bytes([data[12], data[13], data[14], data[15]]);
        let sample_rate = u32::from_le_bytes([data[20], data[21], data[22], data[23]]);
        if total_frames == 0 {
            return Ok(None);
        }
        let samples = u64::from(total_frames - 1)
            .saturating_mul(u64::from(blocks_per_frame))
            .saturating_add(u64::from(final_frame_blocks));
        return Ok(seconds(samples, sample_rate));
    }
    // 旧头部（无 descriptor）：magic(4) version(2) compression(2) flags(2) channels(2)
    // sample_rate(4) header_bytes(4) header_data(4) terminator(4) total_frames(4)
    // final_frame_blocks(4)。
    let mut old = [0u8; 36];
    if file.read_up_to_at(0, &mut old)? < 36 || &old[..4] != b"MAC " {
        return Err(KernelError::parse_failed("truncated Monkey's Audio header"));
    }
    let sample_rate = u32::from_le_bytes([old[12], old[13], old[14], old[15]]);
    let total_frames = u32::from_le_bytes([old[28], old[29], old[30], old[31]]);
    let final_frame_blocks = u32::from_le_bytes([old[32], old[33], old[34], old[35]]);
    let blocks_per_frame: u64 = if version >= 3950 { 73_728 * 4 } else { 73_728 };
    if total_frames == 0 {
        return Ok(None);
    }
    let samples = u64::from(total_frames - 1)
        .saturating_mul(blocks_per_frame)
        .saturating_add(u64::from(final_frame_blocks));
    Ok(seconds(samples, sample_rate))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;
    use crate::path_guard::open_media;
    use std::io::Write;
    use std::path::{Path, PathBuf};

    use super::super::test_support::apev2_tag;

    fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
        use std::sync::atomic::{AtomicU64, Ordering};
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let sequence = COUNTER.fetch_add(1, Ordering::SeqCst);
        let mut path = std::env::temp_dir();
        path.push(format!(
            "cubby-kernel-ape-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    /// 3.99 版头部：descriptor 之后是 24 字节 header data。
    fn mac_header(
        blocks_per_frame: u32,
        final_frame_blocks: u32,
        total_frames: u32,
        sample_rate: u32,
    ) -> Vec<u8> {
        let mut out = Vec::new();
        out.extend_from_slice(b"MAC ");
        out.extend_from_slice(&3990u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes()); // padding
        out.extend_from_slice(&52u32.to_le_bytes()); // descriptor_bytes
        out.extend_from_slice(&24u32.to_le_bytes()); // header_bytes
        for _ in 0..5 {
            out.extend_from_slice(&0u32.to_le_bytes()); // seektable/wav/audio/terminator
        }
        out.extend_from_slice(&[0u8; 16]); // MD5
        assert_eq!(
            out.len(),
            52,
            "descriptor is 52 bytes; header data starts at offset 60"
        );
        out.extend_from_slice(&2000u16.to_le_bytes()); // compression
        out.extend_from_slice(&0u16.to_le_bytes()); // flags
        out.extend_from_slice(&blocks_per_frame.to_le_bytes());
        out.extend_from_slice(&final_frame_blocks.to_le_bytes());
        out.extend_from_slice(&total_frames.to_le_bytes());
        out.extend_from_slice(&16u16.to_le_bytes()); // bits per sample
        out.extend_from_slice(&2u16.to_le_bytes()); // channels
        out.extend_from_slice(&sample_rate.to_le_bytes());
        out
    }

    fn open(path: &Path) -> OpenedFile {
        open_media(&path.to_string_lossy(), 64 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_header_duration_and_apev2_tags() {
        let mut bytes = mac_header(73_728, 16_384, 3, 44_100);
        bytes.extend_from_slice(&apev2_tag(&[
            ("Title", "Cubby Sample APE"),
            ("Artist", "Cubby"),
            ("Album", "Cubby Album"),
            ("Album Artist", "Cubby"),
            ("Track", "8/12"),
        ]));
        let path = write_temp("a.ape", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "ape");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample APE"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.album.as_deref(), Some("Cubby Album"));
        assert_eq!(probe.tags.album_artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.track, Some(8));
        let expected = (2.0 * 73_728.0 + 16_384.0) / 44_100.0;
        assert!((probe.duration.unwrap() - expected).abs() < 1e-9);
        assert!(!probe.has_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn id3v1_after_apev2_is_skipped_and_fills_missing_fields() {
        let mut bytes = mac_header(73_728, 16_384, 3, 44_100);
        bytes.extend_from_slice(&apev2_tag(&[("Title", "APE Title")]));
        let mut id3v1 = vec![0u8; 128];
        id3v1[..3].copy_from_slice(b"TAG");
        id3v1[3..11].copy_from_slice(b"V1 Title");
        id3v1[33..42].copy_from_slice(b"V1 Artist");
        id3v1[63..71].copy_from_slice(b"V1 Album");
        id3v1[97 + 28] = 0;
        id3v1[97 + 29] = 4;
        bytes.extend_from_slice(&id3v1);
        let path = write_temp("v1.ape", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.title.as_deref(), Some("APE Title"));
        assert_eq!(probe.tags.artist.as_deref(), Some("V1 Artist"));
        assert_eq!(probe.tags.album.as_deref(), Some("V1 Album"));
        assert_eq!(probe.tags.track, Some(4));
        assert!((probe.duration.unwrap() - 3.71565).abs() < 0.01);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn header_only_file_has_null_tags_and_duration() {
        let bytes = mac_header(73_728, 16_384, 3, 44_100);
        let path = write_temp("notags.ape", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.tags.title, None);
        assert!(probe.duration.is_some());
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn non_ape_input_fails_to_parse() {
        let path = write_temp("bad.ape", b"RIFF not monkey audio");
        let mut file = open(&path);
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
