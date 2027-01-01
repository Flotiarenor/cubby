use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::net::{Ipv4Addr, SocketAddr};

use base64::prelude::*;
use serde::{Deserialize, Serialize};

pub const SCHEMA_TUNNEL_V3: &str = "cubby.netd.tunnel/3";
pub const SCHEMA_TUNNEL_V4: &str = "cubby.netd.tunnel/4";
pub const DEFAULT_INTERFACE_NAME: &str = "cubby0";
pub const DEFAULT_PREFIX_LEN: u8 = 24;
pub const DEFAULT_MTU: u16 = 1420;
pub const MIN_MTU: u16 = 576;
pub const MAX_MTU: u16 = 65535;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ConfigError(pub String);

impl fmt::Display for ConfigError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for ConfigError {}

fn default_true() -> bool {
    true
}

fn default_prefix_len() -> u8 {
    DEFAULT_PREFIX_LEN
}

fn default_unspecified_ipv4() -> Ipv4Addr {
    Ipv4Addr::UNSPECIFIED
}

/// Returns true iff `cidr` is a `/24` within one of the three allowed private/CGNAT pools:
/// `100.64.0.0/10`, `10.0.0.0/8`, or `172.16.0.0/12` (excluding `192.168.0.0/16`, loopback, etc.).
pub fn is_allowed_virtual_subnet(cidr: Ipv4Cidr) -> bool {
    if cidr.prefix_len() != 24 {
        return false;
    }
    let octets = cidr.network().octets();
    let in_cgnat = octets[0] == 100 && (64..=127).contains(&octets[1]);
    let in_rfc1918_10 = octets[0] == 10;
    let in_rfc1918_172 = octets[0] == 172 && (16..=31).contains(&octets[1]);
    in_cgnat || in_rfc1918_10 || in_rfc1918_172
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct VirtualSpaceConfig {
    pub space_id: String,
    pub subnet: String,
    pub local_vip: Ipv4Addr,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default)]
    pub hub_forwarding: bool,
    #[serde(default, alias = "lan_raw_reflect")]
    pub lan_broadcast_reflect: bool,
}

impl VirtualSpaceConfig {
    pub fn validate(&self) -> Result<Ipv4Cidr, ConfigError> {
        if self.space_id.is_empty() || self.space_id.contains('\0') {
            return Err(ConfigError(
                "virtual_spaces.space_id must be non-empty".to_owned(),
            ));
        }
        let cidr = Ipv4Cidr::parse(&self.subnet)?;
        if !is_allowed_virtual_subnet(cidr) {
            return Err(ConfigError(format!(
                "virtual_spaces.subnet {:?} must be an IPv4 /24 within 100.64.0.0/10, 10.0.0.0/8, or 172.16.0.0/12",
                self.subnet
            )));
        }
        if !cidr.contains(self.local_vip) {
            return Err(ConfigError(format!(
                "local_vip {} is outside subnet {}",
                self.local_vip, cidr
            )));
        }
        let host_octet = self.local_vip.octets()[3];
        if !(1..=253).contains(&host_octet) {
            return Err(ConfigError(format!(
                "local_vip {} host octet must be 1..=253",
                self.local_vip
            )));
        }
        Ok(cidr)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum AllowedIpEntry {
    Plain(String),
    Scoped { space_id: String, ip: String },
}

impl AllowedIpEntry {
    pub fn cidr_str(&self) -> &str {
        match self {
            Self::Plain(cidr) => cidr.as_str(),
            Self::Scoped { ip, .. } => ip.as_str(),
        }
    }

    pub fn space_id(&self) -> Option<&str> {
        match self {
            Self::Plain(_) => None,
            Self::Scoped { space_id, .. } => Some(space_id.as_str()),
        }
    }

    pub fn parse_cidr(&self) -> Result<Ipv4Cidr, ConfigError> {
        Ipv4Cidr::parse(self.cidr_str())
    }
}

impl From<&str> for AllowedIpEntry {
    fn from(value: &str) -> Self {
        Self::Plain(value.to_owned())
    }
}

impl From<String> for AllowedIpEntry {
    fn from(value: String) -> Self {
        Self::Plain(value)
    }
}

#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TunnelConfig {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub schema: Option<String>,
    #[serde(default = "default_interface_name")]
    pub interface_name: String,
    pub private_key: String,
    #[serde(default = "default_unspecified_ipv4")]
    pub virtual_ip: Ipv4Addr,
    #[serde(default = "default_prefix_len")]
    pub prefix_len: u8,
    #[serde(default = "default_mtu")]
    pub mtu: u16,
    #[serde(default)]
    pub listen_port: u16,
    #[serde(default)]
    pub enable_forward: bool,
    #[serde(default)]
    pub virtual_spaces: Vec<VirtualSpaceConfig>,
    #[serde(default)]
    pub peers: Vec<PeerConfig>,
}

impl Default for TunnelConfig {
    fn default() -> Self {
        Self {
            schema: None,
            interface_name: default_interface_name(),
            private_key: String::new(),
            virtual_ip: Ipv4Addr::UNSPECIFIED,
            prefix_len: DEFAULT_PREFIX_LEN,
            mtu: DEFAULT_MTU,
            listen_port: 0,
            enable_forward: false,
            virtual_spaces: Vec::new(),
            peers: Vec::new(),
        }
    }
}

impl fmt::Debug for TunnelConfig {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("TunnelConfig")
            .field("schema", &self.schema)
            .field("interface_name", &self.interface_name)
            .field("private_key", &"<redacted>")
            .field("virtual_ip", &self.virtual_ip)
            .field("prefix_len", &self.prefix_len)
            .field("mtu", &self.mtu)
            .field("listen_port", &self.listen_port)
            .field("enable_forward", &self.enable_forward)
            .field("virtual_spaces", &self.virtual_spaces)
            .field("peers", &self.peers)
            .finish()
    }
}

impl TunnelConfig {
    pub fn is_v3(&self) -> bool {
        self.schema.is_some() || !self.virtual_spaces.is_empty()
    }

    pub fn is_v4(&self) -> bool {
        self.schema.as_deref() == Some(SCHEMA_TUNNEL_V4)
    }

    /// Returns the offending schema string when a snapshot explicitly uses a
    /// schema version other than `cubby.netd.tunnel/4`.
    pub fn unsupported_schema(&self) -> Option<&str> {
        self.schema
            .as_deref()
            .filter(|schema| *schema != SCHEMA_TUNNEL_V4)
    }

    pub fn enabled_virtual_spaces(&self) -> Vec<&VirtualSpaceConfig> {
        self.virtual_spaces.iter().filter(|s| s.enabled).collect()
    }

    /// True when this is a `cubby.netd.tunnel/4` snapshot with zero enabled spaces
    /// (meaning `cubby-netd` must stop the engine and destroy the `cubby0` interface).
    pub fn should_destroy_interface(&self) -> bool {
        self.is_v3() && self.enabled_virtual_spaces().is_empty()
    }

    /// Returns desired `(local_vip, prefix_len)` bindings in deterministic order.
    pub fn desired_ipv4_bindings(&self) -> Vec<(Ipv4Addr, u8)> {
        if self.is_v3() {
            self.enabled_virtual_spaces()
                .into_iter()
                .map(|s| (s.local_vip, 24u8))
                .collect()
        } else {
            vec![(self.virtual_ip, self.prefix_len)]
        }
    }

    pub fn validate(&self) -> Result<(), ConfigError> {
        if let Some(schema) = self.schema.as_deref() {
            if schema != SCHEMA_TUNNEL_V4 {
                return Err(ConfigError(format!(
                    "unsupported tunnel schema: {schema:?}"
                )));
            }
        }
        if self.interface_name.is_empty() {
            return Err(ConfigError("interface_name must not be empty".to_owned()));
        }
        if self.interface_name.contains('\0') {
            return Err(ConfigError(
                "interface_name must not contain NUL characters".to_owned(),
            ));
        }
        let _ = self.private_key_bytes()?;
        if !(MIN_MTU..=MAX_MTU).contains(&self.mtu) {
            let mtu = self.mtu;
            return Err(ConfigError(format!(
                "mtu must be {MIN_MTU}..={MAX_MTU}, got {mtu}"
            )));
        }

        let mut space_cidrs: BTreeMap<&str, Ipv4Cidr> = BTreeMap::new();
        if self.is_v3() {
            let mut enabled_networks = BTreeSet::new();
            for space in &self.virtual_spaces {
                let cidr = space.validate()?;
                if space_cidrs.insert(space.space_id.as_str(), cidr).is_some() {
                    return Err(ConfigError(format!(
                        "duplicate virtual_spaces.space_id: {}",
                        space.space_id
                    )));
                }
                if space.enabled && !enabled_networks.insert(cidr.network()) {
                    return Err(ConfigError(format!(
                        "overlapping enabled virtual_spaces subnet: {}",
                        space.subnet
                    )));
                }
            }
        } else if !(1..=32).contains(&self.prefix_len) {
            let prefix_len = self.prefix_len;
            return Err(ConfigError(format!(
                "prefix_len must be 1..=32, got {prefix_len}"
            )));
        }

        let mut seen_ids = BTreeSet::new();
        let mut seen_keys = BTreeSet::new();
        for peer in &self.peers {
            peer.validate(self.is_v3(), &space_cidrs)?;
            let eff_id = peer.effective_device_id();
            if !seen_ids.insert(eff_id.clone()) {
                return Err(ConfigError(format!("duplicate peer device_id: {eff_id}")));
            }
            let public_key = peer.public_key_bytes()?;
            if !seen_keys.insert(public_key) {
                return Err(ConfigError(format!(
                    "duplicate peer public_key for device {eff_id}"
                )));
            }
        }
        Ok(())
    }

    pub fn private_key_bytes(&self) -> Result<[u8; 32], ConfigError> {
        decode_key("private_key", self.private_key.as_str())
    }
}

#[derive(Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct PeerConfig {
    #[serde(default)]
    pub device_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub device_key_fp: Option<String>,
    pub public_key: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub preshared_key: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub psk_epoch: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub endpoint: Option<String>,
    #[serde(default)]
    pub allowed_ips: Vec<AllowedIpEntry>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub persistent_keepalive_secs: Option<u16>,
}

impl fmt::Debug for PeerConfig {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let preshared_key = self.preshared_key.as_ref().map(|_| "<redacted>");
        f.debug_struct("PeerConfig")
            .field("device_id", &self.effective_device_id())
            .field("device_key_fp", &self.device_key_fp)
            .field("public_key", &self.public_key)
            .field("preshared_key", &preshared_key)
            .field("psk_epoch", &self.psk_epoch)
            .field("endpoint", &self.endpoint)
            .field("allowed_ips", &self.allowed_ips)
            .field("persistent_keepalive_secs", &self.persistent_keepalive_secs)
            .finish()
    }
}

impl PeerConfig {
    pub fn effective_device_id(&self) -> String {
        if !self.device_id.is_empty() {
            return self.device_id.clone();
        }
        if let Some(fp) = &self.device_key_fp {
            if !fp.is_empty() {
                return fp.clone();
            }
        }
        String::new()
    }

    pub fn validate(
        &self,
        is_v3: bool,
        space_cidrs: &BTreeMap<&str, Ipv4Cidr>,
    ) -> Result<(), ConfigError> {
        let eff_id = self.effective_device_id();
        if eff_id.is_empty() {
            return Err(ConfigError(
                "peer device_id or device_key_fp must not be empty".to_owned(),
            ));
        }
        let _ = self.public_key_bytes()?;
        let _ = self.preshared_key_bytes()?;
        let _ = self.endpoint_addr()?;
        for entry in &self.allowed_ips {
            let cidr = entry.parse_cidr()?;
            if is_v3 {
                let space_id = entry.space_id().ok_or_else(|| {
                    ConfigError(
                        "tunnel/4 peer allowed_ips entries must carry space_id".to_owned(),
                    )
                })?;
                let space_cidr = space_cidrs.get(space_id).ok_or_else(|| {
                    ConfigError(format!(
                        "peer allowed_ips references unknown space_id {space_id:?}"
                    ))
                })?;
                if !space_cidr.contains(cidr.network())
                    || cidr.prefix_len() < space_cidr.prefix_len()
                {
                    return Err(ConfigError(format!(
                        "peer allowed_ip {} falls outside space {space_id} subnet {}",
                        cidr, space_cidr
                    )));
                }
            }
        }
        Ok(())
    }

    pub fn public_key_bytes(&self) -> Result<[u8; 32], ConfigError> {
        decode_key("peer public_key", self.public_key.as_str())
    }

    pub fn preshared_key_bytes(&self) -> Result<Option<[u8; 32]>, ConfigError> {
        match &self.preshared_key {
            Some(value) => decode_key("peer preshared_key", value.as_str()).map(Some),
            None => Ok(None),
        }
    }

    pub fn endpoint_addr(&self) -> Result<Option<SocketAddr>, ConfigError> {
        self.endpoint.as_deref().map(parse_endpoint).transpose()
    }

    pub fn allowed_cidrs(&self) -> Result<Vec<Ipv4Cidr>, ConfigError> {
        self.allowed_ips
            .iter()
            .map(AllowedIpEntry::parse_cidr)
            .collect()
    }

    pub fn scoped_allowed_cidrs(&self) -> Result<Vec<(Option<String>, Ipv4Cidr)>, ConfigError> {
        self.allowed_ips
            .iter()
            .map(|entry| Ok((entry.space_id().map(str::to_owned), entry.parse_cidr()?)))
            .collect()
    }
}

pub fn parse_endpoint(value: &str) -> Result<SocketAddr, ConfigError> {
    let addr: SocketAddr = value
        .parse()
        .map_err(|e| ConfigError(format!("invalid endpoint {value:?}: {e}")))?;
    if addr.port() == 0 {
        return Err(ConfigError(format!(
            "invalid endpoint {value:?}: port must be non-zero"
        )));
    }
    Ok(addr)
}

fn decode_key(field: &str, value: &str) -> Result<[u8; 32], ConfigError> {
    let decoded = BASE64_STANDARD
        .decode(value)
        .map_err(|e| ConfigError(format!("{field} is not valid base64: {e}")))?;
    if decoded.len() != 32 {
        let got = decoded.len();
        return Err(ConfigError(format!(
            "{field} must decode to 32 bytes, got {got}"
        )));
    }
    let mut bytes = [0u8; 32];
    bytes.copy_from_slice(&decoded);
    Ok(bytes)
}

fn default_interface_name() -> String {
    DEFAULT_INTERFACE_NAME.to_owned()
}

fn default_mtu() -> u16 {
    DEFAULT_MTU
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Ipv4Cidr {
    network: u32,
    prefix_len: u8,
}

impl Ipv4Cidr {
    pub fn parse(value: &str) -> Result<Self, ConfigError> {
        let (ip_part, prefix_part) = value.split_once('/').ok_or_else(|| {
            ConfigError(format!(
                "invalid IPv4 CIDR {value:?}: missing prefix length"
            ))
        })?;
        let ip: Ipv4Addr = ip_part
            .parse()
            .map_err(|e| ConfigError(format!("invalid IPv4 CIDR {value:?}: {e}")))?;
        let prefix_len: u8 = prefix_part
            .parse()
            .map_err(|e| ConfigError(format!("invalid IPv4 CIDR {value:?}: {e}")))?;
        if prefix_len > 32 {
            return Err(ConfigError(format!(
                "invalid IPv4 CIDR {value:?}: prefix length must be 0..=32"
            )));
        }
        let network = u32::from(ip) & prefix_mask(prefix_len);
        Ok(Self {
            network,
            prefix_len,
        })
    }

    pub fn contains(&self, ip: Ipv4Addr) -> bool {
        (u32::from(ip) & prefix_mask(self.prefix_len)) == self.network
    }

    pub fn prefix_len(&self) -> u8 {
        self.prefix_len
    }

    pub fn network(&self) -> Ipv4Addr {
        Ipv4Addr::from(self.network)
    }
}

impl fmt::Display for Ipv4Cidr {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let network = self.network();
        let prefix_len = self.prefix_len;
        write!(f, "{network}/{prefix_len}")
    }
}

fn prefix_mask(prefix_len: u8) -> u32 {
    if prefix_len == 0 {
        0
    } else {
        u32::MAX << (32 - prefix_len)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(byte: u8) -> String {
        BASE64_STANDARD.encode([byte; 32])
    }

    fn valid_config() -> TunnelConfig {
        TunnelConfig {
            schema: None,
            interface_name: DEFAULT_INTERFACE_NAME.to_owned(),
            private_key: key(1),
            virtual_ip: Ipv4Addr::new(10, 0, 0, 1),
            prefix_len: 24,
            mtu: DEFAULT_MTU,
            listen_port: 0,
            enable_forward: false,
            virtual_spaces: Vec::new(),
            peers: vec![PeerConfig {
                device_id: "peer-a".to_owned(),
                device_key_fp: None,
                public_key: key(2),
                preshared_key: Some(key(3)),
                psk_epoch: None,
                endpoint: Some("127.0.0.1:51820".to_owned()),
                allowed_ips: vec!["10.0.0.2/32".into()],
                persistent_keepalive_secs: Some(25),
            }],
        }
    }

    #[test]
    fn defaults_apply_when_deserializing_minimal_config() {
        let json = serde_json::json!({
            "private_key": key(1),
            "virtual_ip": "10.0.0.1",
            "prefix_len": 24,
        });
        let config: TunnelConfig = serde_json::from_value(json).expect("valid minimal config");
        assert_eq!(config.interface_name, "cubby0");
        assert_eq!(config.prefix_len, 24);
        assert_eq!(config.mtu, 1420);
        assert_eq!(config.listen_port, 0);
        assert!(!config.enable_forward);
        assert!(config.peers.is_empty());
        assert!(config.validate().is_ok());
    }

    #[test]
    fn validates_tunnel_v4_multi_pool_spaces_and_rejects_overlap_or_192_168() {
        let v3 = serde_json::json!({
            "schema": "cubby.netd.tunnel/4",
            "interface_name": "cubby0",
            "listen_port": 51820,
            "private_key": key(1),
            "mtu": 1420,
            "virtual_spaces": [
                {"space_id": "sp1", "subnet": "100.88.14.0/24", "local_vip": "100.88.14.1", "enabled": true, "hub_forwarding": true, "lan_broadcast_reflect": true},
                {"space_id": "sp2", "subnet": "10.140.9.0/24", "local_vip": "10.140.9.1", "enabled": true, "hub_forwarding": false},
                {"space_id": "sp3", "subnet": "172.26.4.0/24", "local_vip": "172.26.4.1", "enabled": false, "hub_forwarding": false}
            ],
            "peers": [
                {
                    "public_key": key(2),
                    "device_key_fp": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
                    "endpoint": "192.168.31.16:51820",
                    "preshared_key": key(3),
                    "psk_epoch": 1,
                    "persistent_keepalive_secs": 25,
                    "allowed_ips": [
                        {"space_id": "sp1", "ip": "100.88.14.2/32"},
                        {"space_id": "sp2", "ip": "10.140.9.2/32"}
                    ]
                }
            ]
        });
        let parsed: TunnelConfig = serde_json::from_value(v3).expect("parse v3");
        assert!(parsed.is_v3());
        assert!(parsed.is_v4());
        assert!(!parsed.should_destroy_interface());
        assert!(parsed.validate().is_ok());
        assert!(parsed.virtual_spaces[0].lan_broadcast_reflect);
        assert!(!parsed.virtual_spaces[1].lan_broadcast_reflect);
        assert_eq!(parsed.desired_ipv4_bindings().len(), 2);

        // 192.168.0.0/16 is forbidden
        let mut bad_pool = parsed.clone();
        bad_pool.virtual_spaces[0].subnet = "192.168.1.0/24".to_owned();
        bad_pool.virtual_spaces[0].local_vip = Ipv4Addr::new(192, 168, 1, 1);
        assert!(bad_pool.validate().is_err());

        // Overlapping enabled /24 subnets are forbidden
        let mut overlap = parsed.clone();
        overlap.virtual_spaces[1].subnet = "100.88.14.0/24".to_owned();
        overlap.virtual_spaces[1].local_vip = Ipv4Addr::new(100, 88, 14, 5);
        assert!(overlap.validate().is_err());

        // Legacy tunnel/3 snapshots are explicitly rejected.
        let mut old = parsed.clone();
        old.schema = Some("cubby.netd.tunnel/3".to_owned());
        assert!(old.validate().is_err());
        assert!(old.unsupported_schema().is_some());
        assert!(old.schema.is_some());
    }

    #[test]
    fn validates_key_lengths_and_encoding() {
        let mut config = valid_config();
        config.private_key = BASE64_STANDARD.encode([1u8; 31]);
        assert!(config.validate().is_err());
        config.private_key = BASE64_STANDARD.encode([1u8; 33]);
        assert!(config.validate().is_err());
        config.private_key = "not-base64".to_owned();
        assert!(config.validate().is_err());

        config = valid_config();
        config.peers[0].public_key = BASE64_STANDARD.encode([2u8; 31]);
        assert!(config.validate().is_err());

        config = valid_config();
        config.peers[0].preshared_key = Some(BASE64_STANDARD.encode([3u8; 16]));
        assert!(config.validate().is_err());
    }

    #[test]
    fn validates_ranges_and_interface_name() {
        let mut config = valid_config();
        config.prefix_len = 0;
        assert!(config.validate().is_err());
        config.prefix_len = 33;
        assert!(config.validate().is_err());
        config.prefix_len = 32;
        assert!(config.validate().is_ok());

        config = valid_config();
        config.mtu = 575;
        assert!(config.validate().is_err());
        config.mtu = 576;
        assert!(config.validate().is_ok());
        config.mtu = 65535;
        assert!(config.validate().is_ok());

        config = valid_config();
        config.interface_name.clear();
        assert!(config.validate().is_err());
        config.interface_name = "cubby\0".to_owned();
        assert!(config.validate().is_err());
    }

    #[test]
    fn validates_endpoints_and_cidrs() {
        let mut config = valid_config();
        assert_eq!(
            parse_endpoint("127.0.0.1:51820").expect("ipv4 endpoint"),
            "127.0.0.1:51820".parse::<SocketAddr>().expect("socket")
        );
        assert_eq!(
            parse_endpoint("[::1]:51820").expect("ipv6 endpoint"),
            "[::1]:51820".parse::<SocketAddr>().expect("socket")
        );
        assert!(parse_endpoint("127.0.0.1").is_err());
        assert!(parse_endpoint("example.com:51820").is_err());
        assert!(parse_endpoint("127.0.0.1:0").is_err());

        config.peers[0].endpoint = Some("example.com:51820".to_owned());
        assert!(config.validate().is_err());

        config = valid_config();
        config.peers[0].allowed_ips = vec!["10.0.0.0/33".into()];
        assert!(config.validate().is_err());
        config.peers[0].allowed_ips = vec!["10.0.0.1".into()];
        assert!(config.validate().is_err());
        config.peers[0].allowed_ips = vec!["2001:db8::/32".into()];
        assert!(config.validate().is_err());
    }

    #[test]
    fn rejects_duplicate_peers() {
        let mut config = valid_config();
        let duplicate = config.peers[0].clone();
        config.peers.push(duplicate);
        assert!(config.validate().is_err());
    }

    #[test]
    fn cidr_matches_prefixes() {
        let cidr = Ipv4Cidr::parse("10.1.0.0/16").expect("valid cidr");
        assert!(cidr.contains(Ipv4Addr::new(10, 1, 255, 255)));
        assert!(!cidr.contains(Ipv4Addr::new(10, 2, 0, 1)));
        assert_eq!(cidr.to_string(), "10.1.0.0/16");
        let all = Ipv4Cidr::parse("0.0.0.0/0").expect("valid wildcard cidr");
        assert!(all.contains(Ipv4Addr::new(203, 0, 113, 7)));
        assert_eq!(all.prefix_len(), 0);
    }

    #[test]
    fn debug_output_redacts_secrets() {
        let config = valid_config();
        let debug = format!("{config:?}");
        assert!(debug.contains("<redacted>"));
        assert!(!debug.contains(config.private_key.as_str()));
        let psk = config.peers[0]
            .preshared_key
            .as_deref()
            .expect("preshared key");
        assert!(!debug.contains(psk));
        let peer = &config.peers[0];
        let peer_debug = format!("{peer:?}");
        let raw_psk = key(3);
        assert!(!peer_debug.contains(raw_psk.as_str()));
    }
}
