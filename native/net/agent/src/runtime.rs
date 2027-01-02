//! Core runtime of `cubby-mesh-agent`:
//! - Binary Multiplexed Hybrid Frame RPC bridge over parent-child `stdin`/`stdout`
//! - Strong-typed anti-oracle cryptographic record signing & verification
//! - 300s `cubby.pair-auth/1` pairing offer & single-pending confirmation state machine
//! - Dual-stack TCP `[::]:19443` TLS 1.3 (`X25519MLKEM768`) listener & multiplexed P2P client
//! - Secret-free `TunnelPlan` -> `cubby.netd.tunnel/3` injection & auto-refresh on `PQ-PSK` rotation

use std::collections::HashMap;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::prelude::*;
use cubby_net_crypto::canonical::{fingerprint_hex, hex_decode_32, hex_encode};
use cubby_net_crypto::frame::{
    FrameType, HybridFrame, MAX_INFLIGHT_RPCS, PriorityFrameQueue, read_frame, write_frame,
};
use cubby_net_crypto::keys::{
    AccountKeys, DeviceKeys, OwnedSpaceLocator, RecoveryKitEnvelope, SEED_LEN, decode_b64_exact,
    export_recovery_kit, import_recovery_kit, random_bytes,
};
use cubby_net_crypto::records::{
    compute_chat_message_id, compute_policy_id, compute_roster_id, sign_auto_token,
    sign_chat_message, sign_device_cert, sign_device_registration, sign_space_policy,
    sign_space_roster, verify_auto_token, verify_chat_message, verify_device_cert,
    verify_device_registration, verify_space_policy, verify_space_roster_signature,
};
use cubby_net_crypto::tls::{
    AuthenticatedPeer, ClientPairClaim, PqPskTable, accept_pq_tls_server, build_client_config,
    build_server_config, client_handshake_auth, client_pair_request,
    complete_server_auth_after_tls, complete_server_pair_after_tls,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use socket2::{Domain, Protocol, Socket, Type};
use tokio::io::{AsyncRead, AsyncWrite};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{Mutex, Semaphore, oneshot};
use tokio::task::JoinHandle;

use crate::lan_gateway::LanGateway;
use crate::netd_client::{
    TunnelPlan, assemble_tunnel_v3_snapshot, call_netd, default_netd_ipc_path,
};
use crate::secret_store::{SecretVault, VaultPlaintext};

const PAIR_TTL_SECS: i64 = 300;
const RECOVERY_CODE_PREFIX: &str = "cubby-rec1:";
const PAIR_CODE_PREFIX: &str = "cubby-pair:";

fn now_unix() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs() as i64
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct PairCodePayload {
    schema: String,
    offer_id: String,
    pair_token: String,
    primary_tls_fp: String,
    endpoints: Vec<(String, u16)>,
    expires_at: i64,
}

enum PairDecision {
    Confirm(Box<Value>),
    Reject(&'static str),
}

struct PairOfferState {
    offer_id: String,
    pair_token: String,
    requested_at: Option<i64>,
    expires_at: i64,
    state: String, // "created" | "pending" | "accepted" | "rejected" | "expired"
    claim: Option<ClientPairClaim>,
    responder: Option<oneshot::Sender<PairDecision>>,
}

struct ActiveP2pPeer {
    outbound: Arc<PriorityFrameQueue>,
    pending_streams: Arc<Mutex<HashMap<u32, oneshot::Sender<HybridFrame>>>>,
    next_stream_id: Arc<AtomicU32>,
    peer_info: AuthenticatedPeer,
}

struct IdentityMemory {
    account: Option<AccountKeys>,
    account_pub_b64: Option<String>,
    account_name: Option<String>,
    device: Option<DeviceKeys>,
    device_name: Option<String>,
    role: Option<String>,
    device_cert: Option<Value>,
}

type InboundWaiterMap = HashMap<u64, oneshot::Sender<(Value, Vec<u8>)>>;

struct AgentInner {
    vault: SecretVault,
    netd_ipc_path: PathBuf,
    identity: Mutex<IdentityMemory>,
    psk_table: Mutex<PqPskTable>,
    active_plan: Mutex<Option<TunnelPlan>>,
    pair_offers: Mutex<HashMap<String, PairOfferState>>,
    p2p_sessions: Mutex<HashMap<String, Arc<ActiveP2pPeer>>>,
    listener_task: Mutex<Option<(u16, JoinHandle<()>)>>,
    pipe_outbound: Arc<PriorityFrameQueue>,
    inbound_waiters: Mutex<InboundWaiterMap>,
    inbound_sem: Arc<Semaphore>,
    next_rpc_id: AtomicU64,
    lan_gateway: LanGateway,
}

#[derive(Clone)]
pub struct AgentHandle {
    inner: Arc<AgentInner>,
}

impl AgentHandle {
    pub fn new(data_root: PathBuf, netd_ipc_path: Option<PathBuf>) -> Result<Self, String> {
        let vault = SecretVault::new(&data_root);
        let loaded = vault.load().map_err(|e| e.to_string())?;
        let mem = hydrate_identity(loaded)?;
        Ok(Self {
            inner: Arc::new(AgentInner {
                vault,
                netd_ipc_path: netd_ipc_path.unwrap_or_else(default_netd_ipc_path),
                identity: Mutex::new(mem),
                psk_table: Mutex::new(PqPskTable::new()),
                active_plan: Mutex::new(None),
                pair_offers: Mutex::new(HashMap::new()),
                p2p_sessions: Mutex::new(HashMap::new()),
                listener_task: Mutex::new(None),
                pipe_outbound: Arc::new(PriorityFrameQueue::new(MAX_INFLIGHT_RPCS)),
                inbound_waiters: Mutex::new(HashMap::new()),
                inbound_sem: Arc::new(Semaphore::new(MAX_INFLIGHT_RPCS)),
                next_rpc_id: AtomicU64::new(1),
                lan_gateway: LanGateway::new(),
            }),
        })
    }

    pub async fn run_stdio_bridge<R, W>(self, mut reader: R, mut writer: W) -> Result<(), String>
    where
        R: AsyncRead + Unpin + Send + 'static,
        W: AsyncWrite + Unpin + Send + 'static,
    {
        let out_queue = Arc::clone(&self.inner.pipe_outbound);
        let writer_task = tokio::spawn(async move {
            loop {
                let frame = out_queue.dequeue().await;
                if write_frame(&mut writer, &frame).await.is_err() {
                    break;
                }
            }
        });

        // 24-hour PQ-PSK rotation watchdog: releases stale sessions so peers re-handshake.
        let rotation_agent = self.clone();
        let rotation_task = tokio::spawn(async move {
            const ROTATION_MAX_AGE: Duration = Duration::from_secs(24 * 60 * 60);
            let mut ticker = tokio::time::interval(Duration::from_secs(15 * 60));
            ticker.tick().await; // skip immediate first tick
            loop {
                ticker.tick().await;
                let stale = rotation_agent
                    .inner
                    .psk_table
                    .lock()
                    .await
                    .stale_peers(Instant::now(), ROTATION_MAX_AGE);
                for (dev_key, wg_pub) in stale {
                    rotation_agent
                        .inner
                        .psk_table
                        .lock()
                        .await
                        .mark_rotation_needed(&dev_key, &wg_pub);
                    let peer_key_b64 = BASE64_STANDARD.encode(dev_key);
                    rotation_agent
                        .inner
                        .p2p_sessions
                        .lock()
                        .await
                        .remove(&peer_key_b64);
                    rotation_agent
                        .emit_event(
                            "pq_psk_rotation_due",
                            json!({
                                "peer_device_key": peer_key_b64,
                                "peer_wg_public": BASE64_STANDARD.encode(wg_pub),
                            }),
                        )
                        .await;
                }
            }
        });

        while let Some(frame) = read_frame(&mut reader)
            .await
            .map_err(|e| format!("pipe read error: {e}"))?
        {
            let kind = frame
                .header
                .get("kind")
                .and_then(Value::as_str)
                .unwrap_or("req");
            if kind == "inbound_resp" {
                let id = frame.header.get("id").and_then(Value::as_u64).unwrap_or(0);
                let body = frame.header.get("body").cloned().unwrap_or(Value::Null);
                if let Some(tx) = self.inner.inbound_waiters.lock().await.remove(&id) {
                    let _ = tx.send((body, frame.payload));
                }
                continue;
            }
            if kind == "req" {
                let this = self.clone();
                tokio::spawn(async move {
                    this.handle_pipe_request(frame).await;
                });
            }
        }

        self.shutdown().await;
        rotation_task.abort();
        writer_task.abort();
        Ok(())
    }

    pub async fn shutdown(&self) {
        if let Some((_, handle)) = self.inner.listener_task.lock().await.take() {
            handle.abort();
        }
        self.inner.p2p_sessions.lock().await.clear();
    }

    async fn emit_event(&self, event_name: &str, body: Value) {
        let id = self.inner.next_rpc_id.fetch_add(1, Ordering::Relaxed);
        let frame = HybridFrame {
            frame_type: FrameType::Event,
            flags: cubby_net_crypto::frame::FLAG_FIN | cubby_net_crypto::frame::FLAG_PRIO,
            stream_id: 0,
            header: json!({
                "id": id,
                "kind": "event",
                "method": event_name,
                "body": body,
            }),
            payload: Vec::new(),
        };
        self.inner.pipe_outbound.enqueue(frame).await;
    }

    async fn handle_pipe_request(&self, frame: HybridFrame) {
        let req_id = frame.header.get("id").cloned().unwrap_or(Value::Null);
        let stream_id = frame.stream_id;
        let method = frame
            .header
            .get("method")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        let body = frame
            .header
            .get("body")
            .cloned()
            .unwrap_or_else(|| json!({}));

        let outcome = self.dispatch_method(&method, body, frame.payload).await;
        let resp_frame = match outcome {
            Ok((result_val, raw_payload)) => {
                let header = json!({
                    "id": req_id,
                    "kind": "resp",
                    "ok": true,
                    "result": result_val,
                });
                if raw_payload.is_empty() {
                    HybridFrame::control(stream_id, header, true)
                } else {
                    HybridFrame::data(stream_id, header, raw_payload, true)
                }
            }
            Err((code, msg)) => HybridFrame::control(
                stream_id,
                json!({
                    "id": req_id,
                    "kind": "resp",
                    "ok": false,
                    "error": { "code": code, "message": msg },
                }),
                true,
            ),
        };
        self.inner.pipe_outbound.enqueue(resp_frame).await;
    }

    async fn dispatch_method(
        &self,
        method: &str,
        body: Value,
        raw_payload: Vec<u8>,
    ) -> Result<(Value, Vec<u8>), (&'static str, String)> {
        match method {
            "agent.ping" => {
                let listening_port = self
                    .inner
                    .listener_task
                    .lock()
                    .await
                    .as_ref()
                    .map(|(p, _)| *p);
                let initialized = self.inner.identity.lock().await.device_cert.is_some();
                Ok((
                    json!({
                        "version": env!("CARGO_PKG_VERSION"),
                        "platform": cubby_net_core::platform_key(),
                        "protector": self.inner.vault.describe(),
                        "listening": listening_port.is_some(),
                        "listen_port": listening_port,
                        "initialized": initialized,
                    }),
                    Vec::new(),
                ))
            }
            "crypto.get_public_identity" => Ok((self.public_identity_json().await, Vec::new())),
            "crypto.create_account" => self
                .cmd_create_account(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.create_device" => self.cmd_create_device(&body).await.map(|v| (v, Vec::new())),
            "crypto.store_paired_identity" => self
                .cmd_store_paired_identity(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.export_recovery_code" => self
                .cmd_export_recovery_code(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.import_recovery_code" => self
                .cmd_import_recovery_code(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.export_recovery_kit" => self
                .cmd_export_recovery_kit(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.import_recovery_kit" => self
                .cmd_import_recovery_kit(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.sign_device_cert" => self
                .cmd_sign_device_cert(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.verify_device_cert" => {
                verify_device_cert(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "valid": true }), Vec::new()))
            }
            "crypto.sign_space_policy" => self
                .cmd_sign_space_policy(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.verify_space_policy" => {
                let policy_id =
                    verify_space_policy(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "valid": true, "policy_id": policy_id }), Vec::new()))
            }
            "crypto.compute_policy_id" => {
                let policy_id = compute_policy_id(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "policy_id": policy_id }), Vec::new()))
            }
            "crypto.compute_roster_id" => {
                let roster_id = compute_roster_id(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "roster_id": roster_id }), Vec::new()))
            }
            "crypto.sign_space_roster" => self
                .cmd_sign_space_roster(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.compute_chat_message_id" => {
                let msg_id =
                    compute_chat_message_id(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "msg_id": msg_id }), Vec::new()))
            }
            "crypto.sign_chat_message" => self
                .cmd_sign_chat_message(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.verify_chat_message" => {
                let msg_id = verify_chat_message(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "valid": true, "msg_id": msg_id }), Vec::new()))
            }
            "crypto.verify_space_roster" => {
                let roster_id =
                    verify_space_roster_signature(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "valid": true, "roster_id": roster_id }), Vec::new()))
            }
            "crypto.sign_registration" => self
                .cmd_sign_registration(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.verify_registration" => {
                verify_device_registration(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "valid": true }), Vec::new()))
            }
            "crypto.sign_auto_token" => self
                .cmd_sign_auto_token(&body)
                .await
                .map(|v| (v, Vec::new())),
            "crypto.verify_auto_token" => {
                verify_auto_token(&body).map_err(|e| (e.code(), e.to_string()))?;
                Ok((json!({ "valid": true }), Vec::new()))
            }
            "pair.create_offer" => self
                .cmd_pair_create_offer(&body)
                .await
                .map(|v| (v, Vec::new())),
            "pair.cancel_offer" => self
                .cmd_pair_cancel_offer(&body)
                .await
                .map(|v| (v, Vec::new())),
            "pair.list_pending" => self.cmd_pair_list_pending().await.map(|v| (v, Vec::new())),
            "pair.confirm" => self.cmd_pair_confirm(&body).await.map(|v| (v, Vec::new())),
            "pair.reject" => self.cmd_pair_reject(&body).await.map(|v| (v, Vec::new())),
            "pair.request_remote" => self
                .cmd_pair_request_remote(&body)
                .await
                .map(|v| (v, Vec::new())),
            "net.start_listener" => self
                .cmd_net_start_listener(&body)
                .await
                .map(|v| (v, Vec::new())),
            "net.stop_listener" => {
                if let Some((_, h)) = self.inner.listener_task.lock().await.take() {
                    h.abort();
                }
                Ok((json!({ "listening": false }), Vec::new()))
            }
            "net.rpc_call" => self.cmd_net_rpc_call(&body, raw_payload).await,
            "tun.apply_plan" => self
                .cmd_tun_apply_plan(&body)
                .await
                .map(|v| (v, Vec::new())),
            "tun.status" => self.cmd_tun_status(&body).await.map(|v| (v, Vec::new())),
            "tun.stop" => self.cmd_tun_stop(&body).await.map(|v| (v, Vec::new())),
            other if other.starts_with("lan.") => {
                self.inner
                    .lan_gateway
                    .dispatch(other, body, raw_payload)
                    .await
            }
            other => Err((
                "bad_request",
                format!("unknown or forbidden agent method: {other}"),
            )),
        }
    }

    async fn public_identity_json(&self) -> Value {
        let id = self.inner.identity.lock().await;
        let initialized = id.device_cert.is_some() && id.account_pub_b64.is_some();
        let primary = id.role.as_deref() == Some("primary") && id.account.is_some();
        let mut out = json!({
            "initialized": initialized,
            "primary": primary,
            "protector": self.inner.vault.describe(),
        });
        if let Some(obj) = out.as_object_mut() {
            if let Some(ref pub_b64) = id.account_pub_b64 {
                obj.insert("account_pub".to_owned(), json!(pub_b64));
            }
            if let Some(ref name) = id.account_name {
                obj.insert("name".to_owned(), json!(name));
            }
            if let Some(ref role) = id.role {
                obj.insert("role".to_owned(), json!(role));
            }
            if let Some(ref dev) = id.device {
                obj.insert("device_id".to_owned(), json!(dev.device_id()));
                obj.insert("device_key".to_owned(), json!(dev.device_key_b64()));
                obj.insert("tls_pub".to_owned(), json!(dev.tls_pub_b64()));
                obj.insert("wg_public".to_owned(), json!(dev.wg_pub_b64()));
            }
            if let Some(ref dname) = id.device_name {
                obj.insert("device_name".to_owned(), json!(dname));
            }
            if let Some(ref cert) = id.device_cert {
                obj.insert("device_cert".to_owned(), cert.clone());
            }
        }
        out
    }

    fn persist_locked(&self, id: &IdentityMemory) -> Result<(), (&'static str, String)> {
        let plain = VaultPlaintext {
            account_seed_b64: id
                .account
                .as_ref()
                .map(|a| BASE64_STANDARD.encode(a.seed())),
            account_pub_b64: id.account_pub_b64.clone(),
            account_name: id.account_name.clone(),
            device_seed_b64: id.device.as_ref().map(|d| BASE64_STANDARD.encode(d.seed())),
            device_name: id.device_name.clone(),
            role: id.role.clone(),
            device_cert: id.device_cert.clone(),
        };
        self.inner
            .vault
            .save(&plain)
            .map_err(|e| (e.code, e.message))
    }

    async fn cmd_create_account(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let name = body
            .get("name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty() && s.chars().count() <= 60)
            .ok_or_else(|| ("bad_request", "name must be 1..=60 chars".to_owned()))?;
        let dev_name = body
            .get("device_name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty() && s.chars().count() <= 60)
            .unwrap_or("Primary Device");
        let issued_at = body
            .get("issued_at")
            .and_then(Value::as_i64)
            .unwrap_or_else(now_unix);

        let mut id = self.inner.identity.lock().await;
        if id.device_cert.is_some() && id.account_pub_b64.is_some() {
            return Err((
                "already_initialized",
                "account already initialized".to_owned(),
            ));
        }
        let account = AccountKeys::generate().map_err(|e| (e.code(), e.to_string()))?;
        let device = DeviceKeys::generate().map_err(|e| (e.code(), e.to_string()))?;
        let cert = sign_device_cert(
            &account,
            &json!({
                "schema": "cubby.device-cert/1",
                "device_key": device.device_key_b64(),
                "tls_pub": device.tls_pub_b64(),
                "wg_public": device.wg_pub_b64(),
                "device_name": dev_name,
                "role": "primary",
                "issued_at": issued_at,
            }),
        )
        .map_err(|e| (e.code(), e.to_string()))?;

        id.account_pub_b64 = Some(account.public_b64());
        id.account_name = Some(name.to_owned());
        id.device_name = Some(dev_name.to_owned());
        id.role = Some("primary".to_owned());
        id.device_cert = Some(cert.clone());
        id.account = Some(account);
        id.device = Some(device);
        self.persist_locked(&id)?;
        drop(id);

        Ok(json!({
            "account": self.public_identity_json().await,
            "device_cert": cert,
        }))
    }

    async fn cmd_create_device(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let dev_name = body
            .get("device_name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty() && s.chars().count() <= 60)
            .unwrap_or("Cubby Device");
        let mut id = self.inner.identity.lock().await;
        if id.device.is_none() {
            let dev = DeviceKeys::generate().map_err(|e| (e.code(), e.to_string()))?;
            id.device = Some(dev);
        }
        id.device_name = Some(dev_name.to_owned());
        self.persist_locked(&id)?;
        let dev = id.device.as_ref().expect("device exists");
        Ok(json!({
            "device_id": dev.device_id(),
            "device_key": dev.device_key_b64(),
            "tls_pub": dev.tls_pub_b64(),
            "wg_public": dev.wg_pub_b64(),
            "device_name": dev_name,
        }))
    }

    async fn cmd_store_paired_identity(
        &self,
        body: &Value,
    ) -> Result<Value, (&'static str, String)> {
        let cert = body
            .get("device_cert")
            .ok_or_else(|| ("bad_request", "missing device_cert".to_owned()))?;
        verify_device_cert(cert).map_err(|e| (e.code(), e.to_string()))?;
        let acct_pub = cert
            .get("account_pub")
            .and_then(Value::as_str)
            .ok_or_else(|| ("bad_request", "cert missing account_pub".to_owned()))?;
        let dname = cert
            .get("device_name")
            .and_then(Value::as_str)
            .unwrap_or("Subordinate Device");

        let mut id = self.inner.identity.lock().await;
        let dev = id
            .device
            .as_ref()
            .ok_or_else(|| ("not_initialized", "device seed not created".to_owned()))?;
        if cert.get("device_key").and_then(Value::as_str) != Some(&dev.device_key_b64()) {
            return Err((
                "invalid_proof",
                "cert device_key does not match local device".to_owned(),
            ));
        }
        id.account = None;
        id.account_pub_b64 = Some(acct_pub.to_owned());
        if let Some(name) = body.get("name").and_then(Value::as_str) {
            id.account_name = Some(name.to_owned());
        }
        id.device_name = Some(dname.to_owned());
        id.role = Some("subordinate".to_owned());
        id.device_cert = Some(cert.clone());
        self.persist_locked(&id)?;
        drop(id);
        Ok(self.public_identity_json().await)
    }

    async fn cmd_export_recovery_code(
        &self,
        body: &Value,
    ) -> Result<Value, (&'static str, String)> {
        if body.get("user_confirmed").and_then(Value::as_bool) != Some(true) {
            return Err((
                "confirmation_required",
                "user_confirmed: true is required".to_owned(),
            ));
        }
        let id = self.inner.identity.lock().await;
        let acct = id.account.as_ref().ok_or_else(|| {
            (
                "owner_primary_required",
                "recovery export requires primary device".to_owned(),
            )
        })?;
        let code = format!(
            "{RECOVERY_CODE_PREFIX}{}",
            URL_SAFE_NO_PAD.encode(acct.seed())
        );
        Ok(json!({ "recovery_code": code }))
    }

    async fn cmd_import_recovery_code(
        &self,
        body: &Value,
    ) -> Result<Value, (&'static str, String)> {
        let code = body
            .get("recovery_code")
            .and_then(Value::as_str)
            .map(str::trim)
            .ok_or_else(|| ("bad_request", "missing recovery_code".to_owned()))?;
        let b64_part = code.strip_prefix(RECOVERY_CODE_PREFIX).ok_or_else(|| {
            (
                "bad_recovery_code",
                "invalid recovery code prefix".to_owned(),
            )
        })?;
        let raw = URL_SAFE_NO_PAD.decode(b64_part).map_err(|_| {
            (
                "bad_recovery_code",
                "invalid recovery code encoding".to_owned(),
            )
        })?;
        let seed: [u8; SEED_LEN] = raw.try_into().map_err(|_| {
            (
                "bad_recovery_code",
                "invalid recovery seed length".to_owned(),
            )
        })?;

        let name = body
            .get("name")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("Recovered Account");
        let dev_name = body
            .get("device_name")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("Recovered Primary");
        let issued_at = body
            .get("issued_at")
            .and_then(Value::as_i64)
            .unwrap_or_else(now_unix);

        self.restore_primary_from_account(AccountKeys::from_seed(seed), name, dev_name, issued_at)
            .await
    }

    async fn cmd_export_recovery_kit(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        if body.get("user_confirmed").and_then(Value::as_bool) != Some(true) {
            return Err((
                "confirmation_required",
                "user_confirmed: true is required".to_owned(),
            ));
        }
        let passphrase = body
            .get("passphrase")
            .and_then(Value::as_str)
            .ok_or_else(|| ("bad_request", "passphrase is required".to_owned()))?;
        let locators: Vec<OwnedSpaceLocator> = body
            .get("owned_space_locators")
            .cloned()
            .map(serde_json::from_value)
            .transpose()
            .map_err(|e| ("bad_request", format!("invalid owned_space_locators: {e}")))?
            .unwrap_or_default();
        let created_at = body
            .get("created_at")
            .and_then(Value::as_i64)
            .unwrap_or_else(now_unix);

        let id = self.inner.identity.lock().await;
        let acct = id.account.as_ref().ok_or_else(|| {
            (
                "owner_primary_required",
                "recovery kit export requires primary device".to_owned(),
            )
        })?;
        let kit = export_recovery_kit(acct, &locators, passphrase, created_at)
            .map_err(|e| (e.code(), e.to_string()))?;
        let val =
            serde_json::to_value(kit).map_err(|e| ("internal", format!("serialize kit: {e}")))?;
        Ok(json!({ "kit": val }))
    }

    async fn cmd_import_recovery_kit(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let passphrase = body
            .get("passphrase")
            .and_then(Value::as_str)
            .ok_or_else(|| ("bad_request", "passphrase is required".to_owned()))?;
        let kit_val = body
            .get("kit")
            .cloned()
            .ok_or_else(|| ("bad_request", "missing kit".to_owned()))?;
        let kit: RecoveryKitEnvelope = serde_json::from_value(kit_val)
            .map_err(|_| ("bad_recovery_code", "malformed recovery kit".to_owned()))?;
        let (account, locators) =
            import_recovery_kit(&kit, passphrase).map_err(|e| (e.code(), e.to_string()))?;

        let name = body
            .get("name")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("Recovered Account");
        let dev_name = body
            .get("device_name")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("Recovered Primary");
        let issued_at = body
            .get("issued_at")
            .and_then(Value::as_i64)
            .unwrap_or_else(now_unix);

        let mut res = self
            .restore_primary_from_account(account, name, dev_name, issued_at)
            .await?;
        if let Some(obj) = res.as_object_mut() {
            obj.insert(
                "owned_space_locators".to_owned(),
                serde_json::to_value(locators).unwrap_or_else(|_| json!([])),
            );
        }
        Ok(res)
    }

    async fn restore_primary_from_account(
        &self,
        account: AccountKeys,
        name: &str,
        dev_name: &str,
        issued_at: i64,
    ) -> Result<Value, (&'static str, String)> {
        let device = DeviceKeys::generate().map_err(|e| (e.code(), e.to_string()))?;
        let cert = sign_device_cert(
            &account,
            &json!({
                "schema": "cubby.device-cert/1",
                "device_key": device.device_key_b64(),
                "tls_pub": device.tls_pub_b64(),
                "wg_public": device.wg_pub_b64(),
                "device_name": dev_name,
                "role": "primary",
                "issued_at": issued_at,
            }),
        )
        .map_err(|e| (e.code(), e.to_string()))?;

        let mut id = self.inner.identity.lock().await;
        id.account_pub_b64 = Some(account.public_b64());
        id.account_name = Some(name.to_owned());
        id.device_name = Some(dev_name.to_owned());
        id.role = Some("primary".to_owned());
        id.device_cert = Some(cert.clone());
        id.account = Some(account);
        id.device = Some(device);
        self.persist_locked(&id)?;
        drop(id);

        Ok(json!({
            "account": self.public_identity_json().await,
            "device_cert": cert,
        }))
    }

    async fn cmd_sign_device_cert(&self, draft: &Value) -> Result<Value, (&'static str, String)> {
        let id = self.inner.identity.lock().await;
        let acct = id.account.as_ref().ok_or_else(|| {
            (
                "owner_primary_required",
                "signing DeviceCert requires primary account key".to_owned(),
            )
        })?;
        let cert = sign_device_cert(acct, draft).map_err(|e| (e.code(), e.to_string()))?;
        Ok(json!({ "cert": cert }))
    }

    async fn cmd_sign_space_policy(&self, draft: &Value) -> Result<Value, (&'static str, String)> {
        let id = self.inner.identity.lock().await;
        let acct = id.account.as_ref().ok_or_else(|| {
            (
                "owner_primary_required",
                "signing SpacePolicy requires primary account key".to_owned(),
            )
        })?;
        let (policy, policy_id) =
            sign_space_policy(acct, draft).map_err(|e| (e.code(), e.to_string()))?;
        Ok(json!({ "policy": policy, "policy_id": policy_id }))
    }

    async fn cmd_sign_space_roster(&self, draft: &Value) -> Result<Value, (&'static str, String)> {
        let id = self.inner.identity.lock().await;
        let dev = id
            .device
            .as_ref()
            .ok_or_else(|| ("not_initialized", "device not initialized".to_owned()))?;
        let (roster, roster_id) =
            sign_space_roster(dev, draft).map_err(|e| (e.code(), e.to_string()))?;
        Ok(json!({ "roster": roster, "roster_id": roster_id }))
    }

    async fn cmd_sign_chat_message(&self, draft: &Value) -> Result<Value, (&'static str, String)> {
        let id = self.inner.identity.lock().await;
        let dev = id
            .device
            .as_ref()
            .ok_or_else(|| ("not_initialized", "device not initialized".to_owned()))?;
        let message = sign_chat_message(dev, draft).map_err(|e| (e.code(), e.to_string()))?;
        let msg_id = message
            .get("msg_id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        Ok(json!({ "message": message, "msg_id": msg_id }))
    }

    async fn cmd_sign_registration(&self, draft: &Value) -> Result<Value, (&'static str, String)> {
        let id = self.inner.identity.lock().await;
        let dev = id
            .device
            .as_ref()
            .ok_or_else(|| ("not_initialized", "device not initialized".to_owned()))?;
        let reg = sign_device_registration(dev, draft).map_err(|e| (e.code(), e.to_string()))?;
        Ok(json!({ "registration": reg }))
    }

    async fn cmd_sign_auto_token(&self, draft: &Value) -> Result<Value, (&'static str, String)> {
        let id = self.inner.identity.lock().await;
        let dev = id
            .device
            .as_ref()
            .ok_or_else(|| ("not_initialized", "device not initialized".to_owned()))?;
        let token = sign_auto_token(dev, draft).map_err(|e| (e.code(), e.to_string()))?;
        Ok(json!({ "auto_token": token }))
    }

    // ── Pairing (`cubby.pair-auth/1`) ──────────────────────────────────────

    async fn cmd_pair_create_offer(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let primary_tls_fp = {
            let id = self.inner.identity.lock().await;
            if id.account.is_none() {
                return Err((
                    "owner_primary_required",
                    "only primary device can issue pair codes".to_owned(),
                ));
            }
            let dev = id
                .device
                .as_ref()
                .ok_or_else(|| ("not_initialized", "device not initialized".to_owned()))?;
            hex_encode(&dev.tls_fingerprint())
        };
        let endpoints: Vec<(String, u16)> = body
            .get("endpoints")
            .cloned()
            .map(serde_json::from_value)
            .transpose()
            .map_err(|e| ("bad_request", format!("invalid endpoints: {e}")))?
            .unwrap_or_default();
        if endpoints.is_empty() {
            return Err(("bad_request", "endpoints must not be empty".to_owned()));
        }

        let rnd = random_bytes::<32>().map_err(|e| (e.code(), e.to_string()))?;
        let offer_id = format!("pair_{}", hex_encode(&rnd[..8]));
        let pair_token = URL_SAFE_NO_PAD.encode(&rnd[8..]);
        let expires_at = now_unix() + PAIR_TTL_SECS;

        let payload = PairCodePayload {
            schema: "cubby.pair-code/1".to_owned(),
            offer_id: offer_id.clone(),
            pair_token: pair_token.clone(),
            primary_tls_fp,
            endpoints,
            expires_at,
        };
        let encoded_bytes =
            serde_json::to_vec(&payload).map_err(|e| ("internal", e.to_string()))?;
        let pair_code = format!(
            "{PAIR_CODE_PREFIX}{}",
            URL_SAFE_NO_PAD.encode(encoded_bytes)
        );

        self.inner.pair_offers.lock().await.insert(
            offer_id.clone(),
            PairOfferState {
                offer_id: offer_id.clone(),
                pair_token,
                requested_at: None,
                expires_at,
                state: "created".to_owned(),
                claim: None,
                responder: None,
            },
        );
        Ok(json!({
            "pair_id": offer_id,
            "offer_id": offer_id,
            "expires_at": expires_at,
            "pair_code": pair_code,
        }))
    }

    async fn cmd_pair_cancel_offer(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let offer_id = body
            .get("offer_id")
            .or_else(|| body.get("pair_id"))
            .and_then(Value::as_str)
            .ok_or_else(|| ("bad_request", "missing offer_id".to_owned()))?;
        if let Some(mut offer) = self.inner.pair_offers.lock().await.remove(offer_id) {
            if let Some(tx) = offer.responder.take() {
                let _ = tx.send(PairDecision::Reject("pair_consumed"));
            }
        }
        Ok(json!({ "cancelled": true }))
    }

    async fn cmd_pair_list_pending(&self) -> Result<Value, (&'static str, String)> {
        let now = now_unix();
        let mut offers = self.inner.pair_offers.lock().await;
        let mut items = Vec::new();
        for offer in offers.values_mut() {
            if now >= offer.expires_at && offer.state != "accepted" && offer.state != "rejected" {
                offer.state = "expired".to_owned();
                if let Some(tx) = offer.responder.take() {
                    let _ = tx.send(PairDecision::Reject("pair_expired"));
                }
            }
            if let Some(ref claim) = offer.claim {
                items.push(json!({
                    "offer_id": offer.offer_id,
                    "device_name": claim.device_name,
                    "device_key_fp": fingerprint_hex(&claim.device_key),
                    "tls_fp": fingerprint_hex(&claim.tls_pub),
                    "wg_fp": fingerprint_hex(&claim.wg_public),
                    "requested_at": offer.requested_at.unwrap_or(now),
                    "expires_at": offer.expires_at,
                    "state": offer.state,
                }));
            }
        }
        Ok(json!({ "requests": items }))
    }

    async fn cmd_pair_confirm(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let offer_id = body
            .get("offer_id")
            .and_then(Value::as_str)
            .ok_or_else(|| ("bad_request", "missing offer_id".to_owned()))?;
        if body.get("accept").and_then(Value::as_bool) != Some(true) {
            return Err((
                "confirmation_required",
                "accept: true is required".to_owned(),
            ));
        }
        let now = now_unix();
        let (claim, tx) = {
            let mut offers = self.inner.pair_offers.lock().await;
            let offer = offers
                .get_mut(offer_id)
                .ok_or_else(|| ("not_found", "pair offer not found".to_owned()))?;
            if now >= offer.expires_at {
                offer.state = "expired".to_owned();
                if let Some(tx) = offer.responder.take() {
                    let _ = tx.send(PairDecision::Reject("pair_expired"));
                }
                return Err(("pair_expired", "pair offer expired".to_owned()));
            }
            if offer.state != "pending" {
                return Err(("pair_consumed", "pair offer is not pending".to_owned()));
            }
            let claim = offer
                .claim
                .clone()
                .ok_or_else(|| ("not_found", "no device claim attached".to_owned()))?;
            let tx = offer
                .responder
                .take()
                .ok_or_else(|| ("pair_consumed", "pair session closed".to_owned()))?;
            offer.state = "accepted".to_owned();
            (claim, tx)
        };

        let cert = {
            let id = self.inner.identity.lock().await;
            let acct = id.account.as_ref().ok_or_else(|| {
                (
                    "owner_primary_required",
                    "only primary can confirm pair request".to_owned(),
                )
            })?;
            sign_device_cert(
                acct,
                &json!({
                    "schema": "cubby.device-cert/1",
                    "device_key": BASE64_STANDARD.encode(claim.device_key),
                    "tls_pub": BASE64_STANDARD.encode(claim.tls_pub),
                    "wg_public": BASE64_STANDARD.encode(claim.wg_public),
                    "device_name": claim.device_name,
                    "role": "subordinate",
                    "issued_at": now,
                }),
            )
            .map_err(|e| (e.code(), e.to_string()))?
        };
        let _ = tx.send(PairDecision::Confirm(Box::new(cert.clone())));
        Ok(json!({
            "cert": cert,
            "device_key": BASE64_STANDARD.encode(claim.device_key),
            "tls_pub": BASE64_STANDARD.encode(claim.tls_pub),
            "wg_public": BASE64_STANDARD.encode(claim.wg_public),
            "device_name": claim.device_name,
        }))
    }

    async fn cmd_pair_reject(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let offer_id = body
            .get("offer_id")
            .and_then(Value::as_str)
            .ok_or_else(|| ("bad_request", "missing offer_id".to_owned()))?;
        let mut offers = self.inner.pair_offers.lock().await;
        let offer = offers
            .get_mut(offer_id)
            .ok_or_else(|| ("not_found", "pair offer not found".to_owned()))?;
        offer.state = "rejected".to_owned();
        if let Some(tx) = offer.responder.take() {
            let _ = tx.send(PairDecision::Reject("pair_consumed"));
        }
        Ok(json!({ "rejected": true }))
    }

    async fn cmd_pair_request_remote(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let pair_code = body
            .get("pair_code")
            .and_then(Value::as_str)
            .map(str::trim)
            .ok_or_else(|| ("bad_request", "missing pair_code".to_owned()))?;
        let dev_name = body
            .get("device_name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty() && s.chars().count() <= 60)
            .unwrap_or("Cubby Device");

        let b64 = pair_code
            .strip_prefix(PAIR_CODE_PREFIX)
            .ok_or_else(|| ("bad_request", "invalid pair_code prefix".to_owned()))?;
        let decoded = URL_SAFE_NO_PAD
            .decode(b64)
            .map_err(|_| ("bad_request", "invalid pair_code encoding".to_owned()))?;
        let parsed: PairCodePayload = serde_json::from_slice(&decoded)
            .map_err(|_| ("bad_request", "invalid pair_code JSON".to_owned()))?;
        if parsed.schema != "cubby.pair-code/1" {
            return Err(("bad_request", "unsupported pair_code schema".to_owned()));
        }
        if now_unix() >= parsed.expires_at {
            return Err(("pair_expired", "pair_code has expired".to_owned()));
        }
        let primary_fp = hex_decode_32(&parsed.primary_tls_fp)
            .map_err(|_| ("bad_request", "invalid primary_tls_fp".to_owned()))?;

        // Ensure local subordinate device_seed exists.
        let local_dev_seed = {
            let mut id = self.inner.identity.lock().await;
            if id.device.is_none() {
                id.device = Some(DeviceKeys::generate().map_err(|e| (e.code(), e.to_string()))?);
            }
            id.device_name = Some(dev_name.to_owned());
            self.persist_locked(&id)?;
            *id.device.as_ref().expect("device").seed()
        };
        let local_dev =
            DeviceKeys::from_seed(local_dev_seed).map_err(|e| (e.code(), e.to_string()))?;

        let mut last_err = ("primary_unreachable", "no endpoints reachable".to_owned());
        for (host, port) in &parsed.endpoints {
            let addr_str = format_host_port(host, *port);
            let connect =
                tokio::time::timeout(Duration::from_secs(3), TcpStream::connect(&addr_str)).await;
            match connect {
                Ok(Ok(tcp)) => {
                    let rem_ttl = (parsed.expires_at - now_unix()).clamp(5, PAIR_TTL_SECS) as u64;
                    let res = tokio::time::timeout(
                        Duration::from_secs(rem_ttl),
                        client_pair_request(
                            tcp,
                            primary_fp,
                            &local_dev,
                            dev_name,
                            &parsed.offer_id,
                            &parsed.pair_token,
                        ),
                    )
                    .await;
                    match res {
                        Ok(Ok(cert)) => {
                            let acct_pub = cert
                                .get("account_pub")
                                .and_then(Value::as_str)
                                .unwrap_or("")
                                .to_owned();
                            let mut id = self.inner.identity.lock().await;
                            id.account = None;
                            id.account_pub_b64 = Some(acct_pub.clone());
                            id.role = Some("subordinate".to_owned());
                            id.device_cert = Some(cert.clone());
                            self.persist_locked(&id)?;
                            drop(id);
                            return Ok(json!({
                                "cert": cert,
                                "account_pub": acct_pub,
                                "primary_endpoints": parsed.endpoints,
                                "account": self.public_identity_json().await,
                            }));
                        }
                        Ok(Err(err)) => return Err((err.code(), err.to_string())),
                        Err(_) => {
                            return Err((
                                "pair_expired",
                                "pairing confirmation timed out".to_owned(),
                            ));
                        }
                    }
                }
                Ok(Err(e)) => {
                    last_err = ("primary_unreachable", format!("connect {addr_str}: {e}"));
                }
                Err(_) => {
                    last_err = (
                        "primary_unreachable",
                        format!("connect {addr_str}: timed out"),
                    );
                }
            }
        }
        Err(last_err)
    }

    // ── Dual-stack TLS 1.3 `[::]:19443` P2P Listener & Multiplexed Client ──

    async fn cmd_net_start_listener(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let port = body.get("port").and_then(Value::as_u64).unwrap_or(19443) as u16;
        let bind_host = body.get("bind").and_then(Value::as_str).unwrap_or("::");

        if let Some((existing_port, ref task)) = *self.inner.listener_task.lock().await {
            if !task.is_finished() && (port == 0 || existing_port == port) {
                return Ok(json!({ "listening": true, "port": existing_port }));
            }
        }
        if let Some((_, old)) = self.inner.listener_task.lock().await.take() {
            old.abort();
        }

        let listener = bind_dual_stack_tcp(bind_host, port).await.map_err(|e| {
            (
                "internal",
                format!("bind TCP {bind_host}:{port} failed: {e}"),
            )
        })?;
        let actual_port = listener
            .local_addr()
            .map(|a| a.port())
            .map_err(|e| ("internal", e.to_string()))?;

        let this = self.clone();
        let handle = tokio::spawn(async move {
            loop {
                let Ok((tcp, _peer_addr)) = listener.accept().await else {
                    break;
                };
                let agent = this.clone();
                tokio::spawn(async move {
                    agent.handle_inbound_tcp(tcp).await;
                });
            }
        });
        *self.inner.listener_task.lock().await = Some((actual_port, handle));
        Ok(json!({ "listening": true, "port": actual_port }))
    }

    async fn handle_inbound_tcp(&self, tcp: TcpStream) {
        let (dev_seed, local_cert) = {
            let id = self.inner.identity.lock().await;
            let (Some(dev), Some(cert)) = (id.device.as_ref(), id.device_cert.as_ref()) else {
                return;
            };
            (*dev.seed(), cert.clone())
        };
        let Ok(local_dev) = DeviceKeys::from_seed(dev_seed) else {
            return;
        };
        let Ok(srv_cfg) = build_server_config(&local_dev, true) else {
            return;
        };
        let Ok((tls, has_client_cert)) = accept_pq_tls_server(tcp, srv_cfg).await else {
            return;
        };

        if has_client_cert {
            let Ok((tls_stream, peer)) =
                complete_server_auth_after_tls(tls, &local_dev, &local_cert).await
            else {
                return;
            };
            self.on_authenticated_session(tls_stream, &local_dev, peer)
                .await;
        } else {
            let Ok((mut tls_stream, claim)) =
                complete_server_pair_after_tls(tls, &local_dev, &local_cert).await
            else {
                return;
            };
            self.handle_inbound_pair_claim(&mut tls_stream, claim).await;
        }
    }

    async fn handle_inbound_pair_claim<S>(&self, tls: &mut S, claim: ClientPairClaim)
    where
        S: AsyncRead + AsyncWrite + Unpin,
    {
        let now = now_unix();
        let rx_res = {
            let mut offers = self.inner.pair_offers.lock().await;
            match offers.get_mut(&claim.offer_id) {
                None => Err("pair_consumed"),
                Some(offer) => {
                    if now >= offer.expires_at {
                        offer.state = "expired".to_owned();
                        Err("pair_expired")
                    } else if offer.pair_token != claim.pair_token || offer.state != "created" {
                        // Single-pending rule (§1.2): reject any concurrent second connection!
                        Err("pair_consumed")
                    } else {
                        let (tx, rx) = oneshot::channel();
                        offer.state = "pending".to_owned();
                        offer.requested_at = Some(now);
                        offer.claim = Some(claim.clone());
                        offer.responder = Some(tx);
                        Ok((rx, (offer.expires_at - now).clamp(1, PAIR_TTL_SECS) as u64))
                    }
                }
            }
        };

        let (rx, wait_secs) = match rx_res {
            Ok(pair) => pair,
            Err(code) => {
                let _ = write_frame(tls, &HybridFrame::auth(json!({ "error": code }))).await;
                return;
            }
        };

        self.emit_event(
            "pair_request_pending",
            json!({
                "offer_id": claim.offer_id,
                "device_name": claim.device_name,
                "device_key_fp": fingerprint_hex(&claim.device_key),
            }),
        )
        .await;

        match tokio::time::timeout(Duration::from_secs(wait_secs), rx).await {
            Ok(Ok(PairDecision::Confirm(cert))) => {
                let _ = write_frame(tls, &HybridFrame::auth(json!({ "cert": *cert }))).await;
            }
            Ok(Ok(PairDecision::Reject(code))) => {
                let _ = write_frame(tls, &HybridFrame::auth(json!({ "error": code }))).await;
            }
            _ => {
                let _ =
                    write_frame(tls, &HybridFrame::auth(json!({ "error": "pair_expired" }))).await;
            }
        }
    }

    async fn on_authenticated_session<S>(
        &self,
        tls_stream: S,
        local_dev: &DeviceKeys,
        peer: AuthenticatedPeer,
    ) -> Arc<ActiveP2pPeer>
    where
        S: AsyncRead + AsyncWrite + Unpin + Send + 'static,
    {
        let psk_changed = self.inner.psk_table.lock().await.record_session(
            local_dev.device_key_bytes(),
            &peer,
            Instant::now(),
        );
        let peer_key_b64 = BASE64_STANDARD.encode(peer.device_key);

        let outbound = Arc::new(PriorityFrameQueue::new(MAX_INFLIGHT_RPCS));
        let pending_streams: Arc<Mutex<HashMap<u32, oneshot::Sender<HybridFrame>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        // Client uses odd stream IDs, server uses even stream IDs -> zero stream_id collision!
        let start_stream_id = if peer.local_is_tls_client { 1 } else { 2 };
        let session = Arc::new(ActiveP2pPeer {
            outbound: Arc::clone(&outbound),
            pending_streams: Arc::clone(&pending_streams),
            next_stream_id: Arc::new(AtomicU32::new(start_stream_id)),
            peer_info: peer.clone(),
        });
        self.inner
            .p2p_sessions
            .lock()
            .await
            .insert(peer_key_b64.clone(), Arc::clone(&session));

        let (mut read_half, mut write_half) = tokio::io::split(tls_stream);
        let out_clone = Arc::clone(&outbound);
        let writer_job = tokio::spawn(async move {
            loop {
                let frame = out_clone.dequeue().await;
                if write_frame(&mut write_half, &frame).await.is_err() {
                    break;
                }
            }
        });

        let agent = self.clone();
        let peer_meta = peer.clone();
        let local_dev_key = *local_dev.device_key_bytes();
        let was_authoritative = peer.is_authoritative_psk_session(&local_dev_key);
        let peer_key_cleanup = peer_key_b64.clone();
        let session_ptr = Arc::as_ptr(&session) as usize;
        tokio::spawn(async move {
            while let Ok(Some(frame)) = read_frame(&mut read_half).await {
                let is_resp = frame.header.get("kind").and_then(Value::as_str) == Some("resp");
                if is_resp {
                    if let Some(tx) = pending_streams.lock().await.remove(&frame.stream_id) {
                        let _ = tx.send(frame);
                    }
                } else {
                    let Ok(permit) = Arc::clone(&agent.inner.inbound_sem).acquire_owned().await
                    else {
                        break;
                    };
                    let agent_in = agent.clone();
                    let out_reply = Arc::clone(&outbound);
                    let p_info = peer_meta.clone();
                    tokio::spawn(async move {
                        let _permit = permit;
                        agent_in
                            .forward_inbound_p2p_rpc(frame, p_info, out_reply)
                            .await;
                    });
                }
            }
            writer_job.abort();
            let surviving_peer = {
                let mut sessions = agent.inner.p2p_sessions.lock().await;
                if sessions
                    .get(&peer_key_cleanup)
                    .is_some_and(|cur| (Arc::as_ptr(cur) as usize) == session_ptr)
                {
                    sessions.remove(&peer_key_cleanup);
                    None
                } else {
                    sessions.get(&peer_key_cleanup).map(|s| s.peer_info.clone())
                }
            };
            let downgraded = agent.inner.psk_table.lock().await.on_session_closed(
                &peer_meta.device_key,
                &peer_meta.wg_public,
                &peer_meta.pq_psk,
                was_authoritative,
            );
            if let Some(surviving) = surviving_peer {
                let changed = agent.inner.psk_table.lock().await.record_session(
                    &local_dev_key,
                    &surviving,
                    Instant::now(),
                );
                if changed {
                    agent.reapply_active_plan_on_psk_change().await;
                }
            } else if downgraded {
                agent
                    .emit_event(
                        "pq_psk_authoritative_closed",
                        json!({
                            "peer_device_key": peer_key_cleanup,
                            "peer_wg_public": BASE64_STANDARD.encode(peer_meta.wg_public),
                        }),
                    )
                    .await;
            }
        });

        if psk_changed {
            self.reapply_active_plan_on_psk_change().await;
            self.emit_event(
                "pq_psk_updated",
                json!({
                    "peer_device_key": peer_key_b64,
                    "peer_wg_public": BASE64_STANDARD.encode(peer.wg_public),
                }),
            )
            .await;
        }

        session
    }

    async fn forward_inbound_p2p_rpc(
        &self,
        frame: HybridFrame,
        peer: AuthenticatedPeer,
        reply_queue: Arc<PriorityFrameQueue>,
    ) {
        let rpc_id = self.inner.next_rpc_id.fetch_add(1, Ordering::Relaxed);
        let stream_id = frame.stream_id;
        let op = frame
            .header
            .get("op")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        let space_id = frame.header.get("space_id").cloned().unwrap_or(Value::Null);
        let params = frame
            .header
            .get("params")
            .cloned()
            .unwrap_or_else(|| json!({}));

        let (tx, rx) = oneshot::channel();
        self.inner.inbound_waiters.lock().await.insert(rpc_id, tx);

        let pipe_header = json!({
            "id": rpc_id,
            "kind": "inbound_rpc",
            "method": op,
            "body": {
                "peer_device_key": BASE64_STANDARD.encode(peer.device_key),
                "peer_account_pub": BASE64_STANDARD.encode(peer.account_pub),
                "peer_wg_public": BASE64_STANDARD.encode(peer.wg_public),
                "peer_device_name": peer.device_name,
                "peer_cert": peer.cert,
                "peer_capabilities": peer.peer_capabilities,
                "space_id": space_id,
                "params": params,
            }
        });
        let pipe_frame = if frame.payload.is_empty() {
            HybridFrame::control(stream_id, pipe_header, true)
        } else {
            HybridFrame::data(stream_id, pipe_header, frame.payload, true)
        };
        self.inner.pipe_outbound.enqueue(pipe_frame).await;

        let reply_frame = match tokio::time::timeout(Duration::from_secs(25), rx).await {
            Ok(Ok((resp_body, resp_payload))) => {
                let wire_hdr = json!({
                    "kind": "resp",
                    "body": resp_body,
                });
                if resp_payload.is_empty() {
                    HybridFrame::control(stream_id, wire_hdr, true)
                } else {
                    HybridFrame::data(stream_id, wire_hdr, resp_payload, true)
                }
            }
            _ => {
                self.inner.inbound_waiters.lock().await.remove(&rpc_id);
                HybridFrame::control(
                    stream_id,
                    json!({
                        "kind": "resp",
                        "body": { "success": false, "code": "timeout", "error": "inbound handler timeout" }
                    }),
                    true,
                )
            }
        };
        reply_queue.enqueue(reply_frame).await;
    }

    async fn get_or_connect_peer(
        &self,
        peer_device_key_hint: Option<&str>,
        endpoint: Option<&(String, u16)>,
        pinned_tls_fp: Option<[u8; 32]>,
    ) -> Result<Arc<ActiveP2pPeer>, (&'static str, String)> {
        if let Some(key_b64) = peer_device_key_hint {
            if let Some(existing) = self.inner.p2p_sessions.lock().await.get(key_b64).cloned() {
                return Ok(existing);
            }
        }
        let (host, port) = endpoint.ok_or_else(|| {
            (
                "bad_request",
                "endpoint [host, port] required when peer session is not cached".to_owned(),
            )
        })?;
        let (dev_seed, local_cert) = {
            let id = self.inner.identity.lock().await;
            let dev = id
                .device
                .as_ref()
                .ok_or_else(|| ("not_initialized", "device not initialized".to_owned()))?;
            let cert = id
                .device_cert
                .as_ref()
                .ok_or_else(|| ("not_initialized", "device certificate missing".to_owned()))?;
            (*dev.seed(), cert.clone())
        };
        let local_dev = DeviceKeys::from_seed(dev_seed).map_err(|e| (e.code(), e.to_string()))?;
        let cli_cfg = build_client_config(&local_dev, true, pinned_tls_fp)
            .map_err(|e| (e.code(), e.to_string()))?;

        let addr_str = format_host_port(host, *port);
        let tcp = tokio::time::timeout(Duration::from_secs(8), TcpStream::connect(&addr_str))
            .await
            .map_err(|_| ("timeout", format!("connect timeout to {addr_str}")))?
            .map_err(|e| ("not_found", format!("connect {addr_str} failed: {e}")))?;

        let (tls_stream, peer) = tokio::time::timeout(
            Duration::from_secs(10),
            client_handshake_auth(tcp, cli_cfg, &local_dev, &local_cert),
        )
        .await
        .map_err(|_| ("timeout", format!("TLS handshake timeout with {addr_str}")))?
        .map_err(|e| (e.code(), e.to_string()))?;

        Ok(self
            .on_authenticated_session(tls_stream, &local_dev, peer)
            .await)
    }

    async fn cmd_net_rpc_call(
        &self,
        body: &Value,
        raw_payload: Vec<u8>,
    ) -> Result<(Value, Vec<u8>), (&'static str, String)> {
        let peer_hint = body.get("peer_device_key").and_then(Value::as_str);
        let endpoint: Option<(String, u16)> = body
            .get("endpoint")
            .cloned()
            .map(serde_json::from_value)
            .transpose()
            .map_err(|e| ("bad_request", format!("invalid endpoint: {e}")))?;
        let pinned_fp = match body.get("pinned_tls_fp").and_then(Value::as_str) {
            Some(hex_str) if !hex_str.is_empty() => Some(
                hex_decode_32(hex_str)
                    .map_err(|_| ("invalid_invite", "invalid pinned_tls_fp".to_owned()))?,
            ),
            _ => None,
        };
        let op = body
            .get("op")
            .and_then(Value::as_str)
            .ok_or_else(|| ("bad_request", "missing op".to_owned()))?;
        let space_id = body.get("space_id").cloned().unwrap_or(Value::Null);
        let params = body.get("params").cloned().unwrap_or_else(|| json!({}));

        let session = self
            .get_or_connect_peer(peer_hint, endpoint.as_ref(), pinned_fp)
            .await?;

        let stream_id = session.next_stream_id.fetch_add(2, Ordering::Relaxed);
        let (tx, rx) = oneshot::channel();
        session.pending_streams.lock().await.insert(stream_id, tx);

        let wire_hdr = json!({
            "kind": "req",
            "op": op,
            "space_id": space_id,
            "params": params,
        });
        let out_frame = if raw_payload.is_empty() {
            HybridFrame::control(stream_id, wire_hdr, true)
        } else {
            HybridFrame::data(stream_id, wire_hdr, raw_payload, true)
        };
        session.outbound.enqueue(out_frame).await;

        let resp_frame = match tokio::time::timeout(Duration::from_secs(25), rx).await {
            Ok(Ok(f)) => f,
            _ => {
                session.pending_streams.lock().await.remove(&stream_id);
                return Err(("timeout", format!("P2P RPC {op} timed out")));
            }
        };

        let resp_body = resp_frame
            .header
            .get("body")
            .cloned()
            .unwrap_or(Value::Null);
        Ok((
            json!({
                "peer_device_key": BASE64_STANDARD.encode(session.peer_info.device_key),
                "peer_account_pub": BASE64_STANDARD.encode(session.peer_info.account_pub),
                "peer_wg_public": BASE64_STANDARD.encode(session.peer_info.wg_public),
                "peer_cert": session.peer_info.cert,
                "peer_capabilities": session.peer_info.peer_capabilities,
                "response": resp_body,
            }),
            resp_frame.payload,
        ))
    }

    // ── Secret-free TUN Plan Bridge (`cubby-netd` `tunnel/3`) ──────────────

    async fn cmd_tun_apply_plan(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let ipc_path = body
            .get("ipc_path")
            .and_then(Value::as_str)
            .map(PathBuf::from)
            .unwrap_or_else(|| self.inner.netd_ipc_path.clone());
        let plan_val = body.get("plan").cloned().unwrap_or_else(|| body.clone());
        let plan: TunnelPlan = serde_json::from_value(plan_val)
            .map_err(|e| ("invalid_config", format!("invalid TunnelPlan: {e}")))?;

        let snapshot = {
            let id = self.inner.identity.lock().await;
            let dev = id
                .device
                .as_ref()
                .ok_or_else(|| ("not_initialized", "device not initialized".to_owned()))?;
            let psk_table = self.inner.psk_table.lock().await;
            assemble_tunnel_v3_snapshot(dev, &psk_table, &plan)
                .map_err(|e| ("invalid_config", e.to_string()))?
        };

        *self.inner.active_plan.lock().await = Some(plan);
        let cfg_val = serde_json::to_value(snapshot).map_err(|e| ("internal", e.to_string()))?;
        let applied = call_netd(&ipc_path, "apply_config", cfg_val).await?;
        let status = call_netd(&ipc_path, "get_status", json!({}))
            .await
            .unwrap_or_else(|_| json!({}));
        Ok(json!({
            "applied": applied,
            "daemon": status,
        }))
    }

    async fn cmd_tun_status(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let ipc_path = body
            .get("ipc_path")
            .and_then(Value::as_str)
            .map(PathBuf::from)
            .unwrap_or_else(|| self.inner.netd_ipc_path.clone());
        match call_netd(&ipc_path, "get_status", json!({})).await {
            Ok(mut st) => {
                if let Some(obj) = st.as_object_mut() {
                    obj.insert("available".to_owned(), json!(true));
                }
                Ok(st)
            }
            Err((code, msg)) => Ok(json!({
                "available": false,
                "running": false,
                "degraded": false,
                "data_plane_pq": false,
                "applied_config_id": 0,
                "virtual_spaces": [],
                "peers": [],
                "errors": [format!("{code}: {msg}")],
            })),
        }
    }

    async fn cmd_tun_stop(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        *self.inner.active_plan.lock().await = None;
        let ipc_path = body
            .get("ipc_path")
            .and_then(Value::as_str)
            .map(PathBuf::from)
            .unwrap_or_else(|| self.inner.netd_ipc_path.clone());
        match call_netd(&ipc_path, "stop_tunnel", json!({})).await {
            Ok(res) => Ok(res),
            Err(("tun_unavailable", _)) => Ok(json!({ "running": false, "available": false })),
            Err(e) => Err(e),
        }
    }

    async fn reapply_active_plan_on_psk_change(&self) {
        let Some(plan) = self.inner.active_plan.lock().await.clone() else {
            return;
        };
        let snapshot = {
            let id = self.inner.identity.lock().await;
            let Some(dev) = id.device.as_ref() else {
                return;
            };
            let psk_table = self.inner.psk_table.lock().await;
            let Ok(snap) = assemble_tunnel_v3_snapshot(dev, &psk_table, &plan) else {
                return;
            };
            snap
        };
        if let Ok(cfg_val) = serde_json::to_value(snapshot) {
            let _ = call_netd(&self.inner.netd_ipc_path, "apply_config", cfg_val).await;
        }
    }
}

fn hydrate_identity(loaded: Option<VaultPlaintext>) -> Result<IdentityMemory, String> {
    let Some(v) = loaded else {
        return Ok(IdentityMemory {
            account: None,
            account_pub_b64: None,
            account_name: None,
            device: None,
            device_name: None,
            role: None,
            device_cert: None,
        });
    };
    let account = match v.account_seed_b64 {
        Some(ref b64) => {
            let seed =
                decode_b64_exact::<SEED_LEN>("account_seed", b64).map_err(|e| e.to_string())?;
            Some(AccountKeys::from_seed(seed))
        }
        None => None,
    };
    let device = match v.device_seed_b64 {
        Some(ref b64) => {
            let seed =
                decode_b64_exact::<SEED_LEN>("device_seed", b64).map_err(|e| e.to_string())?;
            Some(DeviceKeys::from_seed(seed).map_err(|e| e.to_string())?)
        }
        None => None,
    };
    Ok(IdentityMemory {
        account,
        account_pub_b64: v.account_pub_b64,
        account_name: v.account_name,
        device,
        device_name: v.device_name,
        role: v.role,
        device_cert: v.device_cert,
    })
}

fn format_host_port(host: &str, port: u16) -> String {
    if host.contains(':') && !host.starts_with('[') {
        format!("[{host}]:{port}")
    } else {
        format!("{host}:{port}")
    }
}

async fn bind_dual_stack_tcp(bind_host: &str, port: u16) -> std::io::Result<TcpListener> {
    if bind_host == "::" || bind_host == "[::]" {
        let sock = Socket::new(Domain::IPV6, Type::STREAM, Some(Protocol::TCP));
        if let Ok(sock) = sock {
            let _ = sock.set_only_v6(false);
            let _ = sock.set_reuse_address(true);
            let _ = sock.set_nonblocking(true);
            let addr = SocketAddr::new(IpAddr::V6(Ipv6Addr::UNSPECIFIED), port);
            if sock.bind(&addr.into()).is_ok() && sock.listen(128).is_ok() {
                let std_listener: std::net::TcpListener = sock.into();
                return TcpListener::from_std(std_listener);
            }
        }
        return TcpListener::bind(SocketAddr::from((Ipv4Addr::UNSPECIFIED, port))).await;
    }
    let clean = bind_host.trim_matches(|c| c == '[' || c == ']');
    let ip: IpAddr = clean
        .parse()
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidInput, e))?;
    TcpListener::bind(SocketAddr::new(ip, port)).await
}

#[cfg(test)]
mod tests {
    use super::*;

    async fn pipe_call(
        tx: &mut tokio::io::DuplexStream,
        rx: &mut tokio::io::DuplexStream,
        id: u64,
        method: &str,
        body: Value,
        payload: Vec<u8>,
    ) -> (Value, Vec<u8>) {
        let hdr = json!({
            "id": id,
            "kind": "req",
            "method": method,
            "body": body,
        });
        let frame = if payload.is_empty() {
            HybridFrame::control(id as u32, hdr, true)
        } else {
            HybridFrame::data(id as u32, hdr, payload, true)
        };
        write_frame(tx, &frame).await.expect("write req");
        loop {
            let got = read_frame(rx).await.expect("read").expect("frame");
            if got.header.get("kind").and_then(Value::as_str) == Some("resp")
                && got.header.get("id").and_then(Value::as_u64) == Some(id)
            {
                return (got.header, got.payload);
            }
        }
    }

    #[tokio::test]
    async fn two_agents_pair_device_and_transfer_binary_file_chunk_over_pq_tls() {
        let base_dir = std::env::temp_dir().join(format!(
            "cubby-agent-e2e-{}-{}",
            std::process::id(),
            now_unix()
        ));
        let dir_a = base_dir.join("primary");
        let dir_b = base_dir.join("subordinate");

        let agent_a = AgentHandle::new(dir_a, None).expect("agent a");
        let agent_b = AgentHandle::new(dir_b, None).expect("agent b");

        let (mut py_to_a, a_stdin) = tokio::io::duplex(2 * 1024 * 1024);
        let (a_stdout, mut py_from_a) = tokio::io::duplex(2 * 1024 * 1024);
        let task_a = tokio::spawn(agent_a.clone().run_stdio_bridge(a_stdin, a_stdout));

        let (mut py_to_b, b_stdin) = tokio::io::duplex(2 * 1024 * 1024);
        let (b_stdout, mut py_from_b) = tokio::io::duplex(2 * 1024 * 1024);
        let task_b = tokio::spawn(agent_b.clone().run_stdio_bridge(b_stdin, b_stdout));

        // 1. Primary creates account & starts TLS 1.3 X25519MLKEM768 listener on ephemeral port.
        let (resp, _) = pipe_call(
            &mut py_to_a,
            &mut py_from_a,
            1,
            "crypto.create_account",
            json!({ "name": "Alice", "device_name": "Alice-Desktop" }),
            Vec::new(),
        )
        .await;
        assert_eq!(resp["ok"], json!(true));

        let (resp, _) = pipe_call(
            &mut py_to_a,
            &mut py_from_a,
            2,
            "net.start_listener",
            json!({ "bind": "127.0.0.1", "port": 0 }),
            Vec::new(),
        )
        .await;
        let port_a = resp["result"]["port"].as_u64().expect("port") as u16;

        // 2. Primary creates 300s pair offer; Subordinate pairs remotely while Primary confirms!
        let (offer_resp, _) = pipe_call(
            &mut py_to_a,
            &mut py_from_a,
            3,
            "pair.create_offer",
            json!({ "endpoints": [["127.0.0.1", port_a]] }),
            Vec::new(),
        )
        .await;
        let pair_code = offer_resp["result"]["pair_code"]
            .as_str()
            .expect("pair code")
            .to_owned();
        let offer_id = offer_resp["result"]["offer_id"]
            .as_str()
            .expect("offer_id")
            .to_owned();

        let pair_b_task = tokio::spawn(async move {
            let (resp_b, _) = pipe_call(
                &mut py_to_b,
                &mut py_from_b,
                10,
                "pair.request_remote",
                json!({ "pair_code": pair_code, "device_name": "Alice-Laptop" }),
                Vec::new(),
            )
            .await;
            assert_eq!(resp_b["ok"], json!(true));
            (py_to_b, py_from_b)
        });

        // Wait for `pair_request_pending` event on Primary's stdout, then call `pair.confirm`!
        loop {
            let ev = read_frame(&mut py_from_a).await.expect("read").expect("ev");
            if ev.header.get("method").and_then(Value::as_str) == Some("pair_request_pending") {
                break;
            }
        }
        let (confirm_resp, _) = pipe_call(
            &mut py_to_a,
            &mut py_from_a,
            4,
            "pair.confirm",
            json!({ "offer_id": offer_id, "accept": true }),
            Vec::new(),
        )
        .await;
        assert_eq!(confirm_resp["ok"], json!(true));
        let (mut py_to_b, mut py_from_b) = pair_b_task.await.expect("pair b join");

        // 3. Subordinate sends a 256 KiB raw binary file chunk over P2P RPC to Primary,
        // Primary's simulated Python handler echoes back a raw binary chunk — ZERO Base64!
        let primary_inbound = tokio::spawn(async move {
            loop {
                let f = read_frame(&mut py_from_a)
                    .await
                    .expect("read a")
                    .expect("frame");
                if f.header.get("kind").and_then(Value::as_str) == Some("inbound_rpc") {
                    assert_eq!(
                        f.header.get("method").and_then(Value::as_str),
                        Some("file.read_stream")
                    );
                    assert_eq!(f.payload.len(), 256 * 1024);
                    let rpc_id = f.header["id"].as_u64().expect("rpc_id");
                    let reply = HybridFrame::data(
                        f.stream_id,
                        json!({
                            "id": rpc_id,
                            "kind": "inbound_resp",
                            "body": { "success": true, "eof": true }
                        }),
                        vec![0x7au8; 256 * 1024],
                        true,
                    );
                    write_frame(&mut py_to_a, &reply)
                        .await
                        .expect("write inbound_resp");
                    break;
                }
            }
            (py_to_a, py_from_a)
        });

        let (rpc_resp, raw_reply) = pipe_call(
            &mut py_to_b,
            &mut py_from_b,
            11,
            "net.rpc_call",
            json!({
                "endpoint": ["127.0.0.1", port_a],
                "op": "file.read_stream",
                "space_id": "0123456789abcdef0123456789abcdef",
                "params": { "share_id": "docs", "offset": 0 }
            }),
            vec![0x3cu8; 256 * 1024],
        )
        .await;
        assert_eq!(rpc_resp["ok"], json!(true));
        assert_eq!(rpc_resp["result"]["response"]["success"], json!(true));
        assert_eq!(raw_reply.len(), 256 * 1024);
        assert_eq!(raw_reply[0], 0x7a);

        let (_py_to_a, _py_from_a) = primary_inbound.await.expect("primary handler");
        agent_a.shutdown().await;
        agent_b.shutdown().await;
        drop(py_to_b);
        task_a.abort();
        task_b.abort();
        let _ = std::fs::remove_dir_all(&base_dir);
    }
}
