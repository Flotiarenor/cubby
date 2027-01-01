use std::net::Ipv4Addr;

use async_trait::async_trait;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::config::TunnelConfig;

pub const MAX_LINE_BYTES: usize = 2 * 1024 * 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    BadRequest,
    InvalidConfig,
    UnsupportedSchema,
    Unauthorized,
    IpcUnauthorized,
    NotRunning,
    TunError,
    ApplyFailedRolledBack,
    ApplyDegraded,
    AclViolation,
    Internal,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct IpcError {
    pub code: ErrorCode,
    pub message: String,
}

impl IpcError {
    pub fn new(code: ErrorCode, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Request {
    #[serde(default)]
    pub id: Value,
    pub method: String,
    #[serde(default)]
    pub params: Value,
}

impl Request {
    pub fn new(id: Value, method: impl Into<String>, params: Value) -> Self {
        Self {
            id,
            method: method.into(),
            params,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Response {
    pub id: Value,
    pub ok: bool,
    #[serde(default)]
    pub result: Option<Value>,
    #[serde(default)]
    pub error: Option<IpcError>,
}

impl Response {
    pub fn ok(id: Value, result: Value) -> Self {
        Self {
            id,
            ok: true,
            result: Some(result),
            error: None,
        }
    }

    pub fn error(id: Value, error: IpcError) -> Self {
        Self {
            id,
            ok: false,
            result: None,
            error: Some(error),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct VirtualSpaceStatus {
    pub space_id: String,
    pub subnet: String,
    pub local_vip: Ipv4Addr,
    pub enabled: bool,
    pub address_present: bool,
    pub forwarding_active: bool,
    #[serde(default)]
    pub lan_broadcast_reflect: bool,
    #[serde(default)]
    pub broadcast_reflected: u64,
    #[serde(default)]
    pub broadcast_dropped: BroadcastDropCounters,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct BroadcastDropCounters {
    #[serde(default)]
    pub malformed: u64,
    #[serde(default)]
    pub too_large: u64,
    #[serde(default)]
    pub rate: u64,
    #[serde(default)]
    pub unknown_dest: u64,
    #[serde(default)]
    pub cross_space: u64,
    #[serde(default)]
    pub no_peer: u64,
    #[serde(default)]
    pub total: u64,
}

impl BroadcastDropCounters {
    pub fn record_malformed(&mut self) {
        self.malformed += 1;
        self.total += 1;
    }

    pub fn record_too_large(&mut self) {
        self.too_large += 1;
        self.total += 1;
    }

    pub fn record_rate(&mut self) {
        self.rate += 1;
        self.total += 1;
    }

    pub fn record_unknown_dest(&mut self) {
        self.unknown_dest += 1;
        self.total += 1;
    }

    pub fn record_cross_space(&mut self) {
        self.cross_space += 1;
        self.total += 1;
    }

    pub fn record_no_peer(&mut self) {
        self.no_peer += 1;
        self.total += 1;
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TunnelStatus {
    pub running: bool,
    #[serde(default)]
    pub degraded: bool,
    #[serde(default)]
    pub data_plane_pq: bool,
    #[serde(default)]
    pub applied_config_id: u64,
    pub interface_name: String,
    pub virtual_ip: Ipv4Addr,
    pub prefix_len: u8,
    pub mtu: u16,
    pub listen_port: u16,
    pub enable_forward: bool,
    #[serde(default)]
    pub virtual_spaces: Vec<VirtualSpaceStatus>,
    pub peers: Vec<crate::peer_table::PeerStats>,
}

pub fn parse_request_line(line: &str) -> Result<Request, IpcError> {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return Err(IpcError::new(ErrorCode::BadRequest, "empty request line"));
    }
    serde_json::from_str(trimmed)
        .map_err(|e| IpcError::new(ErrorCode::BadRequest, format!("invalid request JSON: {e}")))
}

pub fn ping_result(running: bool) -> Value {
    serde_json::json!({
        "version": crate::VERSION,
        "protocol": crate::PROTOCOL_MAJOR,
        "platform": crate::platform_key(),
        "running": running,
    })
}

#[async_trait]
pub trait TunnelController: Send + Sync {
    async fn ping(&self) -> Result<Value, IpcError> {
        Ok(ping_result(false))
    }
    async fn apply_config(&self, config: TunnelConfig) -> Result<Value, IpcError>;
    async fn get_status(&self) -> Result<Value, IpcError>;
    async fn stop_tunnel(&self) -> Result<Value, IpcError>;
}

pub async fn dispatch(controller: &dyn TunnelController, request: Request) -> Response {
    let Request { id, method, params } = request;
    let result: Result<Value, IpcError> = match method.as_str() {
        "ping" => controller.ping().await,
        "apply_config" => apply_config(controller, params).await,
        "get_status" => controller.get_status().await,
        "stop_tunnel" => controller.stop_tunnel().await,
        _ => Err(IpcError::new(
            ErrorCode::BadRequest,
            format!("unknown method: {method}"),
        )),
    };
    match result {
        Ok(result) => Response::ok(id, result),
        Err(error) => Response::error(id, error),
    }
}

async fn apply_config(controller: &dyn TunnelController, params: Value) -> Result<Value, IpcError> {
    let config_value = params.get("config").cloned().unwrap_or(params);
    if let Some(schema) = config_value.get("schema").and_then(Value::as_str) {
        if schema != crate::config::SCHEMA_TUNNEL_V4 {
            return Err(IpcError::new(
                ErrorCode::UnsupportedSchema,
                format!("unsupported tunnel schema: {schema:?}"),
            ));
        }
    }
    let is_v3 =
        config_value.get("schema").is_some() || config_value.get("virtual_spaces").is_some();
    let err_code = if is_v3 {
        ErrorCode::InvalidConfig
    } else {
        ErrorCode::BadRequest
    };
    let config: TunnelConfig = serde_json::from_value(config_value)
        .map_err(|e| IpcError::new(err_code, format!("invalid config: {e}")))?;
    config
        .validate()
        .map_err(|e| {
            let message = format!("invalid config: {e}");
            if message.contains("unsupported tunnel schema") {
                IpcError::new(ErrorCode::UnsupportedSchema, message)
            } else {
                IpcError::new(err_code, message)
            }
        })?;
    controller.apply_config(config).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use base64::prelude::*;

    struct FakeController {
        stop_ok: bool,
    }

    #[async_trait::async_trait]
    impl TunnelController for FakeController {
        async fn apply_config(&self, config: TunnelConfig) -> Result<Value, IpcError> {
            Ok(serde_json::json!({
                "applied": true,
                "peer_count": config.peers.len(),
            }))
        }

        async fn get_status(&self) -> Result<Value, IpcError> {
            Ok(serde_json::json!({ "running": true }))
        }

        async fn stop_tunnel(&self) -> Result<Value, IpcError> {
            if self.stop_ok {
                Ok(serde_json::json!({ "stopped": true }))
            } else {
                Err(IpcError::new(
                    ErrorCode::NotRunning,
                    "tunnel is not running",
                ))
            }
        }
    }

    fn valid_config_json() -> Value {
        let private_key = BASE64_STANDARD.encode([1u8; 32]);
        serde_json::json!({
            "private_key": private_key,
            "virtual_ip": "10.0.0.1",
            "prefix_len": 24,
        })
    }

    #[tokio::test]
    async fn error_codes_use_fixed_wire_strings() {
        let cases = [
            (ErrorCode::BadRequest, "\"bad_request\""),
            (ErrorCode::UnsupportedSchema, "\"unsupported_schema\""),
            (ErrorCode::Unauthorized, "\"unauthorized\""),
            (ErrorCode::NotRunning, "\"not_running\""),
            (ErrorCode::TunError, "\"tun_error\""),
            (ErrorCode::AclViolation, "\"acl_violation\""),
            (ErrorCode::Internal, "\"internal\""),
        ];
        for (code, expected) in cases {
            assert_eq!(serde_json::to_string(&code).expect("serialize"), expected);
        }
    }

    #[test]
    fn request_and_response_roundtrip_as_ndjson() {
        let request = Request::new(serde_json::json!(7), "ping", serde_json::json!({}));
        let line = serde_json::to_string(&request).expect("serialize request");
        let decoded = parse_request_line(&line).expect("parse request");
        assert_eq!(decoded, request);

        let response = Response::error(
            serde_json::json!(7),
            IpcError::new(ErrorCode::NotRunning, "not running"),
        );
        let serialized = serde_json::to_string(&response).expect("serialize");
        let decoded: Response = serde_json::from_str(&serialized).expect("parse response");
        assert_eq!(decoded, response);
        assert!(!decoded.ok);
        assert!(decoded.result.is_none());
        assert_eq!(decoded.error.expect("error").code, ErrorCode::NotRunning);

        let malformed = parse_request_line("{").expect_err("malformed");
        assert_eq!(malformed.code, ErrorCode::BadRequest);
    }

    #[test]
    fn ping_result_contains_protocol_identity() {
        let payload = ping_result(true);
        assert_eq!(payload["version"], serde_json::json!(crate::VERSION));
        assert_eq!(
            payload["protocol"],
            serde_json::json!(crate::PROTOCOL_MAJOR)
        );
        assert_eq!(
            payload["platform"],
            serde_json::json!(crate::platform_key())
        );
        assert_eq!(payload["running"], Value::Bool(true));
    }

    #[tokio::test]
    async fn dispatch_handles_all_methods_and_rejects_bad_requests() {
        let controller = FakeController { stop_ok: true };
        let ping = dispatch(
            &controller,
            Request::new(serde_json::json!("p1"), "ping", Value::Null),
        )
        .await;
        assert!(ping.ok);
        let ping_payload = ping.result.expect("result");
        assert_eq!(ping_payload["version"], serde_json::json!(crate::VERSION));
        assert_eq!(
            ping_payload["protocol"],
            serde_json::json!(crate::PROTOCOL_MAJOR)
        );
        assert_eq!(
            ping_payload["platform"],
            serde_json::json!(crate::platform_key())
        );
        assert_eq!(ping_payload["running"], Value::Bool(false));

        let applied = dispatch(
            &controller,
            Request::new(
                serde_json::json!(2),
                "apply_config",
                serde_json::json!({ "config": valid_config_json() }),
            ),
        )
        .await;
        assert!(applied.ok);

        let direct = dispatch(
            &controller,
            Request::new(serde_json::json!(3), "apply_config", valid_config_json()),
        )
        .await;
        assert!(direct.ok);

        let invalid = dispatch(
            &controller,
            Request::new(
                serde_json::json!(4),
                "apply_config",
                serde_json::json!({
                    "config": { "private_key": "bad", "virtual_ip": "10.0.0.1" }
                }),
            ),
        )
        .await;
        assert!(!invalid.ok);
        assert_eq!(invalid.error.expect("error").code, ErrorCode::BadRequest);

        let legacy_schema = dispatch(
            &controller,
            Request::new(
                serde_json::json!(40),
                "apply_config",
                serde_json::json!({
                    "config": {
                        "schema": "cubby.netd.tunnel/3",
                        "private_key": BASE64_STANDARD.encode([1u8; 32]),
                        "virtual_spaces": []
                    }
                }),
            ),
        )
        .await;
        assert!(!legacy_schema.ok);
        assert_eq!(
            legacy_schema.error.expect("error").code,
            ErrorCode::UnsupportedSchema
        );

        let status = dispatch(
            &controller,
            Request::new(serde_json::json!(5), "get_status", Value::Null),
        )
        .await;
        assert!(status.ok);

        let stopped = dispatch(
            &controller,
            Request::new(serde_json::json!(6), "stop_tunnel", Value::Null),
        )
        .await;
        assert!(stopped.ok);

        let unknown = dispatch(
            &controller,
            Request::new(serde_json::json!(7), "missing", Value::Null),
        )
        .await;
        assert!(!unknown.ok);
        assert_eq!(unknown.error.expect("error").code, ErrorCode::BadRequest);

        let not_running = FakeController { stop_ok: false };
        let stopped = dispatch(
            &not_running,
            Request::new(serde_json::json!(8), "stop_tunnel", Value::Null),
        )
        .await;
        assert!(!stopped.ok);
        assert_eq!(stopped.error.expect("error").code, ErrorCode::NotRunning);
    }
}
