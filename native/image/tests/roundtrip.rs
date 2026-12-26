use std::fs::{self, File};
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use cubby_image::{
    CancelCallback, ImageError, ImageLimits, dhash, dhash_with_limits, frames_to_webp_lossy,
    frames_to_webp_lossy_paths, frames_to_webp_lossy_paths_with_info, gif_to_webp_lossless,
    gif_to_webp_lossless_with_info, gif_to_webp_lossless_with_limits, image_dimensions,
    image_dimensions_with_limits, reorder_rgb_rows, reorder_strips_jpeg,
    reorder_strips_jpeg_with_limits, thumbnail_dimensions, thumbnail_dimensions_in_box,
    thumbnail_jpeg, thumbnail_with_dimensions, thumbnail_with_dimensions_in_box,
    thumbnail_with_dimensions_in_box_cancellable,
    thumbnail_with_dimensions_in_box_cancellable_with_limits,
};
use image::codecs::gif::{GifEncoder, Repeat};
use image::{
    Delay, Frame, GenericImageView, GrayImage, ImageBuffer, ImageFormat, Luma, LumaA, Rgb,
    RgbImage, Rgba, RgbaImage,
};
use webp_animation::Decoder;

fn temp_path(name: &str) -> PathBuf {
    let mut path = std::env::temp_dir();
    path.push(format!("cubby-image-test-{}-{name}", std::process::id()));
    let _ = fs::remove_file(&path);
    path
}

fn gradient(width: u32, height: u32) -> RgbaImage {
    RgbaImage::from_fn(width, height, |x, y| {
        Rgba([(x % 256) as u8, (y % 256) as u8, ((x + y) % 256) as u8, 255])
    })
}

fn rgb_gradient(width: u32, height: u32) -> RgbImage {
    RgbImage::from_fn(width, height, |x, y| {
        Rgb([
            (x * 255 / width.max(1)) as u8,
            (y * 255 / height.max(1)) as u8,
            ((x + y) % 256) as u8,
        ])
    })
}

fn png_bytes(image: &RgbaImage) -> Vec<u8> {
    let mut cursor = std::io::Cursor::new(Vec::new());
    image
        .write_to(&mut cursor, ImageFormat::Png)
        .expect("encode PNG fixture");
    cursor.into_inner()
}

#[test]
fn dimensions_and_thumbnail_shrink_without_upscaling() {
    let source = temp_path("thumb.png");
    gradient(400, 300).save(&source).expect("save fixture");
    assert_eq!(image_dimensions(&source).unwrap(), (400, 300));
    assert_eq!(thumbnail_dimensions(400, 300, 100), (100, 75));
    assert_eq!(thumbnail_dimensions(300, 400, 100), (75, 100));
    assert_eq!(thumbnail_dimensions(50, 40, 100), (50, 40));
    assert_eq!(thumbnail_dimensions_in_box(400, 300, 300, 200), (267, 200));
    assert_eq!(
        thumbnail_dimensions_in_box(1080, 1920, 600, 600),
        (337, 600)
    );
    assert_eq!(thumbnail_dimensions_in_box(400, 300, 300, 300), (300, 225));
    assert_eq!(thumbnail_dimensions_in_box(300, 400, 100, 100), (75, 100));
    assert_eq!(thumbnail_dimensions_in_box(50, 40, 100, 100), (50, 40));
    assert_eq!(
        thumbnail_dimensions_in_box(1000, 500, 300, 1000),
        (300, 150)
    );

    let boxed = thumbnail_with_dimensions_in_box(&source, 300, 200, 85).unwrap();
    assert_eq!((boxed.1, boxed.2, boxed.3), ("image/png", 267, 200));
    assert_eq!(
        image::load_from_memory(&boxed.0).unwrap().dimensions(),
        (267, 200)
    );
    assert!(thumbnail_with_dimensions_in_box(&source, 0, 100, 85).is_err());
    assert!(thumbnail_with_dimensions_in_box(&source, 100, 0, 85).is_err());

    let encoded = thumbnail_jpeg(&source, 100, 85).unwrap();
    let decoded = image::load_from_memory(&encoded).unwrap();
    assert_eq!(decoded.dimensions(), (100, 75));

    let tall = temp_path("tall.png");
    gradient(30, 500).save(&tall).unwrap();
    let encoded = thumbnail_jpeg(&tall, 100, 85).unwrap();
    let decoded = image::load_from_memory(&encoded).unwrap();
    assert_eq!(decoded.dimensions(), (6, 100));

    let _ = fs::remove_file(&source);
    let _ = fs::remove_file(&tall);
}

#[test]
fn dhash_is_stable_and_sensitive_to_gradient() {
    let source = temp_path("hash.png");
    let banded: RgbaImage = RgbaImage::from_fn(64, 48, |x, y| {
        let band = ((x / 8) + (y / 8)) % 2;
        let value = if band == 0 { 240 } else { 20 };
        Rgba([value, value, value, 255])
    });
    banded.save(&source).expect("save fixture");
    let first = dhash(&source).unwrap();
    let second = dhash(&source).unwrap();
    assert_eq!(first, second);
    assert_ne!(first, u64::MAX);
    let _ = fs::remove_file(&source);
}

#[test]
fn gif_becomes_animated_lossless_webp() {
    let source = temp_path("anim.gif");
    let file = File::create(&source).unwrap();
    let mut encoder = GifEncoder::new_with_speed(file, 10);
    encoder.set_repeat(Repeat::Infinite).unwrap();
    for (index, color) in [(0, 240u8), (1, 120u8), (2, 16u8)] {
        let frame: RgbaImage = RgbaImage::from_pixel(64, 48, Rgba([color, 32, 200, 255]));
        encoder
            .encode_frame(Frame::from_parts(
                frame,
                0,
                0,
                Delay::from_numer_denom_ms(50, 1),
            ))
            .unwrap();
        let _ = index;
    }
    drop(encoder);

    let webp = gif_to_webp_lossless(&source).unwrap();
    let decoder = Decoder::new(&webp).unwrap();
    assert_eq!(decoder.dimensions(), (64, 48));
    let frames: Vec<_> = decoder.into_iter().collect();
    assert_eq!(frames.len(), 3);
    let timestamps: Vec<i32> = frames.iter().map(|frame| frame.timestamp()).collect();
    assert_eq!(timestamps, vec![50, 100, 150]);
    let _ = fs::remove_file(&source);
}

#[test]
fn png_frames_become_lossy_animated_webp() {
    let first = png_bytes(&RgbaImage::from_pixel(32, 24, Rgba([250, 10, 10, 255])));
    let second = png_bytes(&RgbaImage::from_pixel(32, 24, Rgba([10, 10, 250, 255])));
    let webp = frames_to_webp_lossy(&[first, second], &[120, 80], 75.0, 0).unwrap();
    let decoder = Decoder::new(&webp).unwrap();
    assert_eq!(decoder.dimensions(), (32, 24));
    let frames: Vec<_> = decoder.into_iter().collect();
    assert_eq!(frames.len(), 2);
    assert!(frames[1].timestamp() > 0);
}

#[test]
fn strip_reorder_produces_decodable_jpeg() {
    let source = gradient(90, 240);
    let mut png = Vec::new();
    source
        .write_to(&mut std::io::Cursor::new(&mut png), ImageFormat::Png)
        .unwrap();
    let jpeg = reorder_strips_jpeg(&png, 4, 80).unwrap();
    let decoded = image::load_from_memory(&jpeg).unwrap();
    assert_eq!(decoded.dimensions(), (90, 240));
    assert_eq!(image::guess_format(&jpeg).unwrap(), ImageFormat::Jpeg);
    // 条带重排固定走旧编码行为：4:4:4 baseline + 标准 Huffman，与缩略图的 4:2:0/优化表不同。
    let (marker, sampling) = jpeg_sampling(&jpeg);
    assert_eq!(marker, 0xC0, "strip JPEG must stay baseline");
    assert_eq!(
        sampling,
        vec![(1, 1), (1, 1), (1, 1)],
        "strip JPEG must stay 4:4:4"
    );
    let rgb = image::load_from_memory(&png).unwrap().to_rgb8();
    let reordered = reorder_rgb_rows(rgb.as_raw(), 90, 240, 4).unwrap();
    let mut expected = Vec::new();
    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut expected, 80)
        .encode(&reordered, 90, 240, image::ExtendedColorType::Rgb8)
        .unwrap();
    assert_eq!(
        jpeg, expected,
        "strip JPEG must keep image crate's standard-Huffman 4:4:4 encoder"
    );
}

#[test]
fn thumbnail_keeps_source_format_and_alpha() {
    // JPEG 源保持 JPEG。
    let jpeg_src = temp_path("format-src.jpg");
    image::DynamicImage::ImageRgba8(gradient(40, 30))
        .to_rgb8()
        .save(&jpeg_src)
        .unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&jpeg_src, 20, 85).unwrap();
    assert_eq!((mime, width, height), ("image/jpeg", 20, 15));
    assert_eq!(image::guess_format(&data).unwrap(), ImageFormat::Jpeg);
    let _ = fs::remove_file(&jpeg_src);

    // PNG 源保持 PNG 与 alpha（透明区域经缩放后仍应存在半透明/透明像素）。
    let png_src = temp_path("format-src.png");
    let mut transparent: RgbaImage = RgbaImage::from_pixel(40, 30, Rgba([0, 0, 0, 0]));
    for y in 0..15 {
        for x in 0..20 {
            transparent.put_pixel(x, y, Rgba([220, 40, 20, 128]));
        }
    }
    transparent.save(&png_src).unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&png_src, 20, 85).unwrap();
    assert_eq!((mime, width, height), ("image/png", 20, 15));
    let decoded = image::load_from_memory(&data).unwrap();
    assert!(decoded.color().has_alpha());
    assert!(decoded.to_rgba8().pixels().any(|pixel| pixel.0[3] < 250));
    let _ = fs::remove_file(&png_src);

    // BMP 源保持 BMP。
    let bmp_src = temp_path("format-src.bmp");
    image::DynamicImage::ImageRgba8(gradient(40, 30))
        .to_rgb8()
        .save(&bmp_src)
        .unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&bmp_src, 20, 85).unwrap();
    assert_eq!((mime, width, height), ("image/bmp", 20, 15));
    assert_eq!(image::guess_format(&data).unwrap(), ImageFormat::Bmp);
    let _ = fs::remove_file(&bmp_src);

    // 静态 GIF 源保持 GIF。
    let gif_src = temp_path("format-src.gif");
    {
        let file = File::create(&gif_src).unwrap();
        let mut encoder = GifEncoder::new_with_speed(file, 10);
        encoder
            .encode_frame(Frame::from_parts(
                gradient(40, 30),
                0,
                0,
                Delay::from_numer_denom_ms(100, 1),
            ))
            .unwrap();
    }
    let (data, mime, width, height) = thumbnail_with_dimensions(&gif_src, 20, 85).unwrap();
    assert_eq!((mime, width, height), ("image/gif", 20, 15));
    assert_eq!(image::guess_format(&data).unwrap(), ImageFormat::Gif);
    let _ = fs::remove_file(&gif_src);

    // WebP 源保持 WebP（单帧有损）。
    let webp_src = temp_path("format-src.webp");
    gradient(40, 30).save(&webp_src).unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&webp_src, 20, 85).unwrap();
    assert_eq!((mime, width, height), ("image/webp", 20, 15));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.dimensions(), (20, 15));
    let _ = fs::remove_file(&webp_src);
}

#[test]
fn jpeg_thumbnail_uses_scaled_decode_and_handles_grayscale() {
    let color_src = temp_path("scaled-color.jpg");
    rgb_gradient(400, 300).save(&color_src).unwrap();
    // 400x300 → 目标 120x90：100x75（1/4）高度不足，选 1/2 档（200x150）再缩小。
    let (data, mime, width, height) = thumbnail_with_dimensions(&color_src, 120, 85).unwrap();
    assert_eq!((mime, width, height), ("image/jpeg", 120, 90));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.dimensions(), (120, 90));
    let pixels: Vec<_> = decoded.to_rgb8().pixels().map(|pixel| pixel.0).collect();
    assert!(
        pixels.iter().any(|pixel| *pixel != pixels[0]),
        "scaled JPEG thumbnail should not be a flat color"
    );

    // 不放大：目标大于源尺寸时保持原尺寸。
    let (_, mime, width, height) = thumbnail_with_dimensions(&color_src, 500, 85).unwrap();
    assert_eq!((mime, width, height), ("image/jpeg", 400, 300));
    let _ = fs::remove_file(&color_src);

    let gray_src = temp_path("scaled-gray.jpg");
    let gray = GrayImage::from_fn(200, 150, |x, y| {
        image::Luma([((x * 3 + y * 5) % 256) as u8])
    });
    gray.save(&gray_src).unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&gray_src, 40, 85).unwrap();
    assert_eq!((mime, width, height), ("image/jpeg", 40, 30));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.dimensions(), (40, 30));
    let _ = fs::remove_file(&gray_src);
}

#[test]
fn opaque_png_thumbnail_is_encoded_without_alpha() {
    let source = temp_path("opaque.png");
    gradient(120, 90).save(&source).unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&source, 60, 85).unwrap();
    assert_eq!((mime, width, height), ("image/png", 60, 45));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.dimensions(), (60, 45));
    assert!(!decoded.color().has_alpha());
    let _ = fs::remove_file(&source);
}

#[test]
fn thumbnail_honors_cancel_callback_at_stage_boundaries() {
    let source = temp_path("cancel.png");
    gradient(400, 300).save(&source).unwrap();
    let always_cancel: CancelCallback = Arc::new(|| true);
    let result =
        thumbnail_with_dimensions_in_box_cancellable(&source, 100, 100, 85, Some(always_cancel));
    assert!(matches!(result, Err(ImageError::Cancelled)));

    let checks = Arc::new(AtomicUsize::new(0));
    let counter = Arc::clone(&checks);
    let cancel: CancelCallback = Arc::new(move || counter.fetch_add(1, Ordering::SeqCst) >= 4);
    let result = thumbnail_with_dimensions_in_box_cancellable(&source, 100, 100, 85, Some(cancel));
    assert!(matches!(result, Err(ImageError::Cancelled)));
    assert!(checks.load(Ordering::SeqCst) >= 5);

    let ok = thumbnail_with_dimensions_in_box_cancellable(&source, 100, 100, 85, None).unwrap();
    assert_eq!((ok.1, ok.2, ok.3), ("image/png", 100, 75));
    let _ = fs::remove_file(&source);

    let jpeg = temp_path("cancel.jpg");
    rgb_gradient(400, 300).save(&jpeg).unwrap();
    let always_cancel: CancelCallback = Arc::new(|| true);
    let result =
        thumbnail_with_dimensions_in_box_cancellable(&jpeg, 100, 100, 85, Some(always_cancel));
    assert!(matches!(result, Err(ImageError::Cancelled)));
    let _ = fs::remove_file(&jpeg);
}

fn decode_hex(text: &str) -> Vec<u8> {
    let bytes = text.as_bytes();
    assert_eq!(bytes.len() % 2, 0);
    bytes
        .chunks_exact(2)
        .map(|pair| {
            let digit = |byte: u8| match byte {
                b'0'..=b'9' => byte - b'0',
                b'a'..=b'f' => byte - b'a' + 10,
                _ => panic!("invalid hex digit"),
            };
            (digit(pair[0]) << 4) | digit(pair[1])
        })
        .collect()
}

// 用 Pillow 生成的 32×24 合成样本：渐进式 JPEG 与 Adobe CMYK JPEG，各约 680 字节。
const PROGRESSIVE_JPEG_HEX: &str = concat!(
    "ffd8ffe000104a46494600010100000100010000ffdb00430006040506050406060506070706080a100a0a09090a140e0f0c1017141818171416161a1d251f1a1b231c1616202c20232627292a29191f2d302d283025282928ffdb0043010707070a080a",
    "130a0a13281a161a2828282828282828282828282828282828282828282828282828282828282828282828282828282828282828282828282828ffc20011080018002003012200021101031101ffc4001800010101010100000000000000000000000500",
    "040106ffc4001801000301010000000000000000000000000304060507ffda000c03010002100310000001f0082681446a09ed76832214873bdddac0a7ffc400191000030101010000000000000000000000000203011211ffda00080101000105024889",
    "11222444889112264f9c48891327ce64fddfffc400191100020301000000000000000000000000000401021103ffda0008010301013f0159c156c5bad84af39a7fffc4001d110002020105000000000000000000000000020103130405122142ffda0008",
    "010201013f01ae4c8b5af379e8acddf50ed761f307ffc400161000030000000000000000000000000000002130ffda0008010100063f029b3fffc4001810000301010000000000000000000000000001611181ffda0008010100013f2191224489122423",
    "46b848908d1ae0fd87ffda000c0301000200030000001059179fffc4001811010101010100000000000000000000000100211131ffda0008010301013f10f0d95406c1b1c75b7fffc400191101000301010000000000000000000000010011315161ffda",
    "0008010201013f1090d501ac72d8706baa5dbdf27fffc4001910000301010100000000000000000000000001311151a1ffda0008010100013f108080808080808044d0dce8808044d0dce8ce5adf87ffd9"
);
const CMYK_JPEG_HEX: &str = concat!(
    "ffd8ffee000e41646f626500640000000000ffdb00430006040506050406060506070706080a100a0a09090a140e0f0c1017141818171416161a1d251f1a1b231c1616202c20232627292a29191f2d302d283025282928ffc00014080018002004431100",
    "4d11005911004b1100ffc4001f0000010501010101010100000000000000000102030405060708090a0bffc400b5100002010303020403050504040000017d01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282",
    "090a161718191a25262728292a3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5",
    "d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffda000e0443004d0059004b00003f00fa13c49fc75ef7ff000927fb7fad7b8eb7ab7def9abdfebcabc49fc747fc249fedfeb5e7fadeadf7be6a2bca7c49fc747fc249fedfeb5e7fadeadf",
    "7be6a2bcabc49fc747fc249fedfeb5e7fadeadf7be6a2bf403c49fc75e29ff000927fb7fad7d01adeadf7be6a2bcabc49fc747fc249fedfeb5e7fadeadf7be6a2bca7c49fc747fc249fedfeb5e7fadeadf7be6a2bcabc49fc747fc249fedfeb557c07e0f",
    "d63e24f893fb374afdcda4587bdbe75263b68c9ea7fbcc7076a672483d0066057e807893f8ebc53fe124ff006ff5af4ad6f56fbdf3515e55e24fe3a3fe124ff6ff005af3fd6f56fbdf3515e53e24fe3a3fe124ff6ff5aabe03f07eb1f127c49fd9ba57",
    "ee6d22c3dedf3a931db464f53fde6383b5339241e803302bcabc49fc747fc249fedfeb5f60681a368fe07f0dc1a2787e0f26d22cb3bb10649e4206e9246fe26381cf4000000000057fffd9"
);

#[test]
fn jpeg_thumbnail_handles_progressive_and_cmyk_synthetics() {
    for (name, hex) in [
        ("synthetic-progressive.jpg", PROGRESSIVE_JPEG_HEX),
        ("synthetic-cmyk.jpg", CMYK_JPEG_HEX),
    ] {
        let source = temp_path(name);
        fs::write(&source, decode_hex(hex)).unwrap();
        let (data, mime, width, height) = thumbnail_with_dimensions(&source, 8, 85).unwrap();
        assert_eq!((mime, width, height), ("image/jpeg", 8, 6));
        let decoded = image::load_from_memory(&data).unwrap();
        assert_eq!(decoded.dimensions(), (8, 6));
        let _ = fs::remove_file(&source);
    }
}

fn png_ihdr(data: &[u8]) -> (u32, u32, u8, u8) {
    assert_eq!(&data[..8], b"\x89PNG\r\n\x1a\n");
    assert_eq!(&data[12..16], b"IHDR");
    let width = u32::from_be_bytes(data[16..20].try_into().unwrap());
    let height = u32::from_be_bytes(data[20..24].try_into().unwrap());
    (width, height, data[24], data[25])
}

fn png_indexed_info(data: &[u8]) -> (usize, Option<Vec<u8>>) {
    let decoder = png::Decoder::new(std::io::Cursor::new(data));
    let reader = decoder.read_info().unwrap();
    let info = reader.info();
    assert_eq!(info.color_type, png::ColorType::Indexed);
    let entries = info.palette.as_ref().unwrap().len() / 3;
    (entries, info.trns.as_ref().map(|bytes| bytes.to_vec()))
}

fn write_indexed_png(
    path: &PathBuf,
    width: u32,
    height: u32,
    palette: &[u8],
    trns: Option<&[u8]>,
    indices: &[u8],
) {
    let file = File::create(path).unwrap();
    let mut encoder = png::Encoder::new(file, width, height);
    encoder.set_color(png::ColorType::Indexed);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.set_palette(palette.to_vec());
    if let Some(trns) = trns {
        encoder.set_trns(trns.to_vec());
    }
    let mut writer = encoder.write_header().unwrap();
    writer.write_image_data(indices).unwrap();
    writer.finish().unwrap();
}

fn write_packed_indexed_png(
    path: &PathBuf,
    width: u32,
    height: u32,
    depth: u8,
    palette: &[u8],
    trns: Option<&[u8]>,
    indices: &[u8],
) {
    let bit_depth = match depth {
        1 => png::BitDepth::One,
        2 => png::BitDepth::Two,
        4 => png::BitDepth::Four,
        _ => panic!("packed fixture only supports 1/2/4-bit"),
    };
    let bits = usize::from(depth);
    let per_byte = 8 / bits;
    let row_bytes = (width as usize * bits).div_ceil(8);
    let mut packed = vec![0u8; row_bytes * height as usize];
    for y in 0..height as usize {
        for x in 0..width as usize {
            let index = indices[y * width as usize + x];
            assert!(u16::from(index) < (1u16 << bits));
            let shift = 8 - bits * (x % per_byte + 1);
            packed[y * row_bytes + x / per_byte] |= index << shift;
        }
    }
    let file = File::create(path).unwrap();
    let mut encoder = png::Encoder::new(file, width, height);
    encoder.set_color(png::ColorType::Indexed);
    encoder.set_depth(bit_depth);
    encoder.set_palette(palette.to_vec());
    if let Some(trns) = trns {
        encoder.set_trns(trns.to_vec());
    }
    let mut writer = encoder.write_header().unwrap();
    writer.write_image_data(&packed).unwrap();
    writer.finish().unwrap();
}

fn expected_indexed_depth(entries: usize) -> u8 {
    match entries {
        1..=2 => 1,
        3..=4 => 2,
        5..=16 => 4,
        _ => 8,
    }
}

fn jpeg_sampling(data: &[u8]) -> (u8, Vec<(u8, u8)>) {
    assert_eq!(&data[..2], &[0xFF, 0xD8]);
    let mut i = 2usize;
    while i + 4 <= data.len() {
        assert_eq!(data[i], 0xFF);
        while i < data.len() && data[i] == 0xFF {
            i += 1;
        }
        if i >= data.len() {
            break;
        }
        let marker = data[i];
        i += 1;
        if marker == 0xD8 || marker == 0xD9 || (0xD0..=0xD7).contains(&marker) {
            continue;
        }
        if marker == 0xDA {
            break;
        }
        assert!(i + 2 <= data.len());
        let length = usize::from(u16::from_be_bytes([data[i], data[i + 1]]));
        assert!(length >= 2 && i + length <= data.len());
        if marker == 0xC0 || marker == 0xC2 {
            let payload = &data[i + 2..i + length];
            let components = usize::from(payload[5]);
            assert!(payload.len() >= 6 + components * 3);
            let sampling: Vec<(u8, u8)> = (0..components)
                .map(|component| {
                    let factor = payload[6 + component * 3 + 1];
                    (factor >> 4, factor & 0x0F)
                })
                .collect();
            return (marker, sampling);
        }
        i += length;
    }
    panic!("JPEG has no SOF marker");
}

fn webp_chunks(data: &[u8]) -> Vec<String> {
    assert_eq!(&data[..4], b"RIFF");
    assert_eq!(&data[8..12], b"WEBP");
    let mut chunks = Vec::new();
    let mut offset = 12usize;
    while offset + 8 <= data.len() {
        let name = String::from_utf8_lossy(&data[offset..offset + 4]).into_owned();
        let length = u32::from_le_bytes(data[offset + 4..offset + 8].try_into().unwrap()) as usize;
        assert!(offset + 8 + length <= data.len());
        chunks.push(name);
        offset += 8 + length + (length & 1);
    }
    chunks
}

#[test]
fn jpeg_thumbnail_is_baseline_420_and_quality_sensitive() {
    let source = temp_path("encoding-420.jpg");
    rgb_gradient(160, 120).save(&source).unwrap();
    let (low, mime, width, height) = thumbnail_with_dimensions(&source, 160, 40).unwrap();
    assert_eq!((mime, width, height), ("image/jpeg", 160, 120));
    let (marker, sampling) = jpeg_sampling(&low);
    assert_eq!(marker, 0xC0, "thumbnail JPEG should be baseline");
    assert_eq!(sampling, vec![(2, 2), (1, 1), (1, 1)], "4:2:0 sampling");
    let decoded = image::load_from_memory(&low).unwrap();
    assert_eq!(decoded.dimensions(), (160, 120));
    let (high, _, _, _) = thumbnail_with_dimensions(&source, 160, 95).unwrap();
    assert!(
        high.len() > low.len(),
        "higher quality should keep more bytes: low={} high={}",
        low.len(),
        high.len()
    );
    let _ = fs::remove_file(&source);
}

#[test]
fn png_thumbnail_preserves_grayscale_and_low_bit_depth() {
    let gray = temp_path("encoding-gray.png");
    GrayImage::from_fn(80, 60, |x, y| Luma([(x * 3 + y * 2) as u8]))
        .save(&gray)
        .unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&gray, 40, 85).unwrap();
    assert_eq!((mime, width, height), ("image/png", 40, 30));
    assert_eq!(png_ihdr(&data), (40, 30, 8, 0));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.color(), image::ColorType::L8);
    let _ = fs::remove_file(&gray);

    let gray_alpha = temp_path("encoding-gray-alpha.png");
    ImageBuffer::<LumaA<u8>, Vec<u8>>::from_fn(80, 60, |x, _| {
        LumaA([(x * 3) as u8, if x < 20 { 0 } else { 180 }])
    })
    .save(&gray_alpha)
    .unwrap();
    let (data, _, _, _) = thumbnail_with_dimensions(&gray_alpha, 40, 85).unwrap();
    assert_eq!(png_ihdr(&data), (40, 30, 8, 4));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.color(), image::ColorType::La8);
    assert!(
        decoded
            .to_luma_alpha8()
            .pixels()
            .any(|pixel| pixel.0[1] < 250)
    );
    let _ = fs::remove_file(&gray_alpha);

    let opaque_gray_alpha = temp_path("encoding-gray-alpha-opaque.png");
    ImageBuffer::<LumaA<u8>, Vec<u8>>::from_fn(80, 60, |x, y| LumaA([(x + y) as u8, 255]))
        .save(&opaque_gray_alpha)
        .unwrap();
    let (data, _, _, _) = thumbnail_with_dimensions(&opaque_gray_alpha, 40, 85).unwrap();
    assert_eq!(png_ihdr(&data), (40, 30, 8, 0));
    let _ = fs::remove_file(&opaque_gray_alpha);

    // 1-bit 灰度：解码 EXPAND 到 8-bit 后仍保持灰度（而不是 RGB）。
    let one_bit = temp_path("encoding-gray-1bit.png");
    {
        let file = File::create(&one_bit).unwrap();
        let mut encoder = png::Encoder::new(file, 64, 32);
        encoder.set_color(png::ColorType::Grayscale);
        encoder.set_depth(png::BitDepth::One);
        let mut writer = encoder.write_header().unwrap();
        let mut rows = Vec::new();
        for y in 0..32usize {
            for byte in 0..8usize {
                // 16 像素宽的棋盘块：缩到 32×16 后仍应保留明显的明暗区间。
                rows.push(if (y / 4 + byte / 2) % 2 == 0 {
                    0x00
                } else {
                    0xFF
                });
            }
        }
        writer.write_image_data(&rows).unwrap();
        writer.finish().unwrap();
    }
    let (data, _, width, height) = thumbnail_with_dimensions(&one_bit, 32, 85).unwrap();
    assert_eq!((width, height), (32, 16));
    assert_eq!(png_ihdr(&data), (32, 16, 8, 0));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.color(), image::ColorType::L8);
    let luma: Vec<u8> = decoded
        .to_luma8()
        .pixels()
        .map(|pixel| pixel.0[0])
        .collect();
    assert!(luma.iter().any(|value| *value < 64));
    assert!(luma.iter().any(|value| *value > 191));
    let _ = fs::remove_file(&one_bit);
}

#[test]
fn png_thumbnail_preserves_palette_with_alpha_and_trims_unused_entries() {
    let source = temp_path("encoding-palette.png");
    let palette = vec![
        255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255, // 前四项：红、绿、蓝、白
        255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255, // 后四项重复，不应被选中
    ];
    let trns = [0u8, 128, 255, 255];
    let indices: Vec<u8> = (0..80 * 60)
        .map(|index| {
            let x = index % 80;
            let y = index / 80;
            ((x / 20 + y / 20) % 4) as u8
        })
        .collect();
    write_indexed_png(&source, 80, 60, &palette, Some(&trns), &indices);
    let (data, mime, width, height) = thumbnail_with_dimensions(&source, 40, 85).unwrap();
    assert_eq!((mime, width, height), ("image/png", 40, 30));
    let (header_w, header_h, output_depth, output_type) = png_ihdr(&data);
    assert_eq!((header_w, header_h, output_type), (40, 30, 3));
    let (entries, output_trns) = png_indexed_info(&data);
    assert!(
        entries > 0 && entries <= 4,
        "unused palette entries should be trimmed, got {entries}"
    );
    assert_eq!(output_depth, expected_indexed_depth(entries));
    let output_trns = output_trns.expect("transparent palette source should keep tRNS");
    assert!(!output_trns.is_empty() && output_trns.len() <= entries);
    assert!(output_trns.iter().any(|alpha| *alpha < 255));
    let decoded = image::load_from_memory(&data).unwrap().to_rgba8();
    let source_colors = [[255u8, 0, 0], [0, 255, 0], [0, 0, 255], [255, 255, 255]];
    let mut saw_transparent = false;
    let mut saw_opaque = false;
    for pixel in decoded.pixels() {
        assert!(source_colors.contains(&[pixel.0[0], pixel.0[1], pixel.0[2]]));
        assert!(matches!(pixel.0[3], 0 | 128 | 255));
        saw_transparent |= pixel.0[3] == 0;
        saw_opaque |= pixel.0[3] == 255;
    }
    assert!(saw_transparent && saw_opaque);
    let _ = fs::remove_file(&source);

    let opaque = temp_path("encoding-palette-opaque.png");
    let palette = vec![255, 0, 0, 0, 255, 0, 0, 0, 255];
    let indices: Vec<u8> = (0..80 * 60)
        .map(|index| {
            let x = index % 80;
            let y = index / 80;
            ((x / 20 + y / 20) % 3) as u8
        })
        .collect();
    write_indexed_png(&opaque, 80, 60, &palette, None, &indices);
    let (data, _, _, _) = thumbnail_with_dimensions(&opaque, 40, 85).unwrap();
    let (header_w, header_h, output_depth, output_type) = png_ihdr(&data);
    assert_eq!((header_w, header_h, output_type), (40, 30, 3));
    let (entries, output_trns) = png_indexed_info(&data);
    assert!(entries > 0 && entries <= 3);
    assert_eq!(output_depth, expected_indexed_depth(entries));
    assert!(output_trns.is_none(), "opaque palette must not gain tRNS");
    let decoded = image::load_from_memory(&data).unwrap();
    assert!(!decoded.color().has_alpha());
    let always_cancel: CancelCallback = Arc::new(|| true);
    let cancelled =
        thumbnail_with_dimensions_in_box_cancellable(&opaque, 40, 40, 85, Some(always_cancel));
    assert!(matches!(cancelled, Err(ImageError::Cancelled)));
    let _ = fs::remove_file(&opaque);
}

#[test]
fn png_thumbnail_packs_low_bit_palette_inputs_with_odd_dimensions() {
    for depth in [1u8, 2, 4] {
        let colors = 1usize << depth;
        let palette: Vec<u8> = (0..colors)
            .flat_map(|index| {
                [
                    (index * 43 + 7) as u8,
                    (index * 71 + 31) as u8,
                    (index * 97 + 53) as u8,
                ]
            })
            .collect();
        let width = 37u32;
        let height = 23u32;
        let indices: Vec<u8> = (0..height)
            .flat_map(|_| (0..width).map(move |x| ((x as usize / 3) % colors) as u8))
            .collect();
        let source = temp_path(&format!("encoding-palette-depth-{depth}.png"));
        write_packed_indexed_png(&source, width, height, depth, &palette, None, &indices);
        let (data, mime, output_w, output_h) = thumbnail_with_dimensions(&source, 19, 85).unwrap();
        assert_eq!((mime, output_w, output_h), ("image/png", 19, 12));
        let (header_w, header_h, output_depth, output_type) = png_ihdr(&data);
        assert_eq!((header_w, header_h, output_type), (19, 12, 3));
        let (entries, output_trns) = png_indexed_info(&data);
        assert!(entries > 0 && entries <= colors);
        assert_eq!(output_depth, expected_indexed_depth(entries));
        assert!(
            output_trns.is_none(),
            "opaque palette source without tRNS should not gain transparency"
        );
        let decoded = image::load_from_memory(&data).unwrap();
        assert!(!decoded.color().has_alpha());
        assert_eq!(decoded.dimensions(), (19, 12));
        let decoded_colors = decoded.into_rgb8();
        let palette_colors: Vec<[u8; 3]> = palette
            .chunks_exact(3)
            .map(|color| [color[0], color[1], color[2]])
            .collect();
        for pixel in decoded_colors.pixels() {
            assert!(palette_colors.contains(&pixel.0));
        }
        let _ = fs::remove_file(&source);
    }
}

#[test]
fn png_thumbnail_downconverts_16bit_color_and_keeps_16bit_grayscale() {
    let rgb16 = temp_path("encoding-rgb16.png");
    ImageBuffer::<Rgb<u16>, Vec<u16>>::from_fn(64, 48, |x, y| {
        Rgb([(x * 1000) as u16, (y * 1300) as u16, ((x + y) * 500) as u16])
    })
    .save(&rgb16)
    .unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&rgb16, 32, 85).unwrap();
    assert_eq!((mime, width, height), ("image/png", 32, 24));
    assert_eq!(png_ihdr(&data), (32, 24, 8, 2), "RGB16 thumbnail -> RGB8");
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.color(), image::ColorType::Rgb8);
    let pixels = decoded.to_rgb8();
    assert!(pixels.pixels().any(|pixel| pixel.0 != [0, 0, 0]));
    let _ = fs::remove_file(&rgb16);

    let rgba16_opaque = temp_path("encoding-rgba16-opaque.png");
    ImageBuffer::<Rgba<u16>, Vec<u16>>::from_fn(64, 48, |x, y| {
        Rgba([
            (x * 1000) as u16,
            (y * 1300) as u16,
            ((x + y) * 500) as u16,
            65535,
        ])
    })
    .save(&rgba16_opaque)
    .unwrap();
    let (data, _, _, _) = thumbnail_with_dimensions(&rgba16_opaque, 32, 85).unwrap();
    assert_eq!(png_ihdr(&data), (32, 24, 8, 2), "opaque RGBA16 -> RGB8");
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.color(), image::ColorType::Rgb8);
    let _ = fs::remove_file(&rgba16_opaque);

    let rgba16_alpha = temp_path("encoding-rgba16-alpha.png");
    ImageBuffer::<Rgba<u16>, Vec<u16>>::from_fn(64, 48, |x, y| {
        Rgba([
            (x * 1000) as u16,
            (y * 1300) as u16,
            ((x + y) * 500) as u16,
            if x < 16 { 0 } else { 40000 },
        ])
    })
    .save(&rgba16_alpha)
    .unwrap();
    let (data, _, _, _) = thumbnail_with_dimensions(&rgba16_alpha, 32, 85).unwrap();
    assert_eq!(
        png_ihdr(&data),
        (32, 24, 8, 6),
        "transparent RGBA16 -> RGBA8"
    );
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.color(), image::ColorType::Rgba8);
    let pixels = decoded.to_rgba8();
    assert!(pixels.pixels().any(|pixel| pixel.0[3] == 0));
    assert!(
        pixels
            .pixels()
            .any(|pixel| pixel.0[3] > 0 && pixel.0[3] < 255)
    );
    let _ = fs::remove_file(&rgba16_alpha);

    let l16 = temp_path("encoding-l16.png");
    ImageBuffer::<Luma<u16>, Vec<u16>>::from_fn(64, 48, |x, y| {
        Luma([((x * 1000 + y * 37) % 65536) as u16])
    })
    .save(&l16)
    .unwrap();
    let (data, _, _, _) = thumbnail_with_dimensions(&l16, 32, 85).unwrap();
    assert_eq!(png_ihdr(&data), (32, 24, 16, 0));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.color(), image::ColorType::L16);
    let pixels = decoded.as_luma16().unwrap();
    assert!(pixels.pixels().any(|pixel| pixel.0[0] > 255));
    let _ = fs::remove_file(&l16);

    let la16 = temp_path("encoding-la16.png");
    ImageBuffer::<LumaA<u16>, Vec<u16>>::from_fn(64, 48, |x, y| {
        LumaA([
            ((x * 1000 + y * 37) % 65536) as u16,
            if x < 16 { 0 } else { 50000 },
        ])
    })
    .save(&la16)
    .unwrap();
    let (data, _, _, _) = thumbnail_with_dimensions(&la16, 32, 85).unwrap();
    assert_eq!(png_ihdr(&data), (32, 24, 16, 4));
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.color(), image::ColorType::La16);
    let pixels = decoded.as_luma_alpha16().unwrap();
    assert!(pixels.pixels().any(|pixel| pixel.0[1] == 0));
    assert!(
        pixels
            .pixels()
            .any(|pixel| pixel.0[1] == 50000 || pixel.0[1] > 49000)
    );
    let _ = fs::remove_file(&la16);

    let la16_opaque = temp_path("encoding-la16-opaque.png");
    ImageBuffer::<LumaA<u16>, Vec<u16>>::from_fn(64, 48, |x, y| {
        LumaA([((x * 1000 + y * 37) % 65536) as u16, 65535])
    })
    .save(&la16_opaque)
    .unwrap();
    let (data, _, _, _) = thumbnail_with_dimensions(&la16_opaque, 32, 85).unwrap();
    assert_eq!(png_ihdr(&data), (32, 24, 16, 0), "opaque LA16 -> Gray16");
    let _ = fs::remove_file(&la16_opaque);
}

#[test]
fn webp_thumbnail_is_a_single_lossy_frame_and_keeps_alpha() {
    let opaque = temp_path("encoding-opaque.webp");
    rgb_gradient(160, 120).save(&opaque).unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&opaque, 80, 85).unwrap();
    assert_eq!((mime, width, height), ("image/webp", 80, 60));
    let chunks = webp_chunks(&data);
    assert!(
        chunks.iter().any(|name| name == "VP8 "),
        "lossy VP8 frame missing: {chunks:?}"
    );
    assert!(
        !chunks.iter().any(|name| name == "VP8L"),
        "thumbnail must stay lossy: {chunks:?}"
    );
    assert!(
        !chunks
            .iter()
            .any(|name| matches!(name.as_str(), "VP8X" | "ALPH" | "ANIM" | "ANMF"))
    );
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.dimensions(), (80, 60));
    let _ = fs::remove_file(&opaque);

    let alpha_source = temp_path("encoding-alpha.webp");
    let alpha_image = RgbaImage::from_fn(160, 120, |x, _| {
        Rgba([(x * 2) as u8, 80, 200, if x < 40 { 0 } else { 180 }])
    });
    alpha_image.save(&alpha_source).unwrap();
    let (data, mime, width, height) = thumbnail_with_dimensions(&alpha_source, 80, 85).unwrap();
    assert_eq!((mime, width, height), ("image/webp", 80, 60));
    let chunks = webp_chunks(&data);
    assert!(
        chunks.iter().any(|name| name == "VP8 "),
        "lossy VP8 frame missing: {chunks:?}"
    );
    assert!(
        chunks.iter().any(|name| name == "VP8X"),
        "alpha WebP needs VP8X: {chunks:?}"
    );
    assert!(
        chunks.iter().any(|name| name == "ALPH"),
        "alpha chunk missing: {chunks:?}"
    );
    assert!(
        !chunks
            .iter()
            .any(|name| matches!(name.as_str(), "ANIM" | "ANMF"))
    );
    let decoded = image::load_from_memory(&data).unwrap();
    assert_eq!(decoded.dimensions(), (80, 60));
    assert!(decoded.color().has_alpha());
    let rgba = decoded.to_rgba8();
    assert!(rgba.pixels().any(|pixel| pixel.0[3] < 20));
    assert!(rgba.pixels().any(|pixel| pixel.0[3] > 150));
    let _ = fs::remove_file(&alpha_source);
}

fn webp_chunk_payload<'a>(data: &'a [u8], wanted: &str) -> Option<&'a [u8]> {
    assert_eq!(&data[..4], b"RIFF");
    assert_eq!(&data[8..12], b"WEBP");
    let mut offset = 12usize;
    while offset + 8 <= data.len() {
        let name = std::str::from_utf8(&data[offset..offset + 4]).ok()?;
        let length = u32::from_le_bytes(data[offset + 4..offset + 8].try_into().unwrap()) as usize;
        assert!(offset + 8 + length <= data.len());
        if name == wanted {
            return Some(&data[offset + 8..offset + 8 + length]);
        }
        offset += 8 + length + (length & 1);
    }
    None
}

fn webp_loop_count(data: &[u8]) -> u16 {
    let anim = webp_chunk_payload(data, "ANIM").expect("animated WebP has ANIM chunk");
    assert!(anim.len() >= 6);
    u16::from_le_bytes([anim[4], anim[5]])
}

fn write_gif(path: &PathBuf, repeat: Option<Repeat>, delays_ms: &[u32], colors: &[Rgba<u8>]) {
    let file = File::create(path).unwrap();
    let mut encoder = GifEncoder::new_with_speed(file, 10);
    match repeat {
        Some(repeat) => encoder.set_repeat(repeat).unwrap(),
        None => encoder.set_repeat(Repeat::Infinite).unwrap(),
    }
    for (color, delay) in colors.iter().zip(delays_ms.iter()) {
        let frame = RgbaImage::from_pixel(16, 12, *color);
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

#[test]
fn gif_conversion_preserves_loop_counts_and_frame_pixels() {
    let colors = [
        Rgba([240, 10, 10, 255]),
        Rgba([10, 240, 10, 255]),
        Rgba([10, 10, 240, 255]),
    ];
    for (name, repeat, expected_loop) in [
        ("loop-infinite.gif", Repeat::Infinite, 0u16),
        ("loop-three.gif", Repeat::Finite(3), 3u16),
        ("loop-one.gif", Repeat::Finite(1), 1u16),
    ] {
        let source = temp_path(name);
        write_gif(&source, Some(repeat), &[80, 120, 50], &colors);
        let info = gif_to_webp_lossless_with_info(&source, None, &ImageLimits::DESKTOP).unwrap();
        assert_eq!((info.width, info.height, info.frames), (16, 12, 3));
        let chunks = webp_chunks(&info.data);
        assert!(
            chunks.iter().any(|chunk| chunk == "ANIM"),
            "multi-frame GIF must produce an animated WebP container: {chunks:?}"
        );
        assert_eq!(
            webp_loop_count(&info.data),
            expected_loop,
            "loop for {name}"
        );
        let decoder = Decoder::new(&info.data).unwrap();
        let frames: Vec<_> = decoder.into_iter().collect();
        assert_eq!(frames.len(), 3);
        let timestamps: Vec<i32> = frames.iter().map(|frame| frame.timestamp()).collect();
        assert_eq!(timestamps, vec![80, 200, 250], "durations for {name}");
        let pixels: Vec<Rgba<u8>> = frames
            .iter()
            .map(|frame| {
                let data = frame.data();
                Rgba([data[0], data[1], data[2], data[3]])
            })
            .collect();
        assert_eq!(pixels, colors, "lossless pixels for {name}");
        let _ = fs::remove_file(&source);
    }
}

#[test]
fn gif_conversion_single_frame_is_decodable_webp() {
    let source = temp_path("single-frame.gif");
    write_gif(&source, None, &[100], &[Rgba([20, 130, 220, 255])]);
    let info = gif_to_webp_lossless_with_info(&source, None, &ImageLimits::DESKTOP).unwrap();
    assert_eq!((info.width, info.height, info.frames), (16, 12, 1));
    assert_eq!(&info.data[..4], b"RIFF");
    assert_eq!(&info.data[8..12], b"WEBP");
    let chunks = webp_chunks(&info.data);
    assert!(
        chunks.iter().any(|chunk| chunk == "VP8L"),
        "single-frame GIF must be a static lossless WebP (VP8L): {chunks:?}"
    );
    assert!(
        !chunks
            .iter()
            .any(|chunk| matches!(chunk.as_str(), "VP8X" | "ANIM" | "ANMF")),
        "single-frame GIF output must not be an animated container: {chunks:?}"
    );
    let decoder = Decoder::new(&info.data).unwrap();
    assert_eq!(decoder.dimensions(), (16, 12));
    let frames: Vec<_> = decoder.into_iter().collect();
    assert_eq!(frames.len(), 1);
    assert_eq!(&frames[0].data()[..4], &[20, 130, 220, 255]);
    let _ = fs::remove_file(&source);
}

#[test]
fn gif_conversion_honors_frames_pixels_output_and_cancel_limits() {
    let source = temp_path("limited.gif");
    write_gif(
        &source,
        None,
        &[80, 80, 80],
        &[
            Rgba([200, 0, 0, 255]),
            Rgba([0, 200, 0, 255]),
            Rgba([0, 0, 200, 255]),
        ],
    );
    let tight_frames = ImageLimits {
        max_animation_frames: 2,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        gif_to_webp_lossless_with_limits(&source, None, &tight_frames),
        Err(ImageError::TooLarge(_))
    ));
    let tight_pixels = ImageLimits {
        max_animation_total_pixels: 16 * 12 * 3 - 1,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        gif_to_webp_lossless_with_limits(&source, None, &tight_pixels),
        Err(ImageError::TooLarge(_))
    ));
    let tight_output = ImageLimits {
        max_animation_output_bytes: 32,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        gif_to_webp_lossless_with_limits(&source, None, &tight_output),
        Err(ImageError::TooLarge(_))
    ));
    // 独立的动画输出上限不继承缩略图上限：缩小缩略图预算不应影响动画。
    let tight_thumbnail = ImageLimits {
        max_thumbnail_output_bytes: 8,
        ..ImageLimits::DESKTOP
    };
    assert!(gif_to_webp_lossless_with_limits(&source, None, &tight_thumbnail).is_ok());
    let gif_size = fs::metadata(&source).unwrap().len();
    let tight_gif_file = ImageLimits {
        max_file_bytes: gif_size - 1,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        gif_to_webp_lossless_with_limits(&source, None, &tight_gif_file),
        Err(ImageError::TooLarge(_))
    ));

    let always_cancel: CancelCallback = Arc::new(|| true);
    assert!(matches!(
        gif_to_webp_lossless_with_limits(&source, Some(&always_cancel), &ImageLimits::DESKTOP),
        Err(ImageError::Cancelled)
    ));
    let checks = Arc::new(AtomicUsize::new(0));
    let counter = Arc::clone(&checks);
    let cancel_after_two: CancelCallback =
        Arc::new(move || counter.fetch_add(1, Ordering::SeqCst) >= 2);
    assert!(matches!(
        gif_to_webp_lossless_with_limits(&source, Some(&cancel_after_two), &ImageLimits::DESKTOP),
        Err(ImageError::Cancelled)
    ));
    let _ = fs::remove_file(&source);
}

fn rgba_frame_png(width: u32, height: u32, color: [u8; 4]) -> Vec<u8> {
    png_bytes(&RgbaImage::from_pixel(width, height, Rgba(color)))
}

#[test]
fn ugoira_paths_drop_alpha_preserve_loop_and_durations_and_are_streaming() {
    let dir = std::env::temp_dir().join(format!("cubby-image-ugoira-{}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    let frames = [
        // RGB 值保留、alpha=0/64 被丢弃并写为不透明 255（与旧 Pillow convert("RGB") 一致）。
        rgba_frame_png(24, 18, [250, 20, 20, 0]),
        rgba_frame_png(24, 18, [20, 250, 20, 64]),
        rgba_frame_png(24, 18, [20, 20, 250, 128]),
    ];
    let mut paths = Vec::new();
    for (index, bytes) in frames.iter().enumerate() {
        let path = dir.join(format!("frame-{index}.png"));
        fs::write(&path, bytes).unwrap();
        paths.push(path);
    }
    let output = frames_to_webp_lossy_paths_with_info(
        &paths,
        &[80, 120, 50],
        100.0,
        3,
        None,
        &ImageLimits::DESKTOP,
    )
    .unwrap();
    assert_eq!((output.width, output.height, output.frames), (24, 18, 3));
    assert_eq!(webp_loop_count(&output.data), 3);
    let decoder = Decoder::new(&output.data).unwrap();
    let decoded: Vec<_> = decoder.into_iter().collect();
    assert_eq!(decoded.len(), 3);
    let timestamps: Vec<i32> = decoded.iter().map(|frame| frame.timestamp()).collect();
    assert_eq!(timestamps, vec![80, 200, 250]);
    let expected = [[250u8, 20, 20], [20, 250, 20], [20, 20, 250]];
    for (frame, rgb) in decoded.iter().zip(expected) {
        for pixel in frame.data().chunks_exact(4) {
            assert_eq!(
                pixel[3], 255,
                "ugoira output must be opaque (alpha dropped)"
            );
            for channel in 0..3 {
                assert!(
                    (i16::from(pixel[channel]) - i16::from(rgb[channel])).abs() <= 24,
                    "lossy RGB should stay near source: got {:?}, want {rgb:?}",
                    pixel
                );
            }
        }
    }
    // 旧字节数组兼容包装仍可用，且使用同一流式路径。
    let legacy = frames_to_webp_lossy(
        &frames.map(|bytes| bytes.to_vec()),
        &[80, 120, 50],
        100.0,
        3,
    )
    .unwrap();
    assert_eq!(webp_loop_count(&legacy), 3);
    let info = frames_to_webp_lossy_paths_with_info(
        &paths,
        &[80, 120, 50],
        90.0,
        0,
        None,
        &ImageLimits::MOBILE,
    )
    .unwrap();
    assert_eq!(webp_loop_count(&info.data), 0);

    let tight_output = ImageLimits {
        max_animation_output_bytes: 16,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        frames_to_webp_lossy_paths(&paths, &[80, 120, 50], 90.0, 0, None, &tight_output),
        Err(ImageError::TooLarge(_))
    ));
    let tight_frames = ImageLimits {
        max_animation_frames: 2,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        frames_to_webp_lossy_paths(&paths, &[80, 120, 50], 90.0, 0, None, &tight_frames),
        Err(ImageError::TooLarge(_))
    ));
    let tight_pixels = ImageLimits {
        max_animation_total_pixels: 24 * 18 * 3 - 1,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        frames_to_webp_lossy_paths(&paths, &[80, 120, 50], 90.0, 0, None, &tight_pixels),
        Err(ImageError::TooLarge(_))
    ));
    // ugoira 帧路径只看 max_animation_frame_bytes，不看 max_file_bytes。
    let tiny_file_limit = ImageLimits {
        max_file_bytes: 1,
        ..ImageLimits::DESKTOP
    };
    assert!(
        frames_to_webp_lossy_paths(&paths, &[80, 120, 50], 90.0, 0, None, &tiny_file_limit).is_ok()
    );
    let frame_size = fs::metadata(&paths[0]).unwrap().len();
    let tight_frame_bytes = ImageLimits {
        max_animation_frame_bytes: frame_size - 1,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        frames_to_webp_lossy_paths(&paths, &[80, 120, 50], 90.0, 0, None, &tight_frame_bytes),
        Err(ImageError::TooLarge(_))
    ));
    assert!(matches!(
        frames_to_webp_lossy_paths(&paths[..2], &[80], 90.0, 0, None, &ImageLimits::DESKTOP),
        Err(ImageError::InvalidArgument(_))
    ));
    assert!(matches!(
        frames_to_webp_lossy_paths(
            &paths,
            &[80, 120, 50],
            f32::NAN,
            0,
            None,
            &ImageLimits::DESKTOP
        ),
        Err(ImageError::InvalidArgument(_))
    ));
    let always_cancel: CancelCallback = Arc::new(|| true);
    assert!(matches!(
        frames_to_webp_lossy_paths(
            &paths,
            &[80, 120, 50],
            90.0,
            0,
            Some(&always_cancel),
            &ImageLimits::DESKTOP
        ),
        Err(ImageError::Cancelled)
    ));
    let missing = dir.join("missing.png");
    assert!(matches!(
        frames_to_webp_lossy_paths(&[missing], &[80], 90.0, 0, None, &ImageLimits::DESKTOP),
        Err(ImageError::Io(_))
    ));
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn strip_reordering_accepts_all_supported_formats_prechecks_headers_and_validates() {
    let source_image = RgbImage::from_fn(30, 48, |x, y| {
        Rgb([(x * 8) as u8, (y * 5) as u8, ((x + y) * 3) as u8])
    });
    let mut png = Vec::new();
    source_image
        .write_to(&mut std::io::Cursor::new(&mut png), ImageFormat::Png)
        .unwrap();
    let mut jpeg = Vec::new();
    source_image
        .write_to(&mut std::io::Cursor::new(&mut jpeg), ImageFormat::Jpeg)
        .unwrap();
    let mut webp = Vec::new();
    source_image
        .write_to(&mut std::io::Cursor::new(&mut webp), ImageFormat::WebP)
        .unwrap();
    let mut bmp = Vec::new();
    source_image
        .write_to(&mut std::io::Cursor::new(&mut bmp), ImageFormat::Bmp)
        .unwrap();
    let mut gif = Vec::new();
    {
        let mut encoder = image::codecs::gif::GifEncoder::new(&mut gif);
        encoder
            .encode_frame(Frame::from_parts(
                image::DynamicImage::ImageRgb8(source_image.clone()).to_rgba8(),
                0,
                0,
                Delay::from_numer_denom_ms(100, 1),
            ))
            .unwrap();
    }
    for (label, bytes) in [
        ("png", &png),
        ("jpeg", &jpeg),
        ("webp", &webp),
        ("bmp", &bmp),
        ("gif", &gif),
    ] {
        let out =
            reorder_strips_jpeg(bytes, 4, 80).unwrap_or_else(|error| panic!("{label}: {error}"));
        let decoded = image::load_from_memory(&out).unwrap();
        assert_eq!(decoded.dimensions(), (30, 48), "{label}");
        assert_eq!(
            image::guess_format(&out).unwrap(),
            ImageFormat::Jpeg,
            "{label}"
        );
    }
    // height(6) < segments(10)：base == 0，按旧公式原样返回 → 与 segments=0 输出字节一致。
    let tiny = RgbImage::from_fn(8, 6, |_, y| Rgb([(y * 40) as u8, 30, 200]));
    let mut tiny_png = Vec::new();
    tiny.write_to(&mut std::io::Cursor::new(&mut tiny_png), ImageFormat::Png)
        .unwrap();
    assert_eq!(
        reorder_strips_jpeg(&tiny_png, 10, 80).unwrap(),
        reorder_strips_jpeg(&tiny_png, 0, 80).unwrap()
    );
    let tight_side = ImageLimits {
        max_side: 40,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        reorder_strips_jpeg_with_limits(&png, 4, 80, None, &tight_side),
        Err(ImageError::TooLarge(_))
    ));
    let tight_output = ImageLimits {
        max_strip_output_bytes: 32,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        reorder_strips_jpeg_with_limits(&png, 4, 80, None, &tight_output),
        Err(ImageError::TooLarge(_))
    ));
    // 独立预算：缩略图预算很小不影响条带输出。
    let tight_thumbnail_only = ImageLimits {
        max_thumbnail_output_bytes: 8,
        ..ImageLimits::DESKTOP
    };
    assert!(reorder_strips_jpeg_with_limits(&png, 4, 80, None, &tight_thumbnail_only).is_ok());
    let always_cancel: CancelCallback = Arc::new(|| true);
    assert!(matches!(
        reorder_strips_jpeg_with_limits(&png, 4, 80, Some(&always_cancel), &ImageLimits::DESKTOP),
        Err(ImageError::Cancelled)
    ));
    for bad in [b"not an image".as_slice(), b"".as_slice()] {
        assert!(reorder_strips_jpeg(bad, 4, 80).is_err());
    }
    assert!(matches!(
        reorder_strips_jpeg(&png, 4, 0),
        Err(ImageError::InvalidArgument(_))
    ));
    assert!(matches!(
        reorder_strips_jpeg(&png, 257, 80),
        Err(ImageError::InvalidArgument(_))
    ));
}

#[test]
fn dimensions_dhash_and_thumbnail_honor_limits_and_classify_errors() {
    let png_path = temp_path("limits.png");
    gradient(64, 48).save(&png_path).unwrap();
    assert_eq!(
        image_dimensions_with_limits(&png_path, &ImageLimits::DESKTOP).unwrap(),
        (64, 48)
    );
    let tiny = ImageLimits {
        max_side: 32,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        image_dimensions_with_limits(&png_path, &tiny),
        Err(ImageError::TooLarge(_))
    ));
    assert!(matches!(
        dhash_with_limits(&png_path, None, &tiny),
        Err(ImageError::TooLarge(_))
    ));
    let tight_pixels = ImageLimits {
        max_decode_pixels: 100,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        dhash_with_limits(&png_path, None, &tight_pixels),
        Err(ImageError::TooLarge(_))
    ));
    let png_size = fs::metadata(&png_path).unwrap().len();
    let tight_file = ImageLimits {
        max_file_bytes: png_size - 1,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        image_dimensions_with_limits(&png_path, &tight_file),
        Err(ImageError::TooLarge(_))
    ));
    assert!(matches!(
        dhash_with_limits(&png_path, None, &tight_file),
        Err(ImageError::TooLarge(_))
    ));
    assert!(matches!(
        thumbnail_with_dimensions_in_box_cancellable_with_limits(
            &png_path,
            32,
            32,
            85,
            None,
            &tight_file
        ),
        Err(ImageError::TooLarge(_))
    ));
    let exact_file = ImageLimits {
        max_file_bytes: png_size,
        ..ImageLimits::DESKTOP
    };
    assert!(image_dimensions_with_limits(&png_path, &exact_file).is_ok());
    assert!(dhash_with_limits(&png_path, None, &exact_file).is_ok());
    assert!(
        thumbnail_with_dimensions_in_box_cancellable_with_limits(
            &png_path,
            32,
            32,
            85,
            None,
            &exact_file
        )
        .is_ok()
    );
    let always_cancel: CancelCallback = Arc::new(|| true);
    assert!(matches!(
        dhash_with_limits(&png_path, Some(&always_cancel), &ImageLimits::DESKTOP),
        Err(ImageError::Cancelled)
    ));
    // 自定义小预算缩略图输出上限与取消。
    let tiny_thumbnail = ImageLimits {
        max_thumbnail_output_bytes: 16,
        ..ImageLimits::DESKTOP
    };
    assert!(matches!(
        thumbnail_with_dimensions_in_box_cancellable_with_limits(
            &png_path,
            32,
            32,
            85,
            None,
            &tiny_thumbnail
        ),
        Err(ImageError::TooLarge(_))
    ));
    assert!(matches!(
        thumbnail_with_dimensions_in_box_cancellable_with_limits(
            &png_path,
            32,
            32,
            0,
            None,
            &ImageLimits::DESKTOP
        ),
        Err(ImageError::InvalidArgument(_))
    ));
    assert!(matches!(
        thumbnail_with_dimensions_in_box_cancellable_with_limits(
            &png_path,
            0,
            32,
            85,
            None,
            &ImageLimits::DESKTOP
        ),
        Err(ImageError::InvalidArgument(_))
    ));
    // 受支持扩展名但内容为垃圾：按 invalid_image（Decode）分类，不靠字符串。
    let bogus = temp_path("bogus.png");
    fs::write(&bogus, b"this is not an image at all").unwrap();
    assert!(matches!(
        image_dimensions(&bogus),
        Err(ImageError::Decode(_))
    ));
    let _ = fs::remove_file(&png_path);
    let _ = fs::remove_file(&bogus);
}
