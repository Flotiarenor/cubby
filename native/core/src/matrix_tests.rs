//! 能力矩阵自检：遍历 `capabilities` 声明的每个扩展名，用合成的最小容器验证
//! "声明了就有解析器、返回字段形状与声明一致、缺失标签为 null、未声明的操作返回
//! unsupported_format"。真实媒体样本不入仓；合成容器构造器在这里独立写一份，
//! 与各解析器单元测试里的构造器互为印证。

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::{Value, json};

use crate::{CancelToken, DecoderRegistry, Request, capabilities, handle_request};

const EXPECTED_AUDIO_EXTS: [&str; 10] = [
    ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".ape", ".wv",
];
const EXPECTED_VIDEO_EXTS: [&str; 7] = [".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv"];
const EXPECTED_COVER_EXTS: [&str; 5] = [".mp3", ".flac", ".m4a", ".mp4", ".aac"];

struct AudioExpect {
    format: &'static str,
    duration: f64,
    title: &'static str,
    album_artist: Option<&'static str>,
    track: u32,
    cover_when_tagged: bool,
}

struct VideoExpect {
    format: &'static str,
    duration: f64,
    width: u32,
    height: u32,
    container: &'static str,
    codec: &'static str,
    has_embedded_cover: bool,
}

fn audio_expect(ext: &str) -> AudioExpect {
    let mp3_duration = 10.0 * 417.0 * 8.0 / 128_000.0;
    let aac_duration = 10.0 * 1024.0 / 44_100.0;
    let ape_duration = (2.0 * 73_728.0 + 16_384.0) / 44_100.0;
    match ext {
        ".wav" => AudioExpect {
            format: "wav",
            duration: 0.5,
            title: "Cubby Sample WAV",
            album_artist: None,
            track: 7,
            cover_when_tagged: false,
        },
        ".mp3" => AudioExpect {
            format: "mp3",
            duration: mp3_duration,
            title: "Cubby Sample MP3",
            album_artist: Some("Cubby"),
            track: 3,
            cover_when_tagged: true,
        },
        ".flac" => AudioExpect {
            format: "flac",
            duration: 2.0,
            title: "Cubby Sample FLAC",
            album_artist: Some("Cubby"),
            track: 12,
            cover_when_tagged: true,
        },
        ".m4a" => AudioExpect {
            format: "m4a",
            duration: 3.0,
            title: "Cubby Sample M4A",
            album_artist: Some("Cubby"),
            track: 5,
            cover_when_tagged: true,
        },
        ".aac" => AudioExpect {
            format: "aac",
            duration: aac_duration,
            title: "Cubby Sample AAC",
            album_artist: Some("Cubby"),
            track: 8,
            cover_when_tagged: true,
        },
        ".ogg" => AudioExpect {
            format: "ogg",
            duration: 2.0,
            title: "Cubby Sample OGG",
            album_artist: Some("Cubby"),
            track: 6,
            cover_when_tagged: false,
        },
        ".opus" => AudioExpect {
            format: "opus",
            duration: 2.0,
            title: "Cubby Sample OPUS",
            album_artist: Some("Cubby"),
            track: 9,
            cover_when_tagged: false,
        },
        ".wma" => AudioExpect {
            format: "wma",
            duration: 3.0,
            title: "Cubby Sample WMA",
            album_artist: Some("Cubby"),
            track: 11,
            cover_when_tagged: false,
        },
        ".ape" => AudioExpect {
            format: "ape",
            duration: ape_duration,
            title: "Cubby Sample APE",
            album_artist: Some("Cubby"),
            track: 8,
            cover_when_tagged: false,
        },
        ".wv" => AudioExpect {
            format: "wv",
            duration: 2.0,
            title: "Cubby Sample WV",
            album_artist: Some("Cubby"),
            track: 10,
            cover_when_tagged: false,
        },
        other => panic!("no expectation for audio ext {other}"),
    }
}

fn video_expect(ext: &str) -> VideoExpect {
    match ext {
        ".mp4" => VideoExpect {
            format: "mp4",
            duration: 5.0,
            width: 1280,
            height: 720,
            container: "isobmff",
            codec: "h264",
            has_embedded_cover: true,
        },
        ".mkv" => VideoExpect {
            format: "mkv",
            duration: 5.0,
            width: 1280,
            height: 720,
            container: "ebml",
            codec: "h264",
            has_embedded_cover: false,
        },
        ".webm" => VideoExpect {
            format: "webm",
            duration: 4.0,
            width: 640,
            height: 360,
            container: "ebml",
            codec: "vp9",
            has_embedded_cover: false,
        },
        ".avi" => VideoExpect {
            format: "avi",
            duration: 4.0,
            width: 1280,
            height: 720,
            container: "riff",
            codec: "h264",
            has_embedded_cover: false,
        },
        ".mov" => VideoExpect {
            format: "mov",
            duration: 3.5,
            width: 1920,
            height: 1080,
            container: "isobmff",
            codec: "prores",
            has_embedded_cover: false,
        },
        ".flv" => VideoExpect {
            format: "flv",
            duration: 6.0,
            width: 1920,
            height: 1080,
            container: "flv",
            codec: "h264",
            has_embedded_cover: false,
        },
        ".wmv" => VideoExpect {
            format: "wmv",
            duration: 8.0,
            width: 1280,
            height: 720,
            container: "asf",
            codec: "wmv3",
            has_embedded_cover: false,
        },
        other => panic!("no expectation for video ext {other}"),
    }
}

fn write_temp(ext: &str, bytes: &[u8]) -> PathBuf {
    static COUNTER: AtomicU64 = AtomicU64::new(0);
    let sequence = COUNTER.fetch_add(1, Ordering::SeqCst);
    let mut path = std::env::temp_dir();
    path.push(format!(
        "cubby-kernel-matrix-{}-{sequence}{ext}",
        std::process::id()
    ));
    std::fs::write(&path, bytes).expect("write temp sample");
    path
}

fn call(method: &str, params: Value) -> Value {
    let registry = DecoderRegistry::new();
    let cancel = CancelToken::new();
    let request = Request {
        id: 1,
        method: method.to_string(),
        params,
    };
    let response = handle_request(&request, &registry, &cancel);
    serde_json::from_str(&response.to_json()).expect("response is JSON")
}

fn call_path(method: &str, path: &Path) -> Value {
    call(method, json!({"path": path.to_string_lossy()}))
}

fn expect_error_code(response: &Value, code: &str, context: &str) {
    assert_eq!(
        response["ok"], false,
        "{context}: expected failure: {response}"
    );
    assert_eq!(
        response["error"]["code"], code,
        "{context}: wrong error code"
    );
}

// ---------------------------------------------------------------------------
// 合成容器：公共片段
// ---------------------------------------------------------------------------

fn png() -> Vec<u8> {
    vec![0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3, 4]
}

fn le16(value: u16) -> Vec<u8> {
    value.to_le_bytes().to_vec()
}

fn le32(value: u32) -> Vec<u8> {
    value.to_le_bytes().to_vec()
}

fn be16(value: u16) -> Vec<u8> {
    value.to_be_bytes().to_vec()
}

fn be32(value: u32) -> Vec<u8> {
    value.to_be_bytes().to_vec()
}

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
    out.extend_from_slice(&be32(payload.len() as u32));
    out.extend_from_slice(&[0, 0]);
    out.extend_from_slice(payload);
    out
}

fn id3_text(id: &[u8; 4], text: &str) -> Vec<u8> {
    let mut payload = vec![3u8];
    payload.extend_from_slice(text.as_bytes());
    id3v23_frame(id, &payload)
}

fn id3_apic(image: &[u8]) -> Vec<u8> {
    let mut payload = vec![
        0u8, b'i', b'm', b'a', b'g', b'e', b'/', b'p', b'n', b'g', 0, 3, 0,
    ];
    payload.extend_from_slice(image);
    id3v23_frame(b"APIC", &payload)
}

fn id3_tag(title: &str, album_artist: &str, track: &str, with_cover: bool) -> Vec<u8> {
    let mut frames = vec![
        id3_text(b"TIT2", title),
        id3_text(b"TPE1", "Cubby"),
        id3_text(b"TALB", "Cubby Album"),
        id3_text(b"TPE2", album_artist),
        id3_text(b"TRCK", track),
    ];
    if with_cover {
        frames.push(id3_apic(&png()));
    }
    let body: Vec<u8> = frames.concat();
    let mut out = vec![b'I', b'D', b'3', 3, 0, 0];
    out.extend_from_slice(&syncsafe(body.len() as u32));
    out.extend_from_slice(&body);
    out
}

fn apev2_tag(title: &str, album_artist: &str, track: &str) -> Vec<u8> {
    let entries = [
        ("Title", title.to_string()),
        ("Artist", "Cubby".to_string()),
        ("Album", "Cubby Album".to_string()),
        ("Album Artist", album_artist.to_string()),
        ("Track", track.to_string()),
    ];
    let mut items = Vec::new();
    for (key, value) in &entries {
        items.extend_from_slice(&le32(value.len() as u32));
        items.extend_from_slice(&0u32.to_le_bytes());
        items.extend_from_slice(key.as_bytes());
        items.push(0);
        items.extend_from_slice(value.as_bytes());
    }
    let mut out = items.clone();
    out.extend_from_slice(b"APETAGEX");
    out.extend_from_slice(&le32(2000));
    out.extend_from_slice(&le32((items.len() + 32) as u32));
    out.extend_from_slice(&le32(entries.len() as u32));
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&[0u8; 8]);
    out
}

// ---------------------------------------------------------------------------
// 合成容器：音频
// ---------------------------------------------------------------------------

fn riff_chunk(id: &[u8; 4], payload: &[u8]) -> Vec<u8> {
    let mut out = id.to_vec();
    out.extend_from_slice(&le32(payload.len() as u32));
    out.extend_from_slice(payload);
    if payload.len() % 2 == 1 {
        out.push(0);
    }
    out
}

fn build_wav(with_tags: bool) -> Vec<u8> {
    let fmt = riff_chunk(
        b"fmt ",
        &[
            le16(1),
            le16(1),
            le32(8000),
            le32(16_000),
            le16(2),
            le16(16),
        ]
        .concat(),
    );
    let mut chunks = vec![fmt];
    if with_tags {
        let mut info = b"INFO".to_vec();
        for (id, value) in [
            (b"INAM", "Cubby Sample WAV"),
            (b"IART", "Cubby"),
            (b"IPRD", "Cubby Album"),
            (b"ITRK", "7"),
        ] {
            let mut payload = value.as_bytes().to_vec();
            payload.push(0);
            info.extend_from_slice(&riff_chunk(id, &payload));
        }
        chunks.push(riff_chunk(b"LIST", &info));
    }
    chunks.push(riff_chunk(b"data", &vec![0u8; 8000]));
    let body = chunks.concat();
    let mut out = b"RIFF".to_vec();
    out.extend_from_slice(&le32((body.len() + 4) as u32));
    out.push(b'W');
    out.extend_from_slice(b"AVE");
    out.extend_from_slice(&body);
    out
}

fn build_mp3(with_tags: bool) -> Vec<u8> {
    let mut out = Vec::new();
    if with_tags {
        out.extend_from_slice(&id3_tag("Cubby Sample MP3", "Cubby", "3/12", true));
    }
    for _ in 0..10 {
        let mut frame = vec![0u8; 417];
        frame[..4].copy_from_slice(&[0xFF, 0xFB, 0x90, 0x00]);
        out.extend_from_slice(&frame);
    }
    out
}

fn flac_block(block_type: u8, payload: &[u8], last: bool) -> Vec<u8> {
    let mut out = vec![block_type | if last { 0x80 } else { 0 }];
    out.push(((payload.len() >> 16) & 0xFF) as u8);
    out.push(((payload.len() >> 8) & 0xFF) as u8);
    out.push((payload.len() & 0xFF) as u8);
    out.extend_from_slice(payload);
    out
}

fn flac_stream_info() -> Vec<u8> {
    let mut info = vec![0u8; 34];
    info[0..2].copy_from_slice(&be16(4096));
    info[2..4].copy_from_slice(&be16(4096));
    let packed: u64 = (44_100u64 << 44) | (1u64 << 41) | (15u64 << 36) | 88_200u64;
    info[10..18].copy_from_slice(&packed.to_be_bytes());
    info
}

fn vorbis_comment_payload(entries: &[(&str, &str)]) -> Vec<u8> {
    let mut out = Vec::new();
    let vendor = b"cubby matrix";
    out.extend_from_slice(&le32(vendor.len() as u32));
    out.extend_from_slice(vendor);
    out.extend_from_slice(&le32(entries.len() as u32));
    for (key, value) in entries {
        let entry = format!("{key}={value}");
        out.extend_from_slice(&le32(entry.len() as u32));
        out.extend_from_slice(entry.as_bytes());
    }
    out
}

fn build_flac(with_tags: bool) -> Vec<u8> {
    let mut out = b"fLaC".to_vec();
    if !with_tags {
        out.extend_from_slice(&flac_block(0, &flac_stream_info(), true));
        return out;
    }
    out.extend_from_slice(&flac_block(0, &flac_stream_info(), false));
    let comments = vorbis_comment_payload(&[
        ("TITLE", "Cubby Sample FLAC"),
        ("ARTIST", "Cubby"),
        ("ALBUM", "Cubby Album"),
        ("ALBUMARTIST", "Cubby"),
        ("TRACKNUMBER", "12/12"),
    ]);
    out.extend_from_slice(&flac_block(4, &comments, false));
    let image = png();
    let mut picture = Vec::new();
    picture.extend_from_slice(&be32(3));
    picture.extend_from_slice(&be32(9));
    picture.extend_from_slice(b"image/png");
    picture.extend_from_slice(&be32(0));
    picture.extend_from_slice(&be32(1));
    picture.extend_from_slice(&be32(1));
    picture.extend_from_slice(&be32(24));
    picture.extend_from_slice(&be32(0));
    picture.extend_from_slice(&be32(image.len() as u32));
    picture.extend_from_slice(&image);
    out.extend_from_slice(&flac_block(6, &picture, true));
    out
}

fn iso_box(box_type: &[u8; 4], payload: &[u8]) -> Vec<u8> {
    let mut out = be32((8 + payload.len()) as u32);
    out.extend_from_slice(box_type);
    out.extend_from_slice(payload);
    out
}

fn mp4_mvhd(timescale: u32, duration: u32) -> Vec<u8> {
    let mut payload = vec![0u8; 100];
    payload[12..16].copy_from_slice(&be32(timescale));
    payload[16..20].copy_from_slice(&be32(duration));
    iso_box(b"mvhd", &payload)
}

fn mp4_tkhd(width: u16, height: u16) -> Vec<u8> {
    let mut payload = vec![0u8; 84];
    payload[76..80].copy_from_slice(&be32(u32::from(width) << 16));
    payload[80..84].copy_from_slice(&be32(u32::from(height) << 16));
    iso_box(b"tkhd", &payload)
}

fn mp4_mdhd(timescale: u32, duration: u32) -> Vec<u8> {
    let mut payload = vec![0u8; 24];
    payload[12..16].copy_from_slice(&be32(timescale));
    payload[16..20].copy_from_slice(&be32(duration));
    iso_box(b"mdhd", &payload)
}

fn mp4_hdlr(handler: &[u8; 4]) -> Vec<u8> {
    let mut payload = vec![0u8; 25];
    payload[8..12].copy_from_slice(handler);
    iso_box(b"hdlr", &payload)
}

fn mp4_stsd(fourcc: &[u8; 4], width: u16, height: u16) -> Vec<u8> {
    let mut entry = vec![0u8; 86];
    entry[0..4].copy_from_slice(&be32(86));
    entry[4..8].copy_from_slice(fourcc);
    entry[32..34].copy_from_slice(&be16(width));
    entry[34..36].copy_from_slice(&be16(height));
    iso_box(b"stsd", &[be32(0), be32(1), entry].concat())
}

fn mp4_data_atom(data_type: u32, value: &[u8]) -> Vec<u8> {
    iso_box(
        b"data",
        &[be32(data_type), be32(0), value.to_vec()].concat(),
    )
}

fn mp4_text_item(name: &[u8; 4], text: &str) -> Vec<u8> {
    iso_box(name, &mp4_data_atom(1, text.as_bytes()))
}

fn mp4_ilst(with_tags: bool, with_cover: bool, title: &str) -> Vec<u8> {
    let mut items: Vec<Vec<u8>> = Vec::new();
    if with_tags {
        items.push(mp4_text_item(b"\xa9nam", title));
        items.push(mp4_text_item(b"\xa9ART", "Cubby"));
        items.push(mp4_text_item(b"\xa9alb", "Cubby Album"));
        items.push(mp4_text_item(b"aART", "Cubby"));
        items.push(iso_box(
            b"trkn",
            &mp4_data_atom(0, &[0, 0, 0, 5, 0, 0, 0, 0]),
        ));
    }
    if with_cover {
        items.push(iso_box(b"covr", &mp4_data_atom(14, &png())));
    }
    iso_box(b"ilst", &items.concat())
}

fn mp4_udta(ilst: &[u8]) -> Vec<u8> {
    let meta = iso_box(b"meta", &[vec![0u8; 4], ilst.to_vec()].concat());
    iso_box(b"udta", &meta)
}

fn mp4_video_track(
    fourcc: &[u8; 4],
    width: u16,
    height: u16,
    timescale: u32,
    duration: u32,
) -> Vec<u8> {
    let stbl = iso_box(b"stbl", &mp4_stsd(fourcc, width, height));
    let minf = iso_box(b"minf", &stbl);
    let mdia = iso_box(
        b"mdia",
        &[mp4_mdhd(timescale, duration), mp4_hdlr(b"vide"), minf].concat(),
    );
    iso_box(b"trak", &[mp4_tkhd(width, height), mdia].concat())
}

fn mp4_ftyp(brand: &[u8; 4]) -> Vec<u8> {
    iso_box(
        b"ftyp",
        &[brand.to_vec(), be32(0), b"mp42isom".to_vec()].concat(),
    )
}

fn build_m4a(with_tags: bool) -> Vec<u8> {
    let mut moov_payload = mp4_mvhd(1000, 3000);
    if with_tags {
        moov_payload.extend_from_slice(&mp4_udta(&mp4_ilst(true, true, "Cubby Sample M4A")));
    }
    let mut out = mp4_ftyp(b"M4A ");
    out.extend_from_slice(&iso_box(b"moov", &moov_payload));
    out.extend_from_slice(&iso_box(b"mdat", &[0u8; 32]));
    out
}

fn build_mp4() -> Vec<u8> {
    let moov_payload = [
        mp4_mvhd(1000, 5000),
        mp4_video_track(b"avc1", 1280, 720, 1000, 5000),
        mp4_udta(&mp4_ilst(true, true, "Cubby Sample MP4")),
    ]
    .concat();
    let mut out = mp4_ftyp(b"isom");
    out.extend_from_slice(&iso_box(b"moov", &moov_payload));
    out.extend_from_slice(&iso_box(b"mdat", &[0u8; 64]));
    out
}

fn build_mov() -> Vec<u8> {
    let moov_payload = [
        mp4_mvhd(1000, 3500),
        mp4_video_track(b"apcn", 1920, 1080, 1000, 3500),
        mp4_udta(&mp4_ilst(false, true, "Cubby Sample MOV")),
    ]
    .concat();
    let mut out = mp4_ftyp(b"qt  ");
    out.extend_from_slice(&iso_box(b"moov", &moov_payload));
    out.extend_from_slice(&iso_box(b"mdat", &[0u8; 16]));
    out
}

fn adts_frames(count: usize) -> Vec<u8> {
    let mut out = Vec::new();
    let frame_length: u32 = 100;
    for _ in 0..count {
        let mut frame = vec![0u8; frame_length as usize];
        frame[0] = 0xFF;
        frame[1] = 0xF1;
        frame[2] = 0x50;
        frame[3] = 0x80;
        frame[4] = ((frame_length >> 3) & 0xFF) as u8;
        frame[5] = (((frame_length & 0x07) << 5) | 0x1F) as u8;
        frame[6] = 0xFC;
        out.extend_from_slice(&frame);
    }
    out
}

fn build_aac(with_tags: bool) -> Vec<u8> {
    let mut out = Vec::new();
    if with_tags {
        out.extend_from_slice(&id3_tag("Cubby Sample AAC", "Cubby", "8/12", true));
    }
    out.extend_from_slice(&adts_frames(10));
    out
}

fn ogg_page(header_type: u8, granule: u64, sequence: u32, packet: &[u8]) -> Vec<u8> {
    let mut lacing = Vec::new();
    let mut remaining = packet.len();
    loop {
        if remaining >= 255 {
            lacing.push(255);
            remaining -= 255;
        } else {
            lacing.push(remaining as u8);
            break;
        }
    }
    let mut page = Vec::new();
    page.extend_from_slice(b"OggS");
    page.push(0);
    page.push(header_type);
    page.extend_from_slice(&granule.to_le_bytes());
    page.extend_from_slice(&le32(1));
    page.extend_from_slice(&le32(sequence));
    page.extend_from_slice(&le32(0));
    page.push(lacing.len() as u8);
    page.extend_from_slice(&lacing);
    page.extend_from_slice(packet);
    page
}

fn vorbis_identification(sample_rate: u32) -> Vec<u8> {
    let mut packet = b"\x01vorbis".to_vec();
    packet.extend_from_slice(&le32(0));
    packet.push(2);
    packet.extend_from_slice(&le32(sample_rate));
    packet.extend_from_slice(&[0u8; 12]);
    packet.push(0xB8);
    packet.push(1);
    packet
}

fn vorbis_comment_packet(entries: &[(&str, &str)]) -> Vec<u8> {
    let mut packet = b"\x03vorbis".to_vec();
    packet.extend_from_slice(&vorbis_comment_payload(entries));
    packet.push(1);
    packet
}

fn opus_head() -> Vec<u8> {
    let mut packet = b"OpusHead".to_vec();
    packet.push(1);
    packet.push(2);
    packet.extend_from_slice(&le16(312));
    packet.extend_from_slice(&le32(48_000));
    packet.extend_from_slice(&[0, 0]);
    packet.push(0);
    packet
}

fn opus_tags(entries: &[(&str, &str)]) -> Vec<u8> {
    let mut packet = b"OpusTags".to_vec();
    packet.extend_from_slice(&vorbis_comment_payload(entries));
    packet
}

fn build_ogg(with_tags: bool) -> Vec<u8> {
    let entries = if with_tags {
        vec![
            ("TITLE", "Cubby Sample OGG"),
            ("ARTIST", "Cubby"),
            ("ALBUM", "Cubby Album"),
            ("ALBUMARTIST", "Cubby"),
            ("TRACKNUMBER", "6/12"),
        ]
    } else {
        Vec::new()
    };
    let mut out = ogg_page(0x02, 0, 0, &vorbis_identification(44_100));
    out.extend(ogg_page(0x00, 0, 1, &vorbis_comment_packet(&entries)));
    out.extend(ogg_page(0x00, 0, 2, b"\x05vorbissetup"));
    out.extend(ogg_page(0x04, 88_200, 3, b"audio"));
    out
}

fn build_opus(with_tags: bool) -> Vec<u8> {
    let entries = if with_tags {
        vec![
            ("TITLE", "Cubby Sample OPUS"),
            ("ARTIST", "Cubby"),
            ("ALBUM", "Cubby Album"),
            ("ALBUMARTIST", "Cubby"),
            ("TRACKNUMBER", "9"),
        ]
    } else {
        Vec::new()
    };
    let mut out = ogg_page(0x02, 0, 0, &opus_head());
    out.extend(ogg_page(0x00, 0, 1, &opus_tags(&entries)));
    out.extend(ogg_page(0x04, 96_312, 2, b"audio"));
    out
}

fn asf_object(guid: &[u8; 16], payload: &[u8]) -> Vec<u8> {
    let mut out = guid.to_vec();
    out.extend_from_slice(&((24 + payload.len()) as u64).to_le_bytes());
    out.extend_from_slice(payload);
    out
}

const ASF_HEADER: [u8; 16] = [
    0x30, 0x26, 0xB2, 0x75, 0x8E, 0x66, 0xCF, 0x11, 0xA6, 0xD9, 0x00, 0xAA, 0x00, 0x62, 0xCE, 0x6C,
];
const ASF_FILE_PROPERTIES: [u8; 16] = [
    0xA1, 0xDC, 0xAB, 0x8C, 0x47, 0xA9, 0xCF, 0x11, 0x8E, 0xE4, 0x00, 0xC0, 0x0C, 0x20, 0x53, 0x65,
];
const ASF_STREAM_PROPERTIES: [u8; 16] = [
    0x91, 0x07, 0xDC, 0xB7, 0xB7, 0xA9, 0xCF, 0x11, 0x8E, 0xE6, 0x00, 0xC0, 0x0C, 0x20, 0x53, 0x65,
];
const ASF_CONTENT_DESCRIPTION: [u8; 16] = [
    0x33, 0x26, 0xB2, 0x75, 0x8E, 0x66, 0xCF, 0x11, 0xA6, 0xD9, 0x00, 0xAA, 0x00, 0x62, 0xCE, 0x6C,
];
const ASF_EXTENDED_CONTENT_DESCRIPTION: [u8; 16] = [
    0x40, 0xA4, 0xD0, 0xD2, 0x07, 0xE3, 0xD2, 0x11, 0x97, 0xF0, 0x00, 0xA0, 0xC9, 0x5E, 0xA8, 0x50,
];
const ASF_VIDEO_MEDIA: [u8; 16] = [
    0xC0, 0xEF, 0x19, 0xBC, 0x4D, 0x5B, 0xCF, 0x11, 0xA8, 0xFD, 0x00, 0x80, 0x5F, 0x5C, 0x44, 0x2B,
];

fn asf_header_object(children: &[Vec<u8>]) -> Vec<u8> {
    let mut payload = le32(children.len() as u32);
    payload.extend_from_slice(&[0x01, 0x02]);
    for child in children {
        payload.extend_from_slice(child);
    }
    asf_object(&ASF_HEADER, &payload)
}

fn asf_file_properties(play_duration: u64, preroll: u64) -> Vec<u8> {
    let mut payload = vec![0u8; 80];
    payload[40..48].copy_from_slice(&play_duration.to_le_bytes());
    payload[56..64].copy_from_slice(&preroll.to_le_bytes());
    asf_object(&ASF_FILE_PROPERTIES, &payload)
}

fn utf16le(text: &str) -> Vec<u8> {
    let mut out = Vec::new();
    for unit in text.encode_utf16() {
        out.extend_from_slice(&unit.to_le_bytes());
    }
    out.push(0);
    out.push(0);
    out
}

fn build_wma(with_tags: bool) -> Vec<u8> {
    let mut children = vec![asf_file_properties(35_000_000, 500)];
    if with_tags {
        let title = utf16le("Cubby Sample WMA");
        let author = utf16le("Cubby");
        let mut content = Vec::new();
        content.extend_from_slice(&le16(title.len() as u16));
        content.extend_from_slice(&le16(author.len() as u16));
        content.extend_from_slice(&le16(0));
        content.extend_from_slice(&le16(0));
        content.extend_from_slice(&le16(0));
        content.extend_from_slice(&title);
        content.extend_from_slice(&author);
        children.push(asf_object(&ASF_CONTENT_DESCRIPTION, &content));
        let mut extended = Vec::new();
        let descriptors: [(&str, u16, Vec<u8>); 3] = [
            ("WM/AlbumTitle", 0, utf16le("Cubby Album")),
            ("WM/AlbumArtist", 0, utf16le("Cubby")),
            ("WM/TrackNumber", 3, le32(11)),
        ];
        extended.extend_from_slice(&le16(descriptors.len() as u16));
        for (name, data_type, value) in &descriptors {
            let name_bytes = utf16le(name);
            extended.extend_from_slice(&le16(name_bytes.len() as u16));
            extended.extend_from_slice(&name_bytes);
            extended.extend_from_slice(&le16(*data_type));
            extended.extend_from_slice(&le16(value.len() as u16));
            extended.extend_from_slice(value);
        }
        children.push(asf_object(&ASF_EXTENDED_CONTENT_DESCRIPTION, &extended));
    }
    asf_header_object(&children)
}

fn build_wmv() -> Vec<u8> {
    let mut type_specific = vec![0u8; 40];
    type_specific[0..4].copy_from_slice(&le32(40));
    type_specific[4..8].copy_from_slice(&1280i32.to_le_bytes());
    type_specific[8..12].copy_from_slice(&720i32.to_le_bytes());
    type_specific[12..14].copy_from_slice(&le16(1));
    type_specific[14..16].copy_from_slice(&le16(24));
    type_specific[16..20].copy_from_slice(b"WMV3");
    let mut stream_payload = Vec::new();
    stream_payload.extend_from_slice(&ASF_VIDEO_MEDIA);
    stream_payload.extend_from_slice(&[0u8; 16]);
    stream_payload.extend_from_slice(&0u64.to_le_bytes());
    stream_payload.extend_from_slice(&le32(type_specific.len() as u32));
    stream_payload.extend_from_slice(&le32(0));
    stream_payload.extend_from_slice(&le16(0));
    stream_payload.extend_from_slice(&le32(0));
    stream_payload.extend_from_slice(&type_specific);
    let stream = asf_object(&ASF_STREAM_PROPERTIES, &stream_payload);
    asf_header_object(&[asf_file_properties(85_000_000, 500), stream])
}

fn monkey_header() -> Vec<u8> {
    let mut out = b"MAC ".to_vec();
    out.extend_from_slice(&le16(3990));
    out.extend_from_slice(&le16(0));
    out.extend_from_slice(&le32(52));
    out.extend_from_slice(&le32(24));
    for _ in 0..5 {
        out.extend_from_slice(&le32(0));
    }
    out.extend_from_slice(&[0u8; 16]);
    out.extend_from_slice(&le16(2000));
    out.extend_from_slice(&le16(0));
    out.extend_from_slice(&le32(73_728));
    out.extend_from_slice(&le32(16_384));
    out.extend_from_slice(&le32(3));
    out.extend_from_slice(&le16(16));
    out.extend_from_slice(&le16(2));
    out.extend_from_slice(&le32(44_100));
    out
}

fn build_ape(with_tags: bool) -> Vec<u8> {
    let mut out = monkey_header();
    if with_tags {
        out.extend_from_slice(&apev2_tag("Cubby Sample APE", "Cubby", "8/12"));
    }
    out
}

fn build_wv(with_tags: bool) -> Vec<u8> {
    let mut out = b"wvpk".to_vec();
    out.extend_from_slice(&le32(24)); // block size（无元数据子块）
    out.extend_from_slice(&le16(0x410));
    out.push(0);
    out.push(0);
    out.extend_from_slice(&le32(88_200)); // total samples
    out.extend_from_slice(&le32(0));
    out.extend_from_slice(&le32(44_100));
    out.extend_from_slice(&le32(9 << 23)); // 采样率索引 9 = 44100
    out.extend_from_slice(&le32(0));
    if with_tags {
        out.extend_from_slice(&apev2_tag("Cubby Sample WV", "Cubby", "10/12"));
    }
    out
}

// ---------------------------------------------------------------------------
// 合成容器：视频
// ---------------------------------------------------------------------------

fn ebml_size(value: u64) -> Vec<u8> {
    for len in 1..=8usize {
        let max = (1u64 << (7 * len)) - 1;
        if value < max {
            let encoded = (1u64 << (7 * len)) | value;
            let bytes = encoded.to_be_bytes();
            return bytes[8 - len..].to_vec();
        }
    }
    panic!("size too large");
}

fn ebml_element(id: &[u8], payload: &[u8]) -> Vec<u8> {
    let mut out = id.to_vec();
    out.extend_from_slice(&ebml_size(payload.len() as u64));
    out.extend_from_slice(payload);
    out
}

fn ebml_uint(id: &[u8], value: u64) -> Vec<u8> {
    let bytes = value.to_be_bytes();
    let start = bytes.iter().position(|&byte| byte != 0).unwrap_or(7);
    ebml_element(id, &bytes[start..])
}

fn ebml_string(id: &[u8], value: &str) -> Vec<u8> {
    ebml_element(id, value.as_bytes())
}

fn ebml_header(doc_type: &str) -> Vec<u8> {
    let payload = [
        ebml_uint(&[0x42, 0x86], 1),
        ebml_uint(&[0x42, 0xF7], 1),
        ebml_uint(&[0x42, 0xF2], 4),
        ebml_uint(&[0x42, 0xF3], 8),
        ebml_string(&[0x42, 0x82], doc_type),
        ebml_uint(&[0x42, 0x87], 4),
        ebml_uint(&[0x42, 0x85], 2),
    ]
    .concat();
    ebml_element(&[0x1A, 0x45, 0xDF, 0xA3], &payload)
}

fn ebml_segment(doc_type: &str, duration: f64, codec: &str, width: u64, height: u64) -> Vec<u8> {
    let mut info = ebml_uint(&[0x2A, 0xD7, 0xB1], 1_000_000);
    info.extend(ebml_element(&[0x44, 0x89], &duration.to_be_bytes()));
    info.extend(ebml_uint(&[0x73, 0xC5], 1));
    let video = [ebml_uint(&[0xB0], width), ebml_uint(&[0xBA], height)].concat();
    let mut track = ebml_uint(&[0xD7], 1);
    track.extend(ebml_uint(&[0x83], 1));
    track.extend(ebml_string(&[0x86], codec));
    track.extend(ebml_element(&[0xE0], &video));
    let tracks = ebml_element(&[0x16, 0x54, 0xAE, 0x6B], &ebml_element(&[0xAE], &track));
    let segment_payload = [ebml_element(&[0x15, 0x49, 0xA9, 0x66], &info), tracks].concat();
    let mut out = ebml_header(doc_type);
    out.extend(ebml_element(&[0x18, 0x53, 0x80, 0x67], &segment_payload));
    out
}

fn build_mkv() -> Vec<u8> {
    ebml_segment("matroska", 5000.0, "V_MPEG4/ISO/AVC", 1280, 720)
}

fn build_webm() -> Vec<u8> {
    ebml_segment("webm", 4000.0, "V_VP9", 640, 360)
}

fn riff_list(list_type: &[u8; 4], children: &[Vec<u8>]) -> Vec<u8> {
    riff_chunk(b"LIST", &[list_type.to_vec(), children.concat()].concat())
}

fn build_avi() -> Vec<u8> {
    let mut avih_payload = vec![0u8; 56];
    avih_payload[0..4].copy_from_slice(&le32(40_000));
    avih_payload[16..20].copy_from_slice(&le32(100));
    avih_payload[24..28].copy_from_slice(&le32(1));
    avih_payload[32..36].copy_from_slice(&le32(1280));
    avih_payload[36..40].copy_from_slice(&le32(720));
    let avih = riff_chunk(b"avih", &avih_payload);
    let mut strh_payload = vec![0u8; 48];
    strh_payload[0..4].copy_from_slice(b"vids");
    strh_payload[4..8].copy_from_slice(b"H264");
    strh_payload[20..24].copy_from_slice(&le32(1));
    strh_payload[24..28].copy_from_slice(&le32(25));
    strh_payload[32..36].copy_from_slice(&le32(100));
    let strh = riff_chunk(b"strh", &strh_payload);
    let mut strf_payload = vec![0u8; 40];
    strf_payload[0..4].copy_from_slice(&le32(40));
    strf_payload[4..8].copy_from_slice(&le32(1280));
    strf_payload[8..12].copy_from_slice(&le32(720));
    strf_payload[12..14].copy_from_slice(&le16(1));
    strf_payload[14..16].copy_from_slice(&le16(24));
    strf_payload[16..20].copy_from_slice(b"H264");
    let strf = riff_chunk(b"strf", &strf_payload);
    let strl = riff_list(b"strl", &[strh, strf]);
    let hdrl = riff_list(b"hdrl", &[avih, strl]);
    let movi = riff_list(b"movi", &[riff_chunk(b"00dc", &[0u8; 16])]);
    let mut body = b"AVI ".to_vec();
    body.extend_from_slice(&hdrl);
    body.extend_from_slice(&movi);
    let mut out = b"RIFF".to_vec();
    out.extend_from_slice(&le32(body.len() as u32));
    out.extend_from_slice(&body);
    out
}

fn amf_string(text: &str) -> Vec<u8> {
    let mut out = be16(text.len() as u16);
    out.extend_from_slice(text.as_bytes());
    out
}

fn flv_tag(tag_type: u8, timestamp: u32, data: &[u8]) -> Vec<u8> {
    let mut out = vec![tag_type];
    out.extend_from_slice(&be32(data.len() as u32)[1..]);
    out.push(((timestamp >> 16) & 0xFF) as u8);
    out.push(((timestamp >> 8) & 0xFF) as u8);
    out.push((timestamp & 0xFF) as u8);
    out.push(((timestamp >> 24) & 0xFF) as u8);
    out.extend_from_slice(&[0, 0, 0]);
    out.extend_from_slice(data);
    out.extend_from_slice(&be32((11 + data.len()) as u32));
    out
}

fn build_flv() -> Vec<u8> {
    let entries = [
        ("duration", 6.0f64),
        ("width", 1920.0),
        ("height", 1080.0),
        ("videocodecid", 7.0),
    ];
    let mut metadata = vec![2u8];
    metadata.extend_from_slice(&amf_string("onMetaData"));
    metadata.push(8);
    metadata.extend_from_slice(&be32(entries.len() as u32));
    for (key, value) in entries {
        metadata.extend_from_slice(&amf_string(key));
        metadata.push(0);
        metadata.extend_from_slice(&value.to_be_bytes());
    }
    metadata.extend_from_slice(&[0, 0, 9]);
    let mut out = b"FLV".to_vec();
    out.push(1);
    out.push(0x05);
    out.extend_from_slice(&be32(9));
    out.extend_from_slice(&be32(0));
    out.extend_from_slice(&flv_tag(18, 0, &metadata));
    out.extend_from_slice(&flv_tag(9, 0, &[0x17, 0, 0, 0, 0]));
    out.extend_from_slice(&flv_tag(8, 40, &[0xAF, 0]));
    out
}

fn build_audio(ext: &str, with_tags: bool) -> Vec<u8> {
    match ext {
        ".wav" => build_wav(with_tags),
        ".mp3" => build_mp3(with_tags),
        ".flac" => build_flac(with_tags),
        ".m4a" => build_m4a(with_tags),
        ".aac" => build_aac(with_tags),
        ".ogg" => build_ogg(with_tags),
        ".opus" => build_opus(with_tags),
        ".wma" => build_wma(with_tags),
        ".ape" => build_ape(with_tags),
        ".wv" => build_wv(with_tags),
        other => panic!("no audio builder for {other}"),
    }
}

fn build_video(ext: &str) -> Vec<u8> {
    match ext {
        ".mp4" => build_mp4(),
        ".mkv" => build_mkv(),
        ".webm" => build_webm(),
        ".avi" => build_avi(),
        ".mov" => build_mov(),
        ".flv" => build_flv(),
        ".wmv" => build_wmv(),
        other => panic!("no video builder for {other}"),
    }
}

// ---------------------------------------------------------------------------
// 用例
// ---------------------------------------------------------------------------

#[test]
fn capability_matrix_lists_expected_extensions_and_full_field_sets() {
    let payload = capabilities::capabilities_payload(&DecoderRegistry::new());
    let parsers = &payload["capabilities"]["parsers"];
    let audio = parsers["audio"].as_array().expect("audio array");
    assert_eq!(audio.len(), EXPECTED_AUDIO_EXTS.len());
    let audio_exts: Vec<&str> = audio
        .iter()
        .map(|entry| entry["ext"].as_str().expect("audio ext"))
        .collect();
    assert_eq!(audio_exts, EXPECTED_AUDIO_EXTS);
    for entry in audio {
        let fields: Vec<&str> = entry["fields"]
            .as_array()
            .expect("audio fields")
            .iter()
            .map(|field| field.as_str().expect("field string"))
            .collect();
        assert_eq!(
            fields,
            capabilities::AUDIO_FIELDS,
            "audio fields for {entry}"
        );
        assert_eq!(fields.len(), 7);
    }

    let video = parsers["video"].as_array().expect("video array");
    assert_eq!(video.len(), EXPECTED_VIDEO_EXTS.len());
    let video_exts: Vec<&str> = video
        .iter()
        .map(|entry| entry["ext"].as_str().expect("video ext"))
        .collect();
    assert_eq!(video_exts, EXPECTED_VIDEO_EXTS);
    for entry in video {
        let fields: Vec<&str> = entry["fields"]
            .as_array()
            .expect("video fields")
            .iter()
            .map(|field| field.as_str().expect("field string"))
            .collect();
        assert_eq!(
            fields,
            capabilities::VIDEO_FIELDS,
            "video fields for {entry}"
        );
        assert_eq!(fields.len(), 6);
    }

    let covers: Vec<&str> = parsers["embedded_cover"]
        .as_array()
        .expect("cover array")
        .iter()
        .map(|ext| ext.as_str().expect("cover ext"))
        .collect();
    assert_eq!(covers, EXPECTED_COVER_EXTS);
    assert_eq!(
        payload["capabilities"]["decoders"]["video_frame"],
        json!([])
    );
}

#[test]
fn every_declared_audio_extension_parses_and_nulls_missing_tags() {
    for ext in EXPECTED_AUDIO_EXTS {
        let expect = audio_expect(ext);
        // 有标签：字段形状、字段值、时长与 has_cover。
        let tagged = write_temp(ext, &build_audio(ext, true));
        let response = call_path("parse_audio", &tagged);
        assert_eq!(response["ok"], true, "parse_audio {ext} failed: {response}");
        let result = &response["result"];
        for field in capabilities::AUDIO_FIELDS {
            assert!(result.get(*field).is_some(), "{ext}: missing field {field}");
        }
        assert_eq!(result["format"], expect.format, "{ext}: format");
        assert_eq!(result["title"], expect.title, "{ext}: title");
        assert_eq!(result["artist"], "Cubby", "{ext}: artist");
        assert_eq!(result["album"], "Cubby Album", "{ext}: album");
        assert_eq!(
            result["album_artist"],
            expect
                .album_artist
                .map_or(Value::Null, |artist| Value::String(artist.to_string())),
            "{ext}: album_artist"
        );
        assert_eq!(result["track"], expect.track, "{ext}: track");
        let duration = result["duration"].as_f64().expect("duration number");
        assert!(
            (duration - expect.duration).abs() < 0.05,
            "{ext}: duration {duration} != {}",
            expect.duration
        );
        assert_eq!(
            result["has_cover"], expect.cover_when_tagged,
            "{ext}: has_cover"
        );
        // 视频操作不声明音频扩展名。
        let wrong = call_path("probe_video", &tagged);
        expect_error_code(&wrong, "unsupported_format", &format!("probe_video {ext}"));
        let _ = std::fs::remove_file(&tagged);

        // 无标签：标签字段全为 null、时长仍可解析、has_cover 为 false。
        let bare = write_temp(ext, &build_audio(ext, false));
        let response = call_path("parse_audio", &bare);
        assert_eq!(
            response["ok"], true,
            "bare parse_audio {ext} failed: {response}"
        );
        let result = &response["result"];
        for field in ["title", "artist", "album", "album_artist", "track"] {
            assert_eq!(result[field], Value::Null, "{ext}: {field} should be null");
        }
        assert_eq!(result["has_cover"], false, "{ext}: bare has_cover");
        let duration = result["duration"].as_f64().expect("bare duration number");
        assert!(
            (duration - expect.duration).abs() < 0.05,
            "{ext}: bare duration {duration} != {}",
            expect.duration
        );
        let _ = std::fs::remove_file(&bare);
    }
}

#[test]
fn every_declared_video_extension_probes_with_declared_fields() {
    for ext in EXPECTED_VIDEO_EXTS {
        let expect = video_expect(ext);
        let path = write_temp(ext, &build_video(ext));
        let response = call_path("probe_video", &path);
        assert_eq!(response["ok"], true, "probe_video {ext} failed: {response}");
        let result = &response["result"];
        for field in capabilities::VIDEO_FIELDS {
            assert!(result.get(*field).is_some(), "{ext}: missing field {field}");
        }
        assert_eq!(result["format"], expect.format, "{ext}: format");
        assert_eq!(result["width"], expect.width, "{ext}: width");
        assert_eq!(result["height"], expect.height, "{ext}: height");
        assert_eq!(result["container"], expect.container, "{ext}: container");
        assert_eq!(result["video_codec"], expect.codec, "{ext}: codec");
        assert_eq!(
            result["has_embedded_cover"], expect.has_embedded_cover,
            "{ext}: has_embedded_cover"
        );
        let duration = result["duration"].as_f64().expect("video duration number");
        assert!(
            (duration - expect.duration).abs() < 0.05,
            "{ext}: duration {duration} != {}",
            expect.duration
        );
        // 音频操作不声明视频扩展名。
        let wrong = call_path("parse_audio", &path);
        expect_error_code(&wrong, "unsupported_format", &format!("parse_audio {ext}"));
        let _ = std::fs::remove_file(&path);
    }
}

#[test]
fn embedded_cover_matrix_matches_implementation() {
    for ext in EXPECTED_COVER_EXTS {
        let bytes = if ext == ".mp4" {
            build_mp4()
        } else {
            build_audio(ext, true)
        };
        let path = write_temp(ext, &bytes);
        let response = call_path("extract_cover", &path);
        assert_eq!(
            response["ok"], true,
            "extract_cover {ext} failed: {response}"
        );
        let result = &response["result"];
        assert!(
            result.is_object(),
            "extract_cover {ext} should return a cover: {response}"
        );
        assert_eq!(result["mime"], "image/png", "{ext}: mime");
        assert!(
            result["data_b64"]
                .as_str()
                .is_some_and(|data| !data.is_empty())
        );
        let _ = std::fs::remove_file(&path);
    }
    // 不在 embedded_cover 清单里的格式：extract_cover 返回 unsupported_format。
    for ext in [
        ".wav", ".ogg", ".opus", ".wma", ".ape", ".wv", ".mkv", ".webm", ".avi", ".mov", ".flv",
        ".wmv",
    ] {
        let bytes = if EXPECTED_AUDIO_EXTS.contains(&ext) {
            build_audio(ext, true)
        } else {
            build_video(ext)
        };
        let path = write_temp(ext, &bytes);
        let response = call_path("extract_cover", &path);
        expect_error_code(
            &response,
            "unsupported_format",
            &format!("extract_cover {ext}"),
        );
        let _ = std::fs::remove_file(&path);
    }
}

#[test]
fn declared_extensions_reject_malformed_files_with_parse_failed() {
    // 非容器的随机字节：已声明的扩展名必须真的去解析并失败，而不是 unsupported_format。
    let garbage: Vec<u8> = (0..64u8)
        .map(|value| value.wrapping_mul(37).wrapping_add(11))
        .collect();
    for ext in EXPECTED_AUDIO_EXTS {
        let path = write_temp(ext, &garbage);
        let response = call_path("parse_audio", &path);
        expect_error_code(&response, "parse_failed", &format!("parse_audio {ext}"));
        let _ = std::fs::remove_file(&path);
    }
    for ext in EXPECTED_VIDEO_EXTS {
        let path = write_temp(ext, &garbage);
        let response = call_path("probe_video", &path);
        expect_error_code(&response, "parse_failed", &format!("probe_video {ext}"));
        let _ = std::fs::remove_file(&path);
    }
}
