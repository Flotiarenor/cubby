//! Placeholder module for the M2-A LAN discovery gateway.
//!
//! The runtime reserves the `lan.*` method namespace and holds one `LanGateway`
//! instance per agent, so the LAN gateway implementation can live in this module
//! without changing the runtime method dispatcher.

use serde_json::Value;

#[derive(Debug, Default)]
pub struct LanGateway;

impl LanGateway {
    pub fn new() -> Self {
        Self
    }

    pub async fn dispatch(
        &self,
        method: &str,
        _body: Value,
        _raw_payload: Vec<u8>,
    ) -> Result<(Value, Vec<u8>), (&'static str, String)> {
        tokio::task::yield_now().await;
        Err((
            "unsupported",
            format!("LAN gateway method {method} is not implemented yet"),
        ))
    }
}
