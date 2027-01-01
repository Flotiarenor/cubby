use std::fmt;

use aws_lc_rs::digest::{Context, SHA256};
use serde_json::Value;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CanonicalError(pub String);

impl fmt::Display for CanonicalError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for CanonicalError {}

pub fn sha256(data: &[u8]) -> [u8; 32] {
    let mut ctx = Context::new(&SHA256);
    ctx.update(data);
    let digest = ctx.finish();
    let mut out = [0u8; 32];
    out.copy_from_slice(digest.as_ref());
    out
}

pub fn sha256_concat(parts: &[&[u8]]) -> [u8; 32] {
    let mut ctx = Context::new(&SHA256);
    for part in parts {
        ctx.update(part);
    }
    let digest = ctx.finish();
    let mut out = [0u8; 32];
    out.copy_from_slice(digest.as_ref());
    out
}

pub fn hex_encode(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &byte in bytes {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 0x0f) as usize] as char);
    }
    out
}

pub fn hex_decode_32(text: &str) -> Result<[u8; 32], CanonicalError> {
    if text.len() != 64 {
        return Err(CanonicalError(format!(
            "expected 64 hex chars, got {}",
            text.len()
        )));
    }
    let mut out = [0u8; 32];
    for (idx, chunk) in text.as_bytes().chunks_exact(2).enumerate() {
        let hi = decode_nibble(chunk[0])?;
        let lo = decode_nibble(chunk[1])?;
        out[idx] = (hi << 4) | lo;
    }
    Ok(out)
}

fn decode_nibble(byte: u8) -> Result<u8, CanonicalError> {
    match byte {
        b'0'..=b'9' => Ok(byte - b'0'),
        b'a'..=b'f' => Ok(byte - b'a' + 10),
        b'A'..=b'F' => Ok(byte - b'A' + 10),
        _ => Err(CanonicalError(format!(
            "invalid hex character: 0x{byte:02x}"
        ))),
    }
}

/// Fingerprint of a raw decoded public key (`SHA-256(raw_pubkey_bytes)`).
pub fn fingerprint_raw_key(raw_pubkey: &[u8]) -> [u8; 32] {
    sha256(raw_pubkey)
}

pub fn fingerprint_hex(raw_pubkey: &[u8]) -> String {
    hex_encode(&fingerprint_raw_key(raw_pubkey))
}

/// Display device ID (`"dev_" + hex(SHA-256(device_key_raw))[..16]`).
pub fn device_id_from_raw_key(device_key_raw: &[u8]) -> String {
    let fp = fingerprint_hex(device_key_raw);
    format!("dev_{}", &fp[..16])
}

/// Strict canonical JSON bytes: UTF-8, lexicographically sorted object keys,
/// `separators=(',', ':')`, no floats/NaN/Infinity (integers only for numeric fields).
pub fn canonical_json_bytes(value: &Value) -> Result<Vec<u8>, CanonicalError> {
    let mut out = Vec::with_capacity(256);
    write_canonical(value, &mut out)?;
    Ok(out)
}

pub fn require_strict_int(value: &Value, field: &str) -> Result<i64, CanonicalError> {
    match value {
        Value::Bool(_) => Err(CanonicalError(format!(
            "integer field {field} must not be boolean"
        ))),
        Value::Number(num) => num
            .as_i64()
            .ok_or_else(|| CanonicalError(format!("field {field} must be a 64-bit integer"))),
        _ => Err(CanonicalError(format!("field {field} must be an integer"))),
    }
}

fn write_canonical(value: &Value, out: &mut Vec<u8>) -> Result<(), CanonicalError> {
    match value {
        Value::Null => out.extend_from_slice(b"null"),
        Value::Bool(true) => out.extend_from_slice(b"true"),
        Value::Bool(false) => out.extend_from_slice(b"false"),
        Value::Number(num) => {
            if let Some(i) = num.as_i64() {
                out.extend_from_slice(i.to_string().as_bytes());
            } else if let Some(u) = num.as_u64() {
                out.extend_from_slice(u.to_string().as_bytes());
            } else {
                return Err(CanonicalError(
                    "floating-point numbers are forbidden in canonical records".to_owned(),
                ));
            }
        }
        Value::String(text) => {
            let encoded = serde_json::to_string(text)
                .map_err(|e| CanonicalError(format!("string encode error: {e}")))?;
            out.extend_from_slice(encoded.as_bytes());
        }
        Value::Array(items) => {
            out.push(b'[');
            for (idx, item) in items.iter().enumerate() {
                if idx > 0 {
                    out.push(b',');
                }
                write_canonical(item, out)?;
            }
            out.push(b']');
        }
        Value::Object(map) => {
            // `serde_json::Map` without `preserve_order` is backed by `BTreeMap<String, Value>`,
            // which iterates in Rust `String` UTF-8 code-point order; collect & sort explicitly
            // so ordering never depends on feature flags.
            let mut entries: Vec<(&String, &Value)> = map.iter().collect();
            entries.sort_by(|(a, _), (b, _)| a.as_str().cmp(b.as_str()));
            out.push(b'{');
            for (idx, (key, val)) in entries.into_iter().enumerate() {
                if idx > 0 {
                    out.push(b',');
                }
                let encoded_key = serde_json::to_string(key)
                    .map_err(|e| CanonicalError(format!("key encode error: {e}")))?;
                out.extend_from_slice(encoded_key.as_bytes());
                out.push(b':');
                write_canonical(val, out)?;
            }
            out.push(b'}');
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn canonical_sorts_keys_preserves_utf8_and_rejects_floats() {
        let val = json!({
            "z": 1,
            "a": "我的设备",
            "nested": {"b": [true, false, null], "a": 42}
        });
        let bytes = canonical_json_bytes(&val).expect("canonical");
        assert_eq!(
            std::str::from_utf8(&bytes).expect("utf8"),
            r#"{"a":"我的设备","nested":{"a":42,"b":[true,false,null]},"z":1}"#
        );

        let float_val = json!({"x": 1.5});
        assert!(canonical_json_bytes(&float_val).is_err());
        assert!(require_strict_int(&json!(true), "version").is_err());
        assert_eq!(require_strict_int(&json!(7), "version").expect("int"), 7);
    }
}
