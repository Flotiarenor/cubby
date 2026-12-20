use std::ffi::{CStr, CString};
use std::fs::{self, File};
use std::path::{Path, PathBuf};
use std::ptr;
use std::sync::atomic::{AtomicU64, Ordering};

use cubby_image_ffi::{
    CUBBY_IMAGE_ABI_VERSION, CUBBY_IMAGE_ERR_CANCELLED, CUBBY_IMAGE_ERR_INVALID_ARGUMENT,
    CUBBY_IMAGE_ERR_INVALID_IMAGE, CUBBY_IMAGE_ERR_IO, CUBBY_IMAGE_ERR_TOO_LARGE,
    CUBBY_IMAGE_ERR_UNSUPPORTED, CUBBY_IMAGE_FORMAT_JPEG, CUBBY_IMAGE_FORMAT_PNG,
    CUBBY_IMAGE_FORMAT_WEBP, CUBBY_IMAGE_OK, CubbyImageBuffer, CubbyImageLimits,
    cubby_image_abi_version, cubby_image_buffer_free, cubby_image_cancel_create,
    cubby_image_cancel_free, cubby_image_cancel_trigger, cubby_image_default_limits,
    cubby_image_dhash, cubby_image_dimensions, cubby_image_gif_to_webp, cubby_image_reorder_strips,
    cubby_image_thumbnail, cubby_image_ugoira_to_webp,
};
use image::codecs::gif::{GifEncoder, Repeat};
use image::{Delay, Frame, GenericImageView, ImageFormat, Rgb, RgbImage, Rgba, RgbaImage};

static NEXT_TEMP: AtomicU64 = AtomicU64::new(0);

fn temp_dir(tag: &str) -> PathBuf {
    let id = NEXT_TEMP.fetch_add(1, Ordering::SeqCst);
    let dir =
        std::env::temp_dir().join(format!("cubby-image-ffi-{}-{tag}-{id}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn cpath(path: &Path) -> CString {
    CString::new(path.to_string_lossy().as_bytes()).unwrap()
}

fn zero_buffer() -> CubbyImageBuffer {
    unsafe { std::mem::zeroed() }
}

fn assert_cleared(out: &CubbyImageBuffer) {
    assert!(out.data.is_null());
    assert_eq!(out.len, 0);
    assert_eq!(out.width, 0);
    assert_eq!(out.height, 0);
    assert_eq!(out.frames, 0);
    assert_eq!(out.format, 0);
    assert!(out.mime.is_null());
}

fn format_png(path: &Path, width: u32, height: u32) {
    let image = RgbaImage::from_fn(width, height, |x, y| {
        Rgba([
            (x * 255 / width.max(1)) as u8,
            (y * 255 / height.max(1)) as u8,
            ((x + y) % 256) as u8,
            255,
        ])
    });
    image.save(path).unwrap();
}

fn write_gif(path: &Path, repeat: Repeat, delays: &[u32], colors: &[[u8; 4]]) {
    let file = File::create(path).unwrap();
    let mut encoder = GifEncoder::new_with_speed(file, 10);
    encoder.set_repeat(repeat).unwrap();
    for (color, delay) in colors.iter().zip(delays) {
        let frame = RgbaImage::from_pixel(16, 12, Rgba(*color));
        encoder
            .encode_frame(Frame::from_parts(
                frame,
                0,
                0,
                Delay::from_numer_denom_ms(*delay, 1),
            ))
            .unwrap();
    }
    drop(encoder);
}

fn webp_chunk<'a>(data: &'a [u8], wanted: &str) -> Option<&'a [u8]> {
    if data.len() < 12 || &data[..4] != b"RIFF" || &data[8..12] != b"WEBP" {
        return None;
    }
    let mut offset = 12usize;
    while offset + 8 <= data.len() {
        let name = std::str::from_utf8(&data[offset..offset + 4]).ok()?;
        let length = u32::from_le_bytes(data[offset + 4..offset + 8].try_into().ok()?) as usize;
        if offset + 8 + length > data.len() {
            return None;
        }
        if name == wanted {
            return Some(&data[offset + 8..offset + 8 + length]);
        }
        offset += 8 + length + (length & 1);
    }
    None
}

fn webp_loop_count(data: &[u8]) -> u16 {
    let anim = webp_chunk(data, "ANIM").expect("ANIM chunk");
    assert!(anim.len() >= 6);
    u16::from_le_bytes([anim[4], anim[5]])
}

fn decode_webp_frames(data: &[u8]) -> Vec<webp_animation::Frame> {
    webp_animation::Decoder::new(data)
        .unwrap()
        .into_iter()
        .collect()
}

fn bytes_from_buffer(buf: &CubbyImageBuffer) -> Vec<u8> {
    assert!(!buf.data.is_null());
    unsafe { std::slice::from_raw_parts(buf.data, buf.len) }.to_vec()
}

#[test]
fn abi_version_default_limits_and_null_arguments() {
    assert_eq!(cubby_image_abi_version(), 1);
    assert_eq!(CUBBY_IMAGE_ABI_VERSION, 1);
    let mut limits: CubbyImageLimits = unsafe { std::mem::zeroed() };
    assert_eq!(
        unsafe { cubby_image_default_limits(ptr::null_mut()) },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(
        unsafe { cubby_image_default_limits(&mut limits) },
        CUBBY_IMAGE_OK
    );
    let expected = if cfg!(target_os = "android") {
        (16_384u32, 8u64 * 1024 * 1024)
    } else {
        (32_768u32, 16u64 * 1024 * 1024)
    };
    assert_eq!(limits.max_side, expected.0);
    assert_eq!(limits.max_animation_output_bytes, expected.1);
    assert!(limits.max_thumbnail_output_bytes > 0);
    assert!(limits.max_strip_output_bytes > 0);

    // 空输出/空参数均返回 invalid_argument 而不是崩溃。
    assert_eq!(
        unsafe {
            cubby_image_thumbnail(
                ptr::null(),
                10,
                10,
                80,
                ptr::null(),
                ptr::null(),
                ptr::null_mut(),
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    let mut out = zero_buffer();
    assert_eq!(
        unsafe {
            cubby_image_thumbnail(ptr::null(), 10, 10, 80, ptr::null(), ptr::null(), &mut out)
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_cleared(&out);
    assert_eq!(
        unsafe {
            cubby_image_dimensions(ptr::null(), ptr::null_mut(), ptr::null_mut(), ptr::null())
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(
        unsafe { cubby_image_dhash(ptr::null(), ptr::null_mut(), ptr::null(), ptr::null()) },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(ptr::null(), ptr::null(), ptr::null(), ptr::null_mut()) },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                ptr::null(),
                0,
                0,
                80,
                ptr::null(),
                ptr::null(),
                ptr::null_mut(),
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                ptr::null(),
                0,
                ptr::null(),
                90.0,
                0,
                ptr::null(),
                ptr::null(),
                ptr::null_mut(),
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    // buffer_free 对 NULL 与全零结构安全。
    unsafe {
        cubby_image_buffer_free(ptr::null_mut());
        cubby_image_buffer_free(&mut out);
    }
    // cancel free 对 NULL 安全。
    unsafe { cubby_image_cancel_free(ptr::null_mut()) };
}

#[test]
fn thumbnail_dimensions_and_dhash_roundtrip_and_ownership() {
    let dir = temp_dir("basic");
    let png = dir.join("photo.png");
    format_png(&png, 64, 48);
    let png_c = cpath(&png);

    let mut out = zero_buffer();
    assert_eq!(
        unsafe {
            cubby_image_thumbnail(
                png_c.as_ptr(),
                32,
                32,
                85,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_OK
    );
    assert_eq!(out.format, CUBBY_IMAGE_FORMAT_PNG);
    assert_eq!(
        (out.width, out.height, out.frames, out.len > 0),
        (32, 24, 1, true)
    );
    assert_eq!(
        unsafe { CStr::from_ptr(out.mime) }.to_str().unwrap(),
        "image/png"
    );
    let png_bytes = bytes_from_buffer(&out);
    assert_eq!(&png_bytes[..8], b"\x89PNG\r\n\x1a\n");
    assert_eq!(
        image::load_from_memory(&png_bytes).unwrap().dimensions(),
        (32, 24)
    );
    let first_copy = png_bytes.clone();
    unsafe { cubby_image_buffer_free(&mut out) };
    assert_cleared(&out);
    // 同一结构体重复释放安全。
    unsafe { cubby_image_buffer_free(&mut out) };
    assert!(!first_copy.is_empty());

    let mut width = 0u32;
    let mut height = 0u32;
    assert_eq!(
        unsafe { cubby_image_dimensions(png_c.as_ptr(), &mut width, &mut height, ptr::null()) },
        CUBBY_IMAGE_OK
    );
    assert_eq!((width, height), (64, 48));
    // 一个输出指针为 NULL 时，另一个非空指针也要先被清零再返回 invalid_argument。
    let mut half_width = 99u32;
    let mut half_height = 99u32;
    assert_eq!(
        unsafe {
            cubby_image_dimensions(
                png_c.as_ptr(),
                &mut half_width,
                ptr::null_mut(),
                ptr::null(),
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(half_width, 0);
    assert_eq!(
        unsafe {
            cubby_image_dimensions(
                png_c.as_ptr(),
                ptr::null_mut(),
                &mut half_height,
                ptr::null(),
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(half_height, 0);

    let mut hash = 1u64;
    assert_eq!(
        unsafe { cubby_image_dhash(png_c.as_ptr(), &mut hash, ptr::null(), ptr::null()) },
        CUBBY_IMAGE_OK
    );
    let first_hash = hash;
    assert_eq!(
        unsafe { cubby_image_dhash(png_c.as_ptr(), &mut hash, ptr::null(), ptr::null()) },
        CUBBY_IMAGE_OK
    );
    assert_eq!(hash, first_hash);

    // 取消句柄：预触发后长操作返回 cancelled；哈希输出先清空。
    let cancel = cubby_image_cancel_create();
    assert!(!cancel.is_null());
    unsafe { cubby_image_cancel_trigger(cancel) };
    let mut hash = 0xdead_beefu64;
    assert_eq!(
        unsafe { cubby_image_dhash(png_c.as_ptr(), &mut hash, ptr::null(), cancel) },
        CUBBY_IMAGE_ERR_CANCELLED
    );
    assert_eq!(hash, 0);
    let mut out = zero_buffer();
    assert_eq!(
        unsafe { cubby_image_thumbnail(png_c.as_ptr(), 32, 32, 85, ptr::null(), cancel, &mut out) },
        CUBBY_IMAGE_ERR_CANCELLED
    );
    assert_cleared(&out);
    unsafe { cubby_image_cancel_free(cancel) };

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn thumbnail_validates_arguments_and_maps_error_codes() {
    let dir = temp_dir("errors");
    let png = dir.join("photo.png");
    format_png(&png, 64, 48);
    let png_c = cpath(&png);
    let text = dir.join("notes.txt");
    fs::write(&text, b"hello").unwrap();
    let text_c = cpath(&text);
    let missing_c = cpath(&dir.join("missing.png"));
    let bad_ext = dir.join("photo.txt");
    {
        let mut bytes = Vec::new();
        RgbaImage::from_pixel(8, 8, Rgba([1, 2, 3, 255]))
            .write_to(&mut std::io::Cursor::new(&mut bytes), ImageFormat::Png)
            .unwrap();
        fs::write(&bad_ext, bytes).unwrap();
    }
    let bad_ext_c = cpath(&bad_ext);
    let corrupt = dir.join("corrupt.png");
    fs::write(&corrupt, b"\x89PNG\r\n\x1a\nnot really a png").unwrap();
    let corrupt_c = cpath(&corrupt);
    let fake_png = dir.join("fake.png");
    fs::write(&fake_png, b"plain text pretending to be a png").unwrap();
    let fake_png_c = cpath(&fake_png);
    let relative = CString::new("relative/path.png").unwrap();
    let non_utf8 = CString::new(vec![b'C', b':', b'\\', 0xff, 0xfe]).unwrap();
    let long = CString::new(format!("C:\\{}", "a".repeat(33_000))).unwrap();

    let mut out = zero_buffer();
    let cases: Vec<(&str, i32)> = vec![
        ("null path", unsafe {
            cubby_image_thumbnail(ptr::null(), 16, 16, 80, ptr::null(), ptr::null(), &mut out)
        }),
        ("relative path", unsafe {
            cubby_image_thumbnail(
                relative.as_ptr(),
                16,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("non utf8", unsafe {
            cubby_image_thumbnail(
                non_utf8.as_ptr(),
                16,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("too long", unsafe {
            cubby_image_thumbnail(
                long.as_ptr(),
                16,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("zero width", unsafe {
            cubby_image_thumbnail(
                png_c.as_ptr(),
                0,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("large height", unsafe {
            cubby_image_thumbnail(
                png_c.as_ptr(),
                16,
                4097,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("quality zero", unsafe {
            cubby_image_thumbnail(
                png_c.as_ptr(),
                16,
                16,
                0,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("quality high", unsafe {
            cubby_image_thumbnail(
                png_c.as_ptr(),
                16,
                16,
                101,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("unsupported ext", unsafe {
            cubby_image_thumbnail(
                text_c.as_ptr(),
                16,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("unsupported ext with image content", unsafe {
            cubby_image_thumbnail(
                bad_ext_c.as_ptr(),
                16,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("missing file", unsafe {
            cubby_image_thumbnail(
                missing_c.as_ptr(),
                16,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("corrupt image", unsafe {
            cubby_image_thumbnail(
                corrupt_c.as_ptr(),
                16,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
        ("garbage with supported extension", unsafe {
            cubby_image_thumbnail(
                fake_png_c.as_ptr(),
                16,
                16,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        }),
    ];
    for (label, status) in cases {
        let expected = match label {
            "unsupported ext" | "unsupported ext with image content" => CUBBY_IMAGE_ERR_UNSUPPORTED,
            "missing file" => CUBBY_IMAGE_ERR_IO,
            "corrupt image" | "garbage with supported extension" => CUBBY_IMAGE_ERR_INVALID_IMAGE,
            _ => CUBBY_IMAGE_ERR_INVALID_ARGUMENT,
        };
        assert_eq!(status, expected, "{label}");
        assert_cleared(&out);
    }
    let zero_limits: CubbyImageLimits = unsafe { std::mem::zeroed() };
    assert_eq!(
        unsafe {
            cubby_image_thumbnail(
                png_c.as_ptr(),
                16,
                16,
                80,
                &zero_limits,
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    let mut tiny_output = unsafe { std::mem::zeroed::<CubbyImageLimits>() };
    assert_eq!(
        unsafe { cubby_image_default_limits(&mut tiny_output) },
        CUBBY_IMAGE_OK
    );
    tiny_output.max_thumbnail_output_bytes = 16;
    assert_eq!(
        unsafe {
            cubby_image_thumbnail(
                png_c.as_ptr(),
                16,
                16,
                80,
                &tiny_output,
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    let mut tiny_side = unsafe { std::mem::zeroed::<CubbyImageLimits>() };
    assert_eq!(
        unsafe { cubby_image_default_limits(&mut tiny_side) },
        CUBBY_IMAGE_OK
    );
    tiny_side.max_side = 32;
    assert_eq!(
        unsafe {
            cubby_image_thumbnail(
                png_c.as_ptr(),
                16,
                16,
                80,
                &tiny_side,
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    // 动画上限的缩减不影响缩略图；缩略图上限的缩减也不影响动画。
    let mut height = 0u32;
    let mut width = 0u32;
    assert_eq!(
        unsafe { cubby_image_dimensions(text_c.as_ptr(), &mut width, &mut height, ptr::null()) },
        CUBBY_IMAGE_ERR_UNSUPPORTED
    );
    assert_eq!((width, height), (0, 0));
    assert_eq!(
        unsafe {
            cubby_image_dimensions(fake_png_c.as_ptr(), &mut width, &mut height, ptr::null())
        },
        CUBBY_IMAGE_ERR_INVALID_IMAGE
    );
    assert_eq!((width, height), (0, 0));
    let mut fake_hash = 123u64;
    assert_eq!(
        unsafe {
            cubby_image_dhash(
                fake_png_c.as_ptr(),
                &mut fake_hash,
                ptr::null(),
                ptr::null(),
            )
        },
        CUBBY_IMAGE_ERR_INVALID_IMAGE
    );
    assert_eq!(fake_hash, 0);
    assert_eq!(
        unsafe { cubby_image_dimensions(missing_c.as_ptr(), &mut width, &mut height, ptr::null()) },
        CUBBY_IMAGE_ERR_IO
    );
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn gif_to_webp_preserves_loop_and_reports_animation_metadata() {
    let dir = temp_dir("gif");
    let gif = dir.join("anim.gif");
    let colors = [[240u8, 10, 10, 255], [10, 240, 10, 255], [10, 10, 240, 255]];
    write_gif(&gif, Repeat::Finite(3), &[80, 120, 50], &colors);
    let gif_c = cpath(&gif);
    let mut out = zero_buffer();
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(gif_c.as_ptr(), ptr::null(), ptr::null(), &mut out) },
        CUBBY_IMAGE_OK
    );
    assert_eq!(out.format, CUBBY_IMAGE_FORMAT_WEBP);
    assert_eq!(
        unsafe { CStr::from_ptr(out.mime) }.to_str().unwrap(),
        "image/webp"
    );
    assert_eq!((out.width, out.height, out.frames), (16, 12, 3));
    let webp = bytes_from_buffer(&out);
    assert_eq!(webp_loop_count(&webp), 3);
    let frames = decode_webp_frames(&webp);
    let timestamps: Vec<i32> = frames.iter().map(|frame| frame.timestamp()).collect();
    assert_eq!(timestamps, vec![80, 200, 250]);
    for (frame, color) in frames.iter().zip(colors) {
        let data = frame.data();
        assert_eq!(&data[..4], &color[..4]);
    }
    unsafe { cubby_image_buffer_free(&mut out) };
    assert_cleared(&out);

    // 无限循环 GIF 保留 loop=0。
    let infinite = dir.join("infinite.gif");
    write_gif(&infinite, Repeat::Infinite, &[100, 100], &colors[..2]);
    let infinite_c = cpath(&infinite);
    let mut out = zero_buffer();
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(infinite_c.as_ptr(), ptr::null(), ptr::null(), &mut out) },
        CUBBY_IMAGE_OK
    );
    let webp = bytes_from_buffer(&out);
    assert_eq!(webp_loop_count(&webp), 0);
    assert_eq!(out.frames, 2);
    unsafe { cubby_image_buffer_free(&mut out) };

    // 单帧 GIF → 静态无损 WebP（VP8L，无动画容器块），frames=1。
    let single = dir.join("single.gif");
    write_gif(&single, Repeat::Infinite, &[100], &colors[..1]);
    let single_c = cpath(&single);
    let mut out = zero_buffer();
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(single_c.as_ptr(), ptr::null(), ptr::null(), &mut out) },
        CUBBY_IMAGE_OK
    );
    assert_eq!(out.frames, 1);
    let webp = bytes_from_buffer(&out);
    assert!(webp_chunk(&webp, "VP8L").is_some());
    for container in ["VP8X", "ANIM", "ANMF"] {
        assert!(webp_chunk(&webp, container).is_none());
    }
    assert_eq!(decode_webp_frames(&webp).len(), 1);
    unsafe { cubby_image_buffer_free(&mut out) };

    // 独立动画输出上限与帧数/取消错误码。
    let mut limits = unsafe { std::mem::zeroed::<CubbyImageLimits>() };
    assert_eq!(
        unsafe { cubby_image_default_limits(&mut limits) },
        CUBBY_IMAGE_OK
    );
    limits.max_animation_output_bytes = 16;
    let mut out = zero_buffer();
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(gif_c.as_ptr(), &limits, ptr::null(), &mut out) },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    limits.max_animation_output_bytes = 16 * 1024 * 1024;
    limits.max_animation_frames = 2;
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(gif_c.as_ptr(), &limits, ptr::null(), &mut out) },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    let cancel = cubby_image_cancel_create();
    unsafe { cubby_image_cancel_trigger(cancel) };
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(gif_c.as_ptr(), ptr::null(), cancel, &mut out) },
        CUBBY_IMAGE_ERR_CANCELLED
    );
    assert_cleared(&out);
    unsafe { cubby_image_cancel_free(cancel) };
    let mut png_dir_path = dir.join("not-gif.png");
    format_png(&png_dir_path, 4, 4);
    let not_gif_c = cpath(&png_dir_path);
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(not_gif_c.as_ptr(), ptr::null(), ptr::null(), &mut out) },
        CUBBY_IMAGE_ERR_UNSUPPORTED
    );
    let corrupt_gif = dir.join("corrupt.gif");
    fs::write(&corrupt_gif, b"GIF89a garbage").unwrap();
    let corrupt_c = cpath(&corrupt_gif);
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(corrupt_c.as_ptr(), ptr::null(), ptr::null(), &mut out) },
        CUBBY_IMAGE_ERR_INVALID_IMAGE
    );
    assert_cleared(&out);
    let missing_c = cpath(&dir.join("missing.gif"));
    assert_eq!(
        unsafe { cubby_image_gif_to_webp(missing_c.as_ptr(), ptr::null(), ptr::null(), &mut out) },
        CUBBY_IMAGE_ERR_IO
    );
    png_dir_path.set_extension("gif");
    let _ = png_dir_path;
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn ugoira_to_webp_is_opaque_streaming_and_validates() {
    let dir = temp_dir("ugoira");
    let mut frame_paths = Vec::new();
    let mut frame_cstrings = Vec::new();
    let mut raw_ptrs = Vec::new();
    let specs = [
        ([250u8, 20, 20], 0u8),
        ([20, 250, 20], 64),
        ([20, 20, 250], 128),
    ];
    for (index, (rgb, alpha)) in specs.iter().enumerate() {
        let path = dir.join(format!("frame-{index}.png"));
        RgbaImage::from_pixel(24, 18, Rgba([rgb[0], rgb[1], rgb[2], *alpha]))
            .save(&path)
            .unwrap();
        let c = cpath(&path);
        raw_ptrs.push(c.as_ptr());
        frame_cstrings.push(c);
        frame_paths.push(path);
    }
    let delays = [80u32, 120, 50];
    let mut out = zero_buffer();
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                raw_ptrs.as_ptr(),
                3,
                delays.as_ptr(),
                100.0,
                3,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_OK
    );
    assert_eq!(out.format, CUBBY_IMAGE_FORMAT_WEBP);
    assert_eq!(
        unsafe { CStr::from_ptr(out.mime) }.to_str().unwrap(),
        "image/webp"
    );
    assert_eq!((out.width, out.height, out.frames), (24, 18, 3));
    let webp = bytes_from_buffer(&out);
    assert_eq!(webp_loop_count(&webp), 3);
    let frames = decode_webp_frames(&webp);
    assert_eq!(
        frames.iter().map(|f| f.timestamp()).collect::<Vec<_>>(),
        vec![80, 200, 250]
    );
    for (frame, (rgb, _)) in frames.iter().zip(specs.iter()) {
        for pixel in frame.data().chunks_exact(4) {
            assert_eq!(pixel[3], 255, "alpha must be dropped to opaque 255");
            for channel in 0..3 {
                assert!(
                    (i16::from(pixel[channel]) - i16::from(rgb[channel])).abs() <= 24,
                    "RGB should stay near source: got {pixel:?}, want {rgb:?}"
                );
            }
        }
    }
    unsafe { cubby_image_buffer_free(&mut out) };
    assert_cleared(&out);

    // 错误码：参数、格式、缺失、上限、取消。
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                ptr::null(),
                3,
                delays.as_ptr(),
                90.0,
                0,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_cleared(&out);
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                raw_ptrs.as_ptr(),
                0,
                delays.as_ptr(),
                90.0,
                0,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                raw_ptrs.as_ptr(),
                3,
                ptr::null(),
                90.0,
                0,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    for bad_quality in [f32::NAN, -1.0, 100.1] {
        assert_eq!(
            unsafe {
                cubby_image_ugoira_to_webp(
                    raw_ptrs.as_ptr(),
                    3,
                    delays.as_ptr(),
                    bad_quality,
                    0,
                    ptr::null(),
                    ptr::null(),
                    &mut out,
                )
            },
            CUBBY_IMAGE_ERR_INVALID_ARGUMENT
        );
    }
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                raw_ptrs.as_ptr(),
                3,
                delays.as_ptr(),
                90.0,
                -1,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    let mut limits = unsafe { std::mem::zeroed::<CubbyImageLimits>() };
    assert_eq!(
        unsafe { cubby_image_default_limits(&mut limits) },
        CUBBY_IMAGE_OK
    );
    limits.max_animation_frames = 2;
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                raw_ptrs.as_ptr(),
                3,
                delays.as_ptr(),
                90.0,
                0,
                &limits,
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    limits.max_animation_frames = 100;
    limits.max_animation_output_bytes = 16;
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                raw_ptrs.as_ptr(),
                3,
                delays.as_ptr(),
                90.0,
                0,
                &limits,
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    let cancel = cubby_image_cancel_create();
    unsafe { cubby_image_cancel_trigger(cancel) };
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                raw_ptrs.as_ptr(),
                3,
                delays.as_ptr(),
                90.0,
                0,
                ptr::null(),
                cancel,
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_CANCELLED
    );
    assert_cleared(&out);
    unsafe { cubby_image_cancel_free(cancel) };

    let missing = cpath(&dir.join("missing.png"));
    let missing_ptrs = [missing.as_ptr()];
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                missing_ptrs.as_ptr(),
                1,
                delays.as_ptr(),
                90.0,
                0,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_IO
    );
    let text = dir.join("frame.txt");
    fs::write(&text, b"not image").unwrap();
    let text_c = cpath(&text);
    let text_ptrs = [text_c.as_ptr()];
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                text_ptrs.as_ptr(),
                1,
                delays.as_ptr(),
                90.0,
                0,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_UNSUPPORTED
    );
    // 单帧文件大小上限。
    let mut tiny_frame = unsafe { std::mem::zeroed::<CubbyImageLimits>() };
    assert_eq!(
        unsafe { cubby_image_default_limits(&mut tiny_frame) },
        CUBBY_IMAGE_OK
    );
    tiny_frame.max_animation_frame_bytes = 8;
    assert_eq!(
        unsafe {
            cubby_image_ugoira_to_webp(
                raw_ptrs.as_ptr(),
                3,
                delays.as_ptr(),
                90.0,
                0,
                &tiny_frame,
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn reorder_strips_accepts_formats_and_validates_inputs() {
    let dir = temp_dir("strips");
    let source = RgbImage::from_fn(30, 48, |x, y| {
        Rgb([(x * 8) as u8, (y * 5) as u8, ((x + y) * 3) as u8])
    });
    let mut fixtures: Vec<(ImageFormat, Vec<u8>, u32)> = Vec::new();
    for (format, expected_format) in [
        (ImageFormat::Png, CUBBY_IMAGE_FORMAT_JPEG),
        (ImageFormat::Jpeg, CUBBY_IMAGE_FORMAT_JPEG),
        (ImageFormat::WebP, CUBBY_IMAGE_FORMAT_JPEG),
        (ImageFormat::Bmp, CUBBY_IMAGE_FORMAT_JPEG),
    ] {
        let mut bytes = Vec::new();
        image::DynamicImage::ImageRgb8(source.clone())
            .write_to(&mut std::io::Cursor::new(&mut bytes), format)
            .unwrap();
        fixtures.push((format, bytes, expected_format));
    }
    let mut gif = Vec::new();
    {
        let mut encoder = GifEncoder::new(&mut gif);
        encoder
            .encode_frame(Frame::from_parts(
                image::DynamicImage::ImageRgb8(source.clone()).to_rgba8(),
                0,
                0,
                Delay::from_numer_denom_ms(100, 1),
            ))
            .unwrap();
    }
    fixtures.push((ImageFormat::Gif, gif, CUBBY_IMAGE_FORMAT_JPEG));

    for (source_format, bytes, expected_format) in &fixtures {
        let mut out = zero_buffer();
        let status = unsafe {
            cubby_image_reorder_strips(
                bytes.as_ptr(),
                bytes.len(),
                4,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        };
        assert_eq!(status, CUBBY_IMAGE_OK, "source {source_format:?}");
        assert_eq!(out.format, *expected_format);
        assert_eq!(out.frames, 1);
        assert_eq!((out.width, out.height), (30, 48));
        assert_eq!(
            unsafe { CStr::from_ptr(out.mime) }.to_str().unwrap(),
            "image/jpeg"
        );
        let jpeg = bytes_from_buffer(&out);
        assert_eq!(&jpeg[..2], &[0xFF, 0xD8]);
        assert_eq!(
            image::load_from_memory(&jpeg).unwrap().dimensions(),
            (30, 48)
        );
        unsafe { cubby_image_buffer_free(&mut out) };
        assert_cleared(&out);
    }

    // height(6) < segments(10)：与 segments=0 的 JPEG 字节一致。
    let tiny = RgbImage::from_fn(8, 6, |_, y| Rgb([(y * 40) as u8, 30, 200]));
    let mut tiny_png = Vec::new();
    tiny.write_to(&mut std::io::Cursor::new(&mut tiny_png), ImageFormat::Png)
        .unwrap();
    let mut a = zero_buffer();
    let mut b = zero_buffer();
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                tiny_png.as_ptr(),
                tiny_png.len(),
                10,
                80,
                ptr::null(),
                ptr::null(),
                &mut a,
            )
        },
        CUBBY_IMAGE_OK
    );
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                tiny_png.as_ptr(),
                tiny_png.len(),
                0,
                80,
                ptr::null(),
                ptr::null(),
                &mut b,
            )
        },
        CUBBY_IMAGE_OK
    );
    assert_eq!(bytes_from_buffer(&a), bytes_from_buffer(&b));
    unsafe {
        cubby_image_buffer_free(&mut a);
        cubby_image_buffer_free(&mut b);
    }

    let png_bytes = &fixtures[0].1;
    let mut out = zero_buffer();
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                png_bytes.as_ptr(),
                png_bytes.len(),
                257,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_cleared(&out);
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                png_bytes.as_ptr(),
                png_bytes.len(),
                4,
                0,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                png_bytes.as_ptr(),
                png_bytes.len(),
                4,
                101,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                png_bytes.as_ptr(),
                0,
                4,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_ARGUMENT
    );
    let garbage = b"this is definitely not an image";
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                garbage.as_ptr(),
                garbage.len(),
                4,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_UNSUPPORTED
    );
    assert_cleared(&out);
    let truncated_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR\x00\x00";
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                truncated_png.as_ptr(),
                truncated_png.len(),
                4,
                80,
                ptr::null(),
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_INVALID_IMAGE
    );
    assert_cleared(&out);
    let mut limits = unsafe { std::mem::zeroed::<CubbyImageLimits>() };
    assert_eq!(
        unsafe { cubby_image_default_limits(&mut limits) },
        CUBBY_IMAGE_OK
    );
    limits.max_strip_output_bytes = 16;
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                png_bytes.as_ptr(),
                png_bytes.len(),
                4,
                80,
                &limits,
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    limits.max_strip_output_bytes = 8 * 1024 * 1024;
    limits.max_side = 40;
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                png_bytes.as_ptr(),
                png_bytes.len(),
                4,
                80,
                &limits,
                ptr::null(),
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_TOO_LARGE
    );
    assert_cleared(&out);
    let cancel = cubby_image_cancel_create();
    unsafe { cubby_image_cancel_trigger(cancel) };
    assert_eq!(
        unsafe {
            cubby_image_reorder_strips(
                png_bytes.as_ptr(),
                png_bytes.len(),
                4,
                80,
                ptr::null(),
                cancel,
                &mut out,
            )
        },
        CUBBY_IMAGE_ERR_CANCELLED
    );
    assert_cleared(&out);
    unsafe { cubby_image_cancel_free(cancel) };
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn concurrent_calls_are_independent_and_thread_safe() {
    let dir = temp_dir("threads");
    let png = dir.join("shared.png");
    format_png(&png, 96, 72);
    let gif = dir.join("shared.gif");
    write_gif(
        &gif,
        Repeat::Infinite,
        &[80, 80],
        &[[200, 0, 0, 255], [0, 0, 200, 255]],
    );
    let mut png_bytes = Vec::new();
    RgbImage::from_fn(40, 60, |x, y| Rgb([(x * 5) as u8, (y * 4) as u8, 100]))
        .write_to(&mut std::io::Cursor::new(&mut png_bytes), ImageFormat::Png)
        .unwrap();

    let handle = std::thread::scope(|scope| {
        let mut handles = Vec::new();
        for worker in 0..6 {
            let png = png.clone();
            let gif = gif.clone();
            let png_bytes = png_bytes.clone();
            handles.push(scope.spawn(move || {
                let png_c = cpath(&png);
                let gif_c = cpath(&gif);
                let cancel = cubby_image_cancel_create();
                for round in 0..4 {
                    let mut out = zero_buffer();
                    let max = 16 + (worker * 4 + round) as u32;
                    assert_eq!(
                        unsafe {
                            cubby_image_thumbnail(
                                png_c.as_ptr(),
                                max,
                                max,
                                85,
                                ptr::null(),
                                cancel,
                                &mut out,
                            )
                        },
                        CUBBY_IMAGE_OK
                    );
                    let bytes = bytes_from_buffer(&out);
                    let dims = image::load_from_memory(&bytes).unwrap().dimensions();
                    assert!(dims.0 <= max && dims.1 <= max);
                    unsafe { cubby_image_buffer_free(&mut out) };
                    let mut hash = 0u64;
                    assert_eq!(
                        unsafe {
                            cubby_image_dhash(png_c.as_ptr(), &mut hash, ptr::null(), cancel)
                        },
                        CUBBY_IMAGE_OK
                    );
                    let mut second = 0u64;
                    assert_eq!(
                        unsafe {
                            cubby_image_dhash(png_c.as_ptr(), &mut second, ptr::null(), cancel)
                        },
                        CUBBY_IMAGE_OK
                    );
                    assert_eq!(hash, second);
                    let mut out = zero_buffer();
                    assert_eq!(
                        unsafe {
                            cubby_image_gif_to_webp(gif_c.as_ptr(), ptr::null(), cancel, &mut out)
                        },
                        CUBBY_IMAGE_OK
                    );
                    assert_eq!(out.frames, 2);
                    unsafe { cubby_image_buffer_free(&mut out) };
                    let mut out = zero_buffer();
                    assert_eq!(
                        unsafe {
                            cubby_image_reorder_strips(
                                png_bytes.as_ptr(),
                                png_bytes.len(),
                                4,
                                80,
                                ptr::null(),
                                cancel,
                                &mut out,
                            )
                        },
                        CUBBY_IMAGE_OK
                    );
                    assert_eq!((out.width, out.height), (40, 60));
                    unsafe { cubby_image_buffer_free(&mut out) };
                }
                unsafe { cubby_image_cancel_free(cancel) };
                worker
            }));
        }
        handles
            .into_iter()
            .map(|h| h.join().unwrap())
            .sum::<usize>()
    });
    assert_eq!(handle, 15);
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn cancel_handle_can_be_triggered_concurrently_and_shared() {
    let dir = temp_dir("cancel-shared");
    let png = dir.join("shared.png");
    format_png(&png, 64, 48);
    let png_c = cpath(&png);
    let cancel = cubby_image_cancel_create();
    assert!(!cancel.is_null());
    let address = cancel as usize;
    std::thread::scope(|scope| {
        for _ in 0..8 {
            scope.spawn(move || {
                let raw = address as *mut cubby_image_ffi::CubbyImageCancel;
                unsafe { cubby_image_cancel_trigger(raw) };
            });
        }
    });
    let mut out = zero_buffer();
    assert_eq!(
        unsafe { cubby_image_thumbnail(png_c.as_ptr(), 32, 32, 85, ptr::null(), cancel, &mut out) },
        CUBBY_IMAGE_ERR_CANCELLED
    );
    assert_cleared(&out);
    unsafe { cubby_image_cancel_free(cancel) };
    let _ = fs::remove_dir_all(&dir);
}
