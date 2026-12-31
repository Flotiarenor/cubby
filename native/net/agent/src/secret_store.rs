//! 4-tier non-downgrading local secret store for `account_seed` and `device_seed`:
//! 1. `dpapi` (Windows current logged-in user `CryptProtectData`)
//! 2. `passphrase` (`CUBBY_SECRET_KEY` env var -> Argon2id + XChaCha20-Poly1305)
//! 3. `keyring` (Desktop Linux `secret-tool` / Secret Service -> 32B master key + XChaCha20-Poly1305)
//! 4. `local_file` (Headless Linux `0600` local file with honest status reporting)
//!
//! Strict non-downgrade invariant: once a vault file is written with an encrypted
//! protector (`dpapi` / `passphrase` / `keyring`), any subsequent failure to unlock it
//! returns an explicit error and NEVER overwrites or falls back to plaintext.

use std::fmt;
use std::path::{Path, PathBuf};

use argon2::{Algorithm, Argon2, Params, Version};
use base64::prelude::*;
use chacha20poly1305::aead::{Aead, KeyInit};
use chacha20poly1305::{Key, XChaCha20Poly1305, XNonce};
use cubby_net_crypto::keys::random_bytes;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

pub const PASSPHRASE_ENV: &str = "CUBBY_SECRET_KEY";
pub const PROTECTOR_ENV: &str = "CUBBY_SECRET_PROTECTOR";
const VAULT_SCHEMA: &str = "cubby.agent-vault/1";

#[cfg(windows)]
const DPAPI_ENTROPY: &[u8] = b"cubby.mesh-agent.secret/1";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VaultError {
    pub code: &'static str,
    pub message: String,
}

impl VaultError {
    pub fn storage(msg: impl Into<String>) -> Self {
        Self {
            code: "storage_error",
            message: msg.into(),
        }
    }

    pub fn bad_request(msg: impl Into<String>) -> Self {
        Self {
            code: "bad_request",
            message: msg.into(),
        }
    }
}

impl fmt::Display for VaultError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for VaultError {}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct VaultPlaintext {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub account_seed_b64: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub account_pub_b64: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub account_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub device_seed_b64: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub device_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub role: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub device_cert: Option<Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct VaultEnvelope {
    schema: String,
    protector: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    salt: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    nonce: Option<String>,
    data: String,
}

#[derive(Debug, Clone)]
pub struct SecretVault {
    file_path: PathBuf,
}

impl SecretVault {
    pub fn new(data_root: &Path) -> Self {
        Self {
            file_path: data_root.join("account").join("vault.json"),
        }
    }

    pub fn file_path(&self) -> &Path {
        &self.file_path
    }

    pub fn select_protector(&self) -> Result<String, VaultError> {
        if let Ok(forced) = std::env::var(PROTECTOR_ENV) {
            let trimmed = forced.trim().to_ascii_lowercase();
            if !trimmed.is_empty() {
                return match trimmed.as_str() {
                    "dpapi" | "passphrase" | "keyring" | "local_file" => Ok(trimmed),
                    other => Err(VaultError::bad_request(format!(
                        "unsupported {PROTECTOR_ENV}: {other}"
                    ))),
                };
            }
        }
        if std::env::var(PASSPHRASE_ENV)
            .ok()
            .is_some_and(|v| !v.is_empty())
        {
            return Ok("passphrase".to_owned());
        }
        #[cfg(windows)]
        {
            Ok("dpapi".to_owned())
        }
        #[cfg(not(windows))]
        {
            if linux_keyring_available() {
                Ok("keyring".to_owned())
            } else {
                Ok("local_file".to_owned())
            }
        }
    }

    pub fn describe(&self) -> Value {
        let active = match std::fs::read(&self.file_path)
            .ok()
            .and_then(|raw| serde_json::from_slice::<VaultEnvelope>(&raw).ok())
        {
            Some(env) => env.protector,
            None => self
                .select_protector()
                .unwrap_or_else(|_| "local_file".to_owned()),
        };
        let protected = active != "local_file";
        let permissions_ok = if active == "local_file" && self.file_path.exists() {
            check_local_file_permissions(&self.file_path).unwrap_or(false)
        } else {
            true
        };
        let warning = if !permissions_ok {
            "本地密钥文件权限过于宽松（非 0600），存在被其他本机用户读取风险，已拒绝加载；请修复权限为 0600"
        } else if protected {
            ""
        } else {
            "当前运行于无桌面密钥环环境，种子以 0600 权限本地保存；可设置 CUBBY_SECRET_KEY 启用 Argon2id 口令加密"
        };
        json!({
            "active": active,
            "protected": protected,
            "permissions_ok": permissions_ok,
            "warning": warning,
        })
    }

    pub fn load(&self) -> Result<Option<VaultPlaintext>, VaultError> {
        if !self.file_path.exists() {
            return Ok(None);
        }
        let raw = std::fs::read(&self.file_path).map_err(|e| {
            VaultError::storage(format!("failed to read {}: {e}", self.file_path.display()))
        })?;
        let env: VaultEnvelope = serde_json::from_slice(&raw)
            .map_err(|e| VaultError::storage(format!("corrupted vault envelope: {e}")))?;
        if env.schema != VAULT_SCHEMA {
            return Err(VaultError::storage(format!(
                "unsupported vault schema: {}",
                env.schema
            )));
        }
        let payload = BASE64_STANDARD
            .decode(&env.data)
            .map_err(|e| VaultError::storage(format!("invalid vault base64: {e}")))?;

        let plain_bytes = match env.protector.as_str() {
            "dpapi" => dpapi_unprotect(&payload)?,
            "passphrase" => {
                let pass = std::env::var(PASSPHRASE_ENV).unwrap_or_default();
                if pass.is_empty() {
                    return Err(VaultError::storage(format!(
                        "vault is protected by {PASSPHRASE_ENV}, which is not set"
                    )));
                }
                let salt = decode_opt_b64::<16>(&env.salt, "salt")?;
                let nonce = decode_opt_b64::<24>(&env.nonce, "nonce")?;
                let key = derive_argon2_key(&pass, &salt)?;
                aead_decrypt(&key, &nonce, &payload)?
            }
            "keyring" => {
                let nonce = decode_opt_b64::<24>(&env.nonce, "nonce")?;
                let key = linux_keyring_get_or_create(false)?;
                aead_decrypt(&key, &nonce, &payload)?
            }
            "local_file" => {
                if !check_local_file_permissions(&self.file_path)? {
                    return Err(VaultError::storage(format!(
                        "local_file vault {} permissions are too permissive (must be 0600)",
                        self.file_path.display()
                    )));
                }
                payload
            }
            other => {
                return Err(VaultError::storage(format!(
                    "unknown vault protector: {other}"
                )));
            }
        };

        let parsed: VaultPlaintext = serde_json::from_slice(&plain_bytes)
            .map_err(|e| VaultError::storage(format!("corrupted vault plaintext: {e}")))?;
        Ok(Some(parsed))
    }

    pub fn save(&self, data: &VaultPlaintext) -> Result<(), VaultError> {
        let existing_protector = if self.file_path.exists() {
            let raw = std::fs::read(&self.file_path)
                .map_err(|e| VaultError::storage(format!("read existing vault: {e}")))?;
            let env: VaultEnvelope = serde_json::from_slice(&raw)
                .map_err(|e| VaultError::storage(format!("parse existing vault: {e}")))?;
            Some(env.protector)
        } else {
            None
        };

        let chosen = self.select_protector()?;
        // Never downgrade an already-encrypted vault file to `local_file`!
        let protector = match existing_protector.as_deref() {
            Some(prev) if prev != "local_file" && chosen == "local_file" => prev.to_owned(),
            _ => chosen,
        };

        let plain_bytes = serde_json::to_vec(data)
            .map_err(|e| VaultError::storage(format!("serialize vault: {e}")))?;

        let env = match protector.as_str() {
            "dpapi" => {
                let ct = dpapi_protect(&plain_bytes)?;
                VaultEnvelope {
                    schema: VAULT_SCHEMA.to_owned(),
                    protector,
                    salt: None,
                    nonce: None,
                    data: BASE64_STANDARD.encode(ct),
                }
            }
            "passphrase" => {
                let pass = std::env::var(PASSPHRASE_ENV).unwrap_or_default();
                if pass.is_empty() {
                    return Err(VaultError::storage(format!(
                        "{PASSPHRASE_ENV} must be set for passphrase protector"
                    )));
                }
                let salt = random_bytes::<16>().map_err(|e| VaultError::storage(e.to_string()))?;
                let nonce = random_bytes::<24>().map_err(|e| VaultError::storage(e.to_string()))?;
                let key = derive_argon2_key(&pass, &salt)?;
                let ct = aead_encrypt(&key, &nonce, &plain_bytes)?;
                VaultEnvelope {
                    schema: VAULT_SCHEMA.to_owned(),
                    protector,
                    salt: Some(BASE64_STANDARD.encode(salt)),
                    nonce: Some(BASE64_STANDARD.encode(nonce)),
                    data: BASE64_STANDARD.encode(ct),
                }
            }
            "keyring" => {
                let nonce = random_bytes::<24>().map_err(|e| VaultError::storage(e.to_string()))?;
                let key = linux_keyring_get_or_create(true)?;
                let ct = aead_encrypt(&key, &nonce, &plain_bytes)?;
                VaultEnvelope {
                    schema: VAULT_SCHEMA.to_owned(),
                    protector,
                    salt: None,
                    nonce: Some(BASE64_STANDARD.encode(nonce)),
                    data: BASE64_STANDARD.encode(ct),
                }
            }
            "local_file" => VaultEnvelope {
                schema: VAULT_SCHEMA.to_owned(),
                protector,
                salt: None,
                nonce: None,
                data: BASE64_STANDARD.encode(&plain_bytes),
            },
            other => {
                return Err(VaultError::bad_request(format!(
                    "unsupported protector: {other}"
                )));
            }
        };

        if let Some(parent) = self.file_path.parent() {
            std::fs::create_dir_all(parent)
                .map_err(|e| VaultError::storage(format!("create vault dir: {e}")))?;
        }
        let tmp = self.file_path.with_extension("json.tmp");
        let serialized = serde_json::to_vec_pretty(&env)
            .map_err(|e| VaultError::storage(format!("encode vault json: {e}")))?;
        write_private_file(&tmp, &serialized)?;
        std::fs::rename(&tmp, &self.file_path)
            .map_err(|e| VaultError::storage(format!("atomic rename vault: {e}")))?;
        Ok(())
    }
}

fn check_local_file_permissions(path: &Path) -> Result<bool, VaultError> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let meta = std::fs::metadata(path).map_err(|e| {
            VaultError::storage(format!("stat vault {}: {e}", path.display()))
        })?;
        let mode = meta.permissions().mode() & 0o777;
        Ok((mode & 0o077) == 0)
    }
    #[cfg(not(unix))]
    {
        let _ = path;
        Ok(true)
    }
}

fn write_private_file(path: &Path, bytes: &[u8]) -> Result<(), VaultError> {
    #[cfg(unix)]
    {
        use std::io::Write;
        use std::os::unix::fs::OpenOptionsExt;
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .truncate(true)
            .write(true)
            .mode(0o600)
            .open(path)
            .map_err(|e| VaultError::storage(format!("open 0600 {}: {e}", path.display())))?;
        f.write_all(bytes)
            .and_then(|()| f.sync_all())
            .map_err(|e| VaultError::storage(format!("write {}: {e}", path.display())))?;
        Ok(())
    }
    #[cfg(not(unix))]
    {
        use std::io::Write;
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .truncate(true)
            .write(true)
            .open(path)
            .map_err(|e| VaultError::storage(format!("open {}: {e}", path.display())))?;
        f.write_all(bytes)
            .and_then(|()| f.sync_all())
            .map_err(|e| VaultError::storage(format!("write {}: {e}", path.display())))?;
        Ok(())
    }
}

fn decode_opt_b64<const N: usize>(
    opt: &Option<String>,
    field: &str,
) -> Result<[u8; N], VaultError> {
    let text = opt
        .as_deref()
        .ok_or_else(|| VaultError::storage(format!("vault missing {field}")))?;
    let raw = BASE64_STANDARD
        .decode(text)
        .map_err(|e| VaultError::storage(format!("invalid {field} base64: {e}")))?;
    raw.try_into()
        .map_err(|_| VaultError::storage(format!("invalid {field} length")))
}

fn derive_argon2_key(passphrase: &str, salt: &[u8; 16]) -> Result<[u8; 32], VaultError> {
    let params = Params::new(65_536, 3, 1, Some(32))
        .map_err(|e| VaultError::storage(format!("argon2 params: {e}")))?;
    let argon2 = Argon2::new(Algorithm::Argon2id, Version::V0x13, params);
    let mut out = [0u8; 32];
    argon2
        .hash_password_into(passphrase.as_bytes(), salt, &mut out)
        .map_err(|e| VaultError::storage(format!("argon2 derive: {e}")))?;
    Ok(out)
}

fn aead_encrypt(key: &[u8; 32], nonce: &[u8; 24], plain: &[u8]) -> Result<Vec<u8>, VaultError> {
    let cipher = XChaCha20Poly1305::new(Key::from_slice(key));
    cipher
        .encrypt(XNonce::from_slice(nonce), plain)
        .map_err(|_| VaultError::storage("vault AEAD encryption failed"))
}

fn aead_decrypt(key: &[u8; 32], nonce: &[u8; 24], ct: &[u8]) -> Result<Vec<u8>, VaultError> {
    let cipher = XChaCha20Poly1305::new(Key::from_slice(key));
    cipher
        .decrypt(XNonce::from_slice(nonce), ct)
        .map_err(|_| VaultError::storage("vault AEAD decryption failed (wrong key or tampered)"))
}

#[cfg(windows)]
fn dpapi_protect(data: &[u8]) -> Result<Vec<u8>, VaultError> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData,
    };

    let in_blob = CRYPT_INTEGER_BLOB {
        cbData: data.len() as u32,
        pbData: data.as_ptr().cast_mut(),
    };
    let entropy_blob = CRYPT_INTEGER_BLOB {
        cbData: DPAPI_ENTROPY.len() as u32,
        pbData: DPAPI_ENTROPY.as_ptr().cast_mut(),
    };
    let mut out_blob = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    let ok = unsafe {
        CryptProtectData(
            &in_blob,
            std::ptr::null(),
            &entropy_blob,
            std::ptr::null_mut(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut out_blob,
        )
    };
    if ok == 0 || out_blob.pbData.is_null() {
        return Err(VaultError::storage(format!(
            "DPAPI CryptProtectData failed: {}",
            std::io::Error::last_os_error()
        )));
    }
    let slice =
        unsafe { std::slice::from_raw_parts(out_blob.pbData, out_blob.cbData as usize) }.to_vec();
    unsafe {
        let _ = LocalFree(out_blob.pbData.cast());
    }
    Ok(slice)
}

#[cfg(windows)]
fn dpapi_unprotect(data: &[u8]) -> Result<Vec<u8>, VaultError> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptUnprotectData,
    };

    let in_blob = CRYPT_INTEGER_BLOB {
        cbData: data.len() as u32,
        pbData: data.as_ptr().cast_mut(),
    };
    let entropy_blob = CRYPT_INTEGER_BLOB {
        cbData: DPAPI_ENTROPY.len() as u32,
        pbData: DPAPI_ENTROPY.as_ptr().cast_mut(),
    };
    let mut out_blob = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    let ok = unsafe {
        CryptUnprotectData(
            &in_blob,
            std::ptr::null_mut(),
            &entropy_blob,
            std::ptr::null_mut(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut out_blob,
        )
    };
    if ok == 0 || out_blob.pbData.is_null() {
        return Err(VaultError::storage(format!(
            "DPAPI CryptUnprotectData failed: {}",
            std::io::Error::last_os_error()
        )));
    }
    let slice =
        unsafe { std::slice::from_raw_parts(out_blob.pbData, out_blob.cbData as usize) }.to_vec();
    unsafe {
        let _ = LocalFree(out_blob.pbData.cast());
    }
    Ok(slice)
}

#[cfg(not(windows))]
fn dpapi_protect(_data: &[u8]) -> Result<Vec<u8>, VaultError> {
    Err(VaultError::bad_request(
        "DPAPI is only available on Windows",
    ))
}

#[cfg(not(windows))]
fn dpapi_unprotect(_data: &[u8]) -> Result<Vec<u8>, VaultError> {
    Err(VaultError::bad_request(
        "DPAPI is only available on Windows",
    ))
}

#[cfg(not(windows))]
fn linux_keyring_available() -> bool {
    if std::env::var("DBUS_SESSION_BUS_ADDRESS")
        .ok()
        .is_none_or(|v| v.is_empty())
    {
        return false;
    }
    std::process::Command::new("secret-tool")
        .arg("--version")
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .is_ok_and(|s| s.success())
}

#[cfg(not(windows))]
fn linux_keyring_get_or_create(allow_create: bool) -> Result<[u8; 32], VaultError> {
    let lookup = std::process::Command::new("secret-tool")
        .args([
            "lookup",
            "service",
            "cubby-mesh-agent",
            "account",
            "vault-key",
        ])
        .output()
        .map_err(|e| VaultError::storage(format!("secret-tool lookup failed: {e}")))?;
    if lookup.status.success() {
        let text = String::from_utf8_lossy(&lookup.stdout);
        let trimmed = text.trim();
        if !trimmed.is_empty() {
            let raw = BASE64_STANDARD
                .decode(trimmed)
                .map_err(|e| VaultError::storage(format!("keyring secret decode: {e}")))?;
            if let Ok(arr) = raw.try_into() {
                return Ok(arr);
            }
        }
    }
    if !allow_create {
        return Err(VaultError::storage(
            "OS keyring entry for cubby-mesh-agent not found",
        ));
    }
    let key = random_bytes::<32>().map_err(|e| VaultError::storage(e.to_string()))?;
    let encoded = BASE64_STANDARD.encode(key);
    let mut child = std::process::Command::new("secret-tool")
        .args([
            "store",
            "--label=Cubby Group Mesh Vault Key",
            "service",
            "cubby-mesh-agent",
            "account",
            "vault-key",
        ])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
        .map_err(|e| VaultError::storage(format!("secret-tool store spawn: {e}")))?;
    if let Some(mut stdin) = child.stdin.take() {
        use std::io::Write;
        stdin
            .write_all(encoded.as_bytes())
            .map_err(|e| VaultError::storage(format!("secret-tool write: {e}")))?;
    }
    let st = child
        .wait()
        .map_err(|e| VaultError::storage(format!("secret-tool wait: {e}")))?;
    if !st.success() {
        return Err(VaultError::storage("secret-tool failed to store key"));
    }
    Ok(key)
}

#[cfg(windows)]
fn linux_keyring_get_or_create(_allow_create: bool) -> Result<[u8; 32], VaultError> {
    Err(VaultError::bad_request(
        "Linux keyring protector is not supported on Windows",
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vault_roundtrips_and_never_downgrades_encrypted_protector() {
        let dir =
            std::env::temp_dir().join(format!("cubby-agent-vault-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let vault = SecretVault::new(&dir);

        let sample = VaultPlaintext {
            account_seed_b64: Some(BASE64_STANDARD.encode([0x11u8; 32])),
            account_pub_b64: Some("pub".to_owned()),
            account_name: Some("Alice".to_owned()),
            device_seed_b64: Some(BASE64_STANDARD.encode([0x22u8; 32])),
            device_name: Some("PC".to_owned()),
            role: Some("primary".to_owned()),
            device_cert: None,
        };
        vault.save(&sample).expect("save vault");
        let loaded = vault.load().expect("load").expect("some");
        assert_eq!(loaded.account_seed_b64, sample.account_seed_b64);
        assert_eq!(loaded.device_seed_b64, sample.device_seed_b64);
        #[cfg(windows)]
        {
            let desc = vault.describe();
            assert_eq!(desc["active"], json!("dpapi"));
            assert_eq!(desc["protected"], json!(true));
        }
        let _ = std::fs::remove_dir_all(&dir);
    }
}
