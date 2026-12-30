use std::fmt;
use std::net::{Ipv4Addr, SocketAddr};

use base64::prelude::*;
use serde::Deserialize;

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

#[derive(Clone, PartialEq, Eq, Deserialize)]
pub struct TunnelConfig {
    #[serde(default = "default_interface_name")]
    pub interface_name: String,
    pub private_key: String,
    pub virtual_ip: Ipv4Addr,
    pub prefix_len: u8,
    #[serde(default = "default_mtu")]
    pub mtu: u16,
    #[serde(default)]
    pub listen_port: u16,
    #[serde(default)]
    pub enable_forward: bool,
    #[serde(default)]
    pub peers: Vec<PeerConfig>,
}

impl Default for TunnelConfig {
    fn default() -> Self {
        Self {
            interface_name: default_interface_name(),
            private_key: String::new(),
            virtual_ip: Ipv4Addr::UNSPECIFIED,
            prefix_len: DEFAULT_PREFIX_LEN,
            mtu: DEFAULT_MTU,
            listen_port: 0,
            enable_forward: false,
            peers: Vec::new(),
        }
    }
}

impl fmt::Debug for TunnelConfig {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("TunnelConfig")
            .field("interface_name", &self.interface_name)
            .field("private_key", &"<redacted>")
            .field("virtual_ip", &self.virtual_ip)
            .field("prefix_len", &self.prefix_len)
            .field("mtu", &self.mtu)
            .field("listen_port", &self.listen_port)
            .field("enable_forward", &self.enable_forward)
            .field("peers", &self.peers)
            .finish()
    }
}

impl TunnelConfig {
    pub fn validate(&self) -> Result<(), ConfigError> {
        if self.interface_name.is_empty() {
            return Err(ConfigError("interface_name must not be empty".to_owned()));
        }
        if self.interface_name.contains('\0') {
            return Err(ConfigError(
                "interface_name must not contain NUL characters".to_owned(),
            ));
        }
        let _ = self.private_key_bytes()?;
        if !(1..=32).contains(&self.prefix_len) {
            let prefix_len = self.prefix_len;
            return Err(ConfigError(format!(
                "prefix_len must be 1..=32, got {prefix_len}"
            )));
        }
        if !(MIN_MTU..=MAX_MTU).contains(&self.mtu) {
            let mtu = self.mtu;
            return Err(ConfigError(format!(
                "mtu must be {MIN_MTU}..={MAX_MTU}, got {mtu}"
            )));
        }

        let mut seen_ids = std::collections::BTreeSet::new();
        let mut seen_keys = std::collections::BTreeSet::new();
        for peer in &self.peers {
            peer.validate()?;
            if !seen_ids.insert(peer.device_id.as_str()) {
                let device_id = &peer.device_id;
                return Err(ConfigError(format!(
                    "duplicate peer device_id: {device_id}"
                )));
            }
            let public_key = peer.public_key_bytes()?;
            if !seen_keys.insert(public_key) {
                let device_id = &peer.device_id;
                return Err(ConfigError(format!(
                    "duplicate peer public_key for device {device_id}"
                )));
            }
        }
        Ok(())
    }

    pub fn private_key_bytes(&self) -> Result<[u8; 32], ConfigError> {
        decode_key("private_key", self.private_key.as_str())
    }
}

#[derive(Clone, Default, PartialEq, Eq, Deserialize)]
pub struct PeerConfig {
    pub device_id: String,
    pub public_key: String,
    #[serde(default)]
    pub preshared_key: Option<String>,
    #[serde(default)]
    pub endpoint: Option<String>,
    #[serde(default)]
    pub allowed_ips: Vec<String>,
    #[serde(default)]
    pub persistent_keepalive_secs: Option<u16>,
}

impl fmt::Debug for PeerConfig {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let preshared_key = self.preshared_key.as_ref().map(|_| "<redacted>");
        f.debug_struct("PeerConfig")
            .field("device_id", &self.device_id)
            .field("public_key", &self.public_key)
            .field("preshared_key", &preshared_key)
            .field("endpoint", &self.endpoint)
            .field("allowed_ips", &self.allowed_ips)
            .field("persistent_keepalive_secs", &self.persistent_keepalive_secs)
            .finish()
    }
}

impl PeerConfig {
    pub fn validate(&self) -> Result<(), ConfigError> {
        if self.device_id.is_empty() {
            return Err(ConfigError("peer device_id must not be empty".to_owned()));
        }
        let _ = self.public_key_bytes()?;
        let _ = self.preshared_key_bytes()?;
        let _ = self.endpoint_addr()?;
        let _ = self.allowed_cidrs()?;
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
            .map(|value| Ipv4Cidr::parse(value))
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
            interface_name: DEFAULT_INTERFACE_NAME.to_owned(),
            private_key: key(1),
            virtual_ip: Ipv4Addr::new(10, 0, 0, 1),
            prefix_len: 24,
            mtu: DEFAULT_MTU,
            listen_port: 0,
            enable_forward: false,
            peers: vec![PeerConfig {
                device_id: "peer-a".to_owned(),
                public_key: key(2),
                preshared_key: Some(key(3)),
                endpoint: Some("127.0.0.1:51820".to_owned()),
                allowed_ips: vec!["10.0.0.2/32".to_owned()],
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
        config.peers[0].allowed_ips = vec!["10.0.0.0/33".to_owned()];
        assert!(config.validate().is_err());
        config.peers[0].allowed_ips = vec!["10.0.0.1".to_owned()];
        assert!(config.validate().is_err());
        config.peers[0].allowed_ips = vec!["2001:db8::/32".to_owned()];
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
