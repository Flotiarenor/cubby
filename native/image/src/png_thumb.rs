//! PNG 缩略图：直接使用 `png` crate 保留可保留的颜色类型与位深，并控制压缩级。
//!
//! - 灰度（含 LA/GA）保留 8-bit / 16-bit 布局；RGB/RGBA 仅保留 8-bit，16-bit RGB/RGBA 先
//!   按 16→8 四舍五入降为 8-bit 再缩放编码（16-bit 彩色缩略图没有可见收益且字节/耗时更大）；
//!   不透明 alpha 仍按既有语义丢弃 alpha 通道并输出无 alpha 类型；
//! - 调色板 PNG 走索引原生路径：按原始位深（1/2/4/8-bit）解码得到索引，用
//!   `fast_image_resize` 的 `Nearest` 算法直接缩放索引（SIMD 库内实现，不做逐像素最近色扫描），
//!   再按输出中实际使用的源调色板项线性压缩 PLTE 与 tRNS，按最小可容纳位深重新打包索引；
//!   不透明调色板不写 tRNS；
//! - 低 bit-depth 灰度由 PNG 解码变换扩展到 8-bit 后按上述规则处理。

use std::borrow::Cow;
use std::fs::File;
use std::io::BufReader;
use std::path::Path;

use fast_image_resize::images::{Image, ImageRef};
use fast_image_resize::{FilterType, PixelType, ResizeAlg, ResizeOptions, Resizer};
use png::{BitDepth, ColorType, DeflateCompression, Filter, Transformations};

use crate::decode::{CancelCallback, check_cancel};
use crate::error::{ImageError, ImageResult};
use crate::limits::ImageLimits;
use crate::thumb::{resize_pixels, thumbnail_dimensions_in_box};

/// PNG 缩略图先以 Level 1 快速编码：照片/复杂图落在这档（比旧 Fast 小约 10%，耗时增加有限）。
const PNG_FAST_LEVEL: u8 = 1;
/// 若快速编码结果已高度可压缩（小于原始像素字节的 1/8，典型为图形/调色板/灰度线稿），
/// 再用 Balanced（Level 6）重编码回收更多字节；这类图重编码耗时仅毫秒级，照片不会走这一遍。
const PNG_REFINE_LEVEL: u8 = 6;
const PNG_REFINE_RATIO: usize = 8;

struct DecodedPng {
    width: u32,
    height: u32,
    source_color: ColorType,
    palette: Option<Vec<u8>>,
    trns: Option<Vec<u8>>,
    out_color: ColorType,
    out_depth: BitDepth,
    data: Vec<u8>,
}

fn png_decode_error(error: png::DecodingError) -> ImageError {
    match error {
        png::DecodingError::IoError(error)
            if matches!(
                error.kind(),
                std::io::ErrorKind::UnexpectedEof | std::io::ErrorKind::InvalidData
            ) =>
        {
            ImageError::Decode(format!("png decode failed: {error}"))
        }
        png::DecodingError::IoError(error) => ImageError::Io(error),
        other => ImageError::Decode(format!("png decode failed: {other}")),
    }
}

fn png_encode_error(error: png::EncodingError) -> ImageError {
    match error {
        png::EncodingError::IoError(error) => ImageError::Io(error),
        other => ImageError::Encode(format!("png encode failed: {other}")),
    }
}

fn png_decoder_memory_limit(limits: &ImageLimits) -> usize {
    usize::try_from(
        limits
            .max_decode_pixels
            .saturating_mul(8)
            .saturating_add(32 * 1024 * 1024),
    )
    .unwrap_or(usize::MAX)
}

fn decode_png(
    path: &Path,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<DecodedPng> {
    check_cancel(cancel)?;
    let file = File::open(path)?;
    let mut decoder = png::Decoder::new_with_limits(
        BufReader::new(file),
        png::Limits {
            bytes: png_decoder_memory_limit(limits),
        },
    );
    // 调色板必须保留原始索引与位深，除 IHDR 外不展开；其余类型只做 EXPAND：低 bit-depth
    // 扩展到 8-bit、tRNS 展开为 alpha。不能用 ALPHA，它会给本无 alpha 的 RGB 图强制加
    // alpha 通道，使 4000×3000 解码多搬 12MB/像素缓冲区。
    let source_color = {
        let header = decoder.read_header_info().map_err(png_decode_error)?;
        limits.check_dimensions(header.width, header.height)?;
        header.color_type
    };
    decoder.set_transformations(if source_color == ColorType::Indexed {
        Transformations::IDENTITY
    } else {
        Transformations::EXPAND
    });
    let mut reader = decoder.read_info().map_err(png_decode_error)?;
    let width = reader.info().width;
    let height = reader.info().height;
    limits.check_dimensions(width, height)?;
    let palette = reader.info().palette.as_ref().map(|bytes| bytes.to_vec());
    let trns = reader.info().trns.as_ref().map(|bytes| bytes.to_vec());
    let (out_color, out_depth) = reader.output_color_type();
    let buffer_size = reader
        .output_buffer_size()
        .ok_or_else(|| ImageError::Decode("png output buffer size overflow".to_string()))?;
    let mut data = vec![0u8; buffer_size];
    let frame = reader.next_frame(&mut data).map_err(png_decode_error)?;
    limits.check_dimensions(frame.width, frame.height)?;
    data.truncate(frame.buffer_size());
    check_cancel(cancel)?;
    Ok(DecodedPng {
        width: frame.width,
        height: frame.height,
        source_color,
        palette,
        trns,
        out_color,
        out_depth,
        data,
    })
}

/// 把 1/2/4-bit 调色板索引解包成每像素一个 `u8` 索引（PNG 位序为高位在前，行按字节对齐）。
fn unpack_indexed(data: &[u8], width: u32, height: u32, depth: BitDepth) -> ImageResult<Vec<u8>> {
    let bits = match depth {
        BitDepth::One => 1usize,
        BitDepth::Two => 2usize,
        BitDepth::Four => 4usize,
        _ => {
            return Err(ImageError::Decode(format!(
                "unsupported packed indexed bit depth {depth:?}"
            )));
        }
    };
    let width_usize = usize::try_from(width)
        .map_err(|_| ImageError::Decode("indexed png width overflow".to_string()))?;
    let height_usize = usize::try_from(height)
        .map_err(|_| ImageError::Decode("indexed png height overflow".to_string()))?;
    let row_bits = width_usize
        .checked_mul(bits)
        .ok_or_else(|| ImageError::Decode("indexed png row size overflow".to_string()))?;
    let row_bytes = row_bits.div_ceil(8);
    let expected = row_bytes
        .checked_mul(height_usize)
        .ok_or_else(|| ImageError::Decode("indexed png buffer size overflow".to_string()))?;
    if data.len() != expected {
        return Err(ImageError::Decode(format!(
            "indexed png buffer is {} bytes, expected {expected}",
            data.len()
        )));
    }
    let pixel_count = width_usize
        .checked_mul(height_usize)
        .ok_or_else(|| ImageError::Decode("indexed png pixel count overflow".to_string()))?;
    let per_byte = 8 / bits;
    let mask = ((1u16 << bits) - 1) as u8;
    let mut indices = Vec::with_capacity(pixel_count);
    for row in data.chunks_exact(row_bytes) {
        for x in 0..width_usize {
            let byte = row[x / per_byte];
            let shift = 8 - bits * (x % per_byte + 1);
            indices.push((byte >> shift) & mask);
        }
    }
    Ok(indices)
}

/// 把每像素 `u8` 索引按位深重新打包为 PNG 需要的连续行字节（每行按字节对齐，空位补 0）。
fn pack_indexed(indices: &[u8], width: u32, height: u32, depth: BitDepth) -> ImageResult<Vec<u8>> {
    let bits = match depth {
        BitDepth::One => 1usize,
        BitDepth::Two => 2usize,
        BitDepth::Four => 4usize,
        BitDepth::Eight => return Ok(indices.to_vec()),
        _ => {
            return Err(ImageError::Encode(format!(
                "unsupported indexed bit depth {depth:?}"
            )));
        }
    };
    let width_usize = usize::try_from(width)
        .map_err(|_| ImageError::Encode("indexed png width overflow".to_string()))?;
    let height_usize = usize::try_from(height)
        .map_err(|_| ImageError::Encode("indexed png height overflow".to_string()))?;
    let pixel_count = width_usize
        .checked_mul(height_usize)
        .ok_or_else(|| ImageError::Encode("indexed png pixel count overflow".to_string()))?;
    if indices.len() != pixel_count {
        return Err(ImageError::Encode(format!(
            "indexed png buffer is {} bytes, expected {pixel_count}",
            indices.len()
        )));
    }
    let row_bits = width_usize
        .checked_mul(bits)
        .ok_or_else(|| ImageError::Encode("indexed png row size overflow".to_string()))?;
    let row_bytes = row_bits.div_ceil(8);
    let packed_len = row_bytes
        .checked_mul(height_usize)
        .ok_or_else(|| ImageError::Encode("indexed png output buffer overflow".to_string()))?;
    let mut packed = vec![0u8; packed_len];
    let per_byte = 8 / bits;
    let limit = 1u16 << bits;
    for y in 0..height_usize {
        let source = &indices[y * width_usize..(y + 1) * width_usize];
        let target = &mut packed[y * row_bytes..(y + 1) * row_bytes];
        for (x, &index) in source.iter().enumerate() {
            if u16::from(index) >= limit {
                return Err(ImageError::Encode(format!(
                    "palette index {index} does not fit {bits}-bit output"
                )));
            }
            let shift = 8 - bits * (x % per_byte + 1);
            target[x / per_byte] |= index << shift;
        }
    }
    Ok(packed)
}

/// 库内 SIMD 的索引最近邻缩放；不改变索引值，也不做颜色空间转换。
fn resize_indices_nearest(
    source: &[u8],
    width: u32,
    height: u32,
    target_width: u32,
    target_height: u32,
    cancel: Option<&CancelCallback>,
) -> ImageResult<Vec<u8>> {
    check_cancel(cancel)?;
    if (width, height) == (target_width, target_height) {
        return Ok(source.to_vec());
    }
    let source_image = ImageRef::new(width, height, source, PixelType::U8)?;
    let mut target_image = Image::new(target_width, target_height, PixelType::U8);
    let mut resizer = Resizer::new();
    let options = ResizeOptions::new().resize_alg(ResizeAlg::Nearest);
    resizer.resize(&source_image, &mut target_image, Some(&options))?;
    check_cancel(cancel)?;
    Ok(target_image.into_vec())
}

fn resize_u8_cow<'a>(
    source: &'a [u8],
    width: u32,
    height: u32,
    target_width: u32,
    target_height: u32,
    pixel_type: PixelType,
    cancel: Option<&CancelCallback>,
) -> ImageResult<Cow<'a, [u8]>> {
    check_cancel(cancel)?;
    let resized = resize_pixels(
        source,
        width,
        height,
        target_width,
        target_height,
        pixel_type,
        FilterType::CatmullRom,
    )?;
    check_cancel(cancel)?;
    Ok(resized)
}

fn resize_u8_owned(
    source: &[u8],
    width: u32,
    height: u32,
    target_width: u32,
    target_height: u32,
    pixel_type: PixelType,
    cancel: Option<&CancelCallback>,
) -> ImageResult<Vec<u8>> {
    Ok(resize_u8_cow(
        source,
        width,
        height,
        target_width,
        target_height,
        pixel_type,
        cancel,
    )?
    .into_owned())
}

fn resize_u16_owned(
    source_be: &[u8],
    width: u32,
    height: u32,
    target_width: u32,
    target_height: u32,
    pixel_type: PixelType,
    cancel: Option<&CancelCallback>,
) -> ImageResult<Vec<u8>> {
    check_cancel(cancel)?;
    let source_native: Vec<u16> = source_be
        .chunks_exact(2)
        .map(|pair| u16::from_be_bytes([pair[0], pair[1]]))
        .collect();
    let channels = match pixel_type {
        PixelType::U16 => 1,
        PixelType::U16x2 => 2,
        PixelType::U16x3 => 3,
        PixelType::U16x4 => 4,
        _ => {
            return Err(ImageError::Decode(
                "unexpected u16 resize pixel type".to_string(),
            ));
        }
    };
    let source_bytes = bytemuck::cast_slice::<u16, u8>(&source_native);
    let source_image = ImageRef::new(width, height, source_bytes, pixel_type)?;
    let target_samples = usize::try_from(target_width)
        .ok()
        .and_then(|w| {
            usize::try_from(target_height)
                .ok()
                .and_then(|h| w.checked_mul(h))
        })
        .and_then(|pixels| pixels.checked_mul(channels))
        .ok_or_else(|| ImageError::Decode("u16 resize target buffer overflow".to_string()))?;
    let target_byte_len = target_samples
        .checked_mul(2)
        .ok_or_else(|| ImageError::Decode("u16 resize output size overflow".to_string()))?;
    let mut target_native = vec![0u16; target_samples];
    {
        let target_bytes = bytemuck::cast_slice_mut::<u16, u8>(&mut target_native);
        let mut target_image =
            Image::from_slice_u8(target_width, target_height, target_bytes, pixel_type)?;
        let mut resizer = Resizer::new();
        let options =
            ResizeOptions::new().resize_alg(ResizeAlg::Convolution(FilterType::CatmullRom));
        resizer.resize(&source_image, &mut target_image, Some(&options))?;
    }
    check_cancel(cancel)?;
    let mut out = Vec::with_capacity(target_byte_len);
    for value in target_native {
        out.extend_from_slice(&value.to_be_bytes());
    }
    Ok(out)
}

fn alpha8_is_opaque(data: &[u8], channels: usize) -> bool {
    data.chunks_exact(channels)
        .all(|pixel| pixel[channels - 1] == 255)
}

fn alpha16_is_opaque(data: &[u8], channels: usize) -> bool {
    data.chunks_exact(channels * 2)
        .all(|pixel| pixel[(channels - 1) * 2..channels * 2] == [0xFF, 0xFF])
}

fn strip_alpha8(data: &[u8], channels: usize) -> Vec<u8> {
    let out_channels = channels - 1;
    let mut out = Vec::with_capacity(data.len() / channels * out_channels);
    for pixel in data.chunks_exact(channels) {
        out.extend_from_slice(&pixel[..out_channels]);
    }
    out
}

fn strip_alpha16_be(data: &[u8], channels: usize) -> Vec<u8> {
    let out_channels = channels - 1;
    let mut out = Vec::with_capacity(data.len() / channels * out_channels);
    for pixel in data.chunks_exact(channels * 2) {
        out.extend_from_slice(&pixel[..out_channels * 2]);
    }
    out
}

/// 16-bit 样本（大端两字节）按 0..65535 满量程四舍五入映射到 0..255。
/// `255 * 65535` 的中间值加半个步长再整除，避免直接截断造成的整体偏暗。
fn u16_to_u8_rounded(high: u8, low: u8) -> u8 {
    let value = u32::from(u16::from_be_bytes([high, low]));
    ((value * 255 + 32767) / 65535) as u8
}

/// 把 16-bit RGB/RGBA 原始大端缓冲降为 8-bit；`drop_alpha` 为真时丢弃最后一个 alpha 通道。
fn downconvert_16_to_8(
    data: &[u8],
    channels: usize,
    drop_alpha: bool,
    cancel: Option<&CancelCallback>,
) -> ImageResult<Vec<u8>> {
    check_cancel(cancel)?;
    let out_channels = if drop_alpha { channels - 1 } else { channels };
    let mut out = Vec::with_capacity(data.len() / channels * out_channels);
    for pixel in data.chunks_exact(channels * 2) {
        for channel in 0..out_channels {
            let offset = channel * 2;
            out.push(u16_to_u8_rounded(pixel[offset], pixel[offset + 1]));
        }
    }
    check_cancel(cancel)?;
    Ok(out)
}

fn non_palette_thumbnail<'a>(
    decoded: &'a DecodedPng,
    target_width: u32,
    target_height: u32,
    cancel: Option<&CancelCallback>,
) -> ImageResult<(ColorType, BitDepth, Cow<'a, [u8]>)> {
    let same_size = (decoded.width, decoded.height) == (target_width, target_height);
    match (decoded.out_color, decoded.out_depth) {
        (ColorType::Grayscale, BitDepth::Eight) => Ok((
            ColorType::Grayscale,
            BitDepth::Eight,
            resize_u8_cow(
                &decoded.data,
                decoded.width,
                decoded.height,
                target_width,
                target_height,
                PixelType::U8,
                cancel,
            )?,
        )),
        (ColorType::Grayscale, BitDepth::Sixteen) => {
            let data = if same_size {
                Cow::Borrowed(decoded.data.as_slice())
            } else {
                Cow::Owned(resize_u16_owned(
                    &decoded.data,
                    decoded.width,
                    decoded.height,
                    target_width,
                    target_height,
                    PixelType::U16,
                    cancel,
                )?)
            };
            Ok((ColorType::Grayscale, BitDepth::Sixteen, data))
        }
        (ColorType::GrayscaleAlpha, BitDepth::Eight) => {
            if alpha8_is_opaque(&decoded.data, 2) {
                let stripped = strip_alpha8(&decoded.data, 2);
                let data = if same_size {
                    Cow::Owned(stripped)
                } else {
                    Cow::Owned(resize_u8_owned(
                        &stripped,
                        decoded.width,
                        decoded.height,
                        target_width,
                        target_height,
                        PixelType::U8,
                        cancel,
                    )?)
                };
                Ok((ColorType::Grayscale, BitDepth::Eight, data))
            } else {
                Ok((
                    ColorType::GrayscaleAlpha,
                    BitDepth::Eight,
                    resize_u8_cow(
                        &decoded.data,
                        decoded.width,
                        decoded.height,
                        target_width,
                        target_height,
                        PixelType::U8x2,
                        cancel,
                    )?,
                ))
            }
        }
        (ColorType::GrayscaleAlpha, BitDepth::Sixteen) => {
            if alpha16_is_opaque(&decoded.data, 2) {
                let stripped = strip_alpha16_be(&decoded.data, 2);
                let data = if same_size {
                    Cow::Owned(stripped)
                } else {
                    Cow::Owned(resize_u16_owned(
                        &stripped,
                        decoded.width,
                        decoded.height,
                        target_width,
                        target_height,
                        PixelType::U16,
                        cancel,
                    )?)
                };
                Ok((ColorType::Grayscale, BitDepth::Sixteen, data))
            } else {
                let data = if same_size {
                    Cow::Borrowed(decoded.data.as_slice())
                } else {
                    Cow::Owned(resize_u16_owned(
                        &decoded.data,
                        decoded.width,
                        decoded.height,
                        target_width,
                        target_height,
                        PixelType::U16x2,
                        cancel,
                    )?)
                };
                Ok((ColorType::GrayscaleAlpha, BitDepth::Sixteen, data))
            }
        }
        (ColorType::Rgb, BitDepth::Eight) => Ok((
            ColorType::Rgb,
            BitDepth::Eight,
            resize_u8_cow(
                &decoded.data,
                decoded.width,
                decoded.height,
                target_width,
                target_height,
                PixelType::U8x3,
                cancel,
            )?,
        )),
        (ColorType::Rgb, BitDepth::Sixteen) => {
            let converted = downconvert_16_to_8(&decoded.data, 3, false, cancel)?;
            let data = resize_u8_owned(
                &converted,
                decoded.width,
                decoded.height,
                target_width,
                target_height,
                PixelType::U8x3,
                cancel,
            )?;
            Ok((ColorType::Rgb, BitDepth::Eight, Cow::Owned(data)))
        }
        (ColorType::Rgba, BitDepth::Eight) => {
            if alpha8_is_opaque(&decoded.data, 4) {
                let stripped = strip_alpha8(&decoded.data, 4);
                let data = if same_size {
                    Cow::Owned(stripped)
                } else {
                    Cow::Owned(resize_u8_owned(
                        &stripped,
                        decoded.width,
                        decoded.height,
                        target_width,
                        target_height,
                        PixelType::U8x3,
                        cancel,
                    )?)
                };
                Ok((ColorType::Rgb, BitDepth::Eight, data))
            } else {
                Ok((
                    ColorType::Rgba,
                    BitDepth::Eight,
                    resize_u8_cow(
                        &decoded.data,
                        decoded.width,
                        decoded.height,
                        target_width,
                        target_height,
                        PixelType::U8x4,
                        cancel,
                    )?,
                ))
            }
        }
        (ColorType::Rgba, BitDepth::Sixteen) => {
            if alpha16_is_opaque(&decoded.data, 4) {
                let converted = downconvert_16_to_8(&decoded.data, 4, true, cancel)?;
                let data = resize_u8_owned(
                    &converted,
                    decoded.width,
                    decoded.height,
                    target_width,
                    target_height,
                    PixelType::U8x3,
                    cancel,
                )?;
                Ok((ColorType::Rgb, BitDepth::Eight, Cow::Owned(data)))
            } else {
                let converted = downconvert_16_to_8(&decoded.data, 4, false, cancel)?;
                let data = resize_u8_owned(
                    &converted,
                    decoded.width,
                    decoded.height,
                    target_width,
                    target_height,
                    PixelType::U8x4,
                    cancel,
                )?;
                Ok((ColorType::Rgba, BitDepth::Eight, Cow::Owned(data)))
            }
        }
        (color, depth) => Err(ImageError::Decode(format!(
            "unsupported png layout {color:?} {depth:?}"
        ))),
    }
}

fn palette_thumbnail(
    decoded: &DecodedPng,
    target_width: u32,
    target_height: u32,
    cancel: Option<&CancelCallback>,
) -> ImageResult<PaletteThumbnail> {
    check_cancel(cancel)?;
    let palette = decoded
        .palette
        .as_deref()
        .ok_or_else(|| ImageError::Decode("indexed png has no palette".to_string()))?;
    if palette.is_empty() || palette.len() % 3 != 0 || palette.len() > 256 * 3 {
        return Err(ImageError::Decode(format!(
            "invalid png palette length {}",
            palette.len()
        )));
    }
    let entries = palette.len() / 3;
    if decoded.out_color != ColorType::Indexed {
        return Err(ImageError::Decode(format!(
            "indexed png decoded as {:?} instead of Indexed",
            decoded.out_color
        )));
    }
    let pixel_count = usize::try_from(decoded.width)
        .ok()
        .and_then(|w| {
            usize::try_from(decoded.height)
                .ok()
                .and_then(|h| w.checked_mul(h))
        })
        .ok_or_else(|| ImageError::Decode("indexed png pixel count overflow".to_string()))?;
    let source_indices: Cow<[u8]> = match decoded.out_depth {
        BitDepth::Eight => {
            if decoded.data.len() != pixel_count {
                return Err(ImageError::Decode(format!(
                    "indexed png buffer is {} bytes, expected {pixel_count}",
                    decoded.data.len()
                )));
            }
            Cow::Borrowed(decoded.data.as_slice())
        }
        depth @ (BitDepth::One | BitDepth::Two | BitDepth::Four) => Cow::Owned(unpack_indexed(
            &decoded.data,
            decoded.width,
            decoded.height,
            depth,
        )?),
        depth => {
            return Err(ImageError::Decode(format!(
                "unsupported indexed png bit depth {depth:?}"
            )));
        }
    };
    if source_indices
        .iter()
        .any(|&index| usize::from(index) >= entries)
    {
        return Err(ImageError::Decode(
            "png palette index is out of range".to_string(),
        ));
    }
    // 索引原生路径：直接把索引缓冲当作 U8 灰度图，用库内 SIMD 最近邻缩放。
    let mut indices = resize_indices_nearest(
        &source_indices,
        decoded.width,
        decoded.height,
        target_width,
        target_height,
        cancel,
    )?;
    check_cancel(cancel)?;
    let mut used = vec![false; entries];
    for &index in &indices {
        let slot = index as usize;
        if slot >= entries {
            return Err(ImageError::Decode(
                "resampled png palette index is out of range".to_string(),
            ));
        }
        used[slot] = true;
    }
    let trns = decoded.trns.as_deref().unwrap_or(&[]);
    let mut remap = [0u8; 256];
    let mut palette_out = Vec::with_capacity(entries * 3);
    let mut trns_out = Vec::with_capacity(entries);
    let mut any_alpha = false;
    let mut last_alpha_index = 0usize;
    for index in 0..entries {
        if !used[index] {
            continue;
        }
        remap[index] = (palette_out.len() / 3) as u8;
        palette_out.extend_from_slice(&palette[index * 3..index * 3 + 3]);
        let alpha = trns.get(index).copied().unwrap_or(255);
        trns_out.push(alpha);
        if alpha != 255 {
            any_alpha = true;
            last_alpha_index = trns_out.len() - 1;
        }
    }
    if palette_out.is_empty() {
        return Err(ImageError::Decode(
            "resampled png has no palette entries".to_string(),
        ));
    }
    for index in &mut indices {
        *index = remap[*index as usize];
    }
    let trns_out = if any_alpha {
        trns_out.truncate(last_alpha_index + 1);
        Some(trns_out)
    } else {
        None
    };
    let output_depth = match palette_out.len() / 3 {
        1..=2 => BitDepth::One,
        3..=4 => BitDepth::Two,
        5..=16 => BitDepth::Four,
        _ => BitDepth::Eight,
    };
    let data = pack_indexed(&indices, target_width, target_height, output_depth)?;
    check_cancel(cancel)?;
    Ok(PaletteThumbnail {
        palette: palette_out,
        trns: trns_out,
        depth: output_depth,
        data,
    })
}

struct PaletteThumbnail {
    palette: Vec<u8>,
    trns: Option<Vec<u8>>,
    depth: BitDepth,
    data: Vec<u8>,
}

struct PngOutput<'a> {
    color: ColorType,
    depth: BitDepth,
    data: Cow<'a, [u8]>,
    palette: Option<Vec<u8>>,
    trns: Option<Vec<u8>>,
}

fn encode_png_pass(
    width: u32,
    height: u32,
    output: &PngOutput<'_>,
    level: u8,
) -> ImageResult<Vec<u8>> {
    let mut bytes = Vec::new();
    {
        let mut encoder = png::Encoder::new(&mut bytes, width, height);
        encoder.set_color(output.color);
        encoder.set_depth(output.depth);
        if let Some(palette) = output.palette.as_deref() {
            encoder.set_palette(palette.to_vec());
        }
        if let Some(trns) = output.trns.as_deref() {
            encoder.set_trns(trns.to_vec());
        }
        encoder.set_deflate_compression(DeflateCompression::Level(level));
        encoder.set_filter(Filter::Adaptive);
        let mut writer = encoder.write_header().map_err(png_encode_error)?;
        writer
            .write_image_data(&output.data)
            .map_err(png_encode_error)?;
        writer.finish().map_err(png_encode_error)?;
    }
    Ok(bytes)
}

fn encode_png_output(
    width: u32,
    height: u32,
    payload: &PngOutput<'_>,
    cancel: Option<&CancelCallback>,
) -> ImageResult<Vec<u8>> {
    check_cancel(cancel)?;
    let fast = encode_png_pass(width, height, payload, PNG_FAST_LEVEL)?;
    check_cancel(cancel)?;
    if fast.len().saturating_mul(PNG_REFINE_RATIO) >= payload.data.len() {
        return Ok(fast);
    }
    let refined = encode_png_pass(width, height, payload, PNG_REFINE_LEVEL)?;
    check_cancel(cancel)?;
    if refined.len() < fast.len() {
        Ok(refined)
    } else {
        Ok(fast)
    }
}

/// 生成 PNG 缩略图字节与目标宽高；保留可保留的源颜色类型与位深。
pub(crate) fn thumbnail_png(
    path: &Path,
    max_width: u32,
    max_height: u32,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<(Vec<u8>, u32, u32)> {
    check_cancel(cancel)?;
    let decoded = decode_png(path, cancel, limits)?;
    check_cancel(cancel)?;
    let (target_width, target_height) =
        thumbnail_dimensions_in_box(decoded.width, decoded.height, max_width, max_height);
    let payload = if decoded.source_color == ColorType::Indexed {
        let indexed = palette_thumbnail(&decoded, target_width, target_height, cancel)?;
        PngOutput {
            color: ColorType::Indexed,
            depth: indexed.depth,
            data: Cow::Owned(indexed.data),
            palette: Some(indexed.palette),
            trns: indexed.trns,
        }
    } else {
        let (color, depth, data) =
            non_palette_thumbnail(&decoded, target_width, target_height, cancel)?;
        PngOutput {
            color,
            depth,
            data,
            palette: None,
            trns: None,
        }
    };
    let encoded = encode_png_output(target_width, target_height, &payload, cancel)?;
    check_cancel(cancel)?;
    Ok((encoded, target_width, target_height))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn png_decoder_memory_limit_is_bounded_by_limits() {
        let desktop = png_decoder_memory_limit(&ImageLimits::DESKTOP);
        assert_eq!(desktop, 100_000_000 * 8 + 32 * 1024 * 1024);
        assert!(desktop < usize::MAX);
        let tiny = png_decoder_memory_limit(&ImageLimits {
            max_decode_pixels: 1024,
            ..ImageLimits::DESKTOP
        });
        assert_eq!(tiny, 1024 * 8 + 32 * 1024 * 1024);
    }

    #[test]
    fn unpack_and_pack_indexed_reject_mismatched_lengths() {
        assert!(unpack_indexed(&[], 4, 4, BitDepth::Four).is_err());
        assert!(pack_indexed(&[0, 1], 4, 4, BitDepth::Four).is_err());
    }
}
