//! Hybrid post-quantum TLS 1.3 (`X25519MLKEM768` only, zero downgrade),
//! `cubby.auth/1` & `cubby.pair-auth/1` channel-bound handshakes, and
//! Simultaneous Open deterministic `PQ-PSK` arbitration.

use std::collections::BTreeMap;
use std::fmt;
use std::sync::Arc;
use std::time::{Duration, Instant};

use aws_lc_rs::signature::{ED25519, UnparsedPublicKey};
use base64::prelude::*;
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::CryptoProvider;
use rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use rustls::server::danger::{ClientCertVerified, ClientCertVerifier};
use rustls::{
    ClientConfig, DigitallySignedStruct, DistinguishedName, Error as RustlsError, ServerConfig,
    SignatureScheme,
};
use serde_json::{Value, json};
use tokio::io::{AsyncRead, AsyncWrite};
use tokio_rustls::{TlsAcceptor, TlsConnector};

use crate::canonical::{fingerprint_raw_key, sha256};
use crate::frame::{FrameType, HybridFrame, read_frame, write_frame};
use crate::keys::{
    CryptoError, DeviceKeys, ED25519_PK_LEN, ML_DSA_65_PK_LEN, ML_DSA_65_SIG_LEN, X25519_KEY_LEN,
    decode_b64_exact, verify_mldsa65_domain,
};
use crate::records::verify_device_cert;
use crate::x509_ed25519::{
    build_ed25519_pkcs8_der, build_self_signed_ed25519_cert, extract_and_verify_ed25519_cert,
};

pub const EXPORTER_AUTH_BIND: &[u8] = b"EXPORTER-cubby-auth-bind-v1";
pub const EXPORTER_WG_PSK: &[u8] = b"EXPORTER-cubby-wg-psk-v1";
pub const M2_AUTH_CAPABILITIES: &[&str] =
    &["dag.v2", "files.v1", "chat.v1", "lan-gateway.v1"];
const DOMAIN_AUTH_BIND: &[u8] = b"cubby/auth-bind/v1\0";
const DOMAIN_PAIR_BIND: &[u8] = b"cubby/pair-bind/v1\0";

#[derive(Debug)]
pub enum HandshakeError {
    PqHandshakeRequired(String),
    InvalidProof(String),
    BadRequest(String),
    PairExpired,
    PairConsumed,
    Io(String),
}

impl HandshakeError {
    pub fn code(&self) -> &'static str {
        match self {
            Self::PqHandshakeRequired(_) => "pq_handshake_required",
            Self::InvalidProof(_) => "invalid_proof",
            Self::BadRequest(_) => "bad_request",
            Self::PairExpired => "pair_expired",
            Self::PairConsumed => "pair_consumed",
            Self::Io(_) => "internal",
        }
    }
}

impl fmt::Display for HandshakeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::PqHandshakeRequired(m)
            | Self::InvalidProof(m)
            | Self::BadRequest(m)
            | Self::Io(m) => f.write_str(m),
            Self::PairExpired => f.write_str("pairing offer expired"),
            Self::PairConsumed => f.write_str("pairing offer already consumed or pending"),
        }
    }
}

impl std::error::Error for HandshakeError {}

/// CryptoProvider locked strictly to TLS 1.3 + `X25519MLKEM768` hybrid post-quantum KEM
/// and contract-approved cipher suites (`AES-256-GCM-SHA384`, `ChaCha20-Poly1305-SHA256`).
pub fn pq_only_crypto_provider() -> Arc<CryptoProvider> {
    let mut provider = rustls::crypto::aws_lc_rs::default_provider();
    provider.kx_groups = vec![rustls::crypto::aws_lc_rs::kx_group::X25519MLKEM768];
    provider.cipher_suites = vec![
        rustls::crypto::aws_lc_rs::cipher_suite::TLS13_AES_256_GCM_SHA384,
        rustls::crypto::aws_lc_rs::cipher_suite::TLS13_CHACHA20_POLY1305_SHA256,
    ];
    Arc::new(provider)
}

fn verify_ed25519_tls_sig(
    message: &[u8],
    cert: &CertificateDer<'_>,
    dss: &DigitallySignedStruct,
) -> Result<HandshakeSignatureValid, RustlsError> {
    if dss.scheme != SignatureScheme::ED25519 {
        return Err(RustlsError::PeerIncompatible(
            rustls::PeerIncompatible::NoSignatureSchemesInCommon,
        ));
    }
    let tls_pub = extract_and_verify_ed25519_cert(cert.as_ref())
        .map_err(|_| RustlsError::InvalidCertificate(rustls::CertificateError::BadEncoding))?;
    UnparsedPublicKey::new(&ED25519, &tls_pub)
        .verify(message, dss.signature())
        .map_err(|_| RustlsError::InvalidCertificate(rustls::CertificateError::BadSignature))?;
    Ok(HandshakeSignatureValid::assertion())
}

#[derive(Debug)]
struct Ed25519TransportServerVerifier {
    pinned_server_tls_fp: Option<[u8; 32]>,
}

impl ServerCertVerifier for Ed25519TransportServerVerifier {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, RustlsError> {
        let tls_pub = extract_and_verify_ed25519_cert(end_entity.as_ref())
            .map_err(|_| RustlsError::InvalidCertificate(rustls::CertificateError::BadEncoding))?;
        if let Some(expected_fp) = &self.pinned_server_tls_fp {
            if &fingerprint_raw_key(&tls_pub) != expected_fp {
                return Err(RustlsError::InvalidCertificate(
                    rustls::CertificateError::ApplicationVerificationFailure,
                ));
            }
        }
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        _message: &[u8],
        _cert: &CertificateDer<'_>,
        _dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RustlsError> {
        Err(RustlsError::PeerIncompatible(
            rustls::PeerIncompatible::Tls12NotOfferedOrEnabled,
        ))
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RustlsError> {
        verify_ed25519_tls_sig(message, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![SignatureScheme::ED25519]
    }
}

#[derive(Debug)]
struct Ed25519TransportClientVerifier {
    allow_unauthenticated_pairing: bool,
}

impl ClientCertVerifier for Ed25519TransportClientVerifier {
    fn root_hint_subjects(&self) -> &[DistinguishedName] {
        &[]
    }

    fn client_auth_mandatory(&self) -> bool {
        !self.allow_unauthenticated_pairing
    }

    fn verify_client_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _now: UnixTime,
    ) -> Result<ClientCertVerified, RustlsError> {
        let _ = extract_and_verify_ed25519_cert(end_entity.as_ref())
            .map_err(|_| RustlsError::InvalidCertificate(rustls::CertificateError::BadEncoding))?;
        Ok(ClientCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        _message: &[u8],
        _cert: &CertificateDer<'_>,
        _dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RustlsError> {
        Err(RustlsError::PeerIncompatible(
            rustls::PeerIncompatible::Tls12NotOfferedOrEnabled,
        ))
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RustlsError> {
        verify_ed25519_tls_sig(message, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![SignatureScheme::ED25519]
    }
}

pub fn build_server_config(
    device: &DeviceKeys,
    allow_pairing_clients: bool,
) -> Result<Arc<ServerConfig>, CryptoError> {
    let provider = pq_only_crypto_provider();
    let (cert_der, _) = build_self_signed_ed25519_cert(device.tls_seed())?;
    let key_der = build_ed25519_pkcs8_der(device.tls_seed());
    let verifier = Arc::new(Ed25519TransportClientVerifier {
        allow_unauthenticated_pairing: allow_pairing_clients,
    });
    let cfg = ServerConfig::builder_with_provider(provider)
        .with_protocol_versions(&[&rustls::version::TLS13])
        .map_err(|e| CryptoError::Internal(format!("TLS 1.3 version config: {e}")))?
        .with_client_cert_verifier(verifier)
        .with_single_cert(vec![cert_der], key_der)
        .map_err(|e| CryptoError::Internal(format!("TLS server cert config: {e}")))?;
    Ok(Arc::new(cfg))
}

pub fn build_client_config(
    device: &DeviceKeys,
    send_client_cert: bool,
    pinned_server_tls_fp: Option<[u8; 32]>,
) -> Result<Arc<ClientConfig>, CryptoError> {
    let provider = pq_only_crypto_provider();
    let verifier = Arc::new(Ed25519TransportServerVerifier {
        pinned_server_tls_fp,
    });
    let builder = ClientConfig::builder_with_provider(provider)
        .with_protocol_versions(&[&rustls::version::TLS13])
        .map_err(|e| CryptoError::Internal(format!("TLS 1.3 version config: {e}")))?
        .dangerous()
        .with_custom_certificate_verifier(verifier);

    let cfg = if send_client_cert {
        let (cert_der, _) = build_self_signed_ed25519_cert(device.tls_seed())?;
        let key_der = build_ed25519_pkcs8_der(device.tls_seed());
        builder
            .with_client_auth_cert(vec![cert_der], key_der)
            .map_err(|e| CryptoError::Internal(format!("TLS client cert config: {e}")))?
    } else {
        builder.with_no_client_auth()
    };
    Ok(Arc::new(cfg))
}

fn classify_tls_error(err: std::io::Error) -> HandshakeError {
    let text = err.to_string();
    let lower = text.to_ascii_lowercase();
    if lower.contains("incompatible")
        || lower.contains("handshake")
        || lower.contains("protocolversion")
        || lower.contains("alert")
        || lower.contains("keyshare")
        || lower.contains("cipher")
    {
        HandshakeError::PqHandshakeRequired(format!(
            "TLS 1.3 X25519MLKEM768 handshake required: {text}"
        ))
    } else if lower.contains("certificate") {
        HandshakeError::InvalidProof(format!("TLS transport certificate rejected: {text}"))
    } else {
        HandshakeError::PqHandshakeRequired(format!("TLS handshake failed: {text}"))
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AuthenticatedPeer {
    pub account_pub: [u8; ML_DSA_65_PK_LEN],
    pub device_key: [u8; ML_DSA_65_PK_LEN],
    pub tls_pub: [u8; ED25519_PK_LEN],
    pub wg_public: [u8; X25519_KEY_LEN],
    pub device_name: String,
    pub cert: Value,
    pub pq_psk: [u8; 32],
    pub local_is_tls_client: bool,
    pub peer_capabilities: Vec<String>,
}

impl AuthenticatedPeer {
    /// True iff this session is the Simultaneous Open authoritative `PQ-PSK` source
    /// (`min(local_dev_key, peer_dev_key)` acting as TLS client).
    pub fn is_authoritative_psk_session(&self, local_device_key: &[u8; ML_DSA_65_PK_LEN]) -> bool {
        if local_device_key < &self.device_key {
            self.local_is_tls_client
        } else {
            !self.local_is_tls_client
        }
    }
}

pub fn compute_wg_psk_context(
    dev_a: &[u8; ML_DSA_65_PK_LEN],
    dev_b: &[u8; ML_DSA_65_PK_LEN],
) -> [u8; 64] {
    let (lo, hi) = if dev_a <= dev_b {
        (dev_a, dev_b)
    } else {
        (dev_b, dev_a)
    };
    let mut ctx = [0u8; 64];
    ctx[..32].copy_from_slice(&sha256(lo));
    ctx[32..].copy_from_slice(&sha256(hi));
    ctx
}

fn sign_auth_binding(
    device: &DeviceKeys,
    role: &str,
    binding: &[u8; 32],
) -> Result<String, HandshakeError> {
    let mut body = Vec::with_capacity(role.len() + 1 + 32);
    body.extend_from_slice(role.as_bytes());
    body.push(0);
    body.extend_from_slice(binding);
    let sig = device
        .sign_domain_message(DOMAIN_AUTH_BIND, &body)
        .map_err(|e| HandshakeError::Io(e.to_string()))?;
    Ok(BASE64_STANDARD.encode(sig))
}

struct VerifiedPeerAuth {
    account_pub: [u8; ML_DSA_65_PK_LEN],
    device_key: [u8; ML_DSA_65_PK_LEN],
    wg_public: [u8; X25519_KEY_LEN],
    device_name: String,
    cert: Value,
    peer_capabilities: Vec<String>,
}

fn verify_peer_auth_frame(
    frame: &HybridFrame,
    expected_peer_role: &str,
    peer_tls_pub: &[u8; 32],
    binding: &[u8; 32],
) -> Result<VerifiedPeerAuth, HandshakeError> {
    if frame.frame_type != FrameType::Auth || frame.stream_id != 0 || !frame.payload.is_empty() {
        return Err(HandshakeError::InvalidProof(
            "first frame must be stream 0 AUTH without binary payload".to_owned(),
        ));
    }
    let obj = frame
        .header
        .as_object()
        .ok_or_else(|| HandshakeError::InvalidProof("AUTH header must be object".to_owned()))?;
    if obj.get("schema").and_then(Value::as_str) != Some("cubby.auth/1") {
        return Err(HandshakeError::InvalidProof(
            "unexpected auth schema".to_owned(),
        ));
    }
    if obj.get("role").and_then(Value::as_str) != Some(expected_peer_role) {
        return Err(HandshakeError::InvalidProof(
            "peer auth role mismatch (reflection blocked)".to_owned(),
        ));
    }
    let cert = obj
        .get("cert")
        .cloned()
        .ok_or_else(|| HandshakeError::InvalidProof("missing DeviceCert".to_owned()))?;
    verify_device_cert(&cert).map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;

    let cert_obj = cert
        .as_object()
        .ok_or_else(|| HandshakeError::InvalidProof("cert must be object".to_owned()))?;
    let account_pub = decode_b64_exact::<ML_DSA_65_PK_LEN>(
        "cert.account_pub",
        cert_obj
            .get("account_pub")
            .and_then(Value::as_str)
            .unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let device_key = decode_b64_exact::<ML_DSA_65_PK_LEN>(
        "cert.device_key",
        cert_obj
            .get("device_key")
            .and_then(Value::as_str)
            .unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let cert_tls_pub = decode_b64_exact::<ED25519_PK_LEN>(
        "cert.tls_pub",
        cert_obj
            .get("tls_pub")
            .and_then(Value::as_str)
            .unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    if &cert_tls_pub != peer_tls_pub {
        return Err(HandshakeError::InvalidProof(
            "DeviceCert tls_pub does not match peer TLS certificate".to_owned(),
        ));
    }
    let wg_public = decode_b64_exact::<X25519_KEY_LEN>(
        "cert.wg_public",
        cert_obj
            .get("wg_public")
            .and_then(Value::as_str)
            .unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let device_name = cert_obj
        .get("device_name")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();

    let sig_b64 = obj
        .get("sig_binding")
        .and_then(Value::as_str)
        .ok_or_else(|| HandshakeError::InvalidProof("missing sig_binding".to_owned()))?;
    let sig_raw = decode_b64_exact::<ML_DSA_65_SIG_LEN>("sig_binding", sig_b64)
        .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;

    let mut body = Vec::with_capacity(expected_peer_role.len() + 1 + 32);
    body.extend_from_slice(expected_peer_role.as_bytes());
    body.push(0);
    body.extend_from_slice(binding);
    verify_mldsa65_domain(&device_key, DOMAIN_AUTH_BIND, &body, &sig_raw)
        .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;

    let peer_capabilities = match obj.get("capabilities") {
        None => Vec::new(),
        Some(Value::Array(items)) => {
            if items.len() > 32 {
                return Err(HandshakeError::InvalidProof(
                    "capabilities exceeds maximum 32 entries".to_owned(),
                ));
            }
            let mut caps = Vec::with_capacity(items.len());
            for item in items {
                let Some(cap) = item.as_str() else {
                    return Err(HandshakeError::InvalidProof(
                        "capabilities entries must be strings".to_owned(),
                    ));
                };
                if cap.len() > 64 {
                    return Err(HandshakeError::InvalidProof(
                        "capability entry exceeds 64 bytes".to_owned(),
                    ));
                }
                caps.push(cap.to_owned());
            }
            caps
        }
        Some(_) => {
            return Err(HandshakeError::InvalidProof(
                "capabilities must be an array of strings".to_owned(),
            ));
        }
    };

    Ok(VerifiedPeerAuth {
        account_pub,
        device_key,
        wg_public,
        device_name,
        cert,
        peer_capabilities,
    })
}

/// Path A (`cubby.auth/1`) outbound client handshake + `PQ-PSK` export.
pub async fn client_handshake_auth<S>(
    tcp: S,
    client_cfg: Arc<ClientConfig>,
    local_device: &DeviceKeys,
    local_cert: &Value,
) -> Result<(tokio_rustls::client::TlsStream<S>, AuthenticatedPeer), HandshakeError>
where
    S: AsyncRead + AsyncWrite + Unpin,
{
    let connector = TlsConnector::from(client_cfg);
    let domain = ServerName::try_from("cubby.mesh")
        .map_err(|e| HandshakeError::Io(format!("invalid server name: {e}")))?;
    let mut tls = connector
        .connect(domain, tcp)
        .await
        .map_err(classify_tls_error)?;

    let peer_tls_pub = {
        let (_, conn) = tls.get_ref();
        if conn.negotiated_key_exchange_group().map(|g| g.name())
            != Some(rustls::NamedGroup::X25519MLKEM768)
        {
            return Err(HandshakeError::PqHandshakeRequired(
                "negotiated group is not X25519MLKEM768".to_owned(),
            ));
        }
        let cert = conn
            .peer_certificates()
            .and_then(|c| c.first())
            .ok_or_else(|| HandshakeError::InvalidProof("missing server TLS cert".to_owned()))?;
        extract_and_verify_ed25519_cert(cert.as_ref())
            .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?
    };

    let mut binding = [0u8; 32];
    tls.get_ref()
        .1
        .export_keying_material(&mut binding, EXPORTER_AUTH_BIND, Some(b""))
        .map_err(|e| HandshakeError::Io(format!("TLS exporter failed: {e}")))?;

    let sig_binding = sign_auth_binding(local_device, "client", &binding)?;
    let auth_frame = HybridFrame::auth(json!({
        "schema": "cubby.auth/1",
        "role": "client",
        "cert": local_cert,
        "sig_binding": sig_binding,
        "capabilities": M2_AUTH_CAPABILITIES,
    }));
    write_frame(&mut tls, &auth_frame)
        .await
        .map_err(|e| HandshakeError::Io(e.to_string()))?;

    let peer_frame = read_frame(&mut tls)
        .await
        .map_err(|e| HandshakeError::Io(e.to_string()))?
        .ok_or_else(|| HandshakeError::InvalidProof("EOF before server cubby.auth/1".to_owned()))?;

    let verified = verify_peer_auth_frame(&peer_frame, "server", &peer_tls_pub, &binding)?;

    let ctx = compute_wg_psk_context(local_device.device_key_bytes(), &verified.device_key);
    let mut pq_psk = [0u8; 32];
    tls.get_ref()
        .1
        .export_keying_material(&mut pq_psk, EXPORTER_WG_PSK, Some(&ctx))
        .map_err(|e| HandshakeError::Io(format!("PQ-PSK exporter failed: {e}")))?;

    Ok((
        tls,
        AuthenticatedPeer {
            account_pub: verified.account_pub,
            device_key: verified.device_key,
            tls_pub: peer_tls_pub,
            wg_public: verified.wg_public,
            device_name: verified.device_name,
            cert: verified.cert,
            pq_psk,
            local_is_tls_client: true,
            peer_capabilities: verified.peer_capabilities,
        },
    ))
}

/// Path A (`cubby.auth/1`) inbound server handshake + `PQ-PSK` export.
pub async fn server_handshake_auth<S>(
    tcp: S,
    server_cfg: Arc<ServerConfig>,
    local_device: &DeviceKeys,
    local_cert: &Value,
) -> Result<(tokio_rustls::server::TlsStream<S>, AuthenticatedPeer), HandshakeError>
where
    S: AsyncRead + AsyncWrite + Unpin,
{
    let acceptor = TlsAcceptor::from(server_cfg);
    let tls = acceptor.accept(tcp).await.map_err(classify_tls_error)?;
    complete_server_auth_after_tls(tls, local_device, local_cert).await
}

pub async fn accept_pq_tls_server<S>(
    tcp: S,
    server_cfg: Arc<ServerConfig>,
) -> Result<(tokio_rustls::server::TlsStream<S>, bool), HandshakeError>
where
    S: AsyncRead + AsyncWrite + Unpin,
{
    let acceptor = TlsAcceptor::from(server_cfg);
    let tls = acceptor.accept(tcp).await.map_err(classify_tls_error)?;
    let (_, conn) = tls.get_ref();
    if conn.negotiated_key_exchange_group().map(|g| g.name())
        != Some(rustls::NamedGroup::X25519MLKEM768)
    {
        return Err(HandshakeError::PqHandshakeRequired(
            "negotiated group is not X25519MLKEM768".to_owned(),
        ));
    }
    let has_client_cert = conn.peer_certificates().is_some_and(|c| !c.is_empty());
    Ok((tls, has_client_cert))
}

pub async fn complete_server_auth_after_tls<S>(
    mut tls: tokio_rustls::server::TlsStream<S>,
    local_device: &DeviceKeys,
    local_cert: &Value,
) -> Result<(tokio_rustls::server::TlsStream<S>, AuthenticatedPeer), HandshakeError>
where
    S: AsyncRead + AsyncWrite + Unpin,
{
    let peer_tls_pub = {
        let (_, conn) = tls.get_ref();
        if conn.negotiated_key_exchange_group().map(|g| g.name())
            != Some(rustls::NamedGroup::X25519MLKEM768)
        {
            return Err(HandshakeError::PqHandshakeRequired(
                "negotiated group is not X25519MLKEM768".to_owned(),
            ));
        }
        let cert = conn
            .peer_certificates()
            .and_then(|c| c.first())
            .ok_or_else(|| HandshakeError::InvalidProof("missing client TLS cert".to_owned()))?;
        extract_and_verify_ed25519_cert(cert.as_ref())
            .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?
    };

    let mut binding = [0u8; 32];
    tls.get_ref()
        .1
        .export_keying_material(&mut binding, EXPORTER_AUTH_BIND, Some(b""))
        .map_err(|e| HandshakeError::Io(format!("TLS exporter failed: {e}")))?;

    let sig_binding = sign_auth_binding(local_device, "server", &binding)?;
    let auth_frame = HybridFrame::auth(json!({
        "schema": "cubby.auth/1",
        "role": "server",
        "cert": local_cert,
        "sig_binding": sig_binding,
        "capabilities": M2_AUTH_CAPABILITIES,
    }));
    write_frame(&mut tls, &auth_frame)
        .await
        .map_err(|e| HandshakeError::Io(e.to_string()))?;

    let peer_frame = read_frame(&mut tls)
        .await
        .map_err(|e| HandshakeError::Io(e.to_string()))?
        .ok_or_else(|| HandshakeError::InvalidProof("EOF before client cubby.auth/1".to_owned()))?;

    let verified = verify_peer_auth_frame(&peer_frame, "client", &peer_tls_pub, &binding)?;

    let ctx = compute_wg_psk_context(local_device.device_key_bytes(), &verified.device_key);
    let mut pq_psk = [0u8; 32];
    tls.get_ref()
        .1
        .export_keying_material(&mut pq_psk, EXPORTER_WG_PSK, Some(&ctx))
        .map_err(|e| HandshakeError::Io(format!("PQ-PSK exporter failed: {e}")))?;

    Ok((
        tls,
        AuthenticatedPeer {
            account_pub: verified.account_pub,
            device_key: verified.device_key,
            tls_pub: peer_tls_pub,
            wg_public: verified.wg_public,
            device_name: verified.device_name,
            cert: verified.cert,
            pq_psk,
            local_is_tls_client: false,
            peer_capabilities: verified.peer_capabilities,
        },
    ))
}

// ── Path B: Unpaired new device pairing handshake (`cubby.pair-auth/1`) ────

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ClientPairClaim {
    pub offer_id: String,
    pub pair_token: String,
    pub device_key: [u8; ML_DSA_65_PK_LEN],
    pub tls_pub: [u8; ED25519_PK_LEN],
    pub wg_public: [u8; X25519_KEY_LEN],
    pub device_name: String,
}

pub async fn client_pair_request<S>(
    tcp: S,
    primary_tls_fp: [u8; 32],
    local_device: &DeviceKeys,
    device_name: &str,
    offer_id: &str,
    pair_token: &str,
) -> Result<Value, HandshakeError>
where
    S: AsyncRead + AsyncWrite + Unpin,
{
    let client_cfg = build_client_config(local_device, false, Some(primary_tls_fp))
        .map_err(|e| HandshakeError::Io(e.to_string()))?;
    let connector = TlsConnector::from(client_cfg);
    let domain = ServerName::try_from("cubby.mesh")
        .map_err(|e| HandshakeError::Io(format!("invalid server name: {e}")))?;
    let mut tls = connector
        .connect(domain, tcp)
        .await
        .map_err(classify_tls_error)?;

    let server_tls_pub = {
        let (_, conn) = tls.get_ref();
        if conn.negotiated_key_exchange_group().map(|g| g.name())
            != Some(rustls::NamedGroup::X25519MLKEM768)
        {
            return Err(HandshakeError::PqHandshakeRequired(
                "negotiated group is not X25519MLKEM768".to_owned(),
            ));
        }
        let cert = conn
            .peer_certificates()
            .and_then(|c| c.first())
            .ok_or_else(|| HandshakeError::InvalidProof("missing primary TLS cert".to_owned()))?;
        extract_and_verify_ed25519_cert(cert.as_ref())
            .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?
    };

    let mut binding = [0u8; 32];
    tls.get_ref()
        .1
        .export_keying_material(&mut binding, EXPORTER_AUTH_BIND, Some(b""))
        .map_err(|e| HandshakeError::Io(format!("TLS exporter failed: {e}")))?;

    // Step 1: Receive and verify primary's `cubby.pair-auth/1` server proof.
    let srv_frame = read_frame(&mut tls)
        .await
        .map_err(|e| HandshakeError::Io(e.to_string()))?
        .ok_or_else(|| HandshakeError::InvalidProof("EOF before primary pair-auth".to_owned()))?;
    let srv_obj = srv_frame
        .header
        .as_object()
        .ok_or_else(|| HandshakeError::InvalidProof("invalid pair-auth header".to_owned()))?;
    if srv_obj.get("schema").and_then(Value::as_str) != Some("cubby.pair-auth/1")
        || srv_obj.get("role").and_then(Value::as_str) != Some("server")
    {
        return Err(HandshakeError::InvalidProof(
            "invalid server pair-auth frame".to_owned(),
        ));
    }
    let srv_cert = srv_obj
        .get("cert")
        .ok_or_else(|| HandshakeError::InvalidProof("missing primary cert".to_owned()))?;
    verify_device_cert(srv_cert).map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let cert_tls_pub = decode_b64_exact::<ED25519_PK_LEN>(
        "cert.tls_pub",
        srv_cert
            .get("tls_pub")
            .and_then(Value::as_str)
            .unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    if cert_tls_pub != server_tls_pub || fingerprint_raw_key(&cert_tls_pub) != primary_tls_fp {
        return Err(HandshakeError::InvalidProof(
            "primary TLS fingerprint mismatch".to_owned(),
        ));
    }
    let srv_dev_key = decode_b64_exact::<ML_DSA_65_PK_LEN>(
        "cert.device_key",
        srv_cert
            .get("device_key")
            .and_then(Value::as_str)
            .unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let srv_sig = decode_b64_exact::<ML_DSA_65_SIG_LEN>(
        "sig_binding",
        srv_obj
            .get("sig_binding")
            .and_then(Value::as_str)
            .unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let mut srv_bind_body = Vec::with_capacity(7 + 32);
    srv_bind_body.extend_from_slice(b"server\0");
    srv_bind_body.extend_from_slice(&binding);
    verify_mldsa65_domain(&srv_dev_key, DOMAIN_AUTH_BIND, &srv_bind_body, &srv_sig)
        .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;

    // Step 2: Send client `cubby.pair-auth/1` proof.
    let mut pair_body = Vec::with_capacity(offer_id.len() + pair_token.len() + 32);
    pair_body.extend_from_slice(offer_id.as_bytes());
    pair_body.extend_from_slice(pair_token.as_bytes());
    pair_body.extend_from_slice(&binding);
    let cli_sig = local_device
        .sign_domain_message(DOMAIN_PAIR_BIND, &pair_body)
        .map_err(|e| HandshakeError::Io(e.to_string()))?;
    let cli_frame = HybridFrame::auth(json!({
        "schema": "cubby.pair-auth/1",
        "role": "client",
        "offer_id": offer_id,
        "pair_token": pair_token,
        "device_key": local_device.device_key_b64(),
        "tls_pub": local_device.tls_pub_b64(),
        "wg_public": local_device.wg_pub_b64(),
        "device_name": device_name,
        "sig_binding": BASE64_STANDARD.encode(cli_sig),
    }));
    write_frame(&mut tls, &cli_frame)
        .await
        .map_err(|e| HandshakeError::Io(e.to_string()))?;

    // Step 3: Receive issued `DeviceCert(role="subordinate")` after primary confirmation.
    let issued_frame = read_frame(&mut tls)
        .await
        .map_err(|e| HandshakeError::Io(e.to_string()))?
        .ok_or_else(|| HandshakeError::InvalidProof("EOF waiting for pair approval".to_owned()))?;
    if let Some(err_code) = issued_frame.header.get("error").and_then(Value::as_str) {
        return match err_code {
            "pair_expired" => Err(HandshakeError::PairExpired),
            "pair_consumed" => Err(HandshakeError::PairConsumed),
            other => Err(HandshakeError::InvalidProof(other.to_owned())),
        };
    }
    let cert = issued_frame
        .header
        .get("cert")
        .cloned()
        .ok_or_else(|| HandshakeError::InvalidProof("missing issued cert".to_owned()))?;
    verify_device_cert(&cert).map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    Ok(cert)
}

pub async fn server_accept_pair_claim<S>(
    tcp: S,
    server_cfg: Arc<ServerConfig>,
    primary_device: &DeviceKeys,
    primary_cert: &Value,
) -> Result<(tokio_rustls::server::TlsStream<S>, ClientPairClaim), HandshakeError>
where
    S: AsyncRead + AsyncWrite + Unpin,
{
    let acceptor = TlsAcceptor::from(server_cfg);
    let tls = acceptor.accept(tcp).await.map_err(classify_tls_error)?;
    complete_server_pair_after_tls(tls, primary_device, primary_cert).await
}

pub async fn complete_server_pair_after_tls<S>(
    mut tls: tokio_rustls::server::TlsStream<S>,
    primary_device: &DeviceKeys,
    primary_cert: &Value,
) -> Result<(tokio_rustls::server::TlsStream<S>, ClientPairClaim), HandshakeError>
where
    S: AsyncRead + AsyncWrite + Unpin,
{
    if tls
        .get_ref()
        .1
        .negotiated_key_exchange_group()
        .map(|g| g.name())
        != Some(rustls::NamedGroup::X25519MLKEM768)
    {
        return Err(HandshakeError::PqHandshakeRequired(
            "negotiated group is not X25519MLKEM768".to_owned(),
        ));
    }
    let mut binding = [0u8; 32];
    tls.get_ref()
        .1
        .export_keying_material(&mut binding, EXPORTER_AUTH_BIND, Some(b""))
        .map_err(|e| HandshakeError::Io(format!("TLS exporter failed: {e}")))?;

    let sig_binding = sign_auth_binding(primary_device, "server", &binding)?;
    write_frame(
        &mut tls,
        &HybridFrame::auth(json!({
            "schema": "cubby.pair-auth/1",
            "role": "server",
            "cert": primary_cert,
            "sig_binding": sig_binding,
        })),
    )
    .await
    .map_err(|e| HandshakeError::Io(e.to_string()))?;

    let cli_frame = read_frame(&mut tls)
        .await
        .map_err(|e| HandshakeError::Io(e.to_string()))?
        .ok_or_else(|| HandshakeError::InvalidProof("EOF before client pair-auth".to_owned()))?;
    let obj = cli_frame
        .header
        .as_object()
        .ok_or_else(|| HandshakeError::InvalidProof("invalid client pair-auth".to_owned()))?;
    if obj.get("schema").and_then(Value::as_str) != Some("cubby.pair-auth/1")
        || obj.get("role").and_then(Value::as_str) != Some("client")
    {
        return Err(HandshakeError::InvalidProof(
            "unexpected client pair-auth schema".to_owned(),
        ));
    }
    let offer_id = obj
        .get("offer_id")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let pair_token = obj
        .get("pair_token")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let device_key = decode_b64_exact::<ML_DSA_65_PK_LEN>(
        "device_key",
        obj.get("device_key").and_then(Value::as_str).unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let tls_pub = decode_b64_exact::<ED25519_PK_LEN>(
        "tls_pub",
        obj.get("tls_pub").and_then(Value::as_str).unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let wg_public = decode_b64_exact::<X25519_KEY_LEN>(
        "wg_public",
        obj.get("wg_public").and_then(Value::as_str).unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;
    let device_name = obj
        .get("device_name")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let sig_raw = decode_b64_exact::<ML_DSA_65_SIG_LEN>(
        "sig_binding",
        obj.get("sig_binding").and_then(Value::as_str).unwrap_or(""),
    )
    .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;

    let mut pair_body = Vec::with_capacity(offer_id.len() + pair_token.len() + 32);
    pair_body.extend_from_slice(offer_id.as_bytes());
    pair_body.extend_from_slice(pair_token.as_bytes());
    pair_body.extend_from_slice(&binding);
    verify_mldsa65_domain(&device_key, DOMAIN_PAIR_BIND, &pair_body, &sig_raw)
        .map_err(|e| HandshakeError::InvalidProof(e.to_string()))?;

    Ok((
        tls,
        ClientPairClaim {
            offer_id,
            pair_token,
            device_key,
            tls_pub,
            wg_public,
            device_name,
        },
    ))
}

// ── Simultaneous Open deterministic `PQ-PSK` table ────────────────────────

#[derive(Debug, Clone)]
pub struct PqPskEntry {
    pub psk: [u8; 32],
    pub epoch: u64,
    pub authoritative: bool,
    pub updated_at: Instant,
    window_start: Instant,
    updates_in_window: u8,
}

/// Composite-keyed `(device_key, wg_public)` `PQ-PSK` registry preventing
/// Simultaneous Open PSK split-brain and `wg_public` spoofing pollution.
#[derive(Debug, Default)]
pub struct PqPskTable {
    entries: BTreeMap<([u8; ML_DSA_65_PK_LEN], [u8; X25519_KEY_LEN]), PqPskEntry>,
}

impl PqPskTable {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn record_session(
        &mut self,
        local_device_key: &[u8; ML_DSA_65_PK_LEN],
        peer: &AuthenticatedPeer,
        now: Instant,
    ) -> bool {
        let is_auth = peer.is_authoritative_psk_session(local_device_key);
        let key = (peer.device_key, peer.wg_public);
        match self.entries.get_mut(&key) {
            None => {
                self.entries.insert(
                    key,
                    PqPskEntry {
                        psk: peer.pq_psk,
                        epoch: 1,
                        authoritative: is_auth,
                        updated_at: now,
                        window_start: now,
                        updates_in_window: 1,
                    },
                );
                true
            }
            Some(existing) => {
                // Non-authoritative inbound/outbound session must never overwrite
                // an already-established authoritative Simultaneous Open session.
                if existing.authoritative && !is_auth {
                    return false;
                }
                if existing.psk == peer.pq_psk && existing.authoritative == is_auth {
                    return false;
                }
                if now.duration_since(existing.window_start) >= Duration::from_secs(60) {
                    existing.window_start = now;
                    existing.updates_in_window = 0;
                }
                // Rate limit: max 2 PSK updates per minute per peer pair (except initial upgrade to authoritative).
                let upgrading_to_auth = !existing.authoritative && is_auth;
                if !upgrading_to_auth && existing.updates_in_window >= 2 {
                    return false;
                }
                existing.psk = peer.pq_psk;
                existing.epoch += 1;
                existing.authoritative = is_auth;
                existing.updated_at = now;
                existing.updates_in_window += 1;
                true
            }
        }
    }

    pub fn get(
        &self,
        device_key: &[u8; ML_DSA_65_PK_LEN],
        wg_public: &[u8; X25519_KEY_LEN],
    ) -> Option<&PqPskEntry> {
        self.entries.get(&(*device_key, *wg_public))
    }

    /// Downgrades the authoritative flag when the authoritative session closes so a
    /// surviving or reconnected session in the opposite direction can take over.
    pub fn on_session_closed(
        &mut self,
        device_key: &[u8; ML_DSA_65_PK_LEN],
        wg_public: &[u8; X25519_KEY_LEN],
        closed_psk: &[u8; 32],
        was_authoritative: bool,
    ) -> bool {
        let key = (*device_key, *wg_public);
        let Some(existing) = self.entries.get_mut(&key) else {
            return false;
        };
        if was_authoritative && existing.authoritative && existing.psk == *closed_psk {
            existing.authoritative = false;
            existing.updates_in_window = 0;
            return true;
        }
        false
    }

    /// Returns peer keys whose PSK is older than `max_age` (e.g. 24h rotation policy).
    pub fn stale_peers(
        &self,
        now: Instant,
        max_age: Duration,
    ) -> Vec<([u8; ML_DSA_65_PK_LEN], [u8; X25519_KEY_LEN])> {
        self.entries
            .iter()
            .filter(|(_, entry)| now.duration_since(entry.updated_at) >= max_age)
            .map(|(k, _)| *k)
            .collect()
    }

    /// Releases authoritative lock and resets rate-limit window so a rotated session can update PSK.
    pub fn mark_rotation_needed(
        &mut self,
        device_key: &[u8; ML_DSA_65_PK_LEN],
        wg_public: &[u8; X25519_KEY_LEN],
    ) {
        if let Some(existing) = self.entries.get_mut(&(*device_key, *wg_public)) {
            existing.authoritative = false;
            existing.updates_in_window = 0;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::keys::AccountKeys;
    use crate::records::sign_device_cert;

    #[tokio::test]
    async fn pq_handshake_succeeds_rejects_classical_x25519_downgrade_and_converges_simultaneous_open()
     {
        let account_a = AccountKeys::from_seed([1u8; 32]);
        let dev_a = DeviceKeys::from_seed([2u8; 32]).expect("dev a");
        let cert_a = sign_device_cert(
            &account_a,
            &json!({
                "schema": "cubby.device-cert/1",
                "device_key": dev_a.device_key_b64(),
                "tls_pub": dev_a.tls_pub_b64(),
                "wg_public": dev_a.wg_pub_b64(),
                "device_name": "Alice-PC",
                "role": "primary",
                "issued_at": 1700000000
            }),
        )
        .expect("cert a");

        let account_b = AccountKeys::from_seed([3u8; 32]);
        let dev_b = DeviceKeys::from_seed([4u8; 32]).expect("dev b");
        let cert_b = sign_device_cert(
            &account_b,
            &json!({
                "schema": "cubby.device-cert/1",
                "device_key": dev_b.device_key_b64(),
                "tls_pub": dev_b.tls_pub_b64(),
                "wg_public": dev_b.wg_pub_b64(),
                "device_name": "Bob-Linux",
                "role": "primary",
                "issued_at": 1700000000
            }),
        )
        .expect("cert b");

        let srv_cfg_a = build_server_config(&dev_a, false).expect("srv a");
        let srv_cfg_b = build_server_config(&dev_b, false).expect("srv b");
        let cli_cfg_a = build_client_config(&dev_a, true, None).expect("cli a");
        let cli_cfg_b = build_client_config(&dev_b, true, None).expect("cli b");

        // 1. Anti-downgrade test: a classical X25519-only TLS 1.3 client MUST be rejected
        // with `pq_handshake_required`.
        {
            let (cli_io, srv_io) = tokio::io::duplex(64 * 1024);
            let mut classical_provider = rustls::crypto::aws_lc_rs::default_provider();
            classical_provider.kx_groups = vec![rustls::crypto::aws_lc_rs::kx_group::X25519];
            let classical_verifier = Arc::new(Ed25519TransportServerVerifier {
                pinned_server_tls_fp: None,
            });
            let (c_cert, _) = build_self_signed_ed25519_cert(dev_a.tls_seed()).expect("cert");
            let c_key = build_ed25519_pkcs8_der(dev_a.tls_seed());
            let classical_cli_cfg = Arc::new(
                ClientConfig::builder_with_provider(Arc::new(classical_provider))
                    .with_protocol_versions(&[&rustls::version::TLS13])
                    .expect("ver")
                    .dangerous()
                    .with_custom_certificate_verifier(classical_verifier)
                    .with_client_auth_cert(vec![c_cert], c_key)
                    .expect("auth"),
            );

            let srv_cfg_clone = Arc::clone(&srv_cfg_b);
            let dev_b_ref = DeviceKeys::from_seed([4u8; 32]).expect("dev b");
            let cert_b_clone = cert_b.clone();
            let srv_task = tokio::spawn(async move {
                server_handshake_auth(srv_io, srv_cfg_clone, &dev_b_ref, &cert_b_clone).await
            });
            let cli_res = client_handshake_auth(cli_io, classical_cli_cfg, &dev_a, &cert_a).await;
            let srv_res = srv_task.await.expect("join");
            assert_eq!(cli_res.unwrap_err().code(), "pq_handshake_required");
            assert_eq!(srv_res.unwrap_err().code(), "pq_handshake_required");
        }

        // 2. Simultaneous Open: A->B and B->A establish two distinct `X25519MLKEM768` sessions
        // concurrently; `PqPskTable` on BOTH sides must converge to the exact same 32-byte `PQ-PSK`!
        let (ab_cli, ab_srv) = tokio::io::duplex(128 * 1024);
        let (ba_cli, ba_srv) = tokio::io::duplex(128 * 1024);

        let ((_, a_from_ab), (_, b_from_ab)) = tokio::try_join!(
            client_handshake_auth(ab_cli, Arc::clone(&cli_cfg_a), &dev_a, &cert_a),
            server_handshake_auth(ab_srv, Arc::clone(&srv_cfg_b), &dev_b, &cert_b),
        )
        .expect("A->B handshake");
        assert_eq!(a_from_ab.pq_psk, b_from_ab.pq_psk);
        assert_eq!(
            a_from_ab.peer_capabilities,
            vec![
                "dag.v2".to_owned(),
                "files.v1".to_owned(),
                "chat.v1".to_owned(),
                "lan-gateway.v1".to_owned(),
            ]
        );
        assert_eq!(a_from_ab.peer_capabilities, b_from_ab.peer_capabilities);

        let ((_, b_from_ba), (_, a_from_ba)) = tokio::try_join!(
            client_handshake_auth(ba_cli, Arc::clone(&cli_cfg_b), &dev_b, &cert_b),
            server_handshake_auth(ba_srv, Arc::clone(&srv_cfg_a), &dev_a, &cert_a),
        )
        .expect("B->A handshake");
        assert_eq!(b_from_ba.pq_psk, a_from_ba.pq_psk);
        assert_ne!(a_from_ab.pq_psk, a_from_ba.pq_psk);

        // Insert in opposite arrival orders on A vs B: both must converge to the same PSK!
        let now = Instant::now();
        let mut table_a = PqPskTable::new();
        table_a.record_session(dev_a.device_key_bytes(), &a_from_ab, now);
        table_a.record_session(dev_a.device_key_bytes(), &a_from_ba, now);

        let mut table_b = PqPskTable::new();
        table_b.record_session(dev_b.device_key_bytes(), &b_from_ba, now);
        table_b.record_session(dev_b.device_key_bytes(), &b_from_ab, now);

        let final_a = table_a
            .get(dev_b.device_key_bytes(), dev_b.wg_pub_bytes())
            .expect("entry a");
        let final_b = table_b
            .get(dev_a.device_key_bytes(), dev_a.wg_pub_bytes())
            .expect("entry b");
        assert!(final_a.authoritative);
        assert!(final_b.authoritative);
        assert_eq!(final_a.psk, final_b.psk);

        // 3. Path B (`cubby.pair-auth/1`): unpaired subordinate device pairs with primary.
        let sub_dev = DeviceKeys::from_seed([99u8; 32]).expect("sub dev");
        let pair_srv_cfg = build_server_config(&dev_a, true).expect("pair srv");
        let primary_fp = dev_a.tls_fingerprint();
        let (p_cli, p_srv) = tokio::io::duplex(128 * 1024);

        let cert_a_pair = cert_a.clone();
        let srv_pair_task = tokio::spawn(async move {
            let dev_a_pair = DeviceKeys::from_seed([2u8; 32]).expect("dev a");
            let acct_a_pair = AccountKeys::from_seed([1u8; 32]);
            let (mut tls, claim) =
                server_accept_pair_claim(p_srv, pair_srv_cfg, &dev_a_pair, &cert_a_pair)
                    .await
                    .expect("accept claim");
            assert_eq!(claim.offer_id, "off_123");
            assert_eq!(claim.pair_token, "tok_secret");
            let sub_cert = sign_device_cert(
                &acct_a_pair,
                &json!({
                    "schema": "cubby.device-cert/1",
                    "device_key": BASE64_STANDARD.encode(claim.device_key),
                    "tls_pub": BASE64_STANDARD.encode(claim.tls_pub),
                    "wg_public": BASE64_STANDARD.encode(claim.wg_public),
                    "device_name": claim.device_name,
                    "role": "subordinate",
                    "issued_at": 1700000010
                }),
            )
            .expect("sign subordinate cert");
            write_frame(&mut tls, &HybridFrame::auth(json!({ "cert": sub_cert })))
                .await
                .expect("send sub cert");
        });

        let received_sub_cert = client_pair_request(
            p_cli,
            primary_fp,
            &sub_dev,
            "Alice-Laptop",
            "off_123",
            "tok_secret",
        )
        .await
        .expect("pair client");
        srv_pair_task.await.expect("pair srv join");
        assert_eq!(
            received_sub_cert.get("role").and_then(Value::as_str),
            Some("subordinate")
        );

        // 4. V-13: Peer offering only AES-128-GCM-SHA256 must be rejected.
        {
            let (cli_io, srv_io) = tokio::io::duplex(64 * 1024);
            let mut aes128_provider = rustls::crypto::aws_lc_rs::default_provider();
            aes128_provider.kx_groups = vec![rustls::crypto::aws_lc_rs::kx_group::X25519MLKEM768];
            aes128_provider.cipher_suites =
                vec![rustls::crypto::aws_lc_rs::cipher_suite::TLS13_AES_128_GCM_SHA256];
            let verifier = Arc::new(Ed25519TransportServerVerifier {
                pinned_server_tls_fp: None,
            });
            let (c_cert, _) = build_self_signed_ed25519_cert(dev_a.tls_seed()).expect("cert");
            let c_key = build_ed25519_pkcs8_der(dev_a.tls_seed());
            let aes128_cli_cfg = Arc::new(
                ClientConfig::builder_with_provider(Arc::new(aes128_provider))
                    .with_protocol_versions(&[&rustls::version::TLS13])
                    .expect("ver")
                    .dangerous()
                    .with_custom_certificate_verifier(verifier)
                    .with_client_auth_cert(vec![c_cert], c_key)
                    .expect("auth"),
            );
            let srv_cfg_clone = Arc::clone(&srv_cfg_b);
            let dev_b_ref = DeviceKeys::from_seed([4u8; 32]).expect("dev b");
            let cert_b_clone = cert_b.clone();
            let srv_task = tokio::spawn(async move {
                server_handshake_auth(srv_io, srv_cfg_clone, &dev_b_ref, &cert_b_clone).await
            });
            let cli_res = client_handshake_auth(cli_io, aes128_cli_cfg, &dev_a, &cert_a).await;
            let srv_res = srv_task.await.expect("join");
            assert!(cli_res.is_err());
            assert!(srv_res.is_err());
        }

        // 5. V-11: Closing the authoritative session downgrades authority so opposite-direction
        // session can take over, and stale_peers/mark_rotation_needed supports 24h rotation.
        {
            let auth_a = a_from_ab.is_authoritative_psk_session(dev_a.device_key_bytes());
            let (auth_peer, non_auth_peer) = if auth_a {
                (&a_from_ab, &a_from_ba)
            } else {
                (&a_from_ba, &a_from_ab)
            };
            let mut tbl = PqPskTable::new();
            assert!(tbl.record_session(dev_a.device_key_bytes(), auth_peer, now));
            assert!(!tbl.record_session(dev_a.device_key_bytes(), non_auth_peer, now));
            assert!(tbl.on_session_closed(
                &auth_peer.device_key,
                &auth_peer.wg_public,
                &auth_peer.pq_psk,
                true,
            ));
            assert!(tbl.record_session(dev_a.device_key_bytes(), non_auth_peer, now));
            let after = tbl
                .get(&non_auth_peer.device_key, &non_auth_peer.wg_public)
                .expect("after takeover");
            assert_eq!(after.psk, non_auth_peer.pq_psk);
            assert!(!after.authoritative);

            let future = now + Duration::from_secs(24 * 60 * 60 + 1);
            let stale = tbl.stale_peers(future, Duration::from_secs(24 * 60 * 60));
            assert_eq!(stale.len(), 1);
            tbl.mark_rotation_needed(&non_auth_peer.device_key, &non_auth_peer.wg_public);
        }
    }
}
