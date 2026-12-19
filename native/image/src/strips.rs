//! 漫画条带重排：把纵向切成 `num_segments` 段的图按参考算法倒序拼回，再编码 JPEG。

use crate::error::{ImageError, ImageResult};
use crate::limits::{check_dimensions, check_output_size};

/// 条带重排保持原始漫画编码行为：4:4:4、baseline、标准 Huffman。
/// 缩略图专用的 `jpeg-encoder`（4:2:0 + optimized Huffman）不得用于这里。
fn encode_strip_jpeg(rgb: &[u8], width: u32, height: u32, quality: u8) -> ImageResult<Vec<u8>> {
    let mut output = Vec::new();
    let mut encoder =
        image::codecs::jpeg::JpegEncoder::new_with_quality(&mut output, quality.clamp(1, 100));
    encoder.encode(rgb, width, height, image::ExtendedColorType::Rgb8)?;
    Ok(output)
}

/// 解码图像字节，按条带公式重排 RGB 行，编码 JPEG（quality 1–100）。
pub fn reorder_strips_jpeg(data: &[u8], num_segments: u32, quality: u8) -> ImageResult<Vec<u8>> {
    let image =
        image::load_from_memory(data).map_err(|error| ImageError::Decode(error.to_string()))?;
    let rgb = image.to_rgb8();
    let (width, height) = rgb.dimensions();
    check_dimensions(width, height)?;
    let reordered = reorder_rgb_rows(rgb.as_raw(), width, height, num_segments)?;
    let encoded = encode_strip_jpeg(&reordered, width, height, quality)?;
    check_output_size(encoded.len())?;
    Ok(encoded)
}

/// 纯行重排：与 `jm_mini.decode` 的条带取整公式一致（`num == 0` 原样返回）。
pub fn reorder_rgb_rows(
    data: &[u8],
    width: u32,
    height: u32,
    num_segments: u32,
) -> ImageResult<Vec<u8>> {
    check_dimensions(width, height)?;
    let stride = width as usize * 3;
    let row_count = height as usize;
    if data.len() != stride * row_count {
        return Err(ImageError::Decode(format!(
            "RGB buffer is {} bytes, expected {}",
            data.len(),
            stride * row_count
        )));
    }
    let segments = num_segments as usize;
    if segments <= 1 {
        return Ok(data.to_vec());
    }
    let base = row_count / segments;
    let over = row_count % segments;
    if base == 0 {
        return Err(ImageError::Decode(format!(
            "cannot split {height} rows into {segments} segments"
        )));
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
}
