//! 协议 v1 的请求 / 响应信封与行级编解码。
//!
//! 线路：每行一个 UTF-8 JSON 对象，`\n` 定界。请求为
//! `{"id": 1, "method": "...", "params": {...}}`；响应为
//! `{"id": 1, "ok": true, "result": ...}` 或
//! `{"id": 1, "ok": false, "error": {"code": "...", "message": "...", "detail": {}}}`。
//! 启动事件 `hello` 不带 `id`，由 [`crate::capabilities::hello_payload`] 生成。
//!
//! 本模块只处理单行文本，不碰 stdin/stdout；读写的字节上限与逐行 flush 由
//! `native/cli` 的协议循环负责。

use serde_json::{Map, Value};

use crate::error::{ErrorCode, KernelError};
use crate::limits::MAX_RESPONSE_LINE_BYTES;

/// 一条合法请求。`params` 缺失或为 `null` 时归一为空对象。
#[derive(Debug, Clone, PartialEq)]
pub struct Request {
    pub id: u64,
    pub method: String,
    pub params: Value,
}

/// 请求行校验失败。`id` 为 `None` 表示无法安全关联响应（调用方只记日志、不写响应）。
#[derive(Debug, Clone, PartialEq)]
pub struct RequestError {
    pub id: Option<u64>,
    pub error: KernelError,
}

/// 响应主体：成功结果或内核错误。
#[derive(Debug, Clone, PartialEq)]
pub enum ResponseBody {
    Ok(Value),
    Err(KernelError),
}

/// 一条响应；`id` 是请求方生成的递增正整数。
#[derive(Debug, Clone, PartialEq)]
pub struct Response {
    pub id: u64,
    pub body: ResponseBody,
}

impl Response {
    pub fn ok(id: u64, result: Value) -> Self {
        Self {
            id,
            body: ResponseBody::Ok(result),
        }
    }

    pub fn error(id: u64, error: KernelError) -> Self {
        Self {
            id,
            body: ResponseBody::Err(error),
        }
    }

    /// 序列化为单行 JSON（不含换行符）。字段顺序固定为 `id`、`ok`、`result`/`error`。
    pub fn to_json(&self) -> String {
        let mut map = Map::new();
        map.insert("id".to_string(), Value::from(self.id));
        match &self.body {
            ResponseBody::Ok(result) => {
                map.insert("ok".to_string(), Value::Bool(true));
                map.insert("result".to_string(), result.clone());
            }
            ResponseBody::Err(error) => {
                map.insert("ok".to_string(), Value::Bool(false));
                let payload = serde_json::to_value(error.payload())
                    .unwrap_or_else(|_| Value::Object(Map::new()));
                map.insert("error".to_string(), payload);
            }
        }
        Value::Object(map).to_string()
    }
}

/// 解析一行请求文本。
///
/// 只有在 `id` 已经确定为合法正整数时，响应才可能被关联；`id` 非法、不是对象、
/// 或 JSON 本身非法时返回的 `RequestError.id` 为 `None`——调用方不得猜测 id。
pub fn parse_request_line(line: &str) -> Result<Request, RequestError> {
    let value: Value = match serde_json::from_str(line) {
        Ok(value) => value,
        Err(error) => {
            return Err(RequestError {
                id: None,
                error: KernelError::bad_request(format!("request line is not valid JSON: {error}")),
            });
        }
    };
    let map = match value {
        Value::Object(map) => map,
        _ => {
            return Err(RequestError {
                id: None,
                error: KernelError::bad_request("request line must be a JSON object"),
            });
        }
    };
    let id = match map.get("id").and_then(Value::as_u64) {
        Some(id) if id > 0 => id,
        _ => {
            return Err(RequestError {
                id: None,
                error: KernelError::bad_request(
                    "request id must be a positive integer; the request was dropped",
                ),
            });
        }
    };
    let method = match map.get("method") {
        Some(Value::String(method)) => method.clone(),
        Some(_) => {
            return Err(RequestError {
                id: Some(id),
                error: KernelError::bad_request("method must be a string"),
            });
        }
        None => {
            return Err(RequestError {
                id: Some(id),
                error: KernelError::bad_request("method is required"),
            });
        }
    };
    let params = match map.get("params") {
        None | Some(Value::Null) => Value::Object(Map::new()),
        Some(Value::Object(params)) => Value::Object(params.clone()),
        Some(_) => {
            return Err(RequestError {
                id: Some(id),
                error: KernelError::bad_request("params must be a JSON object"),
            });
        }
    };
    Ok(Request { id, method, params })
}

/// 响应行的最后一道闸：编码后超过单行上限时改写为同 `id` 的 `too_large` 错误行。
/// 内核不写出超长行。
pub fn encode_response_line(response: &Response) -> String {
    let line = response.to_json();
    if line.len() <= MAX_RESPONSE_LINE_BYTES {
        return line;
    }
    Response::error(
        response.id,
        KernelError::new(
            ErrorCode::TooLarge,
            format!("response exceeds the {MAX_RESPONSE_LINE_BYTES}-byte line limit"),
        ),
    )
    .to_json()
}

/// 从被截断 / 非法的前缀里尽力找出 `"id": <正整数>`。
///
/// 只在整行无法按 JSON 解析（超长行、非法 UTF-8）时用于给 `too_large` / `bad_request`
/// 响应找出可关联的 id；正常请求一律走 [`parse_request_line`]。
pub fn best_effort_id(prefix: &str) -> Option<u64> {
    let start = prefix.find("\"id\"")?;
    let rest = prefix[start + 4..].trim_start();
    let rest = rest.strip_prefix(':')?.trim_start();
    let digits: String = rest.chars().take_while(char::is_ascii_digit).collect();
    if digits.is_empty() {
        return None;
    }
    let id = digits.parse::<u64>().ok()?;
    if id == 0 { None } else { Some(id) }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::limits::MAX_RESPONSE_LINE_BYTES;

    #[test]
    fn parses_a_request_and_defaults_missing_params() {
        let request =
            parse_request_line(r#"{"id": 7, "method": "capabilities"}"#).expect("valid request");
        assert_eq!(request.id, 7);
        assert_eq!(request.method, "capabilities");
        assert_eq!(request.params, Value::Object(Map::new()));

        let with_null = parse_request_line(r#"{"id": 8, "method": "shutdown", "params": null}"#)
            .expect("null params are tolerated");
        assert_eq!(with_null.params, Value::Object(Map::new()));
    }

    #[test]
    fn rejects_requests_without_a_usable_id() {
        for line in [
            r#"{"method": "capabilities"}"#,
            r#"{"id": 0, "method": "capabilities"}"#,
            r#"{"id": -1, "method": "capabilities"}"#,
            r#"{"id": "1", "method": "capabilities"}"#,
            r#"{"id": 1.5, "method": "capabilities"}"#,
        ] {
            let error = parse_request_line(line).unwrap_err();
            assert!(error.id.is_none(), "id must not be guessed for {line}");
            assert_eq!(error.error.code, ErrorCode::BadRequest);
        }
        assert!(parse_request_line("not json").unwrap_err().id.is_none());
        assert!(parse_request_line("[]").unwrap_err().id.is_none());
    }

    #[test]
    fn rejects_bad_method_and_params_shapes_with_the_request_id() {
        let error = parse_request_line(r#"{"id": 3, "method": 9}"#).unwrap_err();
        assert_eq!(error.id, Some(3));
        assert_eq!(error.error.code, ErrorCode::BadRequest);
        let error =
            parse_request_line(r#"{"id": 4, "method": "parse_audio", "params": []}"#).unwrap_err();
        assert_eq!(error.id, Some(4));
        assert_eq!(error.error.code, ErrorCode::BadRequest);
        let error = parse_request_line(r#"{"id": 5}"#).unwrap_err();
        assert_eq!(error.id, Some(5));
        assert_eq!(error.error.code, ErrorCode::BadRequest);
    }

    #[test]
    fn encodes_success_and_error_envelopes() {
        let ok = Response::ok(11, Value::Null);
        let value: Value = serde_json::from_str(&ok.to_json()).unwrap();
        assert_eq!(value["id"], 11);
        assert_eq!(value["ok"], true);
        assert!(value.as_object().unwrap().contains_key("result"));
        assert_eq!(value["result"], Value::Null);

        let error = Response::error(
            12,
            KernelError::new(ErrorCode::UnknownMethod, "no such method").with_detail("method", "x"),
        );
        let value: Value = serde_json::from_str(&error.to_json()).unwrap();
        assert_eq!(value["id"], 12);
        assert_eq!(value["ok"], false);
        assert_eq!(value["error"]["code"], "unknown_method");
        assert_eq!(value["error"]["message"], "no such method");
        assert_eq!(value["error"]["detail"]["method"], "x");
        assert!(!value.as_object().unwrap().contains_key("result"));
    }

    #[test]
    fn rewrites_oversize_responses_to_too_large() {
        let huge = "x".repeat(MAX_RESPONSE_LINE_BYTES);
        let line = encode_response_line(&Response::ok(21, Value::String(huge)));
        assert!(
            line.len() < 1024,
            "oversize line must be rewritten, got {} bytes",
            line.len()
        );
        let value: Value = serde_json::from_str(&line).unwrap();
        assert_eq!(value["id"], 21);
        assert_eq!(value["ok"], false);
        assert_eq!(value["error"]["code"], "too_large");
    }

    #[test]
    fn best_effort_id_reads_only_a_positive_integer() {
        assert_eq!(
            best_effort_id(r#"{"id": 42, "method": "parse_audio""#),
            Some(42)
        );
        assert_eq!(best_effort_id(r#"{ "id" : 1 }"#), Some(1));
        assert_eq!(best_effort_id(r#"{"id": 0}"#), None);
        assert_eq!(best_effort_id(r#"{"id": "7"}"#), None);
        assert_eq!(best_effort_id("nope"), None);
    }
}
