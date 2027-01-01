use std::fmt;

use argon2::{Algorithm, Argon2, Params, Version};
use aws_lc_rs::hkdf::{HKDF_SHA256, KeyType, Salt};
use aws_lc_rs::rand::SecureRandom;
use aws_lc_rs::signature::{Ed25519KeyPair, KeyPair};
use base64::prelude::*;
use boringtun::x25519::{PublicKey as WgPublicKey, StaticSecret as WgStaticSecret};
use chacha20poly1305::aead::{Aead, KeyInit, Payload};
use chacha20poly1305::{Key, XChaCha20Poly1305, XNonce};
use fips204::ml_dsa_65;
use fips204::traits::{KeyGen, SerDes, Signer, Verifier};
use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::canonical::{canonical_json_bytes, device_id_from_raw_key, fingerprint_raw_key};

pub const ML_DSA_65_PK_LEN: usize = ml_dsa_65::PK_LEN; // 1952
pub const ML_DSA_65_SIG_LEN: usize = ml_dsa_65::SIG_LEN; // 3309
pub const ED25519_PK_LEN: usize = 32;
pub const X25519_KEY_LEN: usize = 32;
pub const SEED_LEN: usize = 32;
pub const MIN_PASSPHRASE_CHARS: usize = 12;

const DOMAIN_DEV_MLDSA65: &[u8] = b"cubby/dev-mldsa65/v1";
const DOMAIN_DEV_TLS_ED25519: &[u8] = b"cubby/dev-tls-ed25519/v1";
const DOMAIN_DEV_WG_X25519: &[u8] = b"cubby/dev-wg-x25519/v1";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CryptoError {
    BadRequest(String),
    UnsupportedSchema(String),
    InvalidProof(String),
    BadRecoveryCode,
    Internal(String),
}

impl CryptoError {
    pub fn code(&self) -> &'static str {
        match self {
            Self::BadRequest(_) => "bad_request",
            Self::UnsupportedSchema(_) => "unsupported_schema",
            Self::InvalidProof(_) => "invalid_proof",
            Self::BadRecoveryCode => "bad_recovery_code",
            Self::Internal(_) => "internal",
        }
    }
}

impl fmt::Display for CryptoError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::BadRequest(msg)
            | Self::UnsupportedSchema(msg)
            | Self::InvalidProof(msg)
            | Self::Internal(msg) => {
                f.write_str(msg)
            }
            Self::BadRecoveryCode => f.write_str("invalid recovery kit or passphrase"),
        }
    }
}

impl std::error::Error for CryptoError {}

pub fn random_bytes<const N: usize>() -> Result<[u8; N], CryptoError> {
    let rng = aws_lc_rs::rand::SystemRandom::new();
    let mut out = [0u8; N];
    rng.fill(&mut out)
        .map_err(|_| CryptoError::Internal("CSPRNG failure".to_owned()))?;
    Ok(out)
}

struct Len32;

impl KeyType for Len32 {
    fn len(&self) -> usize {
        32
    }
}

fn hkdf_derive_32(seed: &[u8; 32], info: &[u8]) -> Result<[u8; 32], CryptoError> {
    let salt = Salt::new(HKDF_SHA256, b"cubby/device-seed-hkdf/v1");
    let prk = salt.extract(seed);
    let info_parts = [info];
    let okm = prk
        .expand(&info_parts, Len32)
        .map_err(|_| CryptoError::Internal("HKDF expand failed".to_owned()))?;
    let mut out = [0u8; 32];
    okm.fill(&mut out)
        .map_err(|_| CryptoError::Internal("HKDF fill failed".to_owned()))?;
    Ok(out)
}

pub struct AccountKeys {
    seed: [u8; SEED_LEN],
    public_bytes: [u8; ML_DSA_65_PK_LEN],
    private_key: ml_dsa_65::PrivateKey,
}

impl fmt::Debug for AccountKeys {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("AccountKeys")
            .field(
                "account_pub_fp",
                &crate::canonical::fingerprint_hex(&self.public_bytes),
            )
            .field("seed", &"<redacted>")
            .finish()
    }
}

impl AccountKeys {
    pub fn generate() -> Result<Self, CryptoError> {
        let seed = random_bytes::<SEED_LEN>()?;
        Ok(Self::from_seed(seed))
    }

    pub fn from_seed(seed: [u8; SEED_LEN]) -> Self {
        let (pk, sk) = ml_dsa_65::KG::keygen_from_seed(&seed);
        let public_bytes = pk.into_bytes();
        Self {
            seed,
            public_bytes,
            private_key: sk,
        }
    }

    pub fn seed(&self) -> &[u8; SEED_LEN] {
        &self.seed
    }

    pub fn public_bytes(&self) -> &[u8; ML_DSA_65_PK_LEN] {
        &self.public_bytes
    }

    pub fn public_b64(&self) -> String {
        BASE64_STANDARD.encode(self.public_bytes)
    }

    pub fn fingerprint(&self) -> [u8; 32] {
        fingerprint_raw_key(&self.public_bytes)
    }

    pub(crate) fn sign_domain_message(
        &self,
        domain: &[u8],
        body: &[u8],
    ) -> Result<[u8; ML_DSA_65_SIG_LEN], CryptoError> {
        let mut msg = Vec::with_capacity(domain.len() + body.len());
        msg.extend_from_slice(domain);
        msg.extend_from_slice(body);
        let rnd = random_bytes::<32>()?;
        self.private_key
            .try_sign_with_seed(&rnd, &msg, &[])
            .map_err(|e| CryptoError::Internal(format!("ML-DSA-65 sign failed: {e}")))
    }
}

pub struct DeviceKeys {
    seed: [u8; SEED_LEN],
    mldsa_public: [u8; ML_DSA_65_PK_LEN],
    mldsa_private: ml_dsa_65::PrivateKey,
    tls_seed: [u8; 32],
    tls_public: [u8; ED25519_PK_LEN],
    wg_private: [u8; X25519_KEY_LEN],
    wg_public: [u8; X25519_KEY_LEN],
}

impl fmt::Debug for DeviceKeys {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("DeviceKeys")
            .field("device_id", &self.device_id())
            .field("seed", &"<redacted>")
            .finish()
    }
}

impl DeviceKeys {
    pub fn generate() -> Result<Self, CryptoError> {
        let seed = random_bytes::<SEED_LEN>()?;
        Self::from_seed(seed)
    }

    pub fn from_seed(seed: [u8; SEED_LEN]) -> Result<Self, CryptoError> {
        let sign_seed = hkdf_derive_32(&seed, DOMAIN_DEV_MLDSA65)?;
        let tls_seed = hkdf_derive_32(&seed, DOMAIN_DEV_TLS_ED25519)?;
        let wg_seed = hkdf_derive_32(&seed, DOMAIN_DEV_WG_X25519)?;

        let (pk, sk) = ml_dsa_65::KG::keygen_from_seed(&sign_seed);
        let mldsa_public = pk.into_bytes();

        let ed_pair = Ed25519KeyPair::from_seed_unchecked(&tls_seed)
            .map_err(|_| CryptoError::Internal("Ed25519 key derivation failed".to_owned()))?;
        let mut tls_public = [0u8; ED25519_PK_LEN];
        tls_public.copy_from_slice(ed_pair.public_key().as_ref());

        let wg_secret = WgStaticSecret::from(wg_seed);
        let wg_pub = WgPublicKey::from(&wg_secret);
        let wg_private = wg_secret.to_bytes();
        let wg_public = wg_pub.to_bytes();

        Ok(Self {
            seed,
            mldsa_public,
            mldsa_private: sk,
            tls_seed,
            tls_public,
            wg_private,
            wg_public,
        })
    }

    pub fn seed(&self) -> &[u8; SEED_LEN] {
        &self.seed
    }

    pub fn device_id(&self) -> String {
        device_id_from_raw_key(&self.mldsa_public)
    }

    pub fn device_key_bytes(&self) -> &[u8; ML_DSA_65_PK_LEN] {
        &self.mldsa_public
    }

    pub fn device_key_b64(&self) -> String {
        BASE64_STANDARD.encode(self.mldsa_public)
    }

    pub fn tls_seed(&self) -> &[u8; 32] {
        &self.tls_seed
    }

    pub fn tls_pub_bytes(&self) -> &[u8; ED25519_PK_LEN] {
        &self.tls_public
    }

    pub fn tls_pub_b64(&self) -> String {
        BASE64_STANDARD.encode(self.tls_public)
    }

    pub fn tls_fingerprint(&self) -> [u8; 32] {
        fingerprint_raw_key(&self.tls_public)
    }

    pub fn wg_priv_bytes(&self) -> &[u8; X25519_KEY_LEN] {
        &self.wg_private
    }

    pub fn wg_pub_bytes(&self) -> &[u8; X25519_KEY_LEN] {
        &self.wg_public
    }

    pub fn wg_pub_b64(&self) -> String {
        BASE64_STANDARD.encode(self.wg_public)
    }

    pub(crate) fn sign_domain_message(
        &self,
        domain: &[u8],
        body: &[u8],
    ) -> Result<[u8; ML_DSA_65_SIG_LEN], CryptoError> {
        let mut msg = Vec::with_capacity(domain.len() + body.len());
        msg.extend_from_slice(domain);
        msg.extend_from_slice(body);
        let rnd = random_bytes::<32>()?;
        self.mldsa_private
            .try_sign_with_seed(&rnd, &msg, &[])
            .map_err(|e| CryptoError::Internal(format!("ML-DSA-65 sign failed: {e}")))
    }
}

pub fn verify_mldsa65_domain(
    public_key_raw: &[u8],
    domain: &[u8],
    body: &[u8],
    sig_raw: &[u8],
) -> Result<(), CryptoError> {
    let pk_arr: [u8; ML_DSA_65_PK_LEN] = public_key_raw.try_into().map_err(|_| {
        CryptoError::InvalidProof(format!(
            "ML-DSA-65 public key must be {ML_DSA_65_PK_LEN} bytes, got {}",
            public_key_raw.len()
        ))
    })?;
    let sig_arr: [u8; ML_DSA_65_SIG_LEN] = sig_raw.try_into().map_err(|_| {
        CryptoError::InvalidProof(format!(
            "ML-DSA-65 signature must be {ML_DSA_65_SIG_LEN} bytes, got {}",
            sig_raw.len()
        ))
    })?;
    let pk = ml_dsa_65::PublicKey::try_from_bytes(pk_arr)
        .map_err(|e| CryptoError::InvalidProof(format!("invalid ML-DSA-65 public key: {e}")))?;
    let mut msg = Vec::with_capacity(domain.len() + body.len());
    msg.extend_from_slice(domain);
    msg.extend_from_slice(body);
    if pk.verify(&msg, &sig_arr, &[]) {
        Ok(())
    } else {
        Err(CryptoError::InvalidProof(
            "ML-DSA-65 signature verification failed".to_owned(),
        ))
    }
}

pub fn decode_b64_exact<const N: usize>(field: &str, text: &str) -> Result<[u8; N], CryptoError> {
    let bytes = BASE64_STANDARD
        .decode(text)
        .map_err(|e| CryptoError::BadRequest(format!("{field} invalid base64: {e}")))?;
    bytes.try_into().map_err(|v: Vec<u8>| {
        CryptoError::BadRequest(format!("{field} must be {N} bytes, got {}", v.len()))
    })
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OwnedSpaceLocator {
    pub space_id: String,
    pub endpoints: Vec<(String, u16)>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub last_known_roster_id: Option<String>,
}

#[derive(Serialize, Deserialize)]
struct RecoveryPlaintext {
    account_seed: String,
    owned_space_locators: Vec<OwnedSpaceLocator>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RecoveryKitKdf {
    pub name: String,
    pub version: u32,
    pub salt: String,
    pub memory_kib: u32,
    pub iterations: u32,
    pub parallelism: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RecoveryKitAead {
    pub name: String,
    pub nonce: String,
    pub ciphertext: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RecoveryKitEnvelope {
    pub schema: String,
    pub kdf: RecoveryKitKdf,
    pub aead: RecoveryKitAead,
    pub created_at: i64,
}

fn recovery_kit_aad(env: &RecoveryKitEnvelope) -> Result<Vec<u8>, CryptoError> {
    let meta = json!({
        "schema": env.schema,
        "kdf": {
            "name": env.kdf.name,
            "version": env.kdf.version,
            "memory_kib": env.kdf.memory_kib,
            "iterations": env.kdf.iterations,
            "parallelism": env.kdf.parallelism,
        },
        "aead": {
            "name": env.aead.name,
        },
        "created_at": env.created_at,
    });
    let canonical = canonical_json_bytes(&meta)
        .map_err(|e| CryptoError::BadRequest(format!("recovery kit AAD error: {e}")))?;
    let mut aad = Vec::with_capacity(20 + canonical.len());
    aad.extend_from_slice(b"cubby.recovery-kit/1\0");
    aad.extend_from_slice(&canonical);
    Ok(aad)
}

fn derive_argon2id_key(
    passphrase: &str,
    salt: &[u8],
    memory_kib: u32,
    iterations: u32,
    parallelism: u32,
) -> Result<[u8; 32], CryptoError> {
    let params = Params::new(memory_kib, iterations, parallelism, Some(32))
        .map_err(|_| CryptoError::BadRecoveryCode)?;
    let argon2 = Argon2::new(Algorithm::Argon2id, Version::V0x13, params);
    let mut key = [0u8; 32];
    argon2
        .hash_password_into(passphrase.as_bytes(), salt, &mut key)
        .map_err(|_| CryptoError::BadRecoveryCode)?;
    Ok(key)
}

pub fn export_recovery_kit(
    account: &AccountKeys,
    locators: &[OwnedSpaceLocator],
    passphrase: &str,
    created_at: i64,
) -> Result<RecoveryKitEnvelope, CryptoError> {
    if passphrase.chars().count() < MIN_PASSPHRASE_CHARS {
        return Err(CryptoError::BadRequest(format!(
            "passphrase must be at least {MIN_PASSPHRASE_CHARS} Unicode characters"
        )));
    }
    let salt = random_bytes::<16>()?;
    let nonce = random_bytes::<24>()?;
    let key = derive_argon2id_key(passphrase, &salt, 65_536, 3, 1)?;
    let plain = RecoveryPlaintext {
        account_seed: BASE64_STANDARD.encode(account.seed()),
        owned_space_locators: locators.to_vec(),
    };
    let plain_bytes = serde_json::to_vec(&plain)
        .map_err(|e| CryptoError::Internal(format!("serialize recovery kit: {e}")))?;

    let mut env = RecoveryKitEnvelope {
        schema: "cubby.recovery-kit/1".to_owned(),
        kdf: RecoveryKitKdf {
            name: "argon2id".to_owned(),
            version: 19,
            salt: BASE64_STANDARD.encode(salt),
            memory_kib: 65_536,
            iterations: 3,
            parallelism: 1,
        },
        aead: RecoveryKitAead {
            name: "xchacha20poly1305".to_owned(),
            nonce: BASE64_STANDARD.encode(nonce),
            ciphertext: String::new(),
        },
        created_at,
    };
    let aad = recovery_kit_aad(&env)?;
    let cipher = XChaCha20Poly1305::new(Key::from_slice(&key));
    let ciphertext = cipher
        .encrypt(
            XNonce::from_slice(&nonce),
            Payload {
                msg: &plain_bytes,
                aad: &aad,
            },
        )
        .map_err(|_| CryptoError::Internal("XChaCha20-Poly1305 encrypt failed".to_owned()))?;
    env.aead.ciphertext = BASE64_STANDARD.encode(ciphertext);
    Ok(env)
}

pub fn import_recovery_kit(
    env: &RecoveryKitEnvelope,
    passphrase: &str,
) -> Result<(AccountKeys, Vec<OwnedSpaceLocator>), CryptoError> {
    if passphrase.is_empty() {
        return Err(CryptoError::BadRequest("passphrase is required".to_owned()));
    }
    if env.schema != "cubby.recovery-kit/1"
        || env.kdf.name != "argon2id"
        || env.kdf.version != 19
        || env.aead.name != "xchacha20poly1305"
    {
        return Err(CryptoError::BadRecoveryCode);
    }
    if !(8_192..=262_144).contains(&env.kdf.memory_kib)
        || !(1..=16).contains(&env.kdf.iterations)
        || !(1..=8).contains(&env.kdf.parallelism)
    {
        return Err(CryptoError::BadRecoveryCode);
    }
    let salt = BASE64_STANDARD
        .decode(&env.kdf.salt)
        .map_err(|_| CryptoError::BadRecoveryCode)?;
    if salt.len() != 16 {
        return Err(CryptoError::BadRecoveryCode);
    }
    let nonce_vec = BASE64_STANDARD
        .decode(&env.aead.nonce)
        .map_err(|_| CryptoError::BadRecoveryCode)?;
    let nonce: [u8; 24] = nonce_vec
        .try_into()
        .map_err(|_| CryptoError::BadRecoveryCode)?;
    let ciphertext = BASE64_STANDARD
        .decode(&env.aead.ciphertext)
        .map_err(|_| CryptoError::BadRecoveryCode)?;
    let aad = recovery_kit_aad(env).map_err(|_| CryptoError::BadRecoveryCode)?;
    let key = derive_argon2id_key(
        passphrase,
        &salt,
        env.kdf.memory_kib,
        env.kdf.iterations,
        env.kdf.parallelism,
    )?;
    let cipher = XChaCha20Poly1305::new(Key::from_slice(&key));
    let plain_bytes = cipher
        .decrypt(
            XNonce::from_slice(&nonce),
            Payload {
                msg: &ciphertext,
                aad: &aad,
            },
        )
        .map_err(|_| CryptoError::BadRecoveryCode)?;
    let plain: RecoveryPlaintext =
        serde_json::from_slice(&plain_bytes).map_err(|_| CryptoError::BadRecoveryCode)?;
    let seed = decode_b64_exact::<32>("account_seed", &plain.account_seed)
        .map_err(|_| CryptoError::BadRecoveryCode)?;
    Ok((AccountKeys::from_seed(seed), plain.owned_space_locators))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::canonical::sha256;

    /// NIST FIPS 204 ML-DSA-65 deterministic KeyGen + Sign KAT & tamper resistance.
    /// Pins exact deterministic SHA-256 digests of the FIPS 204 `KG::keygen_from_seed`
    /// output (1952B pk) and deterministic `rnd=0^32` signature (3309B sig) for fixed
    /// 32-byte seed `0x00..=0x1f` and message `b"NIST-FIPS-204-ML-DSA-65-KAT"`, ensuring
    /// cross-platform byte-for-byte determinism across Windows MSVC and Linux x86_64.
    #[test]
    fn fips204_mldsa65_deterministic_kat_and_tamper_rejection() {
        let mut seed = [0u8; 32];
        for (i, b) in seed.iter_mut().enumerate() {
            *b = i as u8;
        }
        let (pk, sk) = ml_dsa_65::KG::keygen_from_seed(&seed);
        let pk_bytes = pk.clone().into_bytes();
        assert_eq!(pk_bytes.len(), 1952);

        let msg = b"NIST-FIPS-204-ML-DSA-65-KAT";
        let sig = sk
            .try_sign_with_seed(&[0u8; 32], msg, &[])
            .expect("deterministic sign");
        assert_eq!(sig.len(), 3309);
        assert!(pk.verify(msg, &sig, &[]));

        // Second derivation from the same seed must match byte-for-byte.
        let (pk2, sk2) = ml_dsa_65::KG::keygen_from_seed(&seed);
        assert_eq!(pk2.into_bytes(), pk_bytes);
        let sig2 = sk2.try_sign_with_seed(&[0u8; 32], msg, &[]).expect("sign2");
        assert_eq!(sig2, sig);

        // Pin exact NIST FIPS 204 ML-DSA-65 deterministic SHA-256 digests and boundary slices.
        const EXPECTED_PK_SHA256: &str =
            "d666806e11cee19a7c989f7445f90dd419cf4d2d51db8c0fdb4c0f0a542238c9";
        const EXPECTED_SIG_SHA256: &str =
            "55d8175f4a3c0bcc10bae3b6cea61a7c134c9381d6f47612ae0a5c4dd0f1e73a";
        const EXPECTED_PK_PREFIX: [u8; 8] = [0x48, 0x68, 0x3d, 0x91, 0x97, 0x8e, 0x31, 0xeb];
        const EXPECTED_PK_SUFFIX: [u8; 8] = [0x0a, 0x05, 0x1e, 0x02, 0xf2, 0xe8, 0x44, 0x4f];
        const EXPECTED_SIG_PREFIX: [u8; 8] = [0x63, 0x78, 0x5c, 0x26, 0x0f, 0xbd, 0xdf, 0x27];
        const EXPECTED_SIG_SUFFIX: [u8; 8] = [0x00, 0x00, 0x06, 0x0b, 0x11, 0x18, 0x1d, 0x22];

        let pk_digest = crate::canonical::hex_encode(&sha256(&pk_bytes));
        let sig_digest = crate::canonical::hex_encode(&sha256(&sig));
        assert_eq!(pk_digest, EXPECTED_PK_SHA256);
        assert_eq!(sig_digest, EXPECTED_SIG_SHA256);
        assert_eq!(&pk_bytes[..8], &EXPECTED_PK_PREFIX);
        assert_eq!(&pk_bytes[pk_bytes.len() - 8..], &EXPECTED_PK_SUFFIX);
        assert_eq!(&sig[..8], &EXPECTED_SIG_PREFIX);
        assert_eq!(&sig[sig.len() - 8..], &EXPECTED_SIG_SUFFIX);

        // Bit-flip in message or signature must fail verification.
        let mut bad_sig = sig;
        bad_sig[100] ^= 0x01;
        assert!(!pk.verify(msg, &bad_sig, &[]));
        assert!(!pk.verify(b"NIST-FIPS-204-ML-DSA-65-KAU", &sig, &[]));
    }

    #[test]
    fn device_seed_derives_three_domain_separated_keypairs() {
        let dev_a = DeviceKeys::from_seed([7u8; 32]).expect("dev a");
        let dev_b = DeviceKeys::from_seed([7u8; 32]).expect("dev b");
        assert_eq!(dev_a.device_key_bytes(), dev_b.device_key_bytes());
        assert_eq!(dev_a.tls_pub_bytes(), dev_b.tls_pub_bytes());
        assert_eq!(dev_a.wg_pub_bytes(), dev_b.wg_pub_bytes());
        assert_ne!(dev_a.tls_pub_bytes(), dev_a.wg_pub_bytes());
        assert!(dev_a.device_id().starts_with("dev_"));
        assert_eq!(dev_a.device_id().len(), 20);
    }

    #[test]
    fn recovery_kit_roundtrip_and_unified_error_on_tamper() {
        let account = AccountKeys::from_seed([0x42; 32]);
        let locators = vec![OwnedSpaceLocator {
            space_id: "0123456789abcdef0123456789abcdef".to_owned(),
            endpoints: vec![("2409:8a60::1".to_owned(), 19443)],
            last_known_roster_id: None,
        }];
        assert_eq!(
            export_recovery_kit(&account, &locators, "short-pass", 1700000000)
                .unwrap_err()
                .code(),
            "bad_request"
        );
        let kit = export_recovery_kit(&account, &locators, "correct-horse-battery", 1700000000)
            .expect("export");
        let (restored, restored_locs) =
            import_recovery_kit(&kit, "correct-horse-battery").expect("import");
        assert_eq!(restored.public_bytes(), account.public_bytes());
        assert_eq!(restored_locs, locators);

        // Wrong passphrase -> bad_recovery_code
        assert_eq!(
            import_recovery_kit(&kit, "wrong-passphrase-123")
                .unwrap_err()
                .code(),
            "bad_recovery_code"
        );

        // Tampered AAD metadata (`created_at`) -> bad_recovery_code
        let mut tampered = kit.clone();
        tampered.created_at += 1;
        assert_eq!(
            import_recovery_kit(&tampered, "correct-horse-battery")
                .unwrap_err()
                .code(),
            "bad_recovery_code"
        );
    }
}
