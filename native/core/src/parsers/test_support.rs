//! 解析器测试共用的合成片段（只在 `cfg(test)` 下编译）。

/// 构造一个 APEv2 标签（条目 + 32 字节页脚），供 `.ape` / `.wv` 的用例拼接在文件末尾。
pub(crate) fn apev2_tag(entries: &[(&str, &str)]) -> Vec<u8> {
    let mut items: Vec<u8> = Vec::new();
    for (key, value) in entries {
        items.extend_from_slice(&(value.len() as u32).to_le_bytes());
        items.extend_from_slice(&0u32.to_le_bytes()); // item_flags：文本
        items.extend_from_slice(key.as_bytes());
        items.push(0);
        items.extend_from_slice(value.as_bytes());
    }
    let mut out = items.clone();
    out.extend_from_slice(b"APETAGEX");
    out.extend_from_slice(&2000u32.to_le_bytes()); // version
    out.extend_from_slice(&((items.len() + 32) as u32).to_le_bytes()); // tag size（含页脚）
    out.extend_from_slice(&(entries.len() as u32).to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes()); // flags：无页头
    out.extend_from_slice(&[0u8; 8]);
    out
}
