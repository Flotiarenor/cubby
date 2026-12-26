//! 漫画条带重排：把纵向切成 `num_segments` 段的图按参考算法倒序拼回，再编码 JPEG。
//!
//! 输入可以是任意受支持格式的压缩字节（PNG/JPEG/WebP/GIF/BMP），解码前先按文件头尺寸做
//! 资源上限预检；输出上限使用独立的条带输出预算。

use crate::decode::{CancelCallback, check_cancel, decode_rgb8_from_memory_checked};
use crate::error::{ImageError, ImageResult};
use crate::limits::{ImageLimits, MAX_REORDER_SEGMENTS};

/// 条带重排保持原始漫画编码行为：4:4:4、baseline、标准 Huffman。
/// 缩略图专用的 `jpeg-encoder`（4:2:0 + optimized Huffman）不得用于这里。
fn encode_strip_jpeg(rgb: &[u8], width: u32, height: u32, quality: u8) -> ImageResult<Vec<u8>> {
    let mut output = Vec::new();
    let mut encoder = image::codecs::jpeg::JpegEncoder::new_with_quality(&mut output, quality);
    encoder.encode(rgb, width, height, image::ExtendedColorType::Rgb8)?;
    Ok(output)
}

fn validate_strip_args(num_segments: u32, quality: u8) -> ImageResult<()> {
    if num_segments > MAX_REORDER_SEGMENTS {
        return Err(ImageError::InvalidArgument(format!(
            "segments {num_segments} exceeds {MAX_REORDER_SEGMENTS}"
        )));
    }
    if quality == 0 || quality > 100 {
        return Err(ImageError::InvalidArgument(format!(
            "quality {quality} is outside 1..=100"
        )));
    }
    Ok(())
}

/// 解码图像字节，按条带公式重排 RGB 行，编码 JPEG（quality 1–100；桌面默认上限）。
pub fn reorder_strips_jpeg(data: &[u8], num_segments: u32, quality: u8) -> ImageResult<Vec<u8>> {
    reorder_strips_jpeg_with_info_with_limits(
        data,
        num_segments,
        quality,
        None,
        &ImageLimits::DESKTOP,
    )
    .map(|(encoded, _, _)| encoded)
}

/// 带取消回调与资源上限的条带重排（仅返回 JPEG 字节）。
pub fn reorder_strips_jpeg_with_limits(
    data: &[u8],
    num_segments: u32,
    quality: u8,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<Vec<u8>> {
    reorder_strips_jpeg_with_info_with_limits(data, num_segments, quality, cancel, limits)
        .map(|(encoded, _, _)| encoded)
}

/// 带取消回调与资源上限的条带重排，同时返回输出 JPEG 的宽高。
///
/// - `segments` 允许 `0..=MAX_REORDER_SEGMENTS`（0/1 不重排，仍解码为 RGB 再编码 JPEG）；
/// - `quality` 必须在 1..=100；
/// - 解码前按文件头尺寸校验 `limits.max_side` / `limits.max_decode_pixels`，源字节数不超过
///   `limits.max_file_bytes`，输出不超过 `limits.max_strip_output_bytes`；
/// - 取消在解码前后、重排前后、编码前后检查（底层单次解码/编码内部不可抢占）。
pub fn reorder_strips_jpeg_with_info_with_limits(
    data: &[u8],
    num_segments: u32,
    quality: u8,
    cancel: Option<&CancelCallback>,
    limits: &ImageLimits,
) -> ImageResult<(Vec<u8>, u32, u32)> {
    limits.validate()?;
    validate_strip_args(num_segments, quality)?;
    if data.len() as u64 > limits.max_file_bytes {
        return Err(ImageError::TooLarge(format!(
            "image input is {} bytes, exceeds the {}-byte limit",
            data.len(),
            limits.max_file_bytes
        )));
    }
    check_cancel(cancel)?;
    let (rgb, width, height) = decode_rgb8_from_memory_checked(data, cancel, limits)?;
    check_cancel(cancel)?;
    let reordered = reorder_rgb_rows_inner(&rgb, width, height, num_segments, limits)?;
    check_cancel(cancel)?;
    let encoded = encode_strip_jpeg(&reordered, width, height, quality)?;
    check_cancel(cancel)?;
    limits.check_output_size(encoded.len(), limits.max_strip_output_bytes, "strip output")?;
    Ok((encoded, width, height))
}

/// 纯行重排（桌面默认上限）：与 `jm_mini.decode` 的条带取整公式一致。
pub fn reorder_rgb_rows(
    data: &[u8],
    width: u32,
    height: u32,
    num_segments: u32,
) -> ImageResult<Vec<u8>> {
    reorder_rgb_rows_inner(data, width, height, num_segments, &ImageLimits::DESKTOP)
}

fn reorder_rgb_rows_inner(
    data: &[u8],
    width: u32,
    height: u32,
    num_segments: u32,
    limits: &ImageLimits,
) -> ImageResult<Vec<u8>> {
    limits.check_dimensions(width, height)?;
    if num_segments > MAX_REORDER_SEGMENTS {
        return Err(ImageError::InvalidArgument(format!(
            "segments {num_segments} exceeds {MAX_REORDER_SEGMENTS}"
        )));
    }
    let stride = (width as usize)
        .checked_mul(3)
        .ok_or_else(|| ImageError::TooLarge("row stride overflow".to_string()))?;
    let row_count = height as usize;
    let expected = stride
        .checked_mul(row_count)
        .ok_or_else(|| ImageError::TooLarge("RGB buffer size overflow".to_string()))?;
    if data.len() != expected {
        return Err(ImageError::Decode(format!(
            "RGB buffer is {} bytes, expected {expected}",
            data.len()
        )));
    }
    let segments = num_segments as usize;
    let base = row_count / segments.max(1);
    let over = row_count % segments.max(1);
    // 旧 Pillow/jmcomic 公式：move = floor(height/num)，over = height % num；当 base == 0
    // 时第一条搬移全部 over 行、其余搬 0 行，结果等于原图。segments <= 1 同样原样返回。
    if segments <= 1 || base == 0 {
        return Ok(data.to_vec());
    }
    let mut output = vec![0u8; data.len()];
    for index in 0..segments {
        let moved = if index == 0 { base + over } else { base };
        let source_y = row_count - base * (index + 1) - over;
        let target_y = if index == 0 { 0 } else { base * index + over };
        let source = source_y * stride;
        let target = target_y * stride;
        output[target..target + moved * stride]
            .copy_from_slice(&data[source..source + moved * stride]);
    }
    Ok(output)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row_marker_image(rows: u32) -> Vec<u8> {
        let width = 2u32;
        let mut data = Vec::new();
        for row in 0..rows {
            for column in 0..width {
                data.extend_from_slice(&[row as u8, column as u8, 7]);
            }
        }
        data
    }

    #[test]
    fn zero_or_one_segment_returns_input() {
        let data = row_marker_image(9);
        assert_eq!(reorder_rgb_rows(&data, 2, 9, 0).unwrap(), data);
        assert_eq!(reorder_rgb_rows(&data, 2, 9, 1).unwrap(), data);
    }

    #[test]
    fn segments_exceeding_height_return_input_unchanged() {
        // height=5, segments=10：base=0, over=5；旧公式第一条搬全部 5 行，其余 0 行 → 原图。
        let data = row_marker_image(5);
        assert_eq!(reorder_rgb_rows(&data, 2, 5, 10).unwrap(), data);
        assert_eq!(reorder_rgb_rows(&data, 2, 5, 6).unwrap(), data);
        // height=4, segments=3 → base=1, over=1，正常重排（0 在最后一条）。
        // height=4, segments=3 → base=1, over=1：第一条搬 2 行（2,3），其余各 1 行。
        let reordered = reorder_rgb_rows(&row_marker_image(4), 2, 4, 3).unwrap();
        let rows: Vec<u8> = (0..4).map(|row| reordered[row * 6]).collect();
        assert_eq!(rows, vec![2, 3, 1, 0]);
    }

    #[test]
    fn rows_are_reordered_with_reference_rounding() {
        // height=11, segments=3: base=3, over=2。
        // index 0: source 6..11 -> target 0..5；index 1: source 3..6 -> target 5..8；
        // index 2: source 0..3 -> target 8..11。
        let width = 2u32;
        let data = row_marker_image(11);
        let output = reorder_rgb_rows(&data, width, 11, 3).unwrap();
        let stride = width as usize * 3;
        let source_rows: Vec<u8> = (0..11).map(|row| output[row * stride]).collect();
        assert_eq!(source_rows, vec![6, 7, 8, 9, 10, 3, 4, 5, 0, 1, 2]);
    }

    #[test]
    fn arguments_are_validated() {
        let data = row_marker_image(4);
        assert!(matches!(
            reorder_rgb_rows(&data, 2, 4, MAX_REORDER_SEGMENTS + 1),
            Err(ImageError::InvalidArgument(_))
        ));
        assert!(matches!(
            reorder_strips_jpeg_with_limits(&data, 2, 0, None, &ImageLimits::DESKTOP),
            Err(ImageError::InvalidArgument(_))
        ));
        assert!(matches!(
            reorder_strips_jpeg_with_limits(&data, 2, 101, None, &ImageLimits::DESKTOP),
            Err(ImageError::InvalidArgument(_))
        ));
        assert!(matches!(
            reorder_strips_jpeg_with_limits(&data, 257, 80, None, &ImageLimits::DESKTOP),
            Err(ImageError::InvalidArgument(_))
        ));
    }
}
