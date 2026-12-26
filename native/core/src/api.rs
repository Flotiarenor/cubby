//! 协议方法的业务处理（`capabilities` / `parse_audio` / `probe_video` / `extract_cover` /
//! `extract_frame` / `image_thumbnail`）。
//!
//! `cancel` 与 `shutdown` 是进程级方法，由 `native/cli` 的协议循环拦截处理；若走到这里
//! 返回 `internal`（说明传输层漏了路由）。`unknown_method` 只表示方法不在 `methods` 列表。
//! 输入校验顺序：路径形态与参数（`bad_request`）→ 能力/格式判定 → 文件（`not_found` /
//! `not_a_file` / `too_large`）→ 解析或解码。

use std::path::Path;
use std::sync::Arc;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde_json::{Map, Value};

use crate::cancel::CancelToken;
use crate::capabilities;
use crate::decoder::{DecodeContext, DecoderRegistry, EncodedFrame};
use crate::error::{ErrorCode, KernelError, KernelResult};
use crate::frame::finalize_frame;
use crate::limits::{
    DEFAULT_FRAME_QUALITY, DEFAULT_FRAME_WIDTH, DEFAULT_IMAGE_THUMBNAIL_MAX_SIZE,
    DEFAULT_IMAGE_THUMBNAIL_QUALITY, MAX_AUDIO_FILE_BYTES, MAX_COVER_BYTES, MAX_FRAME_QUALITY,
    MAX_FRAME_WIDTH, MAX_IMAGE_FILE_BYTES, MAX_IMAGE_THUMBNAIL_MAX_SIZE,
    MAX_IMAGE_THUMBNAIL_QUALITY, MAX_SEEKS, MAX_VIDEO_FILE_BYTES, MIN_FRAME_QUALITY,
    MIN_IMAGE_THUMBNAIL_QUALITY,
};
use crate::parsers::{self, AudioProbe, VideoProbe, extension_of};
use crate::path_guard::{OpenedFile, open_media, open_path_for};
use crate::protocol::{Request, Response};

/// 由协议循环直接处理、不进入本模块的进程级方法。
pub const PROCESS_METHODS: &[&str] = &["cancel", "shutdown"];

/// 处理一条已通过信封校验的请求。
pub fn handle_request(
    request: &Request,
    registry: &DecoderRegistry,
    cancel: &CancelToken,
) -> Response {
    match handle_method(request, registry, cancel) {
        Ok(result) => Response::ok(request.id, result),
        Err(error) => Response::error(request.id, error),
    }
}

fn handle_method(
    request: &Request,
    registry: &DecoderRegistry,
    cancel: &CancelToken,
) -> KernelResult<Value> {
    match request.method.as_str() {
        "capabilities" => Ok(capabilities::capabilities_payload(registry)),
        "parse_audio" => handle_parse_audio(&request.params, cancel),
        "probe_video" => handle_probe_video(&request.params, cancel),
        "extract_cover" => handle_extract_cover(&request.params, cancel),
        "extract_frame" => handle_extract_frame(&request.params, registry, cancel),
        "image_thumbnail" => handle_image_thumbnail(&request.params, cancel),
        "cancel" | "shutdown" => Err(KernelError::internal(
            "process-level method must be routed by the protocol loop",
        )),
        other => Err(KernelError::new(
            ErrorCode::UnknownMethod,
            format!("unknown method {other:?}"),
        )),
    }
}

fn unsupported(operation: &str, ext: &str) -> KernelError {
    KernelError::new(
        ErrorCode::UnsupportedFormat,
        format!("{operation} is not declared for extension {ext:?}"),
    )
}

fn params_object(params: &Value) -> KernelResult<&Map<String, Value>> {
    params
        .as_object()
        .ok_or_else(|| KernelError::bad_request("params must be a JSON object"))
}

fn param_path(params: &Value) -> KernelResult<&str> {
    let object = params_object(params)?;
    match object.get("path") {
        Some(Value::String(path)) => Ok(path.as_str()),
        Some(_) => Err(KernelError::bad_request("params.path must be a string")),
        None => Err(KernelError::bad_request("params.path is required")),
    }
}

fn finite_or_null(value: Option<f64>) -> Value {
    match value {
        Some(number) if number.is_finite() => Value::from(number),
        _ => Value::Null,
    }
}

fn optional_string(value: Option<String>) -> Value {
    match value {
        Some(text) => Value::String(text),
        None => Value::Null,
    }
}

fn audio_probe_json(probe: AudioProbe) -> Value {
    let mut map = Map::new();
    map.insert(
        "format".to_string(),
        Value::String(probe.format.to_string()),
    );
    map.insert("title".to_string(), optional_string(probe.tags.title));
    map.insert("artist".to_string(), optional_string(probe.tags.artist));
    map.insert("album".to_string(), optional_string(probe.tags.album));
    map.insert(
        "album_artist".to_string(),
        optional_string(probe.tags.album_artist),
    );
    map.insert(
        "track".to_string(),
        probe.tags.track.map_or(Value::Null, Value::from),
    );
    map.insert("duration".to_string(), finite_or_null(probe.duration));
    map.insert("has_cover".to_string(), Value::Bool(probe.has_cover));
    Value::Object(map)
}

fn video_probe_json(probe: VideoProbe) -> Value {
    let mut map = Map::new();
    map.insert(
        "format".to_string(),
        Value::String(probe.format.to_string()),
    );
    map.insert("duration".to_string(), finite_or_null(probe.duration));
    map.insert(
        "width".to_string(),
        probe.width.map_or(Value::Null, Value::from),
    );
    map.insert(
        "height".to_string(),
        probe.height.map_or(Value::Null, Value::from),
    );
    map.insert(
        "container".to_string(),
        Value::String(probe.container.to_string()),
    );
    map.insert(
        "video_codec".to_string(),
        optional_string(probe.video_codec),
    );
    map.insert(
        "has_embedded_cover".to_string(),
        Value::Bool(probe.has_embedded_cover),
    );
    Value::Object(map)
}

fn frame_json(frame: EncodedFrame) -> Value {
    let mut map = Map::new();
    map.insert(
        "data_b64".to_string(),
        Value::String(STANDARD.encode(&frame.data)),
    );
    map.insert("mime".to_string(), Value::String(frame.mime.to_string()));
    map.insert("width".to_string(), Value::from(frame.width));
    map.insert("height".to_string(), Value::from(frame.height));
    map.insert("seek".to_string(), finite_or_null(Some(frame.seek)));
    map.insert(
        "decoder".to_string(),
        Value::String(frame.decoder.to_string()),
    );
    Value::Object(map)
}

fn handle_parse_audio(params: &Value, cancel: &CancelToken) -> KernelResult<Value> {
    cancel.check()?;
    let path = param_path(params)?;
    OpenedFile::validate_path(path)?;
    let Some(ext) = extension_of(path) else {
        return Err(unsupported("parse_audio", ""));
    };
    if !capabilities::AUDIO_EXTS.contains(&ext.as_str()) {
        return Err(unsupported("parse_audio", &ext));
    }
    let mut file = open_media(path, MAX_AUDIO_FILE_BYTES)?;
    let probe = parsers::parse_audio(&mut file, &ext, cancel)?;
    Ok(audio_probe_json(probe))
}

fn handle_probe_video(params: &Value, cancel: &CancelToken) -> KernelResult<Value> {
    cancel.check()?;
    let path = param_path(params)?;
    OpenedFile::validate_path(path)?;
    let Some(ext) = extension_of(path) else {
        return Err(unsupported("probe_video", ""));
    };
    if !capabilities::VIDEO_EXTS.contains(&ext.as_str()) {
        return Err(unsupported("probe_video", &ext));
    }
    let mut file = open_media(path, MAX_VIDEO_FILE_BYTES)?;
    let probe = parsers::probe_video(&mut file, &ext, cancel)?;
    Ok(video_probe_json(probe))
}

fn handle_extract_cover(params: &Value, cancel: &CancelToken) -> KernelResult<Value> {
    cancel.check()?;
    let path = param_path(params)?;
    OpenedFile::validate_path(path)?;
    let Some(ext) = extension_of(path) else {
        return Err(unsupported("extract_cover", ""));
    };
    if !capabilities::EMBEDDED_COVER_EXTS.contains(&ext.as_str()) {
        return Err(unsupported("extract_cover", &ext));
    }
    let max_bytes = if ext == ".mp4" || ext == ".m4a" {
        MAX_VIDEO_FILE_BYTES
    } else {
        MAX_AUDIO_FILE_BYTES
    };
    let mut file = open_media(path, max_bytes)?;
    let Some(cover) = parsers::extract_cover(&mut file, &ext, cancel)? else {
        return Ok(Value::Null);
    };
    if cover.data.len() > MAX_COVER_BYTES {
        return Err(KernelError::too_large(format!(
            "embedded cover is {} bytes, exceeds the {MAX_COVER_BYTES}-byte limit",
            cover.data.len()
        )));
    }
    let mut map = Map::new();
    map.insert(
        "data_b64".to_string(),
        Value::String(STANDARD.encode(&cover.data)),
    );
    map.insert("mime".to_string(), Value::String(cover.mime));
    Ok(Value::Object(map))
}

fn parse_image_thumbnail_max_size(params: &Value) -> KernelResult<u32> {
    let object = params_object(params)?;
    let Some(value) = object.get("max_size") else {
        return Ok(DEFAULT_IMAGE_THUMBNAIL_MAX_SIZE);
    };
    let Some(number) = value.as_u64() else {
        return Err(KernelError::bad_request(
            "params.max_size must be a positive integer",
        ));
    };
    if number == 0 || number > u64::from(MAX_IMAGE_THUMBNAIL_MAX_SIZE) {
        return Err(KernelError::bad_request(format!(
            "params.max_size {number} is outside 1..={MAX_IMAGE_THUMBNAIL_MAX_SIZE}"
        )));
    }
    Ok(number as u32)
}

fn parse_image_thumbnail_side(name: &str, value: &Value) -> KernelResult<u32> {
    let Some(number) = value.as_u64() else {
        return Err(KernelError::bad_request(format!(
            "params.{name} must be a positive integer"
        )));
    };
    if number == 0 || number > u64::from(MAX_IMAGE_THUMBNAIL_MAX_SIZE) {
        return Err(KernelError::bad_request(format!(
            "params.{name} {number} is outside 1..={MAX_IMAGE_THUMBNAIL_MAX_SIZE}"
        )));
    }
    Ok(number as u32)
}

/// `image_thumbnail` 的目标包围盒：优先 `max_width`/`max_height`（必须成对），否则用方形
/// `max_size`。
fn parse_image_thumbnail_box(params: &Value) -> KernelResult<(u32, u32)> {
    let object = params_object(params)?;
    let max_size = parse_image_thumbnail_max_size(params)?;
    match (object.get("max_width"), object.get("max_height")) {
        (None, None) => Ok((max_size, max_size)),
        (Some(width), Some(height)) => Ok((
            parse_image_thumbnail_side("max_width", width)?,
            parse_image_thumbnail_side("max_height", height)?,
        )),
        _ => Err(KernelError::bad_request(
            "params.max_width and params.max_height must be provided together",
        )),
    }
}

fn parse_image_thumbnail_quality(params: &Value) -> KernelResult<u8> {
    let object = params_object(params)?;
    let Some(value) = object.get("quality") else {
        return Ok(DEFAULT_IMAGE_THUMBNAIL_QUALITY);
    };
    let Some(number) = value.as_u64() else {
        return Err(KernelError::bad_request(
            "params.quality must be an integer",
        ));
    };
    if number < u64::from(MIN_IMAGE_THUMBNAIL_QUALITY)
        || number > u64::from(MAX_IMAGE_THUMBNAIL_QUALITY)
    {
        return Err(KernelError::bad_request(format!(
            "params.quality {number} is outside \
             {MIN_IMAGE_THUMBNAIL_QUALITY}..={MAX_IMAGE_THUMBNAIL_QUALITY}"
        )));
    }
    Ok(number as u8)
}

fn map_image_error(error: cubby_image::ImageError) -> KernelError {
    match error {
        cubby_image::ImageError::Io(error) if error.kind() == std::io::ErrorKind::NotFound => {
            KernelError::new(ErrorCode::NotFound, error.to_string())
        }
        cubby_image::ImageError::Io(error) => KernelError::io(error.to_string()),
        cubby_image::ImageError::Unsupported(message) => {
            KernelError::new(ErrorCode::UnsupportedFormat, message)
        }
        cubby_image::ImageError::Decode(message) => KernelError::parse_failed(message),
        cubby_image::ImageError::TooLarge(message) => KernelError::too_large(message),
        cubby_image::ImageError::Encode(message) => KernelError::internal(message),
        cubby_image::ImageError::InvalidArgument(message) => KernelError::bad_request(message),
        cubby_image::ImageError::Cancelled => KernelError::cancelled(),
    }
}

fn handle_image_thumbnail(params: &Value, cancel: &CancelToken) -> KernelResult<Value> {
    cancel.check()?;
    let path = param_path(params)?;
    OpenedFile::validate_path(path)?;
    let Some(ext) = extension_of(path) else {
        return Err(unsupported("image_thumbnail", ""));
    };
    if !capabilities::IMAGE_EXTS.contains(&ext.as_str()) {
        return Err(unsupported("image_thumbnail", &ext));
    }
    let (max_width, max_height) = parse_image_thumbnail_box(params)?;
    let quality = parse_image_thumbnail_quality(params)?;
    let _opened = open_media(path, MAX_IMAGE_FILE_BYTES)?;
    let cancel_callback: cubby_image::CancelCallback = {
        let cancel = cancel.clone();
        Arc::new(move || cancel.is_cancelled())
    };
    let open_path = open_path_for(path);
    let (data, mime, width, height) = cubby_image::thumbnail_with_dimensions_in_box_cancellable(
        &open_path,
        max_width,
        max_height,
        quality,
        Some(cancel_callback),
    )
    .map_err(map_image_error)?;
    let mut map = Map::new();
    map.insert(
        "data_b64".to_string(),
        Value::String(STANDARD.encode(&data)),
    );
    map.insert("mime".to_string(), Value::String(mime.to_string()));
    map.insert("width".to_string(), Value::from(width));
    map.insert("height".to_string(), Value::from(height));
    Ok(Value::Object(map))
}

fn parse_seeks(params: &Value) -> KernelResult<Vec<f64>> {
    let object = params_object(params)?;
    let Some(value) = object.get("seeks") else {
        return Err(KernelError::bad_request("params.seeks is required"));
    };
    let Some(items) = value.as_array() else {
        return Err(KernelError::bad_request(
            "params.seeks must be an array of numbers",
        ));
    };
    if items.is_empty() {
        return Err(KernelError::bad_request("params.seeks must not be empty"));
    }
    if items.len() > MAX_SEEKS {
        return Err(KernelError::bad_request(format!(
            "params.seeks has {} items, exceeds the {MAX_SEEKS}-item limit",
            items.len()
        )));
    }
    let mut seeks = Vec::with_capacity(items.len());
    for item in items {
        let Some(seconds) = item.as_f64() else {
            return Err(KernelError::bad_request(
                "params.seeks items must be numbers",
            ));
        };
        if !seconds.is_finite() || seconds < 0.0 {
            return Err(KernelError::bad_request(
                "params.seeks items must be finite and non-negative",
            ));
        }
        seeks.push(seconds);
    }
    Ok(seeks)
}

fn parse_max_width(params: &Value) -> KernelResult<u32> {
    let object = params_object(params)?;
    let Some(value) = object.get("max_width") else {
        return Ok(DEFAULT_FRAME_WIDTH);
    };
    let Some(number) = value.as_u64() else {
        return Err(KernelError::bad_request(
            "params.max_width must be a non-negative integer",
        ));
    };
    if number > u64::from(MAX_FRAME_WIDTH) {
        return Err(KernelError::bad_request(format!(
            "params.max_width {number} exceeds the {MAX_FRAME_WIDTH} limit"
        )));
    }
    Ok(number as u32)
}

fn parse_quality(params: &Value) -> KernelResult<u8> {
    let object = params_object(params)?;
    let Some(value) = object.get("quality") else {
        return Ok(DEFAULT_FRAME_QUALITY);
    };
    let Some(number) = value.as_u64() else {
        return Err(KernelError::bad_request(
            "params.quality must be an integer",
        ));
    };
    if number < u64::from(MIN_FRAME_QUALITY) || number > u64::from(MAX_FRAME_QUALITY) {
        return Err(KernelError::bad_request(format!(
            "params.quality {number} is outside {MIN_FRAME_QUALITY}..={MAX_FRAME_QUALITY}"
        )));
    }
    Ok(number as u8)
}

fn handle_extract_frame(
    params: &Value,
    registry: &DecoderRegistry,
    cancel: &CancelToken,
) -> KernelResult<Value> {
    cancel.check()?;
    let path = param_path(params)?;
    OpenedFile::validate_path(path)?;
    let seeks = parse_seeks(params)?;
    let max_width = parse_max_width(params)?;
    let quality = parse_quality(params)?;

    if !registry.has_available() {
        return Err(KernelError::new(
            ErrorCode::DecoderUnavailable,
            "no video frame decoder is available",
        ));
    }
    // 有可用解码器时先核对路径与容器，再由平台解码器自行打开媒体文件。同一容器可以
    // 有多个候选（Windows 上是 Media Foundation 之后回落 Shell 缩略图；Linux 上只有
    // GStreamer）：按注册顺序逐个解码器尝试全部 seeks，第一个产出可用帧的候选胜出。
    let _file = open_media(path, MAX_VIDEO_FILE_BYTES)?;
    let ext = extension_of(path).unwrap_or_default();
    let candidates = registry.candidates_for(&ext);
    if candidates.is_empty() {
        return Err(KernelError::new(
            ErrorCode::DecoderUnavailable,
            format!("no video frame decoder for container {ext:?}"),
        ));
    }
    let media_path = Path::new(path);
    for decoder in &candidates {
        for &seek in &seeks {
            cancel.check()?;
            let context = DecodeContext::new(media_path, max_width, quality, cancel);
            match decoder.decode_frame(&context, seek) {
                Ok(Some(raw)) => {
                    let frame = finalize_frame(raw, seek, decoder.name(), max_width, quality)?;
                    return Ok(frame_json(frame));
                }
                Ok(None) => continue,
                Err(error) if error.code == ErrorCode::FrameUnavailable => continue,
                Err(error) => return Err(error),
            }
        }
    }
    let names: Vec<&str> = candidates.iter().map(|decoder| decoder.name()).collect();
    Err(KernelError::new(
        ErrorCode::FrameUnavailable,
        format!("no usable frame from decoders {names:?} for seeks {seeks:?}"),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::capabilities;
    use crate::decoder::{RawFrame, VideoDecoder};
    use crate::error::KernelError;
    use std::sync::{Arc, Mutex};
    use std::time::Instant;

    fn request(method: &str, params: Value) -> Request {
        Request {
            id: 1,
            method: method.to_string(),
            params,
        }
    }

    fn call(method: &str, params: Value) -> Response {
        let registry = DecoderRegistry::new();
        let cancel = CancelToken::new();
        handle_request(&request(method, params), &registry, &cancel)
    }

    fn write_temp(name: &str, bytes: &[u8]) -> std::path::PathBuf {
        let mut path = std::env::temp_dir();
        path.push(format!("cubby-kernel-api-{}-{name}", std::process::id()));
        let mut file = std::fs::File::create(&path).unwrap();
        std::io::Write::write_all(&mut file, bytes).unwrap();
        path
    }

    /// 一个“形态合法但不一定存在”的绝对媒体路径；测试里用 `D:\...` 之类的 Windows 字面量
    /// 会在 Linux 上被路径校验判成相对路径，所以统一从临时目录拼绝对路径。
    fn absolute_media_path(name: &str) -> String {
        std::env::temp_dir()
            .join("cubby-kernel-media")
            .join(name)
            .to_string_lossy()
            .into_owned()
    }

    fn minimal_wav() -> Vec<u8> {
        let mut body = b"WAVE".to_vec();
        let mut fmt = Vec::new();
        fmt.extend_from_slice(&1u16.to_le_bytes());
        fmt.extend_from_slice(&1u16.to_le_bytes());
        fmt.extend_from_slice(&8000u32.to_le_bytes());
        fmt.extend_from_slice(&16000u32.to_le_bytes());
        fmt.extend_from_slice(&2u16.to_le_bytes());
        fmt.extend_from_slice(&16u16.to_le_bytes());
        body.extend_from_slice(b"fmt ");
        body.extend_from_slice(&(fmt.len() as u32).to_le_bytes());
        body.extend_from_slice(&fmt);
        body.extend_from_slice(b"data");
        body.extend_from_slice(&1600u32.to_le_bytes());
        body.extend_from_slice(&[0u8; 1600]);
        let mut out = b"RIFF".to_vec();
        out.extend_from_slice(&((body.len() + 4) as u32).to_le_bytes());
        out.extend_from_slice(&body);
        out
    }

    fn minimal_mp3_with_cover() -> Vec<u8> {
        let png = [0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 5, 6, 7];
        let mut apic_payload = vec![
            0u8, b'i', b'm', b'a', b'g', b'e', b'/', b'p', b'n', b'g', 0, 3, 0,
        ];
        apic_payload.extend_from_slice(&png);
        let mut frame = b"APIC".to_vec();
        frame.extend_from_slice(&(apic_payload.len() as u32).to_be_bytes());
        frame.extend_from_slice(&[0, 0]);
        frame.extend_from_slice(&apic_payload);
        let size = frame.len() as u32;
        let mut out = vec![b'I', b'D', b'3', 3, 0, 0];
        out.extend_from_slice(&[
            ((size >> 21) & 0x7F) as u8,
            ((size >> 14) & 0x7F) as u8,
            ((size >> 7) & 0x7F) as u8,
            (size & 0x7F) as u8,
        ]);
        out.extend_from_slice(&frame);
        for _ in 0..2 {
            let mut mpeg = vec![0u8; 417];
            mpeg[..4].copy_from_slice(&[0xFF, 0xFB, 0x90, 0x00]);
            out.extend_from_slice(&mpeg);
        }
        out
    }

    #[test]
    fn capabilities_result_matches_hello_without_event() {
        let response = call("capabilities", Value::Object(Map::new()));
        let result = response_ok(&response);
        assert_eq!(result["protocol"], 1);
        assert_eq!(
            result["methods"],
            serde_json::to_value(capabilities::METHODS).unwrap()
        );
        assert_eq!(
            result["capabilities"]["decoders"]["video_frame"],
            Value::Array(vec![])
        );
    }

    #[test]
    fn parse_audio_rejects_bad_paths_and_unsupported_extensions() {
        let error = call("parse_audio", serde_json::json!({"path": "relative/a.mp3"}));
        assert_eq!(response_error(&error).code, ErrorCode::BadRequest);
        let error = call("parse_audio", serde_json::json!({"path": ""}));
        assert_eq!(response_error(&error).code, ErrorCode::BadRequest);
        let error = call(
            "parse_audio",
            serde_json::json!({"path": absolute_media_path("a.aiff")}),
        );
        assert_eq!(response_error(&error).code, ErrorCode::UnsupportedFormat);
        let error = call(
            "parse_audio",
            serde_json::json!({"path": absolute_media_path("missing.mp3")}),
        );
        assert_eq!(response_error(&error).code, ErrorCode::NotFound);
        let error = call("parse_audio", serde_json::json!({}));
        assert_eq!(response_error(&error).code, ErrorCode::BadRequest);
    }

    fn response_error(response: &Response) -> &KernelError {
        match &response.body {
            crate::protocol::ResponseBody::Err(error) => error,
            crate::protocol::ResponseBody::Ok(result) => panic!("unexpected ok: {result}"),
        }
    }

    fn response_ok(response: &Response) -> &Value {
        match &response.body {
            crate::protocol::ResponseBody::Ok(result) => result,
            crate::protocol::ResponseBody::Err(error) => panic!("unexpected error: {error}"),
        }
    }

    #[test]
    fn parse_audio_returns_the_frozen_field_shape() {
        let wav = minimal_wav();
        let path = write_temp("shape.wav", &wav);
        let response = call(
            "parse_audio",
            serde_json::json!({"path": path.to_string_lossy()}),
        );
        let result = response_ok(&response);
        assert_eq!(result["format"], "wav");
        assert_eq!(result["title"], Value::Null);
        assert_eq!(result["artist"], Value::Null);
        assert_eq!(result["album"], Value::Null);
        assert_eq!(result["album_artist"], Value::Null);
        assert_eq!(result["track"], Value::Null);
        assert_eq!(result["duration"], 0.1);
        assert_eq!(result["has_cover"], false);
        let keys: Vec<&String> = result.as_object().unwrap().keys().collect();
        assert_eq!(keys.len(), 8);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn extract_cover_returns_base64_payload_or_null() {
        let mp3 = minimal_mp3_with_cover();
        let path = write_temp("cover.mp3", &mp3);
        let response = call(
            "extract_cover",
            serde_json::json!({"path": path.to_string_lossy()}),
        );
        let result = response_ok(&response);
        assert_eq!(result["mime"], "image/png");
        let encoded = result["data_b64"].as_str().unwrap();
        let decoded = STANDARD.decode(encoded).unwrap();
        assert_eq!(
            decoded,
            vec![0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A, 5, 6, 7]
        );
        let _ = std::fs::remove_file(&path);

        let wav = minimal_wav();
        let path = write_temp("nocover.wav", &wav);
        let error = call(
            "extract_cover",
            serde_json::json!({"path": path.to_string_lossy()}),
        );
        assert_eq!(response_error(&error).code, ErrorCode::UnsupportedFormat);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn unknown_method_and_process_methods_are_reported() {
        let error = call("nope", Value::Object(Map::new()));
        assert_eq!(response_error(&error).code, ErrorCode::UnknownMethod);
        for method in PROCESS_METHODS {
            let error = call(method, Value::Object(Map::new()));
            assert_eq!(response_error(&error).code, ErrorCode::Internal, "{method}");
        }
    }

    #[test]
    fn extract_frame_validates_params_before_availability() {
        let media = absolute_media_path("a.mp4");
        let base = serde_json::json!({"path": &media, "seeks": [1.0]});
        let registry = DecoderRegistry::new();
        let cancel = CancelToken::new();
        let error = response_error(&handle_request(
            &request("extract_frame", base),
            &registry,
            &cancel,
        ))
        .code;
        assert_eq!(error, ErrorCode::DecoderUnavailable);
        for (params, label) in [
            (serde_json::json!({"path": &media}), "missing seeks"),
            (
                serde_json::json!({"path": &media, "seeks": []}),
                "empty seeks",
            ),
            (
                serde_json::json!({"path": &media, "seeks": [-1.0]}),
                "negative seek",
            ),
            (
                serde_json::json!({"path": &media, "seeks": ["1"]}),
                "string seek",
            ),
            (
                serde_json::json!({"path": &media, "seeks": [1,2,3,4,5,6,7,8,9]}),
                "too many seeks",
            ),
            (
                serde_json::json!({"path": &media, "seeks": [1.0], "quality": 0}),
                "quality low",
            ),
            (
                serde_json::json!({"path": &media, "seeks": [1.0], "quality": 32}),
                "quality high",
            ),
            (
                serde_json::json!({"path": &media, "seeks": [1.0], "quality": 1.5}),
                "quality float",
            ),
            (
                serde_json::json!({"path": &media, "seeks": [1.0], "max_width": 4097}),
                "max_width high",
            ),
            (
                serde_json::json!({"path": &media, "seeks": [1.0], "max_width": -1}),
                "max_width negative",
            ),
            (
                serde_json::json!({"path": "relative.mp4", "seeks": [1.0]}),
                "relative path",
            ),
            (
                serde_json::json!({"path": &media, "seeks": [1.0], "quality": true}),
                "bool quality",
            ),
        ] {
            let response = handle_request(&request("extract_frame", params), &registry, &cancel);
            assert_eq!(
                response_error(&response).code,
                ErrorCode::BadRequest,
                "{label}"
            );
        }
    }

    struct ScriptedDecoder {
        name: &'static str,
        containers: &'static [&'static str],
        available: bool,
        outcomes: Arc<Mutex<Vec<Option<RawFrame>>>>,
        seen_seeks: Arc<Mutex<Vec<f64>>>,
        seen_widths: Arc<Mutex<Vec<u32>>>,
    }

    impl VideoDecoder for ScriptedDecoder {
        fn name(&self) -> &'static str {
            self.name
        }

        fn containers(&self) -> &'static [&'static str] {
            self.containers
        }

        fn is_available(&self) -> bool {
            self.available
        }

        fn decode_frame(
            &self,
            context: &DecodeContext<'_>,
            seek: f64,
        ) -> crate::error::KernelResult<Option<RawFrame>> {
            context.check_interrupt()?;
            self.seen_seeks.lock().unwrap().push(seek);
            self.seen_widths.lock().unwrap().push(context.max_width);
            let mut outcomes = self.outcomes.lock().unwrap();
            if outcomes.is_empty() {
                Ok(None)
            } else {
                Ok(outcomes.remove(0))
            }
        }
    }

    fn frame(width: u32, height: u32) -> RawFrame {
        RawFrame {
            pixels: vec![128; (width * height * 3) as usize],
            width,
            height,
        }
    }

    fn seeded_registry(outcomes: Vec<Option<RawFrame>>) -> DecoderRegistry {
        let mut registry = DecoderRegistry::new();
        let (decoder, _outcomes, _seeks) = scripted_decoder("scripted", true, outcomes);
        registry.register(decoder);
        registry
    }

    type Outcomes = Arc<Mutex<Vec<Option<RawFrame>>>>;
    type SeenSeeks = Arc<Mutex<Vec<f64>>>;

    fn scripted_decoder(
        name: &'static str,
        available: bool,
        outcomes: Vec<Option<RawFrame>>,
    ) -> (Box<ScriptedDecoder>, Outcomes, SeenSeeks) {
        let outcomes = Arc::new(Mutex::new(outcomes));
        let seen_seeks = Arc::new(Mutex::new(Vec::new()));
        let decoder = Box::new(ScriptedDecoder {
            name,
            containers: &[".mp4"],
            available,
            outcomes: Arc::clone(&outcomes),
            seen_seeks: Arc::clone(&seen_seeks),
            seen_widths: Arc::new(Mutex::new(Vec::new())),
        });
        (decoder, outcomes, seen_seeks)
    }

    #[test]
    fn extract_frame_uses_the_first_projectable_seek_and_scales_width() {
        let path = write_temp("frame.mp4", &minimal_wav());
        let registry = seeded_registry(vec![None, Some(frame(40, 20))]);
        let cancel = CancelToken::new();
        let response = handle_request(
            &request(
                "extract_frame",
                serde_json::json!({"path": path.to_string_lossy(), "seeks": [10.0, 3.0, 1.0], "max_width": 20, "quality": 5}),
            ),
            &registry,
            &cancel,
        );
        let result = response_ok(&response);
        assert_eq!(result["mime"], "image/jpeg");
        assert_eq!(result["width"], 20);
        assert_eq!(result["height"], 10);
        assert_eq!(result["seek"], 3.0);
        assert_eq!(result["decoder"], "scripted");
        let data = STANDARD
            .decode(result["data_b64"].as_str().unwrap())
            .unwrap();
        assert_eq!(&data[..2], &[0xFF, 0xD8]);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn extract_frame_reports_frame_unavailable_when_all_seeks_fail() {
        let path = write_temp("noframe.mp4", &minimal_wav());
        let registry = seeded_registry(vec![None, None]);
        let cancel = CancelToken::new();
        let response = handle_request(
            &request(
                "extract_frame",
                serde_json::json!({"path": path.to_string_lossy(), "seeks": [1.0, 2.0]}),
            ),
            &registry,
            &cancel,
        );
        assert_eq!(response_error(&response).code, ErrorCode::FrameUnavailable);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn extract_frame_stops_on_cancelled_seeks() {
        let path = write_temp("cancel.mp4", &minimal_wav());
        let registry = seeded_registry(vec![None]);
        let cancel = CancelToken::new();
        cancel.cancel();
        let response = handle_request(
            &request(
                "extract_frame",
                serde_json::json!({"path": path.to_string_lossy(), "seeks": [1.0]}),
            ),
            &registry,
            &cancel,
        );
        assert_eq!(response_error(&response).code, ErrorCode::Cancelled);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn extract_frame_falls_back_to_next_decoder_when_primary_yields_nothing() {
        let path = write_temp("fallback.mp4", &minimal_wav());
        let mut registry = DecoderRegistry::new();
        let (primary, _primary_outcomes, primary_seeks) =
            scripted_decoder("primary", true, vec![None, None, None]);
        let (secondary, _secondary_outcomes, secondary_seeks) =
            scripted_decoder("secondary", true, vec![Some(frame(40, 20))]);
        registry.register(primary);
        registry.register(secondary);
        let cancel = CancelToken::new();
        let response = handle_request(
            &request(
                "extract_frame",
                serde_json::json!({"path": path.to_string_lossy(), "seeks": [10.0, 3.0, 1.0], "max_width": 20}),
            ),
            &registry,
            &cancel,
        );
        let result = response_ok(&response);
        assert_eq!(result["decoder"], "secondary");
        assert_eq!(result["seek"], 10.0);
        assert_eq!(result["width"], 20);
        assert_eq!(result["height"], 10);
        assert_eq!(
            *primary_seeks.lock().unwrap(),
            vec![10.0, 3.0, 1.0],
            "主解码器按 seeks 顺序全部尝试"
        );
        assert_eq!(
            *secondary_seeks.lock().unwrap(),
            vec![10.0],
            "次级解码器在第一个成功的 seek 停止"
        );
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn extract_frame_skips_unavailable_primary_decoder() {
        let path = write_temp("skip.mp4", &minimal_wav());
        let mut registry = DecoderRegistry::new();
        let (primary, _primary_outcomes, primary_seeks) =
            scripted_decoder("absent", false, vec![Some(frame(8, 8))]);
        let (secondary, _secondary_outcomes, secondary_seeks) =
            scripted_decoder("present", true, vec![Some(frame(40, 20))]);
        registry.register(primary);
        registry.register(secondary);
        let cancel = CancelToken::new();
        let response = handle_request(
            &request(
                "extract_frame",
                serde_json::json!({"path": path.to_string_lossy(), "seeks": [1.0]}),
            ),
            &registry,
            &cancel,
        );
        let result = response_ok(&response);
        assert_eq!(result["decoder"], "present");
        assert!(primary_seeks.lock().unwrap().is_empty());
        assert_eq!(*secondary_seeks.lock().unwrap(), vec![1.0]);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn extract_frame_frame_unavailable_when_all_candidate_decoders_fail() {
        let path = write_temp("allfail.mp4", &minimal_wav());
        let mut registry = DecoderRegistry::new();
        registry.register(scripted_decoder("primary", true, vec![None]).0);
        registry.register(scripted_decoder("secondary", true, vec![None]).0);
        let cancel = CancelToken::new();
        let response = handle_request(
            &request(
                "extract_frame",
                serde_json::json!({"path": path.to_string_lossy(), "seeks": [1.0]}),
            ),
            &registry,
            &cancel,
        );
        assert_eq!(
            response_error(&response).code,
            ErrorCode::FrameUnavailable,
            "有解码器但全都取不到帧应为 frame_unavailable"
        );
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn extract_frame_reports_not_found_after_decoder_is_available() {
        let missing =
            std::env::temp_dir().join(format!("cubby-kernel-missing-{}.mp4", std::process::id()));
        let _ = std::fs::remove_file(&missing);
        let mut registry = DecoderRegistry::new();
        registry.register(scripted_decoder("primary", true, vec![Some(frame(4, 4))]).0);
        let cancel = CancelToken::new();
        let response = handle_request(
            &request(
                "extract_frame",
                serde_json::json!({"path": missing.to_string_lossy(), "seeks": [1.0]}),
            ),
            &registry,
            &cancel,
        );
        assert_eq!(
            response_error(&response).code,
            ErrorCode::NotFound,
            "有解码器后路径错误才会暴露（S5 的能力检查在前）"
        );
    }

    #[test]
    fn extract_frame_decoder_unavailable_for_unlisted_container() {
        let path = write_temp("container.mkv", &minimal_wav());
        let registry = seeded_registry(vec![Some(frame(4, 4))]);
        let cancel = CancelToken::new();
        let response = handle_request(
            &request(
                "extract_frame",
                serde_json::json!({"path": path.to_string_lossy(), "seeks": [1.0]}),
            ),
            &registry,
            &cancel,
        );
        assert_eq!(
            response_error(&response).code,
            ErrorCode::DecoderUnavailable
        );
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn decode_context_deadline_is_visible_to_decoders() {
        let token = CancelToken::new();
        let context = DecodeContext::new(Path::new("D:\\media\\a.mp4"), 640, 3, &token);
        assert!(context.deadline > Instant::now());
        assert!(context.remaining() <= crate::limits::PER_SEEK_TIMEOUT);
    }

    fn tiny_png() -> Vec<u8> {
        STANDARD
            .decode("iVBORw0KGgoAAAANSUhEUgAAAAgAAAAGCAIAAABxZ0isAAAAFElEQVR4nGM8YSPHgA0wYRWlkwQArGwBLnr398IAAAAASUVORK5CYII=")
            .unwrap()
    }

    #[test]
    fn image_thumbnail_returns_jpeg_and_dimensions() {
        let path = write_temp("image.png", &tiny_png());
        let response = call(
            "image_thumbnail",
            serde_json::json!({"path": path.to_string_lossy(), "max_size": 4, "quality": 80}),
        );
        let result = response_ok(&response);
        assert_eq!(result["mime"], "image/png");
        assert_eq!(result["width"], 4);
        assert_eq!(result["height"], 3);
        let data = STANDARD
            .decode(result["data_b64"].as_str().unwrap())
            .unwrap();
        assert_eq!(&data[..8], b"\x89PNG\r\n\x1a\n", "PNG signature");
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn image_thumbnail_validates_params_and_paths() {
        let path = write_temp("image-params.png", &tiny_png());
        let text = path.to_string_lossy().into_owned();
        let cases = [
            (
                serde_json::json!({"path": &text, "max_size": 0}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_size": 4097}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "quality": 0}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "quality": 101}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_width": 0, "max_height": 4}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_width": 4, "max_height": 0}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_width": 4097, "max_height": 4}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_width": 4, "max_height": 4097}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_width": 4}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_height": 4}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_width": true, "max_height": 4}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_width": 4.5, "max_height": 4}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({"path": &text, "max_width": "4", "max_height": 4}),
                ErrorCode::BadRequest,
            ),
            (
                serde_json::json!({
                    "path": &text, "max_size": 0, "max_width": 4, "max_height": 4
                }),
                ErrorCode::BadRequest,
            ),
        ];
        for (params, expected) in cases {
            assert_eq!(
                response_error(&call("image_thumbnail", params)).code,
                expected
            );
        }
        let wav = write_temp("image-unsupported.wav", &minimal_wav());
        let response = call(
            "image_thumbnail",
            serde_json::json!({"path": wav.to_string_lossy()}),
        );
        assert_eq!(response_error(&response).code, ErrorCode::UnsupportedFormat);
        let missing =
            std::env::temp_dir().join(format!("cubby-kernel-missing-{}.png", std::process::id()));
        let _ = std::fs::remove_file(&missing);
        let response = call(
            "image_thumbnail",
            serde_json::json!({"path": missing.to_string_lossy()}),
        );
        assert_eq!(response_error(&response).code, ErrorCode::NotFound);
        let _ = std::fs::remove_file(&path);
        let _ = std::fs::remove_file(&wav);
    }

    #[test]
    fn image_thumbnail_supports_rectangular_box_and_cancellation() {
        let path = write_temp("image-box.png", &tiny_png());
        let text = path.to_string_lossy().into_owned();
        // 8x6 源图放进 4x2 包围盒：Pillow 取整得 3x2，而不是旧 max_size 的 4x3。
        let response = call(
            "image_thumbnail",
            serde_json::json!({
                "path": &text, "max_width": 4, "max_height": 2, "quality": 80
            }),
        );
        let result = response_ok(&response);
        assert_eq!(result["width"], 3);
        assert_eq!(result["height"], 2);
        let data = STANDARD
            .decode(result["data_b64"].as_str().unwrap())
            .unwrap();
        assert_eq!(&data[..8], b"\x89PNG\r\n\x1a\n", "PNG signature");

        // 同时提供 max_size 时 max_width/max_height 生效。
        let response = call(
            "image_thumbnail",
            serde_json::json!({
                "path": &text, "max_size": 4, "max_width": 4, "max_height": 2
            }),
        );
        let result = response_ok(&response);
        assert_eq!(
            (result["width"].as_u64(), result["height"].as_u64()),
            (Some(3), Some(2))
        );

        let registry = DecoderRegistry::new();
        let cancel = CancelToken::new();
        cancel.cancel();
        let response = handle_request(
            &request(
                "image_thumbnail",
                serde_json::json!({"path": &text, "max_width": 4, "max_height": 4}),
            ),
            &registry,
            &cancel,
        );
        assert_eq!(response_error(&response).code, ErrorCode::Cancelled);
        let _ = std::fs::remove_file(&path);
    }
}
