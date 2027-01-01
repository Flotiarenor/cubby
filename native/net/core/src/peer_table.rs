use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::net::{Ipv4Addr, SocketAddr};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::prelude::*;
use boringtun::noise::Tunn;
use boringtun::x25519::{PublicKey, StaticSecret};
use serde::{Deserialize, Serialize};

use crate::config::{ConfigError, Ipv4Cidr, PeerConfig};

const MAX_PEER_INDEX: u32 = 0x00FF_FFFF;
pub const PSK_GRACE_PERIOD: Duration = Duration::from_secs(30);

pub(crate) struct RetiringTunn {
    pub(crate) tunn: Tunn,
    pub(crate) index: u32,
    pub(crate) expires_at: Instant,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PeerStats {
    pub device_id: String,
    pub public_key: String,
    pub endpoint: Option<String>,
    pub allowed_ips: Vec<String>,
    pub rx_bytes: u64,
    pub tx_bytes: u64,
    pub last_handshake_unix: Option<u64>,
    pub has_preshared_key: bool,
    #[serde(default)]
    pub pq_psk_active: bool,
    #[serde(default)]
    pub allowed_count: usize,
    pub persistent_keepalive_secs: Option<u16>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct ReconcileReport {
    pub added: usize,
    pub kept: usize,
    pub rebuilt: usize,
    pub removed: usize,
}

pub struct Peer {
    pub(crate) device_id: String,
    pub(crate) public_key: [u8; 32],
    pub(crate) preshared_key: Option<[u8; 32]>,
    pub(crate) allowed_ips: Vec<Ipv4Cidr>,
    pub(crate) scoped_allowed_ips: Vec<(Option<String>, Ipv4Cidr)>,
    pub(crate) endpoint: Option<SocketAddr>,
    pub(crate) persistent_keepalive_secs: Option<u16>,
    pub(crate) tunn: Tunn,
    pub(crate) index: u32,
    pub(crate) retiring: Option<RetiringTunn>,
}

impl Peer {
    pub fn device_id(&self) -> &str {
        &self.device_id
    }

    pub fn public_key(&self) -> &[u8; 32] {
        &self.public_key
    }

    pub fn endpoint(&self) -> Option<SocketAddr> {
        self.endpoint
    }

    pub fn allowed_ips(&self) -> &[Ipv4Cidr] {
        &self.allowed_ips
    }

    pub fn has_preshared_key(&self) -> bool {
        self.preshared_key.is_some()
    }

    pub fn index(&self) -> u32 {
        self.index
    }

    pub fn has_retiring_tunn(&self) -> bool {
        self.retiring.is_some()
    }

    pub fn allows_ip(&self, ip: Ipv4Addr) -> bool {
        self.allowed_ips.iter().any(|cidr| cidr.contains(ip))
    }

    pub fn matching_space_for_source_ip(&self, ip: Ipv4Addr) -> Option<&str> {
        self.scoped_allowed_ips
            .iter()
            .find_map(|(sid, cidr)| cidr.contains(ip).then_some(sid.as_deref()).flatten())
    }

    pub fn stats(&self) -> PeerStats {
        let (since_handshake, tx_bytes, rx_bytes, _, _) = self.tunn.stats();
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let last_handshake_unix =
            since_handshake.map(|elapsed| now.saturating_sub(elapsed.as_secs()));
        let has_psk = self.preshared_key.is_some();
        PeerStats {
            device_id: self.device_id.clone(),
            public_key: BASE64_STANDARD.encode(self.public_key),
            endpoint: self.endpoint.map(|addr| addr.to_string()),
            allowed_count: self.allowed_ips.len(),
            allowed_ips: self.allowed_ips.iter().map(ToString::to_string).collect(),
            rx_bytes: rx_bytes as u64,
            tx_bytes: tx_bytes as u64,
            last_handshake_unix,
            has_preshared_key: has_psk,
            pq_psk_active: has_psk,
            persistent_keepalive_secs: self.persistent_keepalive_secs,
        }
    }
}

pub struct PeerTable {
    peers: BTreeMap<[u8; 32], Peer>,
    order: Vec<[u8; 32]>,
    index_to_key: HashMap<u32, [u8; 32]>,
    next_index: u32,
    local_private: Option<[u8; 32]>,
}

impl Default for PeerTable {
    fn default() -> Self {
        Self::new()
    }
}

impl PeerTable {
    pub fn new() -> Self {
        Self {
            peers: BTreeMap::new(),
            order: Vec::new(),
            index_to_key: HashMap::new(),
            next_index: 1,
            local_private: None,
        }
    }

    pub fn len(&self) -> usize {
        self.peers.len()
    }

    pub fn is_empty(&self) -> bool {
        self.peers.is_empty()
    }

    pub fn iter(&self) -> impl Iterator<Item = &Peer> + '_ {
        self.order.iter().filter_map(|key| self.peers.get(key))
    }

    pub fn find_by_ip(&self, ip: Ipv4Addr) -> Option<&Peer> {
        let key = self.key_for_ip(ip)?;
        self.find_by_public_key(&key)
    }

    pub fn find_by_public_key(&self, public_key: &[u8; 32]) -> Option<&Peer> {
        self.peers.get(public_key)
    }

    pub fn find_by_sender_index(&self, sender_index: u32) -> Option<&Peer> {
        let key = self.index_to_key.get(&(sender_index >> 8))?;
        self.peers.get(key)
    }

    pub fn stats(&self) -> Vec<PeerStats> {
        self.iter().map(Peer::stats).collect()
    }

    pub fn peer_stats(&self) -> Vec<PeerStats> {
        self.stats()
    }

    pub fn reconcile(
        &mut self,
        private_key: &[u8; 32],
        peers: &[PeerConfig],
    ) -> Result<ReconcileReport, ConfigError> {
        self.reconcile_at(private_key, peers, Instant::now(), PSK_GRACE_PERIOD)
    }

    pub fn reconcile_at(
        &mut self,
        private_key: &[u8; 32],
        peers: &[PeerConfig],
        now: Instant,
        grace_period: Duration,
    ) -> Result<ReconcileReport, ConfigError> {
        self.expire_retiring(now);
        let parsed = parse_peers(peers)?;
        if parsed.len() > MAX_PEER_INDEX as usize {
            return Err(ConfigError(format!(
                "too many peers: maximum is {MAX_PEER_INDEX}"
            )));
        }

        let local_private_changed = self
            .local_private
            .as_ref()
            .is_some_and(|previous| previous != private_key);

        let new_keys: BTreeSet<[u8; 32]> = parsed.iter().map(|peer| peer.public_key).collect();
        let order: Vec<[u8; 32]> = parsed.iter().map(|peer| peer.public_key).collect();
        let old_keys: Vec<[u8; 32]> = self.peers.keys().copied().collect();
        let mut report = ReconcileReport::default();
        for key in old_keys {
            if !new_keys.contains(&key) {
                if let Some(peer) = self.peers.remove(&key) {
                    self.index_to_key.remove(&peer.index);
                    if let Some(retiring) = peer.retiring {
                        self.index_to_key.remove(&retiring.index);
                    }
                    report.removed += 1;
                }
            }
        }

        // Pre-allocate fresh sender indices for peers rotating PSK (dual-Tunn 30s grace period)
        // before mutably borrowing `self.peers`.
        let mut psk_new_indices: BTreeMap<[u8; 32], u32> = BTreeMap::new();
        if !local_private_changed && !grace_period.is_zero() {
            for parsed_peer in &parsed {
                let psk_changed = self
                    .peers
                    .get(&parsed_peer.public_key)
                    .is_some_and(|existing| existing.preshared_key != parsed_peer.preshared_key);
                if psk_changed {
                    let next_idx = self.allocate_index()?;
                    self.index_to_key.insert(next_idx, parsed_peer.public_key);
                    psk_new_indices.insert(parsed_peer.public_key, next_idx);
                }
            }
        }

        for parsed_peer in parsed {
            if let Some(existing) = self.peers.get_mut(&parsed_peer.public_key) {
                let psk_changed = existing.preshared_key != parsed_peer.preshared_key;
                let keepalive_changed =
                    existing.persistent_keepalive_secs != parsed_peer.persistent_keepalive_secs;
                let rebuild = local_private_changed || psk_changed || keepalive_changed;
                if rebuild {
                    let old_endpoint = existing.endpoint;
                    if let Some(new_index) = psk_new_indices.remove(&parsed_peer.public_key) {
                        if let Some(prev_retiring) = existing.retiring.take() {
                            self.index_to_key.remove(&prev_retiring.index);
                        }
                        let new_tunn = build_tunn(
                            private_key,
                            parsed_peer.public_key,
                            parsed_peer.preshared_key,
                            parsed_peer.persistent_keepalive_secs,
                            new_index,
                        );
                        let old_tunn = std::mem::replace(&mut existing.tunn, new_tunn);
                        let old_index = std::mem::replace(&mut existing.index, new_index);
                        existing.retiring = Some(RetiringTunn {
                            tunn: old_tunn,
                            index: old_index,
                            expires_at: now + grace_period,
                        });
                    } else {
                        if let Some(prev_retiring) = existing.retiring.take() {
                            self.index_to_key.remove(&prev_retiring.index);
                        }
                        let index = existing.index;
                        existing.tunn = build_tunn(
                            private_key,
                            parsed_peer.public_key,
                            parsed_peer.preshared_key,
                            parsed_peer.persistent_keepalive_secs,
                            index,
                        );
                    }
                    existing.device_id = parsed_peer.device_id;
                    existing.preshared_key = parsed_peer.preshared_key;
                    existing.allowed_ips = parsed_peer.allowed_ips;
                    existing.scoped_allowed_ips = parsed_peer.scoped_allowed_ips;
                    existing.persistent_keepalive_secs = parsed_peer.persistent_keepalive_secs;
                    existing.endpoint = parsed_peer.endpoint.or(old_endpoint);
                    report.rebuilt += 1;
                } else {
                    existing.device_id = parsed_peer.device_id;
                    existing.allowed_ips = parsed_peer.allowed_ips;
                    existing.scoped_allowed_ips = parsed_peer.scoped_allowed_ips;
                    existing.persistent_keepalive_secs = parsed_peer.persistent_keepalive_secs;
                    if let Some(endpoint) = parsed_peer.endpoint {
                        existing.endpoint = Some(endpoint);
                    }
                    report.kept += 1;
                }
            } else {
                let index = self.allocate_index()?;
                let tunn = build_tunn(
                    private_key,
                    parsed_peer.public_key,
                    parsed_peer.preshared_key,
                    parsed_peer.persistent_keepalive_secs,
                    index,
                );
                let peer = Peer {
                    public_key: parsed_peer.public_key,
                    device_id: parsed_peer.device_id,
                    preshared_key: parsed_peer.preshared_key,
                    allowed_ips: parsed_peer.allowed_ips,
                    scoped_allowed_ips: parsed_peer.scoped_allowed_ips,
                    endpoint: parsed_peer.endpoint,
                    persistent_keepalive_secs: parsed_peer.persistent_keepalive_secs,
                    tunn,
                    index,
                    retiring: None,
                };
                self.index_to_key.insert(index, peer.public_key);
                self.peers.insert(parsed_peer.public_key, peer);
                report.added += 1;
            }
        }

        self.local_private = Some(*private_key);
        self.order = order;
        Ok(report)
    }

    pub fn expire_retiring(&mut self, now: Instant) -> usize {
        let mut expired = 0;
        for peer in self.peers.values_mut() {
            let should_drop = peer
                .retiring
                .as_ref()
                .is_some_and(|retiring| now >= retiring.expires_at);
            if should_drop {
                if let Some(retiring) = peer.retiring.take() {
                    self.index_to_key.remove(&retiring.index);
                    expired += 1;
                }
            }
        }
        expired
    }

    pub(crate) fn key_for_ip(&self, ip: Ipv4Addr) -> Option<[u8; 32]> {
        let mut best: Option<(u8, [u8; 32])> = None;
        for key in &self.order {
            let Some(peer) = self.peers.get(key) else {
                continue;
            };
            for cidr in &peer.allowed_ips {
                if !cidr.contains(ip) {
                    continue;
                }
                let prefix_len = cidr.prefix_len();
                let replace = match best {
                    None => true,
                    Some((best_prefix, _)) => prefix_len > best_prefix,
                };
                if replace {
                    best = Some((prefix_len, *key));
                }
            }
        }
        best.map(|(_, key)| key)
    }

    pub(crate) fn key_for_space_ip(&self, space_id: &str, ip: Ipv4Addr) -> Option<[u8; 32]> {
        let mut best: Option<(u8, [u8; 32])> = None;
        for key in &self.order {
            let Some(peer) = self.peers.get(key) else {
                continue;
            };
            for (sid, cidr) in &peer.scoped_allowed_ips {
                if sid.as_deref() != Some(space_id) || !cidr.contains(ip) {
                    continue;
                }
                let prefix_len = cidr.prefix_len();
                let replace = match best {
                    None => true,
                    Some((best_prefix, _)) => prefix_len > best_prefix,
                };
                if replace {
                    best = Some((prefix_len, *key));
                }
            }
        }
        best.map(|(_, key)| key)
    }

    pub(crate) fn key_by_sender_index(&self, sender_index: u32) -> Option<[u8; 32]> {
        self.index_to_key.get(&(sender_index >> 8)).copied()
    }

    pub(crate) fn contains_public_key(&self, public_key: &[u8; 32]) -> bool {
        self.peers.contains_key(public_key)
    }

    pub(crate) fn peer(&self, public_key: &[u8; 32]) -> Option<&Peer> {
        self.peers.get(public_key)
    }

    pub(crate) fn peer_mut(&mut self, public_key: &[u8; 32]) -> Option<&mut Peer> {
        self.peers.get_mut(public_key)
    }

    pub(crate) fn keys(&self) -> Vec<[u8; 32]> {
        self.order.clone()
    }

    fn allocate_index(&mut self) -> Result<u32, ConfigError> {
        let start = self.next_index;
        let mut candidate = start;
        for _ in 0..MAX_PEER_INDEX {
            if !(1..=MAX_PEER_INDEX).contains(&candidate) {
                candidate = 1;
            }
            if !self.index_to_key.contains_key(&candidate) {
                self.next_index = if candidate >= MAX_PEER_INDEX {
                    1
                } else {
                    candidate + 1
                };
                return Ok(candidate);
            }
            candidate += 1;
        }
        Err(ConfigError("peer index space exhausted".to_owned()))
    }
}

struct ParsedPeer {
    device_id: String,
    public_key: [u8; 32],
    preshared_key: Option<[u8; 32]>,
    endpoint: Option<SocketAddr>,
    allowed_ips: Vec<Ipv4Cidr>,
    scoped_allowed_ips: Vec<(Option<String>, Ipv4Cidr)>,
    persistent_keepalive_secs: Option<u16>,
}

fn parse_peers(peers: &[PeerConfig]) -> Result<Vec<ParsedPeer>, ConfigError> {
    let mut parsed = Vec::with_capacity(peers.len());
    let mut seen_ids = BTreeSet::new();
    let mut seen_keys = BTreeSet::new();
    let empty_spaces = BTreeMap::new();
    for peer in peers {
        peer.validate(false, &empty_spaces)?;
        let public_key = peer.public_key_bytes()?;
        let device_id = peer.effective_device_id();
        if !seen_ids.insert(device_id.clone()) {
            return Err(ConfigError(format!(
                "duplicate peer device_id: {device_id}"
            )));
        }
        if !seen_keys.insert(public_key) {
            return Err(ConfigError(format!(
                "duplicate peer public_key for device {device_id}"
            )));
        }
        parsed.push(ParsedPeer {
            device_id,
            public_key,
            preshared_key: peer.preshared_key_bytes()?,
            endpoint: peer.endpoint_addr()?,
            allowed_ips: peer.allowed_cidrs()?,
            scoped_allowed_ips: peer.scoped_allowed_cidrs()?,
            persistent_keepalive_secs: peer.persistent_keepalive_secs,
        });
    }
    Ok(parsed)
}

fn build_tunn(
    private_key: &[u8; 32],
    peer_public_key: [u8; 32],
    preshared_key: Option<[u8; 32]>,
    persistent_keepalive_secs: Option<u16>,
    index: u32,
) -> Tunn {
    let static_private = StaticSecret::from(*private_key);
    let peer_public = PublicKey::from(peer_public_key);
    Tunn::new(
        static_private,
        peer_public,
        preshared_key,
        persistent_keepalive_secs,
        index,
        None,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(byte: u8) -> String {
        BASE64_STANDARD.encode([byte; 32])
    }

    fn peer(device_id: &str, public_key: u8, cidrs: &[&str]) -> PeerConfig {
        PeerConfig {
            device_id: device_id.to_owned(),
            device_key_fp: None,
            public_key: key(public_key),
            preshared_key: None,
            psk_epoch: None,
            endpoint: Some("127.0.0.1:51820".to_owned()),
            allowed_ips: cidrs.iter().map(|value| (*value).into()).collect(),
            persistent_keepalive_secs: None,
        }
    }

    #[test]
    fn longest_prefix_lookup_and_index_lookup() {
        let mut table = PeerTable::new();
        let peers = [
            peer("wide", 10, &["10.0.0.0/8"]),
            peer("narrow", 11, &["10.1.0.0/16"]),
            peer("other", 12, &["192.168.1.0/24"]),
        ];
        let report = table.reconcile(&[1u8; 32], &peers).expect("reconcile");
        assert_eq!(
            report,
            ReconcileReport {
                added: 3,
                kept: 0,
                rebuilt: 0,
                removed: 0,
            }
        );

        let narrow = table
            .find_by_ip(Ipv4Addr::new(10, 1, 2, 3))
            .expect("narrow match");
        assert_eq!(narrow.device_id(), "narrow");
        let wide = table
            .find_by_ip(Ipv4Addr::new(10, 2, 2, 3))
            .expect("wide match");
        assert_eq!(wide.device_id(), "wide");
        assert!(table.find_by_ip(Ipv4Addr::new(172, 16, 0, 1)).is_none());

        let public_key = [11u8; 32];
        let found = table.find_by_public_key(&public_key);
        let found = found.expect("public key lookup");
        assert_eq!(found.device_id(), "narrow");
        let sender_index = (narrow.index() << 8) | 0x2a;
        let found = table.find_by_sender_index(sender_index);
        let found = found.expect("index lookup");
        assert_eq!(found.device_id(), "narrow");
    }

    #[test]
    fn reconcile_preserves_sessions_and_updates_metadata() {
        let mut table = PeerTable::new();
        let peers = [peer("a", 1, &["10.0.0.2/32"])];
        table.reconcile(&[2u8; 32], &peers).expect("initial");
        let original_index = table.find_by_public_key(&[1u8; 32]).expect("peer").index();

        let updated = vec![PeerConfig {
            device_id: "a".to_owned(),
            device_key_fp: None,
            public_key: key(1),
            preshared_key: None,
            psk_epoch: None,
            endpoint: Some("127.0.0.1:60000".to_owned()),
            allowed_ips: vec!["10.0.0.0/24".into()],
            persistent_keepalive_secs: None,
        }];
        let report = table.reconcile(&[2u8; 32], &updated).expect("reconcile");
        assert_eq!(
            report,
            ReconcileReport {
                added: 0,
                kept: 1,
                rebuilt: 0,
                removed: 0,
            }
        );
        let kept = table.find_by_public_key(&[1u8; 32]).expect("kept peer");
        assert_eq!(kept.index(), original_index);
        assert_eq!(kept.endpoint().expect("endpoint").port(), 60000);
        assert_eq!(kept.allowed_ips().len(), 1);
        assert!(kept.allows_ip(Ipv4Addr::new(10, 0, 0, 99)));

        let mut keepalive_updated = updated;
        keepalive_updated[0].persistent_keepalive_secs = Some(25);
        let report = table
            .reconcile(&[2u8; 32], &keepalive_updated)
            .expect("reconcile keepalive");
        assert_eq!(
            report,
            ReconcileReport {
                added: 0,
                kept: 0,
                rebuilt: 1,
                removed: 0,
            }
        );
        let rebuilt = table.find_by_public_key(&[1u8; 32]).expect("rebuilt peer");
        assert_eq!(rebuilt.index(), original_index);
        assert_eq!(rebuilt.stats().persistent_keepalive_secs, Some(25));
    }

    #[test]
    fn reconcile_rebuilds_on_psk_change_and_removes_missing_peers() {
        let mut table = PeerTable::new();
        let mut peers = vec![
            peer("a", 1, &["10.0.0.2/32"]),
            peer("b", 2, &["10.0.0.3/32"]),
        ];
        table.reconcile(&[9u8; 32], &peers).expect("initial");
        let index_a = table.find_by_public_key(&[1u8; 32]).expect("a").index();

        peers[0].preshared_key = Some(key(3));
        peers.remove(1);
        let report = table.reconcile(&[9u8; 32], &peers).expect("reconcile");
        assert_eq!(
            report,
            ReconcileReport {
                added: 0,
                kept: 0,
                rebuilt: 1,
                removed: 1,
            }
        );
        let rebuilt = table.find_by_public_key(&[1u8; 32]).expect("rebuilt a");
        assert!(rebuilt.has_preshared_key());
        assert!(rebuilt.has_retiring_tunn());
        assert_ne!(rebuilt.index(), index_a);
        // Both new and retiring sender indices resolve to peer A during the 30s grace window.
        assert!(table.find_by_sender_index(index_a << 8).is_some());
        assert!(table.find_by_sender_index(rebuilt.index() << 8).is_some());
        assert!(table.find_by_public_key(&[2u8; 32]).is_none());
        assert!(table.find_by_ip(Ipv4Addr::new(10, 0, 0, 3)).is_none());

        let stats = table.stats();
        assert_eq!(stats.len(), 1);
        assert!(stats[0].has_preshared_key);

        // Expiring past the 30s grace period destroys the retiring Tunn and frees `index_a`.
        assert_eq!(
            table.expire_retiring(Instant::now() + PSK_GRACE_PERIOD + Duration::from_secs(1)),
            1
        );
        assert!(table.find_by_sender_index(index_a << 8).is_none());
        assert!(
            !table
                .find_by_public_key(&[1u8; 32])
                .expect("a")
                .has_retiring_tunn()
        );
    }

    #[test]
    fn reconcile_rebuilds_all_peers_when_local_private_key_changes() {
        let mut table = PeerTable::new();
        let peers = [peer("a", 1, &["10.0.0.2/32"])];
        table.reconcile(&[5u8; 32], &peers).expect("initial");
        let report = table.reconcile(&[6u8; 32], &peers).expect("reconcile");
        assert_eq!(
            report,
            ReconcileReport {
                added: 0,
                kept: 0,
                rebuilt: 1,
                removed: 0,
            }
        );
    }

    #[test]
    fn reconcile_rejects_invalid_peers_without_mutation() {
        let mut table = PeerTable::new();
        let peers = [peer("a", 1, &["10.0.0.2/32"])];
        table.reconcile(&[5u8; 32], &peers).expect("initial");
        let mut invalid = peers.clone();
        invalid[0].allowed_ips = vec!["10.0.0.0/33".into()];
        assert!(table.reconcile(&[5u8; 32], &invalid).is_err());
        assert_eq!(table.len(), 1);
        assert!(table.find_by_public_key(&[1u8; 32]).is_some());
    }
}
