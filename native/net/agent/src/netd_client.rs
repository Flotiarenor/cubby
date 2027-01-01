//! Secret-free `TunnelPlan` assembly and direct length-prefixed IPC client to `cubby-netd`.
//!
//! Python submits a `TunnelPlan` containing only public keys, endpoints, and virtual spaces.
//! `cubby-mesh-agent` injects `device_wg_priv` and `(device_key, wg_public)` `PQ-PSK` entries
//! in memory, sends the `cubby.netd.tunnel/4` snapshot directly to `cubby-netd`, and strips
//! any secret material from error/status replies.

use std::path::{Path, PathBuf};
use std::time::Duration;

use base64::prelude::*;
use cubby_net_core::config::{
    AllowedIpEntry, DEFAULT_INTERFACE_NAME, DEFAULT_MTU, PeerConfig, SCHEMA_TUNNEL_V4,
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
    if let Ok(explicit) = std::env::var("CUBBY_NETD_IPC") {
        let trimmed = explicit.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    #[cfg(windows)]
    {
        PathBuf::from(r"\\.\pipe\cubby-netd")
    }
    #[cfg(not(windows))]
    {
        let system_sock = PathBuf::from("/run/cubby-netd/cubby-netd.sock");
        if system_sock.exists() {
            return system_sock;
        }
        if let Ok(xdg) = std::env::var("XDG_RUNTIME_DIR") {
            let trimmed = xdg.trim();
            if !trimmed.is_empty() {
                return PathBuf::from(trimmed).join("cubby-netd.sock");
            }
        }
        system_sock
    }
}

/// Assembles a `cubby.netd.tunnel/4` snapshot in Rust memory by injecting `device_wg_priv`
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
        schema: Some(SCHEMA_TUNNEL_V4.to_owned()),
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
            cubby_net_core::ipc::ErrorCode::UnsupportedSchema => "unsupported_schema",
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
fn windows_token_user_sid(token: windows_sys::Win32::Foundation::HANDLE) -> Option<String> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Authorization::ConvertSidToStringSidW;
    use windows_sys::Win32::Security::{GetTokenInformation, TOKEN_USER, TokenUser};

    let mut needed: u32 = 0;
    unsafe {
        GetTokenInformation(token, TokenUser, std::ptr::null_mut(), 0, &mut needed);
    }
    if needed == 0 {
        return None;
    }
    let mut buf = vec![0u8; needed as usize];
    let ok = unsafe {
        GetTokenInformation(
            token,
            TokenUser,
            buf.as_mut_ptr().cast(),
            needed,
            &mut needed,
        )
    };
    if ok == 0 {
        return None;
    }
    let user = unsafe { &*(buf.as_ptr().cast::<TOKEN_USER>()) };
    let mut sid_wide: *mut u16 = std::ptr::null_mut();
    let ok = unsafe { ConvertSidToStringSidW(user.User.Sid, &mut sid_wide) };
    if ok == 0 || sid_wide.is_null() {
        return None;
    }
    let mut len = 0usize;
    unsafe {
        while *sid_wide.add(len) != 0 {
            len += 1;
        }
        let slice = std::slice::from_raw_parts(sid_wide, len);
        let s = String::from_utf16_lossy(slice);
        let _ = LocalFree(sid_wide.cast());
        Some(s)
    }
}

#[cfg(windows)]
fn verify_windows_pipe_server(
    pipe: &tokio::net::windows::named_pipe::NamedPipeClient,
) -> Result<(), (&'static str, String)> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::Security::TOKEN_QUERY;
    use windows_sys::Win32::System::Pipes::{
        GetNamedPipeServerProcessId, GetNamedPipeServerSessionId,
    };
    use windows_sys::Win32::System::Threading::{
        GetCurrentProcess, OpenProcess, OpenProcessToken, PROCESS_QUERY_LIMITED_INFORMATION,
    };

    let handle = pipe.as_raw_handle() as HANDLE;
    let mut server_pid: u32 = 0;
    let pid_ok = unsafe { GetNamedPipeServerProcessId(handle, &mut server_pid) };
    if pid_ok == 0 || server_pid == 0 {
        return Err((
            "ipc_unauthorized",
            "failed to verify cubby-netd server PID".to_owned(),
        ));
    }
    let mut server_session: u32 = u32::MAX;
    let sess_ok = unsafe { GetNamedPipeServerSessionId(handle, &mut server_session) };
    if sess_ok != 0 && server_session == 0 {
        // Session 0 is isolated for Windows SYSTEM / privileged services.
        return Ok(());
    }
    let proc_handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, server_pid) };
    if proc_handle.is_null() {
        return Err((
            "ipc_unauthorized",
            format!("refusing to send secrets to unverified pipe server pid={server_pid}"),
        ));
    }
    let mut server_token: HANDLE = std::ptr::null_mut();
    let tok_ok = unsafe { OpenProcessToken(proc_handle, TOKEN_QUERY, &mut server_token) };
    unsafe {
        CloseHandle(proc_handle);
    }
    if tok_ok == 0 || server_token.is_null() {
        return Err((
            "ipc_unauthorized",
            format!("unable to inspect pipe server token pid={server_pid}"),
        ));
    }
    let server_sid = windows_token_user_sid(server_token);
    unsafe {
        CloseHandle(server_token);
    }
    let mut my_token: HANDLE = std::ptr::null_mut();
    let my_ok = unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut my_token) };
    let my_sid = if my_ok != 0 && !my_token.is_null() {
        let sid = windows_token_user_sid(my_token);
        unsafe {
            CloseHandle(my_token);
        }
        sid
    } else {
        None
    };
    match (server_sid.as_deref(), my_sid.as_deref()) {
        (Some("S-1-5-18"), _) => Ok(()),
        (Some(s), Some(m)) if s == m => Ok(()),
        _ => Err((
            "ipc_unauthorized",
            format!("cubby-netd pipe server pid={server_pid} is owned by an untrusted account"),
        )),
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

    // Verify named pipe server identity BEFORE transmitting any WG private key or PQ-PSK.
    verify_windows_pipe_server(&pipe)?;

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
fn verify_unix_server_cred(sock: &tokio::net::UnixStream) -> Result<(), (&'static str, String)> {
    let cred = sock.peer_cred().map_err(|e| {
        (
            "ipc_unauthorized",
            format!("failed to verify cubby-netd SO_PEERCRED: {e}"),
        )
    })?;
    let my_uid = std::fs::metadata("/proc/self")
        .map(|m| {
            use std::os::unix::fs::MetadataExt;
            m.uid()
        })
        .unwrap_or(u32::MAX);
    if cred.uid() == 0 || cred.uid() == my_uid {
        Ok(())
    } else {
        Err((
            "ipc_unauthorized",
            format!(
                "refusing to send secrets to untrusted cubby-netd uid={}",
                cred.uid()
            ),
        ))
    }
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
    // Verify Unix socket server UID via SO_PEERCRED BEFORE transmitting any secrets.
    verify_unix_server_cred(&sock)?;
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
