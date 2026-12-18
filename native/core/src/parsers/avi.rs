//! AVI（RIFF/AVI）：只读 `hdrl` 里的 `avih`、`strl`（`strh` + `strf`），其余 `LIST`
//! （`movi`、`info` 等）按 RIFF 块长度跳过。时长优先取 `avih` 的
//! `total_frames × microsec_per_frame`，否则取视频流 `strh` 的 `length × scale / rate`；
//! 宽高优先取视频 `strf` 的 `BITMAPINFOHEADER`，编码取 `biCompression`（退回 `fccHandler`）。

use crate::cancel::CancelToken;
use crate::error::{KernelError, KernelResult};
use crate::limits::MAX_PARSE_ITERATIONS;
use crate::path_guard::OpenedFile;

use super::VideoProbe;

const MAX_RIFF_DEPTH: u32 = 4;

#[derive(Default)]
struct AviState {
    micro_per_frame: u32,
    total_frames: u32,
    avih_width: Option<u32>,
    avih_height: Option<u32>,
    video: Option<VideoStream>,
}

#[derive(Default)]
struct VideoStream {
    fcc_handler: [u8; 4],
    scale: u32,
    rate: u32,
    length: u32,
    width: Option<u32>,
    height: Option<u32>,
    compression: Option<[u8; 4]>,
}

pub fn probe_video(file: &mut OpenedFile, cancel: &CancelToken) -> KernelResult<VideoProbe> {
    let len = file.len();
    let mut header = [0u8; 12];
    if file.read_up_to_at(0, &mut header)? < 12
        || &header[..4] != b"RIFF"
        || &header[8..12] != b"AVI "
    {
        return Err(KernelError::parse_failed("not a RIFF/AVI file"));
    }
    let mut state = AviState::default();
    walk_top_level(file, 12, len, &mut state, cancel)?;

    let avih_duration = if state.micro_per_frame > 0 && state.total_frames > 0 {
        Some(f64::from(state.total_frames) * f64::from(state.micro_per_frame) / 1_000_000.0)
    } else {
        None
    };
    let stream_duration = state.video.as_ref().and_then(|video| {
        if video.rate > 0 && video.scale > 0 && video.length > 0 {
            let seconds = f64::from(video.length) * f64::from(video.scale) / f64::from(video.rate);
            (seconds.is_finite() && seconds > 0.0).then_some(seconds)
        } else {
            None
        }
    });
    let duration = avih_duration
        .or(stream_duration)
        .filter(|value| value.is_finite() && *value > 0.0);

    let video = state.video.as_ref();
    let width = video.and_then(|stream| stream.width).or(state.avih_width);
    let height = video.and_then(|stream| stream.height).or(state.avih_height);
    let codec = video.and_then(|stream| {
        stream
            .compression
            .as_ref()
            .and_then(codec_from_fourcc)
            .or_else(|| codec_from_fourcc(&stream.fcc_handler))
    });
    Ok(VideoProbe {
        format: "avi",
        duration,
        width,
        height,
        container: "riff",
        video_codec: codec,
        has_embedded_cover: false,
    })
}

fn fourcc_at(data: &[u8], start: usize) -> Option<[u8; 4]> {
    let bytes = data.get(start..start.checked_add(4)?)?;
    Some([bytes[0], bytes[1], bytes[2], bytes[3]])
}

fn walk_top_level(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    state: &mut AviState,
    cancel: &CancelToken,
) -> KernelResult<()> {
    let mut pos = start;
    let mut iterations = 0u32;
    while pos + 8 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let mut header = [0u8; 8];
        file.read_exact_at(pos, &mut header)?;
        let chunk_id = [header[0], header[1], header[2], header[3]];
        let size = u64::from(u32::from_le_bytes([
            header[4], header[5], header[6], header[7],
        ]));
        let data_start = pos + 8;
        let Some(data_end_raw) = data_start.checked_add(size) else {
            break;
        };
        let data_end = data_end_raw.min(end);
        if &chunk_id == b"LIST" && data_end >= data_start + 4 {
            let mut list_type = [0u8; 4];
            file.read_exact_at(data_start, &mut list_type)?;
            if &list_type == b"hdrl" {
                walk_hdrl(
                    file,
                    data_start + 4,
                    data_end,
                    state,
                    cancel,
                    MAX_RIFF_DEPTH - 1,
                )?;
            }
        }
        let padded = size.saturating_add(size & 1);
        let next = data_start.saturating_add(padded);
        if next <= pos {
            break;
        }
        pos = next;
    }
    Ok(())
}

fn walk_hdrl(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    state: &mut AviState,
    cancel: &CancelToken,
    depth: u32,
) -> KernelResult<()> {
    if depth == 0 {
        return Ok(());
    }
    let mut pos = start;
    let mut iterations = 0u32;
    while pos + 8 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let mut header = [0u8; 8];
        file.read_exact_at(pos, &mut header)?;
        let chunk_id = [header[0], header[1], header[2], header[3]];
        let size = u64::from(u32::from_le_bytes([
            header[4], header[5], header[6], header[7],
        ]));
        let data_start = pos + 8;
        let Some(data_end_raw) = data_start.checked_add(size) else {
            break;
        };
        let data_end = data_end_raw.min(end);
        if &chunk_id == b"avih" {
            parse_avih(file, data_start, data_end, state)?;
        } else if &chunk_id == b"LIST" && data_end >= data_start + 4 {
            let mut list_type = [0u8; 4];
            file.read_exact_at(data_start, &mut list_type)?;
            if &list_type == b"strl" {
                parse_strl(file, data_start + 4, data_end, state, cancel, depth - 1)?;
            }
        }
        let padded = size.saturating_add(size & 1);
        let next = data_start.saturating_add(padded);
        if next <= pos {
            break;
        }
        pos = next;
    }
    Ok(())
}

fn parse_avih(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    state: &mut AviState,
) -> KernelResult<()> {
    let wanted = end.saturating_sub(start).min(40) as usize;
    if wanted < 40 {
        return Ok(());
    }
    let mut data = [0u8; 40];
    file.read_exact_at(start, &mut data)?;
    state.micro_per_frame = u32::from_le_bytes([data[0], data[1], data[2], data[3]]);
    state.total_frames = u32::from_le_bytes([data[16], data[17], data[18], data[19]]);
    let width = u32::from_le_bytes([data[32], data[33], data[34], data[35]]);
    let height = u32::from_le_bytes([data[36], data[37], data[38], data[39]]);
    state.avih_width = (width > 0).then_some(width);
    state.avih_height = (height > 0).then_some(height);
    Ok(())
}

fn parse_strl(
    file: &mut OpenedFile,
    start: u64,
    end: u64,
    state: &mut AviState,
    cancel: &CancelToken,
    depth: u32,
) -> KernelResult<()> {
    if depth == 0 {
        return Ok(());
    }
    let mut builder = VideoStream::default();
    let mut is_video = false;
    let mut pos = start;
    let mut iterations = 0u32;
    while pos + 8 <= end {
        iterations += 1;
        if iterations > MAX_PARSE_ITERATIONS {
            break;
        }
        cancel.check()?;
        let mut header = [0u8; 8];
        file.read_exact_at(pos, &mut header)?;
        let chunk_id = [header[0], header[1], header[2], header[3]];
        let size = u64::from(u32::from_le_bytes([
            header[4], header[5], header[6], header[7],
        ]));
        let data_start = pos + 8;
        let Some(data_end_raw) = data_start.checked_add(size) else {
            break;
        };
        let data_end = data_end_raw.min(end);
        if &chunk_id == b"strh" {
            let wanted = data_end.saturating_sub(data_start).min(48) as usize;
            if wanted >= 36 {
                let mut data = vec![0u8; wanted];
                let read = file.read_up_to_at(data_start, &mut data)?;
                data.truncate(read);
                if data.len() >= 36 && &data[..4] == b"vids" {
                    is_video = true;
                    builder.fcc_handler = [data[4], data[5], data[6], data[7]];
                    builder.scale = u32::from_le_bytes([data[20], data[21], data[22], data[23]]);
                    builder.rate = u32::from_le_bytes([data[24], data[25], data[26], data[27]]);
                    builder.length = u32::from_le_bytes([data[32], data[33], data[34], data[35]]);
                }
            }
        } else if &chunk_id == b"strf" && is_video {
            let wanted = data_end.saturating_sub(data_start).min(40) as usize;
            if wanted >= 20 {
                let mut data = vec![0u8; wanted];
                let read = file.read_up_to_at(data_start, &mut data)?;
                data.truncate(read);
                if data.len() >= 20 {
                    let width = i32::from_le_bytes([data[4], data[5], data[6], data[7]]);
                    let height = i32::from_le_bytes([data[8], data[9], data[10], data[11]]);
                    builder.width = (width > 0).then_some(width as u32);
                    builder.height = (height != 0).then_some(height.unsigned_abs());
                    builder.compression = fourcc_at(&data, 16);
                }
            }
        }
        let padded = size.saturating_add(size & 1);
        let next = data_start.saturating_add(padded);
        if next <= pos {
            break;
        }
        pos = next;
    }
    if is_video && state.video.is_none() {
        state.video = Some(builder);
    }
    Ok(())
}

fn codec_from_fourcc(fourcc: &[u8; 4]) -> Option<String> {
    let mut lower = [0u8; 4];
    for (slot, byte) in lower.iter_mut().zip(fourcc.iter()) {
        *slot = byte.to_ascii_lowercase();
    }
    let name = match &lower {
        b"h264" | b"avc1" | b"x264" | b"v264" => "h264",
        b"hevc" | b"h265" | b"hvc1" | b"hev1" => "hevc",
        b"xvid" | b"divx" | b"dx50" | b"fmp4" | b"mp4v" | b"mp42" | b"mp43" => "mpeg4",
        b"mjpg" | b"mjpa" => "mjpeg",
        b"vp80" => "vp8",
        b"vp90" => "vp9",
        b"av01" => "av1",
        b"wmv3" => "wmv3",
        b"wvc1" => "vc1",
        _ => return None,
    };
    Some(name.to_string())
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
            "cubby-kernel-avi-{}-{name}-{sequence}",
            std::process::id()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(bytes).unwrap();
        path
    }

    fn chunk(chunk_id: &[u8; 4], payload: &[u8]) -> Vec<u8> {
        let mut out = chunk_id.to_vec();
        out.extend_from_slice(&(payload.len() as u32).to_le_bytes());
        out.extend_from_slice(payload);
        if payload.len() % 2 == 1 {
            out.push(0);
        }
        out
    }

    fn list(list_type: &[u8; 4], children: &[Vec<u8>]) -> Vec<u8> {
        let mut payload = list_type.to_vec();
        for child in children {
            payload.extend_from_slice(child);
        }
        chunk(b"LIST", &payload)
    }

    fn avih(micro_per_frame: u32, total_frames: u32, width: u32, height: u32) -> Vec<u8> {
        let mut payload = vec![0u8; 56];
        payload[0..4].copy_from_slice(&micro_per_frame.to_le_bytes());
        payload[16..20].copy_from_slice(&total_frames.to_le_bytes());
        payload[24..28].copy_from_slice(&1u32.to_le_bytes());
        payload[32..36].copy_from_slice(&width.to_le_bytes());
        payload[36..40].copy_from_slice(&height.to_le_bytes());
        chunk(b"avih", &payload)
    }

    fn strh(handler: &[u8; 4], scale: u32, rate: u32, length: u32) -> Vec<u8> {
        let mut payload = vec![0u8; 48];
        payload[0..4].copy_from_slice(b"vids");
        payload[4..8].copy_from_slice(handler);
        payload[20..24].copy_from_slice(&scale.to_le_bytes());
        payload[24..28].copy_from_slice(&rate.to_le_bytes());
        payload[32..36].copy_from_slice(&length.to_le_bytes());
        chunk(b"strh", &payload)
    }

    fn strf(width: i32, height: i32, compression: &[u8; 4]) -> Vec<u8> {
        let mut payload = vec![0u8; 40];
        payload[0..4].copy_from_slice(&40u32.to_le_bytes());
        payload[4..8].copy_from_slice(&width.to_le_bytes());
        payload[8..12].copy_from_slice(&height.to_le_bytes());
        payload[12..14].copy_from_slice(&1u16.to_le_bytes());
        payload[14..16].copy_from_slice(&24u16.to_le_bytes());
        payload[16..20].copy_from_slice(compression);
        chunk(b"strf", &payload)
    }

    fn video_strl(
        handler: &[u8; 4],
        compression: &[u8; 4],
        width: i32,
        height: i32,
        scale: u32,
        rate: u32,
        length: u32,
    ) -> Vec<u8> {
        list(
            b"strl",
            &[
                strh(handler, scale, rate, length),
                strf(width, height, compression),
            ],
        )
    }

    fn build_avi(avih_chunk: Vec<u8>, strl: Vec<u8>) -> Vec<u8> {
        let hdrl = list(b"hdrl", &[avih_chunk, strl]);
        let movi = list(b"movi", &[chunk(b"00dc", &[0u8; 16])]);
        let body = [b"AVI ".to_vec(), hdrl, movi].concat();
        let mut out = b"RIFF".to_vec();
        out.extend_from_slice(&(body.len() as u32).to_le_bytes());
        out.extend_from_slice(&body);
        out
    }

    fn open(path: &Path) -> OpenedFile {
        open_media(&path.to_string_lossy(), 64 * 1024 * 1024).unwrap()
    }

    #[test]
    fn parses_avi_video_fields_from_avih_and_stream() {
        let bytes = build_avi(
            avih(40_000, 100, 1280, 720),
            video_strl(b"H264", b"H264", 1280, 720, 1, 25, 100),
        );
        let path = write_temp("a.avi", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.format, "avi");
        assert_eq!(probe.duration, Some(4.0));
        assert_eq!(probe.width, Some(1280));
        assert_eq!(probe.height, Some(720));
        assert_eq!(probe.container, "riff");
        assert_eq!(probe.video_codec.as_deref(), Some("h264"));
        assert!(!probe.has_embedded_cover);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn stream_duration_and_dimensions_cover_missing_avih_values() {
        let bytes = build_avi(
            avih(0, 0, 0, 0),
            video_strl(b"DIVX", b"DX50", 640, -360, 1000, 25_000, 3_000),
        );
        let path = write_temp("stream.avi", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.duration, Some(120.0));
        assert_eq!(probe.width, Some(640));
        assert_eq!(probe.height, Some(360));
        assert_eq!(probe.video_codec.as_deref(), Some("mpeg4"));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn unknown_or_raw_codec_is_null() {
        let bytes = build_avi(
            avih(40_000, 50, 320, 240),
            video_strl(b"DIB ", &[0, 0, 0, 0], 320, 240, 1, 25, 50),
        );
        let path = write_temp("raw.avi", &bytes);
        let mut file = open(&path);
        let probe = probe_video(&mut file, &CancelToken::new()).unwrap();
        assert_eq!(probe.video_codec, None);
        assert_eq!(probe.duration, Some(2.0));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn non_avi_riff_fails_to_parse() {
        let mut bytes = b"RIFF".to_vec();
        let body = b"WAVEfmt ";
        bytes.extend_from_slice(&(body.len() as u32).to_le_bytes());
        bytes.extend_from_slice(body);
        let path = write_temp("bad.avi", &bytes);
        let mut file = open(&path);
        let error = probe_video(&mut file, &CancelToken::new()).unwrap_err();
        assert_eq!(error.code, ErrorCode::ParseFailed);
        let _ = std::fs::remove_file(&path);
    }
}
