//! WavPack（`.wv`）：时长来自 `wvpk` 块头的 `total_samples` 与采样率（`flags` 的采样率
//! 索引；索引 15 时读元数据子块 `0x27` 里的 3 字节自定义采样率），标签来自文件末尾的
//! APEv2 / ID3v1。`.wv` 不在 `parsers.embedded_cover` 里，`has_cover` 恒为 `false`。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::MAX_PARSE_ITERATIONS;
use crate::path_guard::OpenedFile;

use super::AudioProbe;
use super::apev2;

/// WavPack 规范里的采样率索引表（索引 15 表示自定义采样率）。
const SAMPLE_RATES: [u32; 15] = [
    6000, 8000, 9600, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000,
    192_000,
];

/// 元数据子块 `ID_SAMPLE_RATE`。
const ID_SAMPLE_RATE: u8 = 0x27;

pub fn parse_audio(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<AudioProbe> {
    let len = file.len();
    let mut header = [0u8; 32];
    if file.read_up_to_at(0, &mut header)? < 32 || &header[..4] != b"wvpk" {
        return Err(KernelError::parse_failed("missing WavPack block header"));
    }
    let total_samples = u32::from_le_bytes([header[12], header[13], header[14], header[15]]);
    let flags = u32::from_le_bytes([header[24], header[25], header[26], header[27]]);
    let rate_index = (flags >> 23) & 0x0F;
    let sample_rate = if rate_index < SAMPLE_RATES.len() as u32 {
        SAMPLE_RATES[rate_index as usize]
    } else {
        custom_sample_rate(file, len, cancel)?.unwrap_or(0)
    };
    let duration = if total_samples == 0 || total_samples == u32::MAX || sample_rate == 0 {
        None
    } else {
        let seconds = f64::from(total_samples) / f64::from(sample_rate);
        (seconds.is_finite() && seconds > 0.0).then_some(seconds)
    };
    let tags = apev2::read_tags(file, cancel)?;
    Ok(AudioProbe {
        format: "wv",
        tags,
        duration,
        has_cover: false,
    })
}

/// 采样率索引 15 的自定义采样率：在第一个块头之后的元数据子块里找 `ID_SAMPLE_RATE`。
/// 子块头：1 字节 ID（bit7 = 3 字节长度域、bit6 = 奇数个字节、低 6 位为功能号），
/// 长度以 16 位字计。
fn custom_sample_rate(
    file: &mut OpenedFile,
    len: u64,
    cancel: &CancelToken,
) -> KernelResult<Option<u32>> {
    let mut size_bytes = [0u8; 4];
    file.read_exact_at(4, &mut size_bytes)?;
    let block_size = u32::from_le_bytes(size_bytes);
    let block_end = 8u64.saturating_add(u64::from(block_size)).min(len);
    let mut pos = 32u64;
    let mut iterations = 0u32;
    while pos + 2 <= block_end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let mut head = [0u8; 4];
        let available = (block_end - pos).min(4) as usize;
        let read = file.read_up_to_at(pos, &mut head[..available])?;
        if read < 2 {
            break;
        }
        let id_byte = head[0];
        let large = id_byte & 0x80 != 0;
        let odd = id_byte & 0x40 != 0;
        // 低 6 位是功能号（含 0x20 的 optional-data 位）；bit7 = 3 字节长度域、bit6 = 奇数字节。
        let function = id_byte & 0x3F;
        let header_len = if large { 4u64 } else { 2u64 };
        if read < header_len as usize {
            break;
        }
        let words: u64 = if large {
            u64::from(head[1]) | (u64::from(head[2]) << 8) | (u64::from(head[3]) << 16)
        } else {
            u64::from(head[1])
        };
        let data_len = words.saturating_mul(2).saturating_sub(u64::from(odd));
        let data_start = pos + header_len;
        if data_start.saturating_add(data_len) > block_end {
            break;
        }
        if function == ID_SAMPLE_RATE && data_len >= 3 {
            let mut rate_bytes = [0u8; 3];
            file.read_exact_at(data_start, &mut rate_bytes)?;
            let rate = u32::from(rate_bytes[0])
                | (u32::from(rate_bytes[1]) << 8)
                | (u32::from(rate_bytes[2]) << 16);
            if rate > 0 {
                return Ok(Some(rate));
            }
        }
        pos = data_start + data_len;
    }
    Ok(None)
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
            "cubby-kernel-wv-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn wv_header(total_samples: u32, rate_index: u32, extra: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        out.extend_from_slice(b"wvpk");
        let block_size = (24 + extra.len()) as u32;
        out.extend_from_slice(&block_size.to_le_bytes());
        out.extend_from_slice(&0x410u16.to_le_bytes()); // version
        out.push(0); // track
        out.push(0); // index
        out.extend_from_slice(&total_samples.to_le_bytes());
        out.extend_from_slice(&0u32.to_le_bytes()); // block index
        out.extend_from_slice(&44_100u32.to_le_bytes()); // block samples
        out.extend_from_slice(&(rate_index << 23).to_le_bytes());
        out.extend_from_slice(&0u32.to_le_bytes()); // crc
        out.extend_from_slice(extra);
        out
    }

    fn open(path: &Path) -> OpenedFile {
        open_media(&path.to_string_lossy(), 64 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_duration_and_apev2_tags() {
        let mut bytes = wv_header(88_200, 9, &[]);
        bytes.extend_from_slice(&apev2_tag(&[
            ("Title", "Cubby Sample WV"),
            ("Artist", "Cubby"),
            ("Album", "Cubby Album"),
            ("Album Artist", "Cubby"),
            ("Track", "10/12"),
        ]));
        let path = write_temp("a.wv", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "wv");
        assert_eq!(probe.tags.title.as_deref(), Some("Cubby Sample WV"));
        assert_eq!(probe.tags.artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.album.as_deref(), Some("Cubby Album"));
        assert_eq!(probe.tags.album_artist.as_deref(), Some("Cubby"));
        assert_eq!(probe.tags.track, Some(10));
        assert_eq!(probe.duration, Some(2.0));
        assert!(!probe.has_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn custom_sample_rate_metadata_sub_block_is_used() {
        // ID 0x27、奇数长度 3 字节（words = 2）：header 0x67, length 0x02, rate 22050 LE。
        let mut extra = vec![0x67u8, 0x02];
        extra.extend_from_slice(&22_050u32.to_le_bytes()[..3]);
        let bytes = wv_header(44_100, 15, &extra);
        let path = write_temp("customrate.wv", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, Some(2.0));
        assert_eq!(probe.tags.title, None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn unknown_total_samples_or_missing_rate_leaves_duration_null() {
        let bytes = wv_header(u32::MAX, 9, &[]);
        let path = write_temp("unknown.wv", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, None);
        let _ = std::fs::remove_file(&path);

        let bytes = wv_header(44_100, 15, &[]);
        let path = write_temp("norate.wv", &bytes);
        let mut file = open(&path);
        let probe = parse_audio(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, None);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn non_wavpack_input_fails_to_parse() {
        let path = write_temp("bad.wv", b"MAC  not wavpack");
        let mut file = open(&path);
        let error = parse_audio(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
