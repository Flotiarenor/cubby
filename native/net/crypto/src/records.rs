//! Strong-typed structured record signing, verification, and deterministic ID calculation.
//!
//! Anti-signing-oracle boundary: arbitrary byte signing (`sign_bytes`) is intentionally
//! absent. Every signature operation validates the exact schema, field whitelist, integer
//! strictness, and prepends a unique NUL-terminated domain separator.

use std::collections::{HashMap, HashSet};

use base64::prelude::*;
use serde_json::{Map, Value};

use crate::canonical::{canonical_json_bytes, hex_encode, require_strict_int, sha256_concat};
use crate::keys::{
    AccountKeys, CryptoError, DeviceKeys, ED25519_PK_LEN, ML_DSA_65_PK_LEN, ML_DSA_65_SIG_LEN,
    X25519_KEY_LEN, decode_b64_exact, verify_mldsa65_domain,
};

pub const SCHEMA_DEVICE_CERT: &str = "cubby.device-cert/1";
pub const SCHEMA_SPACE_POLICY: &str = "cubby.space-policy/3";
pub const SCHEMA_SPACE_ROSTER: &str = "cubby.space-roster/3";
pub const SCHEMA_CHAT_MESSAGE: &str = "cubby.chat-message/1";
pub const SCHEMA_DEVICE_REG: &str = "cubby.device-registration/1";
pub const SCHEMA_AUTO_INVITE: &str = "cubby.auto-invite/1";

const DOMAIN_DEVICE_CERT: &[u8] = b"cubby/device-cert/1\0";
pub const DOMAIN_SPACE_POLICY: &[u8] = b"cubby/space-policy/3\0";
pub const DOMAIN_SPACE_ROSTER: &[u8] = b"cubby/space-roster/3\0";
pub const DOMAIN_CHAT_MESSAGE: &[u8] = b"cubby/chat-message/1\0";
const DOMAIN_DEVICE_REG: &[u8] = b"cubby/device-registration/1\0";
const DOMAIN_AUTO_INVITE: &[u8] = b"cubby/auto-invite/1\0";

pub const ID_PREFIX_SPACE_POLICY: &[u8] = b"cubby.space-policy-id/3\0";
pub const ID_PREFIX_SPACE_ROSTER: &[u8] = b"cubby.space-roster-id/3\0";
pub const ID_PREFIX_CHAT_MESSAGE: &[u8] = b"cubby.chat-message-id/1\0";
const ID_PREFIX_DEVICE_CERT: &[u8] = b"cubby.device-cert-id/1\0";

pub const MAX_CHAT_MESSAGE_UNSIGNED_BYTES: usize = 48 * 1024;
pub const MAX_CHAT_MESSAGE_SIGNED_BYTES: usize = 64 * 1024;

const DEVICE_CERT_FIELDS: &[&str] = &[
    "account_pub",
    "cert_id",
    "device_key",
    "device_name",
    "issued_at",
    "role",
    "schema",
    "tls_pub",
    "wg_public",
];

const SPACE_POLICY_FIELDS: &[&str] = &[
    "created_at",
    "disbanded",
    "owner_account",
    "prev_policy_id",
    "roles",
    "schema",
    "space_id",
    "version",
];

const SPACE_ROSTER_FIELDS: &[&str] = &[
    "announcement",
    "channels",
    "created_at",
    "hub_device_key",
    "lan_discovery_enabled",
    "members",
    "name",
    "owner_account",
    "parents",
    "policy_hash",
    "policy_version",
    "resolution",
    "role_assignments",
    "schema",
    "space_id",
    "subnet",
    "subnet_epoch",
    "version",
    "writer_account",
    "writer_device",
];

const ROLE_DEF_FIELDS: &[&str] = &[
    "color",
    "icon",
    "kind",
    "name",
    "permissions",
    "position",
    "role_id",
];

const ROLE_ASSIGNMENT_FIELDS: &[&str] = &["account_pub", "role_ids"];

const DEVICE_REG_FIELDS: &[&str] = &[
    "device_key",
    "endpoints",
    "schema",
    "seq",
    "services",
    "share_epoch",
    "space_id",
    "ts",
    "tun_hub",
    "wg_port",
];

const AUTO_INVITE_FIELDS: &[&str] = &[
    "expires_at",
    "issued_at",
    "issuer_account",
    "issuer_device",
    "max_uses",
    "schema",
    "space_id",
    "token_id",
];

const CHAT_MESSAGE_FIELDS: &[&str] = &[
    "attachments",
    "author_account",
    "author_device",
    "body",
    "channel_id",
    "client_nonce",
    "created_at",
    "kind",
    "msg_id",
    "prev_msg_id",
    "reply_to",
    "schema",
    "seq",
    "space_id",
    "stream_id",
];

const CHAT_MESSAGE_REQUIRED_FIELDS: &[&str] = &[
    "attachments",
    "author_account",
    "body",
    "channel_id",
    "client_nonce",
    "created_at",
    "kind",
    "prev_msg_id",
    "reply_to",
    "schema",
    "seq",
    "space_id",
    "stream_id",
];

const CHAT_ATTACHMENT_FIELDS: &[&str] = &["kind", "mime", "name", "sha256", "size"];
const CHANNEL_DEF_FIELDS: &[&str] = &[
    "archived",
    "channel_id",
    "created_at",
    "kind",
    "name",
    "topic",
];

fn unsigned_object(
    record: &Value,
    expected_schema: &str,
    allowed_fields: &[&str],
    required_fields: &[&str],
) -> Result<Map<String, Value>, CryptoError> {
    let Some(obj) = record.as_object() else {
        return Err(CryptoError::BadRequest(
            "record must be a JSON object".to_owned(),
        ));
    };
    match obj.get("schema").and_then(Value::as_str) {
        Some(schema) if schema == expected_schema => {}
        Some(other) => {
            return Err(CryptoError::UnsupportedSchema(format!(
                "unsupported schema {other:?}: expected {expected_schema:?}"
            )));
        }
        None => {
            return Err(CryptoError::BadRequest(format!(
                "schema mismatch: expected {expected_schema:?}, got missing or non-string"
            )));
        }
    }
    let mut cleaned = Map::new();
    for (k, v) in obj {
        if k == "sig" {
            continue;
        }
        if !allowed_fields.contains(&k.as_str()) {
            return Err(CryptoError::BadRequest(format!(
                "unknown field {k:?} for schema {expected_schema}"
            )));
        }
        cleaned.insert(k.clone(), v.clone());
    }
    for &req in required_fields {
        if !cleaned.contains_key(req) {
            return Err(CryptoError::BadRequest(format!(
                "missing required field {req:?} for schema {expected_schema}"
            )));
        }
    }
    Ok(cleaned)
}

fn require_str<'a>(map: &'a Map<String, Value>, field: &str) -> Result<&'a str, CryptoError> {
    map.get(field)
        .and_then(Value::as_str)
        .ok_or_else(|| CryptoError::BadRequest(format!("field {field} must be a string")))
}

fn require_int(map: &Map<String, Value>, field: &str) -> Result<i64, CryptoError> {
    let val = map
        .get(field)
        .ok_or_else(|| CryptoError::BadRequest(format!("missing integer field {field}")))?;
    require_strict_int(val, field).map_err(|e| CryptoError::BadRequest(e.to_string()))
}

fn extract_sig(record: &Value) -> Result<[u8; ML_DSA_65_SIG_LEN], CryptoError> {
    let sig_str = record
        .as_object()
        .and_then(|m| m.get("sig"))
        .and_then(Value::as_str)
        .ok_or_else(|| CryptoError::InvalidProof("missing sig field".to_owned()))?;
    BASE64_STANDARD
        .decode(sig_str)
        .map_err(|e| CryptoError::InvalidProof(format!("invalid sig base64: {e}")))?
        .try_into()
        .map_err(|_| CryptoError::InvalidProof("invalid ML-DSA-65 sig length".to_owned()))
}

fn is_lower_hex(text: &str, expected_len: usize) -> bool {
    text.len() == expected_len
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn is_valid_channel_id(text: &str) -> bool {
    let bytes = text.as_bytes();
    if bytes.is_empty() || bytes.len() > 32 {
        return false;
    }
    let first = bytes[0];
    if !(first.is_ascii_lowercase() || first.is_ascii_digit()) {
        return false;
    }
    bytes[1..]
        .iter()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'_' || *b == b'-')
}

fn is_valid_mime(mime: &str) -> bool {
    let bytes = mime.as_bytes();
    if bytes.is_empty() || bytes.len() > 64 || !bytes.is_ascii() {
        return false;
    }
    let mut parts = mime.split('/');
    let (Some(top), Some(sub), None) = (parts.next(), parts.next(), parts.next()) else {
        return false;
    };
    fn is_token(text: &str) -> bool {
        !text.is_empty()
            && text
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b))
    }
    is_token(top) && is_token(sub)
}

// ── 1. DeviceCert ──────────────────────────────────────────────────────────

fn validate_device_cert_unsigned(map: &Map<String, Value>) -> Result<Vec<u8>, CryptoError> {
    let _ = decode_b64_exact::<ML_DSA_65_PK_LEN>("account_pub", require_str(map, "account_pub")?)?;
    let _ = decode_b64_exact::<ML_DSA_65_PK_LEN>("device_key", require_str(map, "device_key")?)?;
    let _ = decode_b64_exact::<ED25519_PK_LEN>("tls_pub", require_str(map, "tls_pub")?)?;
    let _ = decode_b64_exact::<X25519_KEY_LEN>("wg_public", require_str(map, "wg_public")?)?;
    let name = require_str(map, "device_name")?;
    let chars = name.chars().count();
    if !(1..=60).contains(&chars) {
        return Err(CryptoError::BadRequest(
            "device_name length must be 1..=60".to_owned(),
        ));
    }
    match require_str(map, "role")? {
        "primary" | "subordinate" => {}
        other => {
            return Err(CryptoError::BadRequest(format!(
                "invalid DeviceCert role: {other:?}"
            )));
        }
    }
    let _ = require_int(map, "issued_at")?;
    canonical_json_bytes(&Value::Object(map.clone()))
        .map_err(|e| CryptoError::BadRequest(e.to_string()))
}

pub fn sign_device_cert(account: &AccountKeys, draft: &Value) -> Result<Value, CryptoError> {
    let mut map = unsigned_object(
        draft,
        SCHEMA_DEVICE_CERT,
        DEVICE_CERT_FIELDS,
        &[
            "schema",
            "device_key",
            "tls_pub",
            "wg_public",
            "device_name",
            "role",
            "issued_at",
        ],
    )?;
    map.insert(
        "account_pub".to_owned(),
        Value::String(account.public_b64()),
    );
    if !map.contains_key("cert_id") {
        let mut temp = map.clone();
        temp.insert("cert_id".to_owned(), Value::String(String::new()));
        let seed_bytes = canonical_json_bytes(&Value::Object(temp))
            .map_err(|e| CryptoError::BadRequest(e.to_string()))?;
        let hash = sha256_concat(&[ID_PREFIX_DEVICE_CERT, &seed_bytes]);
        let cert_id = format!("dc_{}", &hex_encode(&hash)[..16]);
        map.insert("cert_id".to_owned(), Value::String(cert_id));
    }
    let canonical = validate_device_cert_unsigned(&map)?;
    let sig = account.sign_domain_message(DOMAIN_DEVICE_CERT, &canonical)?;
    map.insert("sig".to_owned(), Value::String(BASE64_STANDARD.encode(sig)));
    Ok(Value::Object(map))
}

pub fn verify_device_cert(cert: &Value) -> Result<(), CryptoError> {
    let map = unsigned_object(
        cert,
        SCHEMA_DEVICE_CERT,
        DEVICE_CERT_FIELDS,
        DEVICE_CERT_FIELDS,
    )?;
    let canonical = validate_device_cert_unsigned(&map)?;
    let account_pub =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("account_pub", require_str(&map, "account_pub")?)?;
    let sig = extract_sig(cert)?;
    verify_mldsa65_domain(&account_pub, DOMAIN_DEVICE_CERT, &canonical, &sig)
}

// ── 2. SpacePolicy ─────────────────────────────────────────────────────────

fn validate_space_policy_unsigned(map: &Map<String, Value>) -> Result<Vec<u8>, CryptoError> {
    let space_id = require_str(map, "space_id")?;
    if space_id.len() != 32 || !space_id.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(CryptoError::BadRequest(
            "space_id must be 32 hex characters".to_owned(),
        ));
    }
    let version = require_int(map, "version")?;
    if version < 1 {
        return Err(CryptoError::BadRequest("version must be >= 1".to_owned()));
    }
    let prev_policy_id = require_str(map, "prev_policy_id")?;
    if version == 1 {
        if !prev_policy_id.is_empty() {
            return Err(CryptoError::BadRequest(
                "version 1 policy must have empty prev_policy_id".to_owned(),
            ));
        }
    } else if prev_policy_id.len() != 64 || !prev_policy_id.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(CryptoError::BadRequest(
            "version > 1 policy must have 64-hex prev_policy_id".to_owned(),
        ));
    }
    let owner_account = require_str(map, "owner_account")?;
    let _ = decode_b64_exact::<ML_DSA_65_PK_LEN>("owner_account", owner_account)?;
    if !map.get("disbanded").is_some_and(Value::is_boolean) {
        return Err(CryptoError::BadRequest(
            "disbanded must be a boolean".to_owned(),
        ));
    }
    let roles = map
        .get("roles")
        .and_then(Value::as_array)
        .ok_or_else(|| CryptoError::BadRequest("roles must be an array".to_owned()))?;
    if roles.len() > 64 {
        return Err(CryptoError::BadRequest(
            "roles must contain at most 64 entries".to_owned(),
        ));
    }
    let mut role_kinds: HashMap<String, String> = HashMap::new();
    for entry in roles {
        let role = entry
            .as_object()
            .ok_or_else(|| CryptoError::BadRequest("role entry must be an object".to_owned()))?;
        for key in role.keys() {
            if !ROLE_DEF_FIELDS.contains(&key.as_str()) {
                return Err(CryptoError::BadRequest(format!(
                    "unknown role field {key:?}"
                )));
            }
        }
        for &required in ROLE_DEF_FIELDS {
            if !role.contains_key(required) {
                return Err(CryptoError::BadRequest(format!(
                    "missing role field {required:?}"
                )));
            }
        }
        let role_id = require_str(role, "role_id")?;
        let is_system_baseline = role_id == "owner" || role_id == "member";
        let valid_role_id = is_system_baseline
            || role_id == "admin"
            || role_id == "senior_admin"
            || (role_id.starts_with("role_")
                && role_id.len() == 13
                && role_id[5..]
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()));
        if !valid_role_id {
            return Err(CryptoError::BadRequest(format!(
                "invalid role_id {role_id:?}"
            )));
        }
        if role_kinds.contains_key(role_id) {
            return Err(CryptoError::BadRequest(format!(
                "duplicate role_id {role_id:?}"
            )));
        }
        let name = require_str(role, "name")?;
        if !(1..=32).contains(&name.chars().count()) || name.trim().is_empty() {
            return Err(CryptoError::BadRequest(
                "role name must contain 1..=32 characters".to_owned(),
            ));
        }
        let kind = require_str(role, "kind")?;
        if kind != "permission" && kind != "display" {
            return Err(CryptoError::BadRequest(
                "role kind must be permission or display".to_owned(),
            ));
        }
        let perms = role
            .get("permissions")
            .and_then(Value::as_array)
            .ok_or_else(|| CryptoError::BadRequest("role missing permissions".to_owned()))?;
        let mut seen_perms = HashSet::new();
        for perm in perms {
            let perm_str = match perm.as_str() {
                Some(
                    "announcement" | "approve_join" | "reject_join" | "remove_member"
                    | "issue_auto_invite" | "manage_channels" | "manage_network",
                ) => perm.as_str().unwrap_or_default(),
                other => {
                    return Err(CryptoError::BadRequest(format!(
                        "unknown role permission: {other:?}"
                    )));
                }
            };
            if !seen_perms.insert(perm_str.to_owned()) {
                return Err(CryptoError::BadRequest(format!(
                    "duplicate role permission: {perm_str}"
                )));
            }
        }
        if is_system_baseline && kind != "display" {
            return Err(CryptoError::BadRequest(
                "system baseline role must use display kind".to_owned(),
            ));
        }
        if kind == "display" && !perms.is_empty() {
            return Err(CryptoError::BadRequest(
                "display role must not carry permissions".to_owned(),
            ));
        }
        if kind == "permission" && perms.is_empty() {
            return Err(CryptoError::BadRequest(
                "permission role must carry at least one permission".to_owned(),
            ));
        }
        let color = require_str(role, "color")?;
        if !color.is_empty()
            && (color.len() != 7
                || !color.starts_with('#')
                || !color[1..].bytes().all(|b| b.is_ascii_hexdigit()))
        {
            return Err(CryptoError::BadRequest(format!(
                "invalid role color {color:?}"
            )));
        }
        let icon = require_str(role, "icon")?;
        if icon.chars().count() > 8 {
            return Err(CryptoError::BadRequest(
                "role icon must contain at most 8 characters".to_owned(),
            ));
        }
        if require_int(role, "position")? < 0 {
            return Err(CryptoError::BadRequest(
                "role position must be >= 0".to_owned(),
            ));
        }
        role_kinds.insert(role_id.to_owned(), kind.to_owned());
    }
    let _ = require_int(map, "created_at")?;
    canonical_json_bytes(&Value::Object(map.clone()))
        .map_err(|e| CryptoError::BadRequest(e.to_string()))
}

pub fn compute_policy_id(policy: &Value) -> Result<String, CryptoError> {
    let map = unsigned_object(
        policy,
        SCHEMA_SPACE_POLICY,
        SPACE_POLICY_FIELDS,
        SPACE_POLICY_FIELDS,
    )?;
    let canonical = validate_space_policy_unsigned(&map)?;
    Ok(hex_encode(&sha256_concat(&[
        ID_PREFIX_SPACE_POLICY,
        &canonical,
    ])))
}

pub fn sign_space_policy(
    account: &AccountKeys,
    draft: &Value,
) -> Result<(Value, String), CryptoError> {
    let mut map = unsigned_object(
        draft,
        SCHEMA_SPACE_POLICY,
        SPACE_POLICY_FIELDS,
        &[
            "schema",
            "space_id",
            "version",
            "prev_policy_id",
            "disbanded",
            "roles",
            "created_at",
        ],
    )?;
    map.insert(
        "owner_account".to_owned(),
        Value::String(account.public_b64()),
    );
    let canonical = validate_space_policy_unsigned(&map)?;
    let policy_id = hex_encode(&sha256_concat(&[ID_PREFIX_SPACE_POLICY, &canonical]));
    let sig = account.sign_domain_message(DOMAIN_SPACE_POLICY, &canonical)?;
    map.insert("sig".to_owned(), Value::String(BASE64_STANDARD.encode(sig)));
    Ok((Value::Object(map), policy_id))
}

pub fn verify_space_policy(policy: &Value) -> Result<String, CryptoError> {
    let map = unsigned_object(
        policy,
        SCHEMA_SPACE_POLICY,
        SPACE_POLICY_FIELDS,
        SPACE_POLICY_FIELDS,
    )?;
    let canonical = validate_space_policy_unsigned(&map)?;
    let owner_pub =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("owner_account", require_str(&map, "owner_account")?)?;
    let sig = extract_sig(policy)?;
    verify_mldsa65_domain(&owner_pub, DOMAIN_SPACE_POLICY, &canonical, &sig)?;
    Ok(hex_encode(&sha256_concat(&[
        ID_PREFIX_SPACE_POLICY,
        &canonical,
    ])))
}

// ── 3. SpaceRoster ─────────────────────────────────────────────────────────

const REQUIRED_ROSTER_FIELDS: &[&str] = &[
    "announcement",
    "channels",
    "created_at",
    "lan_discovery_enabled",
    "members",
    "name",
    "owner_account",
    "parents",
    "policy_hash",
    "policy_version",
    "role_assignments",
    "schema",
    "space_id",
    "subnet",
    "subnet_epoch",
    "version",
    "writer_account",
    "writer_device",
];

fn validate_space_roster_unsigned(map: &Map<String, Value>) -> Result<Vec<u8>, CryptoError> {
    let space_id = require_str(map, "space_id")?;
    if space_id.len() != 32 || !space_id.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(CryptoError::BadRequest(
            "space_id must be 32 hex characters".to_owned(),
        ));
    }
    let name = require_str(map, "name")?;
    let name_len = name.chars().count();
    if !(1..=60).contains(&name_len) {
        return Err(CryptoError::BadRequest(
            "space name length must be 1..=60".to_owned(),
        ));
    }
    let _ = require_str(map, "subnet")?;
    if require_int(map, "subnet_epoch")? < 0 {
        return Err(CryptoError::BadRequest(
            "subnet_epoch must be >= 0".to_owned(),
        ));
    }
    if require_int(map, "version")? < 1 {
        return Err(CryptoError::BadRequest("version must be >= 1".to_owned()));
    }
    if require_int(map, "policy_version")? < 1 {
        return Err(CryptoError::BadRequest(
            "policy_version must be >= 1".to_owned(),
        ));
    }
    let policy_hash = require_str(map, "policy_hash")?;
    if policy_hash.len() != 64 || !policy_hash.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(CryptoError::BadRequest(
            "policy_hash must be 64 hex characters".to_owned(),
        ));
    }
    let announcement = require_str(map, "announcement")?;
    if announcement.chars().count() > 2000 {
        return Err(CryptoError::BadRequest(
            "announcement exceeds 2000 chars".to_owned(),
        ));
    }
    if !map
        .get("lan_discovery_enabled")
        .is_some_and(Value::is_boolean)
    {
        return Err(CryptoError::BadRequest(
            "lan_discovery_enabled must be a boolean".to_owned(),
        ));
    }
    let channels = map
        .get("channels")
        .and_then(Value::as_array)
        .ok_or_else(|| CryptoError::BadRequest("channels must be an array".to_owned()))?;
    if channels.is_empty() || channels.len() > 16 {
        return Err(CryptoError::BadRequest(
            "channels must contain 1..=16 entries".to_owned(),
        ));
    }
    let mut seen_channels: HashSet<&str> = HashSet::new();
    let mut has_general = false;
    for entry in channels {
        let channel = entry
            .as_object()
            .ok_or_else(|| CryptoError::BadRequest("channel entry must be an object".to_owned()))?;
        for key in channel.keys() {
            if !CHANNEL_DEF_FIELDS.contains(&key.as_str()) {
                return Err(CryptoError::BadRequest(format!(
                    "unknown channel field {key:?}"
                )));
            }
        }
        for &required in CHANNEL_DEF_FIELDS {
            if !channel.contains_key(required) {
                return Err(CryptoError::BadRequest(format!(
                    "missing channel field {required:?}"
                )));
            }
        }
        let channel_id = require_str(channel, "channel_id")?;
        if !is_valid_channel_id(channel_id) {
            return Err(CryptoError::BadRequest(format!(
                "invalid channel_id {channel_id:?}"
            )));
        }
        if !seen_channels.insert(channel_id) {
            return Err(CryptoError::BadRequest(format!(
                "duplicate channel_id {channel_id:?}"
            )));
        }
        if require_str(channel, "kind")? != "text" {
            return Err(CryptoError::BadRequest(
                "channel kind must be \"text\"".to_owned(),
            ));
        }
        let channel_name = require_str(channel, "name")?;
        let channel_name_len = channel_name.chars().count();
        if !(1..=60).contains(&channel_name_len) {
            return Err(CryptoError::BadRequest(
                "channel name length must be 1..=60".to_owned(),
            ));
        }
        let topic = require_str(channel, "topic")?;
        if topic.chars().count() > 200 {
            return Err(CryptoError::BadRequest(
                "channel topic exceeds 200 chars".to_owned(),
            ));
        }
        let archived = channel
            .get("archived")
            .and_then(Value::as_bool)
            .ok_or_else(|| CryptoError::BadRequest("channel archived must be bool".to_owned()))?;
        if require_int(channel, "created_at")? < 0 {
            return Err(CryptoError::BadRequest(
                "channel created_at must be >= 0".to_owned(),
            ));
        }
        if channel_id == "general" {
            if archived {
                return Err(CryptoError::BadRequest(
                    "general channel must not be archived".to_owned(),
                ));
            }
            has_general = true;
        }
    }
    if !has_general {
        return Err(CryptoError::BadRequest(
            "channels must contain general".to_owned(),
        ));
    }
    let _ =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("owner_account", require_str(map, "owner_account")?)?;
    let _ = decode_b64_exact::<ML_DSA_65_PK_LEN>(
        "writer_account",
        require_str(map, "writer_account")?,
    )?;
    let _ =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("writer_device", require_str(map, "writer_device")?)?;
    if !map.get("parents").is_some_and(Value::is_array) {
        return Err(CryptoError::BadRequest(
            "parents must be an array".to_owned(),
        ));
    }
    if !map.get("members").is_some_and(Value::is_array) {
        return Err(CryptoError::BadRequest(
            "members must be an array".to_owned(),
        ));
    }
    let assignments = map
        .get("role_assignments")
        .and_then(Value::as_array)
        .ok_or_else(|| CryptoError::BadRequest("role_assignments must be an array".to_owned()))?;
    if assignments.len() > 1024 {
        return Err(CryptoError::BadRequest(
            "role_assignments must contain at most 1024 entries".to_owned(),
        ));
    }
    let mut seen_assignment_accounts: HashSet<String> = HashSet::new();
    let mut previous_account = String::new();
    for entry in assignments {
        let assignment = entry.as_object().ok_or_else(|| {
            CryptoError::BadRequest("role assignment entry must be an object".to_owned())
        })?;
        for key in assignment.keys() {
            if !ROLE_ASSIGNMENT_FIELDS.contains(&key.as_str()) {
                return Err(CryptoError::BadRequest(format!(
                    "unknown role assignment field {key:?}"
                )));
            }
        }
        for &required in ROLE_ASSIGNMENT_FIELDS {
            if !assignment.contains_key(required) {
                return Err(CryptoError::BadRequest(format!(
                    "missing role assignment field {required:?}"
                )));
            }
        }
        let account_pub = require_str(assignment, "account_pub")?;
        let _ = decode_b64_exact::<ML_DSA_65_PK_LEN>("role_assignment.account_pub", account_pub)?;
        if !seen_assignment_accounts.insert(account_pub.to_owned()) {
            return Err(CryptoError::BadRequest(
                "duplicate role assignment account".to_owned(),
            ));
        }
        if !previous_account.is_empty() && account_pub < previous_account.as_str() {
            return Err(CryptoError::BadRequest(
                "role_assignments must be sorted by account_pub".to_owned(),
            ));
        }
        previous_account = account_pub.to_owned();
        let role_ids = assignment
            .get("role_ids")
            .and_then(Value::as_array)
            .ok_or_else(|| CryptoError::BadRequest("role_ids must be an array".to_owned()))?;
        if role_ids.is_empty() || role_ids.len() > 32 {
            return Err(CryptoError::BadRequest(
                "role_ids must contain 1..=32 entries".to_owned(),
            ));
        }
        let mut previous_role = String::new();
        let mut seen_roles: HashSet<String> = HashSet::new();
        for role_id in role_ids {
            let rid = role_id
                .as_str()
                .ok_or_else(|| CryptoError::BadRequest("role_id must be a string".to_owned()))?;
            let valid_role_id = rid == "admin"
                || rid == "senior_admin"
                || (rid.starts_with("role_")
                    && rid.len() == 13
                    && rid[5..]
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()));
            if !valid_role_id {
                return Err(CryptoError::BadRequest(format!("invalid role_id {rid:?}")));
            }
            if !seen_roles.insert(rid.to_owned()) {
                return Err(CryptoError::BadRequest(format!(
                    "duplicate role_id {rid:?}"
                )));
            }
            if !previous_role.is_empty() && rid < previous_role.as_str() {
                return Err(CryptoError::BadRequest(
                    "role_ids must be sorted".to_owned(),
                ));
            }
            previous_role = rid.to_owned();
        }
    }
    let _ = require_int(map, "created_at")?;
    canonical_json_bytes(&Value::Object(map.clone()))
        .map_err(|e| CryptoError::BadRequest(e.to_string()))
}

pub fn compute_roster_id(roster: &Value) -> Result<String, CryptoError> {
    let map = unsigned_object(
        roster,
        SCHEMA_SPACE_ROSTER,
        SPACE_ROSTER_FIELDS,
        REQUIRED_ROSTER_FIELDS,
    )?;
    let canonical = validate_space_roster_unsigned(&map)?;
    Ok(hex_encode(&sha256_concat(&[
        ID_PREFIX_SPACE_ROSTER,
        &canonical,
    ])))
}

pub fn sign_space_roster(
    device: &DeviceKeys,
    draft: &Value,
) -> Result<(Value, String), CryptoError> {
    let mut map = unsigned_object(
        draft,
        SCHEMA_SPACE_ROSTER,
        SPACE_ROSTER_FIELDS,
        &[
            "announcement",
            "channels",
            "created_at",
            "lan_discovery_enabled",
            "members",
            "name",
            "owner_account",
            "parents",
            "policy_hash",
            "policy_version",
            "role_assignments",
            "schema",
            "space_id",
            "subnet",
            "subnet_epoch",
            "version",
            "writer_account",
        ],
    )?;
    map.insert(
        "writer_device".to_owned(),
        Value::String(device.device_key_b64()),
    );
    let canonical = validate_space_roster_unsigned(&map)?;
    let roster_id = hex_encode(&sha256_concat(&[ID_PREFIX_SPACE_ROSTER, &canonical]));
    let sig = device.sign_domain_message(DOMAIN_SPACE_ROSTER, &canonical)?;
    map.insert("sig".to_owned(), Value::String(BASE64_STANDARD.encode(sig)));
    Ok((Value::Object(map), roster_id))
}

pub fn verify_space_roster_signature(roster: &Value) -> Result<String, CryptoError> {
    let map = unsigned_object(
        roster,
        SCHEMA_SPACE_ROSTER,
        SPACE_ROSTER_FIELDS,
        REQUIRED_ROSTER_FIELDS,
    )?;
    let canonical = validate_space_roster_unsigned(&map)?;
    let writer_dev =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("writer_device", require_str(&map, "writer_device")?)?;
    let sig = extract_sig(roster)?;
    verify_mldsa65_domain(&writer_dev, DOMAIN_SPACE_ROSTER, &canonical, &sig)?;
    Ok(hex_encode(&sha256_concat(&[
        ID_PREFIX_SPACE_ROSTER,
        &canonical,
    ])))
}

// ── 4. DeviceRegistration ──────────────────────────────────────────────────

fn validate_device_reg_unsigned(map: &Map<String, Value>) -> Result<Vec<u8>, CryptoError> {
    let _ = decode_b64_exact::<ML_DSA_65_PK_LEN>("device_key", require_str(map, "device_key")?)?;
    if require_int(map, "seq")? < 1 {
        return Err(CryptoError::BadRequest("seq must be >= 1".to_owned()));
    }
    let _ = require_int(map, "ts")?;
    let wg_port = require_int(map, "wg_port")?;
    if !(1..=65535).contains(&wg_port) {
        return Err(CryptoError::BadRequest(
            "wg_port must be 1..=65535".to_owned(),
        ));
    }
    if require_int(map, "share_epoch")? < 0 {
        return Err(CryptoError::BadRequest(
            "share_epoch must be >= 0".to_owned(),
        ));
    }
    if !map.get("tun_hub").is_some_and(Value::is_boolean) {
        return Err(CryptoError::BadRequest("tun_hub must be bool".to_owned()));
    }
    let services = map
        .get("services")
        .and_then(Value::as_array)
        .ok_or_else(|| CryptoError::BadRequest("services must be an array".to_owned()))?;
    if services.len() > 16 {
        return Err(CryptoError::BadRequest(
            "services exceeds maximum 16 items".to_owned(),
        ));
    }
    let canonical = canonical_json_bytes(&Value::Object(map.clone()))
        .map_err(|e| CryptoError::BadRequest(e.to_string()))?;
    if canonical.len() > 16 * 1024 {
        return Err(CryptoError::BadRequest(
            "DeviceRegistration exceeds 16 KiB limit".to_owned(),
        ));
    }
    Ok(canonical)
}

pub fn sign_device_registration(device: &DeviceKeys, draft: &Value) -> Result<Value, CryptoError> {
    let mut map = unsigned_object(
        draft,
        SCHEMA_DEVICE_REG,
        DEVICE_REG_FIELDS,
        &[
            "endpoints",
            "schema",
            "seq",
            "services",
            "share_epoch",
            "space_id",
            "ts",
            "tun_hub",
            "wg_port",
        ],
    )?;
    map.insert(
        "device_key".to_owned(),
        Value::String(device.device_key_b64()),
    );
    let canonical = validate_device_reg_unsigned(&map)?;
    let sig = device.sign_domain_message(DOMAIN_DEVICE_REG, &canonical)?;
    map.insert("sig".to_owned(), Value::String(BASE64_STANDARD.encode(sig)));
    Ok(Value::Object(map))
}

pub fn verify_device_registration(reg: &Value) -> Result<(), CryptoError> {
    let map = unsigned_object(reg, SCHEMA_DEVICE_REG, DEVICE_REG_FIELDS, DEVICE_REG_FIELDS)?;
    let canonical = validate_device_reg_unsigned(&map)?;
    let dev_key =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("device_key", require_str(&map, "device_key")?)?;
    let sig = extract_sig(reg)?;
    verify_mldsa65_domain(&dev_key, DOMAIN_DEVICE_REG, &canonical, &sig)
}

// ── 5. AutoInviteToken ─────────────────────────────────────────────────────

fn validate_auto_invite_unsigned(map: &Map<String, Value>) -> Result<Vec<u8>, CryptoError> {
    let token_id = require_str(map, "token_id")?;
    if !token_id.starts_with("ai_") || token_id.len() != 35 {
        return Err(CryptoError::BadRequest(
            "token_id must be ai_<32hex>".to_owned(),
        ));
    }
    let _ = decode_b64_exact::<ML_DSA_65_PK_LEN>(
        "issuer_account",
        require_str(map, "issuer_account")?,
    )?;
    let _ =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("issuer_device", require_str(map, "issuer_device")?)?;
    let _ = require_int(map, "issued_at")?;
    let _ = require_int(map, "expires_at")?;
    let max_uses = require_int(map, "max_uses")?;
    if !(1..=32).contains(&max_uses) {
        return Err(CryptoError::BadRequest(
            "max_uses must be 1..=32".to_owned(),
        ));
    }
    canonical_json_bytes(&Value::Object(map.clone()))
        .map_err(|e| CryptoError::BadRequest(e.to_string()))
}

pub fn sign_auto_token(device: &DeviceKeys, draft: &Value) -> Result<Value, CryptoError> {
    let mut map = unsigned_object(
        draft,
        SCHEMA_AUTO_INVITE,
        AUTO_INVITE_FIELDS,
        &[
            "expires_at",
            "issued_at",
            "issuer_account",
            "max_uses",
            "schema",
            "space_id",
            "token_id",
        ],
    )?;
    map.insert(
        "issuer_device".to_owned(),
        Value::String(device.device_key_b64()),
    );
    let canonical = validate_auto_invite_unsigned(&map)?;
    let sig = device.sign_domain_message(DOMAIN_AUTO_INVITE, &canonical)?;
    map.insert("sig".to_owned(), Value::String(BASE64_STANDARD.encode(sig)));
    Ok(Value::Object(map))
}

pub fn verify_auto_token(token: &Value) -> Result<(), CryptoError> {
    let map = unsigned_object(
        token,
        SCHEMA_AUTO_INVITE,
        AUTO_INVITE_FIELDS,
        AUTO_INVITE_FIELDS,
    )?;
    let canonical = validate_auto_invite_unsigned(&map)?;
    let issuer_dev =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("issuer_device", require_str(&map, "issuer_device")?)?;
    let sig = extract_sig(token)?;
    verify_mldsa65_domain(&issuer_dev, DOMAIN_AUTO_INVITE, &canonical, &sig)
}

// ── 6. ChatMessage ─────────────────────────────────────────────────────────

fn validate_chat_attachment(entry: &Value) -> Result<(), CryptoError> {
    let attachment = entry
        .as_object()
        .ok_or_else(|| CryptoError::BadRequest("attachment must be an object".to_owned()))?;
    for key in attachment.keys() {
        if !CHAT_ATTACHMENT_FIELDS.contains(&key.as_str()) {
            return Err(CryptoError::BadRequest(format!(
                "unknown attachment field {key:?}"
            )));
        }
    }
    for &required in CHAT_ATTACHMENT_FIELDS {
        if !attachment.contains_key(required) {
            return Err(CryptoError::BadRequest(format!(
                "missing attachment field {required:?}"
            )));
        }
    }
    match require_str(attachment, "kind")? {
        "image" | "file" => {}
        other => {
            return Err(CryptoError::BadRequest(format!(
                "invalid attachment kind {other:?}"
            )));
        }
    }
    let name = require_str(attachment, "name")?;
    if name.is_empty() || name.len() > 128 {
        return Err(CryptoError::BadRequest(
            "attachment name length must be 1..=128 bytes".to_owned(),
        ));
    }
    if name.contains("..")
        || name
            .bytes()
            .any(|b| b <= 0x1f || b == 0x7f || b == b'/' || b == b'\\')
    {
        return Err(CryptoError::BadRequest(
            "attachment name contains forbidden characters".to_owned(),
        ));
    }
    let mime = require_str(attachment, "mime")?;
    if !is_valid_mime(mime) {
        return Err(CryptoError::BadRequest(format!(
            "invalid attachment mime {mime:?}"
        )));
    }
    let size = require_int(attachment, "size")?;
    if !(1..=268_435_456).contains(&size) {
        return Err(CryptoError::BadRequest(
            "attachment size must be 1..=268435456".to_owned(),
        ));
    }
    let sha256 = require_str(attachment, "sha256")?;
    if !is_lower_hex(sha256, 64) {
        return Err(CryptoError::BadRequest(
            "attachment sha256 must be 64 lowercase hex characters".to_owned(),
        ));
    }
    Ok(())
}

fn validate_chat_message_unsigned(
    map: &Map<String, Value>,
) -> Result<(String, Vec<u8>), CryptoError> {
    let space_id = require_str(map, "space_id")?;
    if !is_lower_hex(space_id, 32) {
        return Err(CryptoError::BadRequest(
            "space_id must be 32 lowercase hex characters".to_owned(),
        ));
    }
    let channel_id = require_str(map, "channel_id")?;
    if !is_valid_channel_id(channel_id) {
        return Err(CryptoError::BadRequest(format!(
            "invalid channel_id {channel_id:?}"
        )));
    }
    if require_str(map, "kind")? != "text" {
        return Err(CryptoError::BadRequest(
            "chat message kind must be \"text\"".to_owned(),
        ));
    }
    let _ = decode_b64_exact::<ML_DSA_65_PK_LEN>(
        "author_account",
        require_str(map, "author_account")?,
    )?;
    let _ =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("author_device", require_str(map, "author_device")?)?;
    if !is_lower_hex(require_str(map, "stream_id")?, 32) {
        return Err(CryptoError::BadRequest(
            "stream_id must be 32 lowercase hex characters".to_owned(),
        ));
    }
    if require_int(map, "seq")? < 1 {
        return Err(CryptoError::BadRequest("seq must be >= 1".to_owned()));
    }
    let prev_msg_id = require_str(map, "prev_msg_id")?;
    if !prev_msg_id.is_empty() && !is_lower_hex(prev_msg_id, 64) {
        return Err(CryptoError::BadRequest(
            "prev_msg_id must be empty or 64 lowercase hex characters".to_owned(),
        ));
    }
    if !is_lower_hex(require_str(map, "client_nonce")?, 32) {
        return Err(CryptoError::BadRequest(
            "client_nonce must be 32 lowercase hex characters".to_owned(),
        ));
    }
    if require_int(map, "created_at")? < 0 {
        return Err(CryptoError::BadRequest(
            "created_at must be >= 0".to_owned(),
        ));
    }
    let reply_to = require_str(map, "reply_to")?;
    if !reply_to.is_empty() && !is_lower_hex(reply_to, 64) {
        return Err(CryptoError::BadRequest(
            "reply_to must be empty or 64 lowercase hex characters".to_owned(),
        ));
    }
    let body = require_str(map, "body")?;
    if body.chars().count() > 4000 || body.len() > 16 * 1024 {
        return Err(CryptoError::BadRequest(
            "body must be <= 4000 chars and <= 16 KiB".to_owned(),
        ));
    }
    let attachments = map
        .get("attachments")
        .and_then(Value::as_array)
        .ok_or_else(|| CryptoError::BadRequest("attachments must be an array".to_owned()))?;
    if attachments.len() > 4 {
        return Err(CryptoError::BadRequest(
            "attachments exceeds maximum 4 items".to_owned(),
        ));
    }
    if attachments.is_empty() && body.trim().is_empty() {
        return Err(CryptoError::BadRequest(
            "body must be non-empty when attachments is empty".to_owned(),
        ));
    }
    for attachment in attachments {
        validate_chat_attachment(attachment)?;
    }

    let mut base = map.clone();
    base.insert("msg_id".to_owned(), Value::String(String::new()));
    let base_canonical = canonical_json_bytes(&Value::Object(base))
        .map_err(|e| CryptoError::BadRequest(e.to_string()))?;
    if base_canonical.len() > MAX_CHAT_MESSAGE_UNSIGNED_BYTES {
        return Err(CryptoError::BadRequest(
            "unsigned chat message exceeds 48 KiB limit".to_owned(),
        ));
    }
    let msg_id = hex_encode(&sha256_concat(&[ID_PREFIX_CHAT_MESSAGE, &base_canonical]));
    let mut with_id = map.clone();
    with_id.insert("msg_id".to_owned(), Value::String(msg_id.clone()));
    let canonical = canonical_json_bytes(&Value::Object(with_id))
        .map_err(|e| CryptoError::BadRequest(e.to_string()))?;
    if canonical.len() > MAX_CHAT_MESSAGE_UNSIGNED_BYTES {
        return Err(CryptoError::BadRequest(
            "unsigned chat message exceeds 48 KiB limit".to_owned(),
        ));
    }
    Ok((msg_id, canonical))
}

pub fn compute_chat_message_id(message: &Value) -> Result<String, CryptoError> {
    let map = unsigned_object(
        message,
        SCHEMA_CHAT_MESSAGE,
        CHAT_MESSAGE_FIELDS,
        CHAT_MESSAGE_REQUIRED_FIELDS,
    )?;
    let (msg_id, _canonical) = validate_chat_message_unsigned(&map)?;
    Ok(msg_id)
}

pub fn sign_chat_message(device: &DeviceKeys, draft: &Value) -> Result<Value, CryptoError> {
    let mut map = unsigned_object(
        draft,
        SCHEMA_CHAT_MESSAGE,
        CHAT_MESSAGE_FIELDS,
        CHAT_MESSAGE_REQUIRED_FIELDS,
    )?;
    map.insert(
        "author_device".to_owned(),
        Value::String(device.device_key_b64()),
    );
    let (msg_id, canonical) = validate_chat_message_unsigned(&map)?;
    let sig = device.sign_domain_message(DOMAIN_CHAT_MESSAGE, &canonical)?;
    map.insert("msg_id".to_owned(), Value::String(msg_id));
    map.insert("sig".to_owned(), Value::String(BASE64_STANDARD.encode(sig)));
    let full = Value::Object(map);
    let full_canonical =
        canonical_json_bytes(&full).map_err(|e| CryptoError::BadRequest(e.to_string()))?;
    if full_canonical.len() > MAX_CHAT_MESSAGE_SIGNED_BYTES {
        return Err(CryptoError::BadRequest(
            "signed chat message exceeds 64 KiB limit".to_owned(),
        ));
    }
    Ok(full)
}

pub fn verify_chat_message(message: &Value) -> Result<String, CryptoError> {
    let map = unsigned_object(
        message,
        SCHEMA_CHAT_MESSAGE,
        CHAT_MESSAGE_FIELDS,
        CHAT_MESSAGE_FIELDS,
    )?;
    let claimed_msg_id = require_str(&map, "msg_id")?;
    if !is_lower_hex(claimed_msg_id, 64) {
        return Err(CryptoError::BadRequest(
            "msg_id must be 64 lowercase hex characters".to_owned(),
        ));
    }
    let (computed_msg_id, canonical) = validate_chat_message_unsigned(&map)?;
    if claimed_msg_id != computed_msg_id {
        return Err(CryptoError::InvalidProof(
            "chat message msg_id does not match canonical content".to_owned(),
        ));
    }
    let author_device =
        decode_b64_exact::<ML_DSA_65_PK_LEN>("author_device", require_str(&map, "author_device")?)?;
    let sig = extract_sig(message)?;
    verify_mldsa65_domain(&author_device, DOMAIN_CHAT_MESSAGE, &canonical, &sig)?;
    let mut full_map = map;
    if let Some(sig_value) = message.as_object().and_then(|obj| obj.get("sig")) {
        full_map.insert("sig".to_owned(), sig_value.clone());
    }
    let full_canonical = canonical_json_bytes(&Value::Object(full_map))
        .map_err(|e| CryptoError::BadRequest(e.to_string()))?;
    if full_canonical.len() > MAX_CHAT_MESSAGE_SIGNED_BYTES {
        return Err(CryptoError::BadRequest(
            "signed chat message exceeds 64 KiB limit".to_owned(),
        ));
    }
    Ok(computed_msg_id)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn strong_typed_records_sign_verify_and_reject_unknown_schemas_or_fields() {
        let account = AccountKeys::from_seed([11u8; 32]);
        let device = DeviceKeys::from_seed([22u8; 32]).expect("device");

        let cert = sign_device_cert(
            &account,
            &json!({
                "schema": "cubby.device-cert/1",
                "device_key": device.device_key_b64(),
                "tls_pub": device.tls_pub_b64(),
                "wg_public": device.wg_pub_b64(),
                "device_name": "Workstation",
                "role": "primary",
                "issued_at": 1700000000
            }),
        )
        .expect("sign cert");
        verify_device_cert(&cert).expect("verify cert");

        // Anti-oracle: unknown schema or extra field rejected before signing.
        assert!(
            sign_device_cert(
                &account,
                &json!({
                    "schema": "cubby.arbitrary/1",
                    "device_key": device.device_key_b64(),
                    "tls_pub": device.tls_pub_b64(),
                    "wg_public": device.wg_pub_b64(),
                    "device_name": "Workstation",
                    "role": "primary",
                    "issued_at": 1700000000
                })
            )
            .is_err()
        );
        assert!(
            sign_device_cert(
                &account,
                &json!({
                    "schema": "cubby.device-cert/1",
                    "device_key": device.device_key_b64(),
                    "tls_pub": device.tls_pub_b64(),
                    "wg_public": device.wg_pub_b64(),
                    "device_name": "Workstation",
                    "role": "primary",
                    "issued_at": 1700000000,
                    "injected": "oracle"
                })
            )
            .is_err()
        );

        let (policy, policy_id) = sign_space_policy(
            &account,
            &json!({
                "schema": "cubby.space-policy/3",
                "space_id": "0123456789abcdef0123456789abcdef",
                "version": 1,
                "prev_policy_id": "",
                "disbanded": false,
                "roles": [
                    {
                        "role_id": "senior_admin",
                        "name": "高级管理员",
                        "kind": "permission",
                        "permissions": ["manage_channels", "manage_network"],
                        "color": "#fb7185",
                        "icon": "⭐",
                        "position": 20
                    }
                ],
                "created_at": 1700000000
            }),
        )
        .expect("sign policy");
        assert_eq!(
            verify_space_policy(&policy).expect("verify policy"),
            policy_id
        );
        let mut display_with_permission = policy.clone();
        display_with_permission["roles"][0]["kind"] = json!("display");
        assert_eq!(
            verify_space_policy(&display_with_permission)
                .expect_err("display role must not carry permissions")
                .code(),
            "bad_request"
        );

        // Pre-computed WAL target_roster_id equals post-signature roster_id.
        let roster_draft = json!({
            "schema": "cubby.space-roster/3",
            "space_id": "0123456789abcdef0123456789abcdef",
            "name": "我的设备",
            "subnet": "100.64.10.0/24",
            "subnet_epoch": 0,
            "version": 1,
            "parents": [],
            "policy_version": 1,
            "policy_hash": policy_id,
            "owner_account": account.public_b64(),
            "announcement": "欢迎",
            "members": [],
            "role_assignments": [],
            "lan_discovery_enabled": false,
            "channels": [
                {
                    "channel_id": "general",
                    "kind": "text",
                    "name": "general",
                    "topic": "",
                    "archived": false,
                    "created_at": 1700000000
                }
            ],
            "writer_account": account.public_b64(),
            "writer_device": device.device_key_b64(),
            "created_at": 1700000001
        });
        let pre_id = compute_roster_id(&roster_draft).expect("pre id");
        let (signed_roster, post_id) =
            sign_space_roster(&device, &roster_draft).expect("sign roster");
        assert_eq!(pre_id, post_id);
        assert_eq!(
            verify_space_roster_signature(&signed_roster).expect("verify roster"),
            post_id
        );
        let mut duplicate_role_assignment = roster_draft.clone();
        duplicate_role_assignment["role_assignments"] = json!([{
            "account_pub": account.public_b64(),
            "role_ids": ["admin", "admin"]
        }]);
        assert_eq!(
            compute_roster_id(&duplicate_role_assignment)
                .expect_err("duplicate role assignment must fail")
                .code(),
            "bad_request"
        );

        // Legacy /1 policy and roster records are rejected with `unsupported_schema`.
        let legacy_policy = json!({
            "schema": "cubby.space-policy/1",
            "space_id": "0123456789abcdef0123456789abcdef",
            "version": 1,
            "prev_policy_id": "",
            "disbanded": false,
            "admins": [],
            "created_at": 1700000000
        });
        assert_eq!(
            compute_policy_id(&legacy_policy)
                .expect_err("legacy policy must fail")
                .code(),
            "unsupported_schema"
        );
        let legacy_roster = json!({
            "schema": "cubby.space-roster/1",
            "space_id": "0123456789abcdef0123456789abcdef"
        });
        assert_eq!(
            compute_roster_id(&legacy_roster)
                .expect_err("legacy roster must fail")
                .code(),
            "unsupported_schema"
        );
        let old_v2_policy = json!({
            "schema": "cubby.space-policy/2",
            "space_id": "0123456789abcdef0123456789abcdef",
            "version": 1,
            "prev_policy_id": "",
            "disbanded": false,
            "admins": [],
            "created_at": 1700000000
        });
        assert_eq!(
            compute_policy_id(&old_v2_policy)
                .expect_err("policy/2 must fail")
                .code(),
            "unsupported_schema"
        );
        let old_v2_roster = json!({
            "schema": "cubby.space-roster/2",
            "space_id": "0123456789abcdef0123456789abcdef"
        });
        assert_eq!(
            compute_roster_id(&old_v2_roster)
                .expect_err("roster/2 must fail")
                .code(),
            "unsupported_schema"
        );
    }

    #[test]
    fn chat_message_signs_verifies_and_enforces_strict_schema_budgets() {
        let account = AccountKeys::from_seed([33u8; 32]);
        let device = DeviceKeys::from_seed([44u8; 32]).expect("device");
        let draft = json!({
            "schema": "cubby.chat-message/1",
            "space_id": "0123456789abcdef0123456789abcdef",
            "channel_id": "general",
            "kind": "text",
            "author_account": account.public_b64(),
            "author_device": device.device_key_b64(),
            "stream_id": "00112233445566778899aabbccddeeff",
            "seq": 1,
            "prev_msg_id": "",
            "client_nonce": "ffeeddccbbaa99887766554433221100",
            "created_at": 1767225600,
            "reply_to": "",
            "body": "今晚 8 点开新档",
            "attachments": []
        });
        let pre_id = compute_chat_message_id(&draft).expect("precompute id");
        let signed = sign_chat_message(&device, &draft).expect("sign chat");
        assert_eq!(
            signed.get("msg_id").and_then(Value::as_str),
            Some(pre_id.as_str())
        );
        assert_eq!(verify_chat_message(&signed).expect("verify chat"), pre_id);

        // Unknown fields and broken msg_id/sig are rejected.
        let mut extra = signed.clone();
        extra
            .as_object_mut()
            .expect("object")
            .insert("injected".to_owned(), json!(true));
        assert!(verify_chat_message(&extra).is_err());

        let mut bad_id = signed.clone();
        bad_id
            .as_object_mut()
            .expect("object")
            .insert("msg_id".to_owned(), json!("0".repeat(64)));
        assert!(verify_chat_message(&bad_id).is_err());

        let mut bad_sig = signed.clone();
        let sig = bad_sig
            .get("sig")
            .and_then(Value::as_str)
            .expect("sig")
            .to_owned();
        let mut sig_raw = BASE64_STANDARD.decode(sig).expect("decode sig");
        sig_raw[0] ^= 0x01;
        bad_sig
            .as_object_mut()
            .expect("object")
            .insert("sig".to_owned(), json!(BASE64_STANDARD.encode(sig_raw)));
        assert!(verify_chat_message(&bad_sig).is_err());

        // Path traversal channel ids / names, empty body without attachments and oversized body fail.
        let mut bad_channel = draft.clone();
        bad_channel
            .as_object_mut()
            .expect("object")
            .insert("channel_id".to_owned(), json!("../escape"));
        assert!(sign_chat_message(&device, &bad_channel).is_err());

        let mut bad_name = draft.clone();
        bad_name.as_object_mut().expect("object").insert(
            "attachments".to_owned(),
            json!([{
                "kind": "image",
                "name": "../map.png",
                "mime": "image/png",
                "size": 128400,
                "sha256": "a".repeat(64)
            }]),
        );
        assert!(sign_chat_message(&device, &bad_name).is_err());

        let mut blank = draft.clone();
        blank
            .as_object_mut()
            .expect("object")
            .insert("body".to_owned(), json!("   "));
        assert!(sign_chat_message(&device, &blank).is_err());

        let mut oversized = draft.clone();
        oversized
            .as_object_mut()
            .expect("object")
            .insert("body".to_owned(), json!("a".repeat(16 * 1024 + 1)));
        assert!(sign_chat_message(&device, &oversized).is_err());
    }
}
