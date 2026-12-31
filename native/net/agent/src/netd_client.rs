//! Secret-free `TunnelPlan` assembly and direct length-prefixed IPC client to `cubby-netd`.
//!
//! Python submits a `TunnelPlan` containing only public keys, endpoints, and virtual spaces.
//! `cubby-mesh-agent` injects `device_wg_priv` and `(device_key, wg_public)` `PQ-PSK` entries
//! in memory, sends the `cubby.netd.tunnel/3` snapshot directly to `cubby-netd`, and strips
//! any secret material from error/status replies.

use std::path::{Path, PathBuf};
use std::time::Duration;

use base64::prelude::*;
use cubby_net_core::config::{
    AllowedIpEntry, DEFAULT_INTERFACE_NAME, DEFAULT_MTU, PeerConfig, SCHEMA_TUNNEL_V3,
    TunnelConfig, VirtualSpaceConfig,
};
use cubby_net_core::ipc::{MAX_LINE_BYTES, Request, Response};
use cubby_net_crypto::canonical::fingerprint_hex;
use cubby_net_crypto::keys::{
    CryptoError, DeviceKeys, ML_DSA_65_PK_LEN, X25519_KEY_LEN, decode_b64_exact,
};
use cubby_net_crypto::tls::PqPskTable;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncWriteExt};

fn default_if_name() -> String {
    DEFAULT_INTERFACE_NAME.to_owned()
}

fn default_mtu() -> u16 {
    DEFAULT_MTU
}

fn default_port() -> u16 {
    51820
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlannedPeer {
    pub device_key: String,
    pub wg_public: String,
    #[serde(default)]
    pub endpoint: Option<String>,
    #[serde(default)]
    pub persistent_keepalive_secs: Option<u16>,
    #[serde(default)]
    pub allowed_ips: Vec<AllowedIpEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TunnelPlan {
    #[serde(default = "default_if_name")]
    pub interface_name: String,
    #[serde(default = "default_port")]
    pub listen_port: u16,
    #[serde(default = "default_mtu")]
    pub mtu: u16,
    #[serde(default)]
    pub virtual_spaces: Vec<VirtualSpaceConfig>,
    #[serde(default)]
    pub peers: Vec<PlannedPeer>,
}

pub fn default_netd_ipc_path() -> PathBuf {
    #[cfg(windows)]
    {
        PathBuf::from(r"\\.\pipe\cubby-netd")
    }
    #[cfg(not(windows))]
    {
        PathBuf::from("/tmp/cubby-netd.sock")
    }
}

/// Assembles a `cubby.netd.tunnel/3` snapshot in Rust memory by injecting `device_wg_priv`
/// and composite-keyed `(device_key, wg_public)` `PQ-PSK` values.
pub fn assemble_tunnel_v3_snapshot(
    device: &DeviceKeys,
    psk_table: &PqPskTable,
    plan: &TunnelPlan,
) -> Result<TunnelConfig, CryptoError> {
    let mut peers = Vec::with_capacity(plan.peers.len());
    for p in &plan.peers {
        let dev_key_raw = decode_b64_exact::<ML_DSA_65_PK_LEN>("peer.device_key", &p.device_key)?;
        let wg_pub_raw = decode_b64_exact::<X25519_KEY_LEN>("peer.wg_public", &p.wg_public)?;
        let dev_fp = fingerprint_hex(&dev_key_raw);
        let psk_entry = psk_table.get(&dev_key_raw, &wg_pub_raw);
        peers.push(PeerConfig {
            device_id: format!("dev_{}", &dev_fp[..16]),
            device_key_fp: Some(dev_fp),
            public_key: p.wg_public.clone(),
            preshared_key: psk_entry.map(|e| BASE64_STANDARD.encode(e.psk)),
            psk_epoch: psk_entry.map(|e| e.epoch),
            endpoint: p.endpoint.clone(),
            allowed_ips: p.allowed_ips.clone(),
            persistent_keepalive_secs: p.persistent_keepalive_secs,
        });
    }
    let cfg = TunnelConfig {
        schema: Some(SCHEMA_TUNNEL_V3.to_owned()),
        interface_name: plan.interface_name.clone(),
        private_key: BASE64_STANDARD.encode(device.wg_priv_bytes()),
        virtual_ip: std::net::Ipv4Addr::UNSPECIFIED,
        prefix_len: 24,
        mtu: plan.mtu,
        listen_port: plan.listen_port,
        enable_forward: false,
        virtual_spaces: plan.virtual_spaces.clone(),
        peers,
    };
    cfg.validate()
        .map_err(|e| CryptoError::BadRequest(e.to_string()))?;
    Ok(cfg)
}

pub async fn call_netd(
    ipc_path: &Path,
    method: &str,
    params: Value,
) -> Result<Value, (&'static str, String)> {
    let req = Request::new(json!("agent-1"), method, params);
    let payload = serde_json::to_vec(&req)
        .map_err(|e| ("bad_request", format!("encode netd request: {e}")))?;
    if payload.is_empty() || payload.len() > MAX_LINE_BYTES {
        return Err((
            "invalid_config",
            "netd snapshot exceeds 2 MiB limit".to_owned(),
        ));
    }

    let raw_resp =
        tokio::time::timeout(Duration::from_secs(6), exchange_framed(ipc_path, &payload))
            .await
            .map_err(|_| {
                (
                    "timeout",
                    "timed out communicating with cubby-netd".to_owned(),
                )
            })??;

    let resp: Response = serde_json::from_slice(&raw_resp)
        .map_err(|e| ("internal", format!("invalid netd response JSON: {e}")))?;
    if resp.ok {
        Ok(resp.result.unwrap_or_else(|| json!({})))
    } else if let Some(err) = resp.error {
        let code_str = match err.code {
            cubby_net_core::ipc::ErrorCode::InvalidConfig => "invalid_config",
            cubby_net_core::ipc::ErrorCode::BadRequest => "bad_request",
            cubby_net_core::ipc::ErrorCode::Unauthorized
            | cubby_net_core::ipc::ErrorCode::IpcUnauthorized => "ipc_unauthorized",
            cubby_net_core::ipc::ErrorCode::NotRunning => "tun_unavailable",
            cubby_net_core::ipc::ErrorCode::TunError => "tun_unavailable",
            cubby_net_core::ipc::ErrorCode::ApplyFailedRolledBack => "apply_failed_rolled_back",
            cubby_net_core::ipc::ErrorCode::ApplyDegraded => "apply_degraded",
            cubby_net_core::ipc::ErrorCode::AclViolation => "ipc_unauthorized",
            cubby_net_core::ipc::ErrorCode::Internal => "internal",
        };
        Err((code_str, err.message))
    } else {
        Err((
            "internal",
            "cubby-netd returned error without details".to_owned(),
        ))
    }
}

#[cfg(windows)]
async fn exchange_framed(
    ipc_path: &Path,
    payload: &[u8],
) -> Result<Vec<u8>, (&'static str, String)> {
    use tokio::net::windows::named_pipe::ClientOptions;

    let mut last_err = None;
    let mut pipe = None;
    for _ in 0..10 {
        match ClientOptions::new().open(ipc_path) {
            Ok(client) => {
                pipe = Some(client);
                break;
            }
            Err(err) if err.raw_os_error() == Some(231) => {
                last_err = Some(err);
                tokio::time::sleep(Duration::from_millis(40)).await;
            }
            Err(err) => {
                return Err((
                    "tun_unavailable",
                    format!("cubby-netd unavailable at {}: {err}", ipc_path.display()),
                ));
            }
        }
    }
    let mut pipe = match pipe {
        Some(p) => p,
        None => {
            return Err((
                "tun_unavailable",
                format!(
                    "cubby-netd pipe busy at {}: {:?}",
                    ipc_path.display(),
                    last_err
                ),
            ));
        }
    };

    pipe.write_all(&(payload.len() as u32).to_be_bytes())
        .await
        .map_err(|e| ("tun_unavailable", format!("write pipe header: {e}")))?;
    pipe.write_all(payload)
        .await
        .map_err(|e| ("tun_unavailable", format!("write pipe body: {e}")))?;
    pipe.flush()
        .await
        .map_err(|e| ("tun_unavailable", format!("flush pipe: {e}")))?;

    let mut len_buf = [0u8; 4];
    pipe.read_exact(&mut len_buf)
        .await
        .map_err(|e| ("tun_unavailable", format!("read pipe header: {e}")))?;
    let resp_len = u32::from_be_bytes(len_buf) as usize;
    if resp_len > MAX_LINE_BYTES {
        return Err(("internal", "netd response exceeds 2 MiB".to_owned()));
    }
    let mut out = vec![0u8; resp_len];
    pipe.read_exact(&mut out)
        .await
        .map_err(|e| ("tun_unavailable", format!("read pipe body: {e}")))?;
    Ok(out)
}

#[cfg(unix)]
async fn exchange_framed(
    ipc_path: &Path,
    payload: &[u8],
) -> Result<Vec<u8>, (&'static str, String)> {
    let mut sock = tokio::net::UnixStream::connect(ipc_path)
        .await
        .map_err(|e| {
            (
                "tun_unavailable",
                format!("cubby-netd unavailable at {}: {e}", ipc_path.display()),
            )
        })?;
    sock.write_all(&(payload.len() as u32).to_be_bytes())
        .await
        .map_err(|e| ("tun_unavailable", format!("write unix header: {e}")))?;
    sock.write_all(payload)
        .await
        .map_err(|e| ("tun_unavailable", format!("write unix body: {e}")))?;
    sock.flush()
        .await
        .map_err(|e| ("tun_unavailable", format!("flush unix: {e}")))?;

    let mut len_buf = [0u8; 4];
    sock.read_exact(&mut len_buf)
        .await
        .map_err(|e| ("tun_unavailable", format!("read unix header: {e}")))?;
    let resp_len = u32::from_be_bytes(len_buf) as usize;
    if resp_len > MAX_LINE_BYTES {
        return Err(("internal", "netd response exceeds 2 MiB".to_owned()));
    }
    let mut out = vec![0u8; resp_len];
    sock.read_exact(&mut out)
        .await
        .map_err(|e| ("tun_unavailable", format!("read unix body: {e}")))?;
    Ok(out)
}
