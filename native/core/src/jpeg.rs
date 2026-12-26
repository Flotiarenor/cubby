//! 基线 JPEG 编码（4:4:4、顺序 DCT、标准 Huffman 表）。
//!
//! 为什么自己写而不引第三方 crate：抽帧公共路径只需要"把 RGB 帧按 `quality` 编成
//! JPEG"这一件事，自写实现不增加 crate 许可面（libjpeg 系编码器通常带 IJG 许可）；
//! 协议 v1 不要求渐进式、色度抽样或 restart marker。解码器实现只负责产出 RGB8 像素，
//! 编码、缩放与上限校验统一走这里与 `frame`。

use crate::error::{ErrorCode, KernelError, KernelResult};

/// 自然序 → 之字形序的索引表（第 k 个之字形系数对应的自然序下标）。
const ZIGZAG: [usize; 64] = [
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20,
    13, 6, 7, 14, 21, 28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59,
    52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63,
];

/// ITU-T T.81 表 K.1 的亮度量化表（自然序）。
const LUMA_QUANT_BASE: [u8; 64] = [
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113,
    92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99,
];

/// ITU-T T.81 表 K.2 的色度量化表（自然序）。
const CHROMA_QUANT_BASE: [u8; 64] = [
    17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99, 24, 26, 56, 99, 99, 99, 99, 99,
    47, 66, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99,
];

const DC_LUMA_BITS: [u8; 16] = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0];
const DC_LUMA_VALS: [u8; 12] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];
const DC_CHROMA_BITS: [u8; 16] = [0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0];
const DC_CHROMA_VALS: [u8; 12] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];

const AC_LUMA_BITS: [u8; 16] = [0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 125];
const AC_LUMA_VALS: [u8; 162] = [
    0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12, 0x21, 0x31, 0x41, 0x06, 0x13, 0x51, 0x61, 0x07,
    0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xa1, 0x08, 0x23, 0x42, 0xb1, 0xc1, 0x15, 0x52, 0xd1, 0xf0,
    0x24, 0x33, 0x62, 0x72, 0x82, 0x09, 0x0a, 0x16, 0x17, 0x18, 0x19, 0x1a, 0x25, 0x26, 0x27, 0x28,
    0x29, 0x2a, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3a, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49,
    0x4a, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5a, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
    0x6a, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7a, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
    0x8a, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9a, 0xa2, 0xa3, 0xa4, 0xa5, 0xa6, 0xa7,
    0xa8, 0xa9, 0xaa, 0xb2, 0xb3, 0xb4, 0xb5, 0xb6, 0xb7, 0xb8, 0xb9, 0xba, 0xc2, 0xc3, 0xc4, 0xc5,
    0xc6, 0xc7, 0xc8, 0xc9, 0xca, 0xd2, 0xd3, 0xd4, 0xd5, 0xd6, 0xd7, 0xd8, 0xd9, 0xda, 0xe1, 0xe2,
    0xe3, 0xe4, 0xe5, 0xe6, 0xe7, 0xe8, 0xe9, 0xea, 0xf1, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7, 0xf8,
    0xf9, 0xfa,
];

const AC_CHROMA_BITS: [u8; 16] = [0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 119];
const AC_CHROMA_VALS: [u8; 162] = [
    0x00, 0x01, 0x02, 0x03, 0x11, 0x04, 0x05, 0x21, 0x31, 0x06, 0x12, 0x41, 0x51, 0x07, 0x61, 0x71,
    0x13, 0x22, 0x32, 0x81, 0x08, 0x14, 0x42, 0x91, 0xa1, 0xb1, 0xc1, 0x09, 0x23, 0x33, 0x52, 0xf0,
    0x15, 0x62, 0x72, 0xd1, 0x0a, 0x16, 0x24, 0x34, 0xe1, 0x25, 0xf1, 0x17, 0x18, 0x19, 0x1a, 0x26,
    0x27, 0x28, 0x29, 0x2a, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3a, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48,
    0x49, 0x4a, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5a, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68,
    0x69, 0x6a, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7a, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87,
    0x88, 0x89, 0x8a, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9a, 0xa2, 0xa3, 0xa4, 0xa5,
    0xa6, 0xa7, 0xa8, 0xa9, 0xaa, 0xb2, 0xb3, 0xb4, 0xb5, 0xb6, 0xb7, 0xb8, 0xb9, 0xba, 0xc2, 0xc3,
    0xc4, 0xc5, 0xc6, 0xc7, 0xc8, 0xc9, 0xca, 0xd2, 0xd3, 0xd4, 0xd5, 0xd6, 0xd7, 0xd8, 0xd9, 0xda,
    0xe2, 0xe3, 0xe4, 0xe5, 0xe6, 0xe7, 0xe8, 0xe9, 0xea, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7, 0xf8,
    0xf9, 0xfa,
];

struct HuffTable {
    codes: [u16; 256],
    sizes: [u8; 256],
}

impl HuffTable {
    fn build(bits: &[u8; 16], values: &[u8]) -> Self {
        let mut codes = [0u16; 256];
        let mut sizes = [0u8; 256];
        let mut code: u32 = 0;
        let mut index = 0usize;
        for (position, &count) in bits.iter().enumerate() {
            let length = (position + 1) as u8;
            for _ in 0..count {
                let symbol = values[index] as usize;
                sizes[symbol] = length;
                codes[symbol] = code as u16;
                code += 1;
                index += 1;
            }
            code <<= 1;
        }
        Self { codes, sizes }
    }

    fn write(&self, writer: &mut BitWriter, symbol: u8) {
        let symbol = symbol as usize;
        let size = self.sizes[symbol];
        debug_assert!(size != 0, "huffman symbol {symbol:#04x} has no code");
        writer.write_bits(self.codes[symbol] as u32, size);
    }
}

struct BitWriter {
    out: Vec<u8>,
    acc: u32,
    nbits: u8,
}

impl BitWriter {
    fn new() -> Self {
        Self {
            out: Vec::new(),
            acc: 0,
            nbits: 0,
        }
    }

    fn write_bits(&mut self, value: u32, len: u8) {
        if len == 0 {
            return;
        }
        self.acc = (self.acc << len) | (value & ((1u32 << len) - 1));
        self.nbits += len;
        while self.nbits >= 8 {
            self.nbits -= 8;
            let byte = ((self.acc >> self.nbits) & 0xFF) as u8;
            self.out.push(byte);
            if byte == 0xFF {
                self.out.push(0x00);
            }
        }
    }

    fn finish(mut self) -> Vec<u8> {
        if self.nbits > 0 {
            let pad = 8 - self.nbits;
            self.write_bits((1u32 << pad) - 1, pad);
        }
        self.out
    }
}

fn scaled_quant(base: &[u8; 64], quality: u8) -> [i32; 64] {
    let rounded = u32::from(quality.clamp(1, 100));
    let scale = if rounded < 50 {
        5000 / rounded
    } else {
        200 - rounded * 2
    };
    let mut out = [0i32; 64];
    for (index, &value) in base.iter().enumerate() {
        let scaled = (u32::from(value) * scale + 50) / 100;
        out[index] = i32::from(scaled.clamp(1, 255) as u8);
    }
    out
}

fn write_u16(out: &mut Vec<u8>, value: u16) {
    out.push((value >> 8) as u8);
    out.push((value & 0xFF) as u8);
}

#[allow(clippy::too_many_arguments)]
fn dct_quantize(
    rgb: &[u8],
    width: usize,
    height: usize,
    block_x: usize,
    block_y: usize,
    quant: &[i32; 64],
    cos: &[[f64; 8]; 8],
    component: u8,
) -> [i32; 64] {
    let mut samples = [0f64; 64];
    for (row, samples_row) in samples.chunks_exact_mut(8).enumerate() {
        let y = (block_y + row).min(height - 1);
        for (col, sample) in samples_row.iter_mut().enumerate() {
            let x = (block_x + col).min(width - 1);
            let offset = (y * width + x) * 3;
            let r = f64::from(rgb[offset]);
            let g = f64::from(rgb[offset + 1]);
            let b = f64::from(rgb[offset + 2]);
            let value = match component {
                0 => 0.299 * r + 0.587 * g + 0.114 * b - 128.0,
                1 => -0.168_736 * r - 0.331_264 * g + 0.5 * b,
                _ => 0.5 * r - 0.418_688 * g - 0.081_312 * b,
            };
            *sample = value;
        }
    }
    let mut temp = [0f64; 64];
    for y in 0..8 {
        for u in 0..8 {
            let mut sum = 0.0;
            for x in 0..8 {
                sum += samples[y * 8 + x] * cos[u][x];
            }
            temp[u * 8 + y] = sum;
        }
    }
    let mut out = [0i32; 64];
    for (v, cos_v) in cos.iter().enumerate() {
        for u in 0..8 {
            let mut sum = 0.0;
            for y in 0..8 {
                sum += temp[u * 8 + y] * cos_v[y];
            }
            let cu = if u == 0 {
                std::f64::consts::FRAC_1_SQRT_2
            } else {
                1.0
            };
            let cv = if v == 0 {
                std::f64::consts::FRAC_1_SQRT_2
            } else {
                1.0
            };
            let coefficient = 0.25 * cu * cv * sum;
            // 自然序下标是 `行 = 垂直频率 v`、`列 = 水平频率 u`，不能写反。
            let natural = v * 8 + u;
            let quantized = (coefficient / f64::from(quant[natural])).round();
            out[natural] = quantized.clamp(-32768.0, 32767.0) as i32;
        }
    }
    out
}

fn magnitude(value: i32) -> (u8, u32) {
    if value == 0 {
        return (0, 0);
    }
    let magnitude = value.unsigned_abs();
    let size = (32 - magnitude.leading_zeros()) as u8;
    let bits = if value < 0 {
        (i64::from(value) + (1i64 << size) - 1) as u32
    } else {
        value as u32
    };
    (size, bits)
}

fn write_block(
    writer: &mut BitWriter,
    coefficients: &[i32; 64],
    previous_dc: &mut i32,
    dc: &HuffTable,
    ac: &HuffTable,
) {
    let difference = coefficients[0] - *previous_dc;
    *previous_dc = coefficients[0];
    let (size, bits) = magnitude(difference);
    dc.write(writer, size);
    if size > 0 {
        writer.write_bits(bits, size);
    }
    let mut run = 0u8;
    for &index in &ZIGZAG[1..] {
        let value = coefficients[index];
        if value == 0 {
            run += 1;
            if run == 16 {
                ac.write(writer, 0xF0);
                run = 0;
            }
            continue;
        }
        let (size, bits) = magnitude(value);
        ac.write(writer, (run << 4) | size);
        writer.write_bits(bits, size);
        run = 0;
    }
    if run > 0 {
        ac.write(writer, 0x00);
    }
}

fn build_cos() -> [[f64; 8]; 8] {
    let mut table = [[0f64; 8]; 8];
    for (u, row) in table.iter_mut().enumerate() {
        for (x, cell) in row.iter_mut().enumerate() {
            *cell = (((2 * x + 1) as f64) * (u as f64) * std::f64::consts::PI / 16.0).cos();
        }
    }
    table
}

/// 把 RGB8 像素编码为基线 JPEG。`quality` 取 1–100（数值越大质量越高）。
///
/// 调用前须保证 `rgb.len() == width * height * 3` 且宽高在 1–8192 之间；本函数再做一次
/// 防御性校验，违反时返回 `internal` / `too_large` 而不是 panic。
pub fn encode_rgb(rgb: &[u8], width: u32, height: u32, quality: u8) -> KernelResult<Vec<u8>> {
    let expected = (width as usize)
        .checked_mul(height as usize)
        .and_then(|pixels| pixels.checked_mul(3))
        .ok_or_else(|| KernelError::new(ErrorCode::TooLarge, "frame dimensions overflow"))?;
    if width == 0 || height == 0 || width > u16::MAX as u32 || height > u16::MAX as u32 {
        return Err(KernelError::internal(
            "JPEG dimensions must be within 1..=65535",
        ));
    }
    if rgb.len() != expected {
        return Err(KernelError::internal(
            "JPEG input buffer does not match the dimensions",
        ));
    }

    let luma_quant = scaled_quant(&LUMA_QUANT_BASE, quality);
    let chroma_quant = scaled_quant(&CHROMA_QUANT_BASE, quality);
    let dc_luma = HuffTable::build(&DC_LUMA_BITS, &DC_LUMA_VALS);
    let ac_luma = HuffTable::build(&AC_LUMA_BITS, &AC_LUMA_VALS);
    let dc_chroma = HuffTable::build(&DC_CHROMA_BITS, &DC_CHROMA_VALS);
    let ac_chroma = HuffTable::build(&AC_CHROMA_BITS, &AC_CHROMA_VALS);
    let cos = build_cos();

    let mut out: Vec<u8> = Vec::with_capacity(1024 + (expected / 8).min(1 << 20));
    out.extend_from_slice(&[0xFF, 0xD8]);
    // APP0 JFIF 1.1，无密度单位、1x1 像素密度、无缩略图
    out.extend_from_slice(&[0xFF, 0xE0, 0x00, 0x10]);
    out.extend_from_slice(b"JFIF\0");
    out.extend_from_slice(&[0x01, 0x01, 0x00, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00]);
    for (id, quant) in [(0u8, &luma_quant), (1u8, &chroma_quant)] {
        out.extend_from_slice(&[0xFF, 0xDB, 0x00, 0x43, id]);
        for &index in &ZIGZAG {
            out.push(quant[index] as u8);
        }
    }
    // SOF0：8 位精度、3 分量、全部 1x1 抽样、量化表 0/1/1
    out.extend_from_slice(&[0xFF, 0xC0, 0x00, 0x11, 0x08]);
    write_u16(&mut out, height as u16);
    write_u16(&mut out, width as u16);
    out.extend_from_slice(&[0x03, 0x01, 0x11, 0x00, 0x02, 0x11, 0x01, 0x03, 0x11, 0x01]);
    for (class_id, bits, values) in [
        (0x00u8, &DC_LUMA_BITS, &DC_LUMA_VALS[..]),
        (0x10u8, &AC_LUMA_BITS, &AC_LUMA_VALS[..]),
        (0x01u8, &DC_CHROMA_BITS, &DC_CHROMA_VALS[..]),
        (0x11u8, &AC_CHROMA_BITS, &AC_CHROMA_VALS[..]),
    ] {
        out.extend_from_slice(&[0xFF, 0xC4]);
        write_u16(&mut out, (2 + 1 + 16 + values.len()) as u16);
        out.push(class_id);
        out.extend_from_slice(bits);
        out.extend_from_slice(values);
    }
    // SOS：3 分量、DC/AC 表 0/1/1、Ss=0、Se=63、Ah/Al=0
    out.extend_from_slice(&[
        0xFF, 0xDA, 0x00, 0x0C, 0x03, 0x01, 0x00, 0x02, 0x11, 0x03, 0x11, 0x00, 0x3F, 0x00,
    ]);

    let mut writer = BitWriter::new();
    let mut previous_y = 0i32;
    let mut previous_cb = 0i32;
    let mut previous_cr = 0i32;
    let width_usize = width as usize;
    let height_usize = height as usize;
    let mut block_y = 0usize;
    while block_y < height_usize {
        let mut block_x = 0usize;
        while block_x < width_usize {
            let y = dct_quantize(
                rgb,
                width_usize,
                height_usize,
                block_x,
                block_y,
                &luma_quant,
                &cos,
                0,
            );
            write_block(&mut writer, &y, &mut previous_y, &dc_luma, &ac_luma);
            let cb = dct_quantize(
                rgb,
                width_usize,
                height_usize,
                block_x,
                block_y,
                &chroma_quant,
                &cos,
                1,
            );
            write_block(&mut writer, &cb, &mut previous_cb, &dc_chroma, &ac_chroma);
            let cr = dct_quantize(
                rgb,
                width_usize,
                height_usize,
                block_x,
                block_y,
                &chroma_quant,
                &cos,
                2,
            );
            write_block(&mut writer, &cr, &mut previous_cr, &dc_chroma, &ac_chroma);
            block_x += 8;
        }
        block_y += 8;
    }
    out.extend_from_slice(&writer.finish());
    out.extend_from_slice(&[0xFF, 0xD9]);
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn solid(width: usize, height: usize, rgb: [u8; 3]) -> Vec<u8> {
        let mut data = Vec::with_capacity(width * height * 3);
        for _ in 0..width * height {
            data.extend_from_slice(&rgb);
        }
        data
    }

    fn find_marker(jpeg: &[u8], marker: u8) -> Option<usize> {
        jpeg.windows(2).position(|window| window == [0xFF, marker])
    }

    #[test]
    fn horizontal_frequencies_stay_in_row_zero() {
        // 只在水平方向变化（左右两种常量）的 8×8 块：DCT 结果只应有 v=0（自然序第 0 行）
        // 的系数；若 u/v 下标写反，垂直方向会出现非零系数，解码后每个 8×8 块会呈现
        // 转置型花屏。真实视频对比暴露过这个错误，保留该回归用例。
        let mut rgb = Vec::with_capacity(8 * 8 * 3);
        for _y in 0..8 {
            for x in 0..8 {
                let value = if x < 4 { 0u8 } else { 255u8 };
                rgb.extend_from_slice(&[value, value, value]);
            }
        }
        let quant = scaled_quant(&LUMA_QUANT_BASE, 100);
        let cos = build_cos();
        let coefficients = dct_quantize(&rgb, 8, 8, 0, 0, &quant, &cos, 0);
        assert!(
            coefficients[1..8].iter().any(|&value| value != 0),
            "expected horizontal frequencies in the first row: {coefficients:?}"
        );
        for v in 1..8 {
            for u in 0..8 {
                assert_eq!(
                    coefficients[v * 8 + u],
                    0,
                    "unexpected vertical frequency at v={v}, u={u}: {coefficients:?}"
                );
            }
        }
    }

    #[test]
    fn encodes_soi_sof0_and_eoi_with_the_requested_dimensions() {
        let rgb = solid(13, 7, [200, 100, 50]);
        let jpeg = encode_rgb(&rgb, 13, 7, 90).expect("encode");
        assert_eq!(&jpeg[..2], &[0xFF, 0xD8]);
        assert_eq!(&jpeg[jpeg.len() - 2..], &[0xFF, 0xD9]);
        let sof = find_marker(&jpeg, 0xC0).expect("SOF0 marker");
        assert_eq!(jpeg[sof + 2..sof + 4], [0x00, 0x11]);
        assert_eq!(jpeg[sof + 4], 8);
        assert_eq!(u16::from_be_bytes([jpeg[sof + 5], jpeg[sof + 6]]), 7);
        assert_eq!(u16::from_be_bytes([jpeg[sof + 7], jpeg[sof + 8]]), 13);
        assert_eq!(jpeg[sof + 9], 3);
        assert!(find_marker(&jpeg, 0xDA).is_some(), "SOS marker");
        assert!(find_marker(&jpeg, 0xDB).is_some(), "DQT marker");
        assert!(find_marker(&jpeg, 0xC4).is_some(), "DHT marker");
        assert!(jpeg.contains(&0xFF));
    }

    #[test]
    fn single_pixel_and_wide_images_encode() {
        let one = encode_rgb(&[255, 255, 255], 1, 1, 94).unwrap();
        assert_eq!(&one[..2], &[0xFF, 0xD8]);
        assert_eq!(&one[one.len() - 2..], &[0xFF, 0xD9]);
        let wide = solid(17, 3, [10, 200, 30]);
        let jpeg = encode_rgb(&wide, 17, 3, 50).unwrap();
        let sof = find_marker(&jpeg, 0xC0).unwrap();
        assert_eq!(u16::from_be_bytes([jpeg[sof + 7], jpeg[sof + 8]]), 17);
        assert_eq!(u16::from_be_bytes([jpeg[sof + 5], jpeg[sof + 6]]), 3);
    }

    #[test]
    fn lower_quality_makes_smaller_files_for_noisy_input() {
        let mut rgb = Vec::with_capacity(64 * 64 * 3);
        let mut state: u32 = 0x1234_5678;
        for _ in 0..64 * 64 {
            state = state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            rgb.push((state >> 24) as u8);
            rgb.push((state >> 16) as u8);
            rgb.push((state >> 8) as u8);
        }
        let high = encode_rgb(&rgb, 64, 64, 95).unwrap();
        let low = encode_rgb(&rgb, 64, 64, 20).unwrap();
        assert!(
            low.len() < high.len(),
            "low={} high={}",
            low.len(),
            high.len()
        );
    }

    #[test]
    fn rejects_mismatched_buffers_and_oversized_dimensions() {
        let error = encode_rgb(&[0, 0, 0], 2, 2, 90).unwrap_err();
        assert_eq!(error.code, ErrorCode::Internal);
        let error = encode_rgb(&[0, 0, 0], 70_000, 1, 90).unwrap_err();
        assert_eq!(error.code, ErrorCode::Internal);
    }
}
