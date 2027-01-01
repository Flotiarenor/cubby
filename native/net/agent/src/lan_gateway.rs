//! User-mode Minecraft Java LAN discovery gateway for the M2-A slice.
//!
//! The gateway keeps the authoritative virtual-space LAN snapshot (pushed by
//! Python), binds UDP 19444 only on each space's `cubby0` VIP, manages
//! HostForward listeners bound on independent temporary ports, caches remote
//! room advertisements with TTL/sequence/rate/quota enforcement, and filters
//! synthetic loopback/physical-LAN echo announcements.

use std::collections::{HashMap, HashSet};
use std::io;
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use cubby_net_crypto::canonical::hex_encode;
use cubby_net_crypto::keys::random_bytes;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::io::copy_bidirectional;
use tokio::net::{TcpListener, TcpStream, UdpSocket};
use tokio::sync::{Mutex, broadcast, watch};
use tokio::task::JoinHandle;

const LAN_UDP_PORT: u16 = 19444;
const MINECRAFT_MULTICAST: Ipv4Addr = Ipv4Addr::new(224, 0, 2, 60);
const MINECRAFT_MULTICAST_PORT: u16 = 4445;
const ADV_TTL_MS: u64 = 6000;
const ADV_MAX_BYTES: usize = 512;
const RESERVED_PORTS: [u16; 3] = [19443, 19444, 51820];
const MAX_ROOMS_PER_SPACE: usize = 8;
const MAX_ROOMS_GLOBAL: usize = 16;
const MAX_LOCAL_ROOMS_PER_SPACE: usize = 4;
const MAX_PROXIES_GLOBAL: usize = 16;
const MAX_PEERS_PER_ROOM: usize = 32;
const MAX_CONNS_PER_ROOM: usize = 64;
const ADV_INTERVAL: Duration = Duration::from_millis(1000);
const SYNTH_INTERVAL: Duration = Duration::from_millis(1500);
const MAX_MOTD_CHARS: usize = 48;
const SEQ_MARK_TTL_MS: u64 = 10 * 60 * 1000;
const MAX_SEQ_MARKS: usize = 4096;

#[derive(Debug, Clone)]
struct SpaceSnapshot {
    space_id: String,
    local_vip: Option<Ipv4Addr>,
    lan_discovery_enabled: bool,
    conflicted: bool,
    tun_effective: bool,
    allowed_peer_vips: Vec<Ipv4Addr>,
    host_devices: HashMap<String, Ipv4Addr>,
}

#[derive(Debug, Clone)]
struct LocalSettings {
    space_id: String,
    receive_enabled: bool,
    publish_host: bool,
    interface_ipv4: Option<Ipv4Addr>,
    interface_prefix_len: u8,
    announce_scope: String,
    lan_share_to_subnet: bool,
    host_device: String,
}

struct ProxyEntry {
    interface_ip: Ipv4Addr,
    port: u16,
    state: String,
    shutdown: Option<watch::Sender<bool>>,
    accept_task: Option<JoinHandle<()>>,
    adv_task: Option<JoinHandle<()>>,
    synthetic_tag: String,
}

struct RoomRecord {
    space_id: String,
    host_device: String,
    room_id: String,
    source: String,
    forward_port: u16,
    game_port: u16,
    motd: String,
    expires_at_ms: u64,
    state: String,
    local: bool,
    local_address: Option<String>,
    host_vip: Option<Ipv4Addr>,
    seq: u64,
    accept_shutdown: Option<watch::Sender<bool>>,
    accept_task: Option<JoinHandle<()>>,
    adv_task: Option<JoinHandle<()>>,
    proxies: Vec<ProxyEntry>,
    conn_kick: broadcast::Sender<()>,
}

impl RoomRecord {
    fn stop_tasks(&mut self) {
        if let Some(tx) = self.accept_shutdown.take() {
            let _ = tx.send(true);
        }
        if let Some(task) = self.accept_task.take() {
            task.abort();
        }
        if let Some(task) = self.adv_task.take() {
            task.abort();
        }
        for proxy in &mut self.proxies {
            if let Some(tx) = proxy.shutdown.take() {
                let _ = tx.send(true);
            }
            if let Some(task) = proxy.accept_task.take() {
                task.abort();
            }
            if let Some(task) = proxy.adv_task.take() {
                task.abort();
            }
        }
        let _ = self.conn_kick.send(());
    }
}

#[derive(Default)]
struct GatewayCounters {
    adv_sent: u64,
    adv_received: u64,
    malformed: u64,
    duplicate_seq: u64,
    rate_dropped: u64,
    echo_dropped: u64,
    rooms_evicted: u64,
    proxies_opened: u64,
    proxies_closed: u64,
    connections_rejected: u64,
}

struct PacketBucket {
    tokens: f64,
    last_ms: u64,
    burst: f64,
    rate_per_sec: f64,
}

impl PacketBucket {
    fn new(burst: f64, rate_per_sec: f64, now_ms: u64) -> Self {
        Self {
            tokens: burst,
            last_ms: now_ms,
            burst,
            rate_per_sec,
        }
    }

    fn allow(&mut self, now_ms: u64) -> bool {
        let elapsed = now_ms.saturating_sub(self.last_ms) as f64 / 1000.0;
        if elapsed > 0.0 {
            self.tokens = (self.tokens + elapsed * self.rate_per_sec).min(self.burst);
            self.last_ms = now_ms;
        }
        if self.tokens >= 1.0 {
            self.tokens -= 1.0;
            true
        } else {
            false
        }
    }
}

#[derive(Default)]
struct GatewayState {
    spaces: HashMap<String, SpaceSnapshot>,
    settings: HashMap<String, LocalSettings>,
    rooms: HashMap<(String, String), RoomRecord>,
    last_seq: HashMap<(String, String, String), SeqMark>,
    echo_entries: HashSet<(u16, String)>,
    receive_buckets: HashMap<Ipv4Addr, PacketBucket>,
    active_publish_space: Option<String>,
    interfaces: Vec<Value>,
    last_error: Option<String>,
    counters: GatewayCounters,
    udp_sockets: HashMap<String, Arc<UdpSocket>>,
    udp_tasks: HashMap<String, JoinHandle<()>>,
    sniff_tasks: HashMap<String, SnifferEntry>,
}

#[derive(Default)]
struct ConnCounts {
    per_peer: HashMap<IpAddr, usize>,
    total: usize,
}

struct SnifferEntry {
    interface_ipv4: Ipv4Addr,
    task: JoinHandle<()>,
}

#[derive(Clone, Copy)]
struct SeqMark {
    seq: u64,
    seen_at_ms: u64,
}

#[derive(Default)]
pub struct LanGateway {
    state: Arc<Mutex<GatewayState>>,
}

#[derive(Debug, Serialize, Deserialize)]
struct AdvPacket {
    v: u8,
    kind: String,
    space_id: String,
    room_id: String,
    host_device: String,
    seq: u64,
    game: String,
    motd: String,
    forward_port: u16,
    ttl_ms: u64,
    revoked: bool,
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

fn bad_request(message: impl Into<String>) -> (&'static str, String) {
    ("bad_request", message.into())
}

fn code_error(code: &'static str, message: impl Into<String>) -> (&'static str, String) {
    (code, message.into())
}

fn is_dad_error(error: &io::Error) -> bool {
    if matches!(
        error.kind(),
        io::ErrorKind::AddrNotAvailable | io::ErrorKind::TimedOut
    ) {
        return true;
    }
    #[cfg(windows)]
    {
        matches!(error.raw_os_error(), Some(10049))
    }
    #[cfg(not(windows))]
    {
        matches!(error.raw_os_error(), Some(99))
    }
}

async fn bind_vip_tcp(vip: Ipv4Addr) -> io::Result<TcpListener> {
    let mut last_error = None;
    for attempt in 0..5 {
        match TcpListener::bind(SocketAddr::from((vip, 0))).await {
            Ok(listener) => return Ok(listener),
            Err(error) if is_dad_error(&error) && attempt < 4 => {
                last_error = Some(error);
                tokio::time::sleep(Duration::from_millis(200)).await;
            }
            Err(error) => return Err(error),
        }
    }
    Err(last_error.unwrap_or_else(|| {
        io::Error::new(
            io::ErrorKind::AddrNotAvailable,
            "virtual VIP is not yet ready",
        )
    }))
}

async fn bind_vip_udp(vip: Ipv4Addr, port: u16) -> io::Result<UdpSocket> {
    let mut last_error = None;
    for attempt in 0..5 {
        match UdpSocket::bind(SocketAddr::from((vip, port))).await {
            Ok(socket) => return Ok(socket),
            Err(error) if is_dad_error(&error) && attempt < 4 => {
                last_error = Some(error);
                tokio::time::sleep(Duration::from_millis(200)).await;
            }
            Err(error) => return Err(error),
        }
    }
    Err(last_error.unwrap_or_else(|| {
        io::Error::new(
            io::ErrorKind::AddrNotAvailable,
            "virtual VIP is not yet ready",
        )
    }))
}

fn parse_ipv4(value: &Value) -> Option<Ipv4Addr> {
    value
        .as_str()
        .map(str::trim)
        .filter(|text| !text.is_empty())
        .and_then(|text| text.parse::<Ipv4Addr>().ok())
}

fn valid_room_id(value: &str) -> bool {
    value.len() == 16 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn advertisement_owns_existing_room(
    existing_local: bool,
    existing_host_device: &str,
    incoming_host_device: &str,
) -> bool {
    !existing_local && existing_host_device == incoming_host_device
}

fn sanitize_motd(raw: &str) -> String {
    let cleaned = raw
        .trim()
        .replace("[MOTD]", " ")
        .replace("[/MOTD]", " ")
        .replace("[AD]", " ")
        .replace("[/AD]", " ");
    let collapsed = cleaned
        .chars()
        .filter(|ch| !ch.is_control())
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    collapsed.chars().take(MAX_MOTD_CHARS).collect()
}

fn validate_game_port(port: u16, extra_reserved: &[u16]) -> Result<(), (&'static str, String)> {
    if !(1024..=65535).contains(&port) {
        return Err(code_error("port_invalid", "游戏端口必须在 1024..=65535"));
    }
    if RESERVED_PORTS.contains(&port) || extra_reserved.contains(&port) {
        return Err(code_error("port_reserved", "端口属于 Cubby 保留或活跃端口"));
    }
    Ok(())
}

fn room_to_json(room: &RoomRecord) -> Value {
    let proxies: Vec<Value> = room
        .proxies
        .iter()
        .map(|proxy| {
            json!({
                "interface_ip": proxy.interface_ip.to_string(),
                "port": proxy.port,
                "state": proxy.state,
            })
        })
        .collect();
    json!({
        "space_id": room.space_id,
        "host_device": room.host_device,
        "room_id": room.room_id,
        "source": room.source,
        "forward_port": room.forward_port,
        "game_port": room.game_port,
        "motd": room.motd,
        "expires_at": room.expires_at_ms,
        "local_proxies": proxies,
        "state": room.state,
        "owner": room.local,
    })
}

fn settings_to_json(settings: &LocalSettings) -> Value {
    json!({
        "space_id": settings.space_id,
        "receive_enabled": settings.receive_enabled,
        "publish_host": settings.publish_host,
        "interface_ipv4": settings.interface_ipv4.map(|ip| ip.to_string()),
        "announce_scope": settings.announce_scope,
        "lan_share_to_subnet": settings.lan_share_to_subnet,
        "host_device": settings.host_device,
    })
}

fn stop_all_proxies(
    echo_entries: &mut HashSet<(u16, String)>,
    counters: &mut GatewayCounters,
    room: &mut RoomRecord,
) {
    for proxy in &mut room.proxies {
        if let Some(tx) = proxy.shutdown.take() {
            let _ = tx.send(true);
        }
        if let Some(task) = proxy.accept_task.take() {
            task.abort();
        }
        if let Some(task) = proxy.adv_task.take() {
            task.abort();
        }
        if echo_entries.remove(&(proxy.port, proxy.synthetic_tag.clone())) {
            counters.proxies_closed += 1;
        }
    }
    room.proxies.clear();
}

fn remove_room(state: &mut GatewayState, key: &(String, String)) -> Option<RoomRecord> {
    let mut room = state.rooms.remove(key)?;
    room.stop_tasks();
    stop_all_proxies(&mut state.echo_entries, &mut state.counters, &mut room);
    Some(room)
}

fn prune_seq_marks(state: &mut GatewayState, now: u64) {
    state.last_seq.retain(|(sid, _device, room_id), mark| {
        state.rooms.contains_key(&(sid.clone(), room_id.clone()))
            || now.saturating_sub(mark.seen_at_ms) <= SEQ_MARK_TTL_MS
    });
    if state.last_seq.len() <= MAX_SEQ_MARKS {
        return;
    }
    let mut evictable: Vec<((String, String, String), u64)> = state
        .last_seq
        .iter()
        .filter(|((sid, _device, room_id), _)| {
            !state.rooms.contains_key(&(sid.clone(), room_id.clone()))
        })
        .map(|(key, mark)| (key.clone(), mark.seen_at_ms))
        .collect();
    evictable.sort_by_key(|(_, seen)| *seen);
    for (key, _) in evictable {
        if state.last_seq.len() <= MAX_SEQ_MARKS {
            break;
        }
        state.last_seq.remove(&key);
    }
}

fn prune_expired(state: &mut GatewayState, now: u64) {
    let expired: Vec<(String, String)> = state
        .rooms
        .iter()
        .filter(|(_, room)| now > room.expires_at_ms)
        .map(|(key, _)| key.clone())
        .collect();
    for key in expired {
        let _ = remove_room(state, &key);
    }
    prune_seq_marks(state, now);
}

fn evict_for_quota(state: &mut GatewayState, space_id: &str, incoming_global: bool) {
    let space_count = state
        .rooms
        .values()
        .filter(|room| !room.local && room.space_id == space_id)
        .count();
    if space_count >= MAX_ROOMS_PER_SPACE {
        if let Some(key) = state
            .rooms
            .iter()
            .filter(|(_, room)| !room.local && room.space_id == space_id)
            .min_by_key(|(_, room)| room.expires_at_ms)
            .map(|(key, _)| key.clone())
        {
            let _ = remove_room(state, &key);
            state.counters.rooms_evicted += 1;
        }
    }
    let global_count = state.rooms.values().filter(|room| !room.local).count();
    if incoming_global && global_count >= MAX_ROOMS_GLOBAL {
        if let Some(key) = state
            .rooms
            .iter()
            .filter(|(_, room)| !room.local)
            .min_by_key(|(_, room)| room.expires_at_ms)
            .map(|(key, _)| key.clone())
        {
            let _ = remove_room(state, &key);
            state.counters.rooms_evicted += 1;
        }
    }
    let proxy_count: usize = state.rooms.values().map(|room| room.proxies.len()).sum();
    if proxy_count >= MAX_PROXIES_GLOBAL {
        if let Some(key) = state
            .rooms
            .iter()
            .filter(|(_, room)| !room.proxies.is_empty())
            .min_by_key(|(_, room)| room.expires_at_ms)
            .map(|(key, _)| key.clone())
        {
            if let Some(room) = state.rooms.get_mut(&key) {
                stop_all_proxies(&mut state.echo_entries, &mut state.counters, room);
                room.state = "evicted".to_owned();
            }
            state.counters.rooms_evicted += 1;
        }
    }
}

fn space_policy_ready(state: &GatewayState, space_id: &str) -> bool {
    let Some(snapshot) = state.spaces.get(space_id) else {
        return false;
    };
    snapshot.lan_discovery_enabled
        && !snapshot.conflicted
        && snapshot.tun_effective
        && snapshot.local_vip.is_some()
}

fn receive_allowed(state: &GatewayState, space_id: &str) -> bool {
    space_policy_ready(state, space_id)
        && state
            .settings
            .get(space_id)
            .is_some_and(|settings| settings.receive_enabled)
}

fn publish_allowed(state: &GatewayState, space_id: &str) -> bool {
    space_policy_ready(state, space_id)
        && state
            .settings
            .get(space_id)
            .is_some_and(|settings| settings.publish_host)
}

fn effective_space(state: &GatewayState, space_id: &str) -> bool {
    let Some(settings) = state.settings.get(space_id) else {
        return false;
    };
    space_policy_ready(state, space_id) && (settings.receive_enabled || settings.publish_host)
}

fn ipv4_in_same_subnet(a: Ipv4Addr, b: Ipv4Addr, prefix_len: u8) -> bool {
    let mask = if prefix_len == 0 {
        0u32
    } else if prefix_len >= 32 {
        u32::MAX
    } else {
        !0u32 << (32 - prefix_len)
    };
    (u32::from(a) & mask) == (u32::from(b) & mask)
}

fn lookup_interface_prefix_len(interfaces: &[Value], ip: Option<Ipv4Addr>) -> u8 {
    let Some(target) = ip else {
        return 24;
    };
    let target_str = target.to_string();
    for entry in interfaces {
        if entry.get("ipv4").and_then(Value::as_str) == Some(target_str.as_str()) {
            if let Some(len) = entry.get("prefix_len").and_then(Value::as_u64) {
                return len.min(32) as u8;
            }
        }
    }
    24
}

fn parse_mc_lan_packet(data: &[u8]) -> Option<(String, u16)> {
    let text = std::str::from_utf8(data).ok()?;
    let motd_start = text.find("[MOTD]")? + 6;
    let motd_end = text[motd_start..].find("[/MOTD]")? + motd_start;
    let ad_start = text.find("[AD]")? + 4;
    let ad_end = text[ad_start..].find("[/AD]")? + ad_start;
    let port: u16 = text[ad_start..ad_end].trim().parse().ok()?;
    let motd = text[motd_start..motd_end]
        .trim()
        .chars()
        .take(64)
        .collect::<String>();
    Some((motd, port))
}

fn is_echo_packet(echo_entries: &HashSet<(u16, String)>, port: u16, motd: &str) -> bool {
    echo_entries
        .iter()
        .any(|(p, tag)| *p == port && !tag.is_empty() && motd.contains(tag.as_str()))
}

fn interface_matches_subnet(settings: &LocalSettings, peer_ip: IpAddr) -> bool {
    let IpAddr::V4(peer) = peer_ip else {
        return false;
    };
    if peer == Ipv4Addr::LOCALHOST {
        return true;
    }
    let Some(interface) = settings.interface_ipv4 else {
        return false;
    };
    if settings.announce_scope != "lan" {
        return false;
    }
    if peer == interface {
        return true;
    }
    if settings.lan_share_to_subnet {
        return ipv4_in_same_subnet(interface, peer, settings.interface_prefix_len);
    }
    false
}

fn host_forward_peer_allowed(state: &GatewayState, space_id: &str, peer_ip: IpAddr) -> bool {
    let IpAddr::V4(ip) = peer_ip else {
        return false;
    };
    let Some(snapshot) = state.spaces.get(space_id) else {
        return false;
    };
    snapshot.allowed_peer_vips.contains(&ip)
}

async fn ensure_udp_listener(
    shared: &Arc<Mutex<GatewayState>>,
    space_id: &str,
    local_vip: Ipv4Addr,
) -> Option<Arc<UdpSocket>> {
    {
        let mut state = shared.lock().await;
        if !effective_space(&state, space_id) {
            return None;
        }
        let alive = state
            .udp_tasks
            .get(space_id)
            .is_some_and(|task| !task.is_finished());
        if alive {
            if let Some(existing) = state.udp_sockets.get(space_id) {
                return Some(Arc::clone(existing));
            }
        }
        state.udp_sockets.remove(space_id);
        if let Some(task) = state.udp_tasks.remove(space_id) {
            task.abort();
        }
    }
    let socket = match bind_vip_udp(local_vip, LAN_UDP_PORT).await {
        Ok(socket) => Arc::new(socket),
        Err(error) => {
            let mut state = shared.lock().await;
            state.last_error = Some(format!("bind {local_vip}:{LAN_UDP_PORT} failed: {error}"));
            return None;
        }
    };
    let mut state = shared.lock().await;
    if !effective_space(&state, space_id) {
        return None;
    }
    let alive = state
        .udp_tasks
        .get(space_id)
        .is_some_and(|task| !task.is_finished());
    if alive {
        if let Some(existing) = state.udp_sockets.get(space_id) {
            return Some(Arc::clone(existing));
        }
    }
    state
        .udp_sockets
        .insert(space_id.to_owned(), Arc::clone(&socket));
    let shared_clone = Arc::clone(shared);
    let sid = space_id.to_owned();
    let recv_sock = Arc::clone(&socket);
    let task = tokio::spawn(async move {
        start_udp_listener(shared_clone, sid, recv_sock).await;
    });
    state.udp_tasks.insert(space_id.to_owned(), task);
    Some(socket)
}

async fn start_udp_listener(
    shared: Arc<Mutex<GatewayState>>,
    space_id: String,
    socket: Arc<UdpSocket>,
) {
    let mut buffer = vec![0u8; 2048];
    loop {
        let Ok((len, src)) = socket.recv_from(&mut buffer).await else {
            break;
        };
        let data = buffer[..len].to_vec();
        let src_ip = match src.ip() {
            IpAddr::V4(ip) => ip,
            IpAddr::V6(v6) => match v6.to_ipv4_mapped() {
                Some(ip) => ip,
                None => continue,
            },
        };
        handle_adv_packet(Arc::clone(&shared), &space_id, src_ip, data).await;
    }
}

async fn handle_adv_packet(
    shared: Arc<Mutex<GatewayState>>,
    expected_space_id: &str,
    src_ip: Ipv4Addr,
    data: Vec<u8>,
) {
    let now = now_ms();
    if data.len() > ADV_MAX_BYTES {
        let mut state = shared.lock().await;
        state.counters.malformed += 1;
        return;
    }
    let Ok(text) = std::str::from_utf8(&data) else {
        let mut state = shared.lock().await;
        state.counters.malformed += 1;
        return;
    };
    let Ok(adv) = serde_json::from_str::<AdvPacket>(text) else {
        let mut state = shared.lock().await;
        state.counters.malformed += 1;
        return;
    };
    if adv.v != 1
        || adv.kind != "lan_adv"
        || adv.game != "minecraft"
        || adv.space_id != expected_space_id
        || !valid_room_id(&adv.room_id)
        || adv.ttl_ms != ADV_TTL_MS
    {
        let mut state = shared.lock().await;
        state.counters.malformed += 1;
        return;
    }
    let mut state = shared.lock().await;
    state.counters.adv_received += 1;
    let Some(snapshot) = state.spaces.get(expected_space_id).cloned() else {
        return;
    };
    if !receive_allowed(&state, expected_space_id) {
        return;
    }
    let source_ok = snapshot.host_devices.get(&adv.host_device) == Some(&src_ip);
    if !source_ok {
        state.counters.malformed += 1;
        return;
    }
    prune_expired(&mut state, now);
    let key = (expected_space_id.to_owned(), adv.room_id.clone());
    if let Some(existing) = state.rooms.get(&key) {
        if !advertisement_owns_existing_room(
            existing.local,
            &existing.host_device,
            &adv.host_device,
        ) {
            state.counters.malformed += 1;
            return;
        }
    }
    let bucket = state
        .receive_buckets
        .entry(src_ip)
        .or_insert_with(|| PacketBucket::new(4.0, 4.0, now));
    if !bucket.allow(now) {
        state.counters.rate_dropped += 1;
        return;
    }
    let clean_motd = sanitize_motd(&adv.motd);
    if !adv.revoked && adv.motd.len() > 128 {
        state.counters.malformed += 1;
        return;
    }
    if !adv.revoked {
        if let Err((code, message)) = validate_game_port(adv.forward_port, &[]) {
            state.last_error = Some(format!("{code}: {message}"));
            state.counters.malformed += 1;
            return;
        }
    }
    let seq_key = (
        expected_space_id.to_owned(),
        adv.host_device.clone(),
        adv.room_id.clone(),
    );
    if let Some(last) = state.last_seq.get(&seq_key) {
        if adv.seq <= last.seq {
            state.counters.duplicate_seq += 1;
            return;
        }
    }
    state.last_seq.insert(
        seq_key,
        SeqMark {
            seq: adv.seq,
            seen_at_ms: now,
        },
    );
    prune_seq_marks(&mut state, now);
    if adv.revoked {
        if state.rooms.contains_key(&key) {
            let _ = remove_room(&mut state, &key);
        }
        return;
    }
    if let Some(room) = state.rooms.get_mut(&key) {
        if room.forward_port == adv.forward_port && room.host_vip == Some(src_ip) {
            room.motd = clean_motd;
            room.expires_at_ms = now + adv.ttl_ms;
            room.seq = adv.seq;
            room.state = "advertised".to_owned();
            return;
        }
    }
    let _ = remove_room(&mut state, &key);
    evict_for_quota(&mut state, expected_space_id, true);
    let mut room = RoomRecord {
        space_id: expected_space_id.to_owned(),
        host_device: adv.host_device.clone(),
        room_id: adv.room_id.clone(),
        source: "auto".to_owned(),
        forward_port: adv.forward_port,
        game_port: adv.forward_port,
        motd: clean_motd,
        expires_at_ms: now + adv.ttl_ms,
        state: "advertised".to_owned(),
        local: false,
        local_address: None,
        host_vip: Some(src_ip),
        seq: adv.seq,
        accept_shutdown: None,
        accept_task: None,
        adv_task: None,
        proxies: Vec::new(),
        conn_kick: broadcast::channel(4).0,
    };
    if let Err(error) = attach_local_proxy(&shared, &mut state, &mut room, now).await {
        state.last_error = Some(error);
    }
    if !room.proxies.is_empty() {
        state.rooms.insert(key, room);
    }
}

async fn attach_local_proxy(
    shared: &Arc<Mutex<GatewayState>>,
    state: &mut GatewayState,
    room: &mut RoomRecord,
    _now: u64,
) -> Result<(), String> {
    let settings = state
        .settings
        .get(&room.space_id)
        .cloned()
        .ok_or_else(|| "local settings missing".to_owned())?;
    let interface_ip = if settings.announce_scope == "lan" {
        settings
            .interface_ipv4
            .ok_or_else(|| "interface_ipv4 missing".to_owned())?
    } else {
        Ipv4Addr::LOCALHOST
    };
    let listener = TcpListener::bind(SocketAddr::from((interface_ip, 0)))
        .await
        .map_err(|error| format!("bind local proxy {interface_ip}:0 failed: {error}"))?;
    let port = listener
        .local_addr()
        .map_err(|error| error.to_string())?
        .port();
    let target = match (room.local, room.host_vip) {
        (true, _) => room
            .local_address
            .clone()
            .unwrap_or_else(|| format!("127.0.0.1:{}", room.game_port)),
        (false, Some(vip)) => format!("{vip}:{}", room.forward_port),
        _ => return Err("remote room has no host vip".to_owned()),
    };
    let tag_rnd = random_bytes::<4>().map_err(|e| e.to_string())?;
    let synthetic_tag = format!("cubby-{}", hex_encode(&tag_rnd));
    let (shutdown_tx, shutdown_rx) = watch::channel(false);
    let target_owned = target.clone();
    let settings_owned = settings.clone();
    let shared_accept = Arc::clone(shared);
    let conn_kick = room.conn_kick.clone();
    let accept_task = tokio::spawn(async move {
        let totals = Arc::new(Mutex::new(ConnCounts::default()));
        let mut shutdown_rx = shutdown_rx;
        loop {
            let accepted = tokio::select! {
                accepted = listener.accept() => accepted,
                changed = shutdown_rx.changed() => {
                    if changed.is_err() || *shutdown_rx.borrow() {
                        break;
                    }
                    continue;
                }
            };
            let Ok((mut inbound, peer)) = accepted else {
                break;
            };
            if !interface_matches_subnet(&settings_owned, peer.ip()) {
                let mut st = shared_accept.lock().await;
                st.counters.connections_rejected += 1;
                continue;
            }
            let allowed = {
                let mut guard = totals.lock().await;
                let per_peer = guard.per_peer.get(&peer.ip()).copied().unwrap_or(0);
                if per_peer >= MAX_PEERS_PER_ROOM || guard.total >= MAX_CONNS_PER_ROOM {
                    false
                } else {
                    *guard.per_peer.entry(peer.ip()).or_insert(0) += 1;
                    guard.total += 1;
                    true
                }
            };
            if !allowed {
                let mut st = shared_accept.lock().await;
                st.counters.connections_rejected += 1;
                continue;
            }
            let totals = Arc::clone(&totals);
            let peer_ip = peer.ip();
            let target_owned = target_owned.clone();
            let mut kick_rx = conn_kick.subscribe();
            tokio::spawn(async move {
                if let Ok(mut outbound) = TcpStream::connect(&target_owned).await {
                    let _ = tokio::select! {
                        result = copy_bidirectional(&mut inbound, &mut outbound) => result,
                        _ = kick_rx.recv() => {
                            Ok((0, 0))
                        }
                    };
                }
                let mut guard = totals.lock().await;
                if let Some(entry) = guard.per_peer.get_mut(&peer_ip) {
                    *entry = entry.saturating_sub(1);
                }
                guard.total = guard.total.saturating_sub(1);
            });
        }
    });
    let adv_shutdown = shutdown_tx.subscribe();
    let adv_task = spawn_synthetic_announcer(
        shared,
        settings.announce_scope.clone(),
        interface_ip,
        sanitize_motd(&room.motd),
        port,
        synthetic_tag.clone(),
        adv_shutdown,
    );
    state.counters.proxies_opened += 1;
    state.echo_entries.insert((port, synthetic_tag.clone()));
    room.proxies.push(ProxyEntry {
        interface_ip,
        port,
        state: "listening".to_owned(),
        shutdown: Some(shutdown_tx.clone()),
        accept_task: Some(accept_task),
        adv_task: Some(adv_task),
        synthetic_tag: synthetic_tag.clone(),
    });
    Ok(())
}

fn spawn_synthetic_announcer(
    shared: &Arc<Mutex<GatewayState>>,
    scope: String,
    interface_ip: Ipv4Addr,
    motd: String,
    port: u16,
    tag: String,
    shutdown_rx: watch::Receiver<bool>,
) -> JoinHandle<()> {
    let shared_clone = Arc::clone(shared);
    tokio::spawn(async move {
        let mut shutdown = shutdown_rx;
        let bind_ip = if scope == "lan" {
            interface_ip
        } else {
            Ipv4Addr::LOCALHOST
        };
        let socket = match UdpSocket::bind(SocketAddr::from((bind_ip, 0))).await {
            Ok(socket) => socket,
            Err(error) => {
                let mut state = shared_clone.lock().await;
                state.last_error = Some(format!("synthetic announcer bind failed: {error}"));
                return;
            }
        };
        let payload = format!("[MOTD]{} {tag}[/MOTD][AD]{port}[/AD]", sanitize_motd(&motd));
        let dest = if scope == "lan" {
            SocketAddr::from((MINECRAFT_MULTICAST, MINECRAFT_MULTICAST_PORT))
        } else {
            SocketAddr::from((Ipv4Addr::LOCALHOST, MINECRAFT_MULTICAST_PORT))
        };
        loop {
            let _ = socket.send_to(payload.as_bytes(), dest).await;
            tokio::select! {
                _ = tokio::time::sleep(SYNTH_INTERVAL) => {}
                changed = shutdown.changed() => {
                    if changed.is_err() || *shutdown.borrow() {
                        break;
                    }
                }
            }
        }
    })
}

fn spawn_mc_sniffer(
    shared: Arc<Mutex<GatewayState>>,
    space_id: String,
    interface_ip: Ipv4Addr,
) -> JoinHandle<()> {
    tokio::spawn(async move {
        let socket = match UdpSocket::bind(SocketAddr::from((
            Ipv4Addr::UNSPECIFIED,
            MINECRAFT_MULTICAST_PORT,
        )))
        .await
        {
            Ok(sock) => sock,
            Err(error) => {
                let mut state = shared.lock().await;
                state.last_error = Some(format!(
                    "multicast sniffer bind 0.0.0.0:{MINECRAFT_MULTICAST_PORT} failed: {error}"
                ));
                return;
            }
        };
        if let Err(error) = socket.join_multicast_v4(MINECRAFT_MULTICAST, interface_ip) {
            let mut state = shared.lock().await;
            state.last_error = Some(format!(
                "join multicast {MINECRAFT_MULTICAST} on {interface_ip} failed: {error}"
            ));
            return;
        }
        let mut buffer = vec![0u8; 1024];
        loop {
            let Ok((len, _src)) = socket.recv_from(&mut buffer).await else {
                break;
            };
            let Some((motd, game_port)) = parse_mc_lan_packet(&buffer[..len]) else {
                continue;
            };
            let mut state = shared.lock().await;
            if is_echo_packet(&state.echo_entries, game_port, &motd) {
                state.counters.echo_dropped += 1;
                continue;
            }
            if validate_game_port(game_port, &[]).is_err() {
                continue;
            }
            if !publish_allowed(&state, &space_id) {
                continue;
            }
            let Some(settings) = state.settings.get(&space_id).cloned() else {
                continue;
            };
            let Some(local_vip) = state.spaces.get(&space_id).and_then(|s| s.local_vip) else {
                continue;
            };
            let clean_motd = sanitize_motd(&motd);
            // Refresh existing auto-sniffed local room on this port if already present.
            if let Some(existing) = state.rooms.values_mut().find(|r| {
                r.local && r.space_id == space_id && r.source == "auto" && r.game_port == game_port
            }) {
                existing.motd = if clean_motd.is_empty() {
                    existing.motd.clone()
                } else {
                    clean_motd
                };
                existing.expires_at_ms = now_ms() + ADV_TTL_MS;
                continue;
            }
            let local_room_count = state
                .rooms
                .values()
                .filter(|r| r.local && r.space_id == space_id)
                .count();
            if local_room_count >= MAX_LOCAL_ROOMS_PER_SPACE
                || state.rooms.len() >= MAX_ROOMS_GLOBAL
            {
                continue;
            }
            drop(state);
            let probe_target = format!("127.0.0.1:{game_port}");
            if tokio::time::timeout(
                Duration::from_millis(500),
                TcpStream::connect(&probe_target),
            )
            .await
            .ok()
            .and_then(Result::ok)
            .is_none()
            {
                continue;
            }
            let Ok(listener) = bind_vip_tcp(local_vip).await else {
                continue;
            };
            let Ok(local_addr) = listener.local_addr() else {
                continue;
            };
            let forward_port = local_addr.port();
            let Ok(room_random) = random_bytes::<8>() else {
                continue;
            };
            let room_id = hex_encode(&room_random);
            let (shutdown_tx, shutdown_rx) = watch::channel(false);
            let conn_kick = broadcast::channel(4).0;
            let accept_conn_kick = conn_kick.clone();
            let shared_accept = Arc::clone(&shared);
            let space_for_task = space_id.clone();
            let target_for_task = probe_target.clone();
            let accept_task = tokio::spawn(async move {
                let mut shutdown = shutdown_rx;
                let totals = Arc::new(Mutex::new(ConnCounts::default()));
                loop {
                    let accepted = tokio::select! {
                        accepted = listener.accept() => accepted,
                        changed = shutdown.changed() => {
                            if changed.is_err() || *shutdown.borrow() {
                                break;
                            }
                            continue;
                        }
                    };
                    let Ok((mut inbound, peer)) = accepted else {
                        break;
                    };
                    let allowed = {
                        let state = shared_accept.lock().await;
                        host_forward_peer_allowed(&state, &space_for_task, peer.ip())
                    };
                    if !allowed {
                        let mut state = shared_accept.lock().await;
                        state.counters.connections_rejected += 1;
                        continue;
                    }
                    let permit = {
                        let mut guard = totals.lock().await;
                        let current = guard.per_peer.get(&peer.ip()).copied().unwrap_or(0);
                        if current >= MAX_PEERS_PER_ROOM || guard.total >= MAX_CONNS_PER_ROOM {
                            false
                        } else {
                            *guard.per_peer.entry(peer.ip()).or_insert(0) += 1;
                            guard.total += 1;
                            true
                        }
                    };
                    if !permit {
                        let mut state = shared_accept.lock().await;
                        state.counters.connections_rejected += 1;
                        continue;
                    }
                    let totals = Arc::clone(&totals);
                    let target = target_for_task.clone();
                    let mut kick_rx = accept_conn_kick.subscribe();
                    let peer_ip = peer.ip();
                    tokio::spawn(async move {
                        if let Ok(mut upstream) = TcpStream::connect(&target).await {
                            let _ = tokio::select! {
                                result = copy_bidirectional(&mut inbound, &mut upstream) => result,
                                _ = kick_rx.recv() => Ok((0, 0)),
                            };
                        }
                        let mut guard = totals.lock().await;
                        if let Some(entry) = guard.per_peer.get_mut(&peer_ip) {
                            *entry = entry.saturating_sub(1);
                        }
                        guard.total = guard.total.saturating_sub(1);
                    });
                }
            });
            let mut state = shared.lock().await;
            let room = RoomRecord {
                space_id: space_id.clone(),
                host_device: settings.host_device.clone(),
                room_id: room_id.clone(),
                source: "auto".to_owned(),
                forward_port,
                game_port,
                motd: if clean_motd.is_empty() {
                    "Minecraft LAN".to_owned()
                } else {
                    clean_motd
                },
                expires_at_ms: now_ms() + ADV_TTL_MS,
                state: "advertising".to_owned(),
                local: true,
                local_address: Some(probe_target),
                host_vip: Some(local_vip),
                seq: 0,
                accept_shutdown: Some(shutdown_tx),
                accept_task: Some(accept_task),
                adv_task: spawn_host_advertiser(&shared, space_id.clone(), room_id.clone()),
                proxies: Vec::new(),
                conn_kick,
            };
            state.rooms.insert((space_id.clone(), room_id), room);
        }
    })
}

fn spawn_host_advertiser(
    shared: &Arc<Mutex<GatewayState>>,
    space_id: String,
    room_id: String,
) -> Option<JoinHandle<()>> {
    let shared_clone = Arc::clone(shared);
    Some(tokio::spawn(async move {
        loop {
            let local_vip = {
                let state = shared_clone.lock().await;
                if !publish_allowed(&state, &space_id) {
                    return;
                }
                let key = (space_id.clone(), room_id.clone());
                let Some(room) = state.rooms.get(&key) else {
                    return;
                };
                if !room.local {
                    return;
                }
                state
                    .spaces
                    .get(&space_id)
                    .and_then(|snapshot| snapshot.local_vip)
            };
            let Some(local_vip) = local_vip else {
                tokio::time::sleep(ADV_INTERVAL).await;
                continue;
            };
            let Some(socket) = ensure_udp_listener(&shared_clone, &space_id, local_vip).await
            else {
                tokio::time::sleep(ADV_INTERVAL).await;
                continue;
            };
            let packet = {
                let mut state = shared_clone.lock().await;
                if !publish_allowed(&state, &space_id) {
                    return;
                }
                let key = (space_id.clone(), room_id.clone());
                let peers: Vec<Ipv4Addr> = state
                    .spaces
                    .get(&space_id)
                    .map(|snapshot| snapshot.allowed_peer_vips.clone())
                    .unwrap_or_default();
                let Some(room) = state.rooms.get_mut(&key) else {
                    return;
                };
                if !room.local {
                    return;
                }
                room.expires_at_ms = now_ms() + ADV_TTL_MS;
                if peers.is_empty() {
                    None
                } else {
                    room.seq = room.seq.wrapping_add(1);
                    let adv = AdvPacket {
                        v: 1,
                        kind: "lan_adv".to_owned(),
                        space_id: space_id.clone(),
                        room_id: room.room_id.clone(),
                        host_device: room.host_device.clone(),
                        seq: room.seq,
                        game: "minecraft".to_owned(),
                        motd: room.motd.clone(),
                        forward_port: room.forward_port,
                        ttl_ms: ADV_TTL_MS,
                        revoked: false,
                    };
                    let Ok(bytes) = serde_json::to_vec(&adv) else {
                        continue;
                    };
                    if bytes.len() > ADV_MAX_BYTES {
                        state.last_error = Some("lan advertisement exceeds 512 bytes".to_owned());
                        continue;
                    }
                    state.counters.adv_sent += peers.len() as u64;
                    Some((bytes, peers))
                }
            };
            if let Some((bytes, peers)) = packet {
                for peer in peers {
                    let _ = socket
                        .send_to(&bytes, SocketAddr::from((peer, LAN_UDP_PORT)))
                        .await;
                }
            }
            tokio::time::sleep(ADV_INTERVAL).await;
        }
    }))
}

async fn reconcile_space(shared: &Arc<Mutex<GatewayState>>, space_id: &str) {
    let mut old_udp: Option<JoinHandle<()>> = None;
    let mut old_sniff: Option<JoinHandle<()>> = None;
    let mut ensure_vip: Option<Ipv4Addr> = None;
    let mut want_sniff: Option<Ipv4Addr> = None;
    {
        let mut state = shared.lock().await;
        let snapshot = state.spaces.get(space_id).cloned();
        let settings = state.settings.get(space_id).cloned();
        let policy_ready = snapshot.as_ref().is_some_and(|snap| {
            snap.lan_discovery_enabled
                && !snap.conflicted
                && snap.tun_effective
                && snap.local_vip.is_some()
        });
        let receive = policy_ready && settings.as_ref().is_some_and(|item| item.receive_enabled);
        let publish = policy_ready && settings.as_ref().is_some_and(|item| item.publish_host);
        if state.active_publish_space.as_deref() == Some(space_id) && !publish {
            state.active_publish_space = None;
        }
        let disallowed: Vec<(String, String)> = state
            .rooms
            .iter()
            .filter(|(_, room)| {
                room.space_id == space_id && ((room.local && !publish) || (!room.local && !receive))
            })
            .map(|(key, _)| key.clone())
            .collect();
        for key in disallowed {
            let _ = remove_room(&mut state, &key);
        }
        if receive || publish {
            let alive = state
                .udp_tasks
                .get(space_id)
                .is_some_and(|task| !task.is_finished());
            if !alive {
                if let Some(task) = state.udp_tasks.remove(space_id) {
                    task.abort();
                    old_udp = Some(task);
                }
                state.udp_sockets.remove(space_id);
                ensure_vip = snapshot.as_ref().and_then(|snap| snap.local_vip);
            }
        } else {
            if let Some(task) = state.udp_tasks.remove(space_id) {
                task.abort();
                old_udp = Some(task);
            }
            state.udp_sockets.remove(space_id);
        }
        if publish {
            let interface = settings
                .as_ref()
                .and_then(|item| item.interface_ipv4)
                .unwrap_or(Ipv4Addr::UNSPECIFIED);
            let need_sniffer = state
                .sniff_tasks
                .get(space_id)
                .is_none_or(|entry| entry.interface_ipv4 != interface || entry.task.is_finished());
            if need_sniffer {
                if let Some(entry) = state.sniff_tasks.remove(space_id) {
                    entry.task.abort();
                    old_sniff = Some(entry.task);
                }
                want_sniff = Some(interface);
            }
            for room in state.rooms.values_mut() {
                if room.space_id == space_id && room.local {
                    let needs_advertiser =
                        room.adv_task.as_ref().is_none_or(|task| task.is_finished());
                    if needs_advertiser {
                        room.adv_task = spawn_host_advertiser(
                            shared,
                            space_id.to_owned(),
                            room.room_id.clone(),
                        );
                    }
                }
            }
        } else if let Some(entry) = state.sniff_tasks.remove(space_id) {
            entry.task.abort();
            old_sniff = Some(entry.task);
        }
    }
    if let Some(task) = old_sniff {
        let _ = task.await;
    }
    if let Some(task) = old_udp {
        let _ = task.await;
    }
    if let Some(interface) = want_sniff {
        let still_desired = {
            let state = shared.lock().await;
            publish_allowed(&state, space_id)
                && state
                    .settings
                    .get(space_id)
                    .and_then(|item| item.interface_ipv4)
                    .unwrap_or(Ipv4Addr::UNSPECIFIED)
                    == interface
        };
        if still_desired {
            let task = spawn_mc_sniffer(Arc::clone(shared), space_id.to_owned(), interface);
            let mut state = shared.lock().await;
            let still_desired = publish_allowed(&state, space_id)
                && state
                    .settings
                    .get(space_id)
                    .and_then(|item| item.interface_ipv4)
                    .unwrap_or(Ipv4Addr::UNSPECIFIED)
                    == interface;
            if still_desired {
                if let Some(old) = state.sniff_tasks.insert(
                    space_id.to_owned(),
                    SnifferEntry {
                        interface_ipv4: interface,
                        task,
                    },
                ) {
                    old.task.abort();
                }
            } else {
                task.abort();
            }
        }
    }
    if let Some(vip) = ensure_vip {
        let _ = ensure_udp_listener(shared, space_id, vip).await;
    }
}

impl LanGateway {
    pub fn new() -> Self {
        Self {
            state: Arc::new(Mutex::new(GatewayState::default())),
        }
    }

    pub async fn dispatch(
        &self,
        method: &str,
        body: Value,
        _raw_payload: Vec<u8>,
    ) -> Result<(Value, Vec<u8>), (&'static str, String)> {
        let result = match method {
            "lan.update_snapshot" => self.cmd_update_snapshot(&body).await?,
            "lan.list_interfaces" => self.cmd_list_interfaces().await?,
            "lan.set_local_discovery" => self.cmd_set_local_discovery(&body).await?,
            "lan.publish_manual_room" => self.cmd_publish_manual_room(&body).await?,
            "lan.withdraw_room" => self.cmd_withdraw_room(&body).await?,
            "lan.get_status" => self.cmd_get_status(&body).await?,
            other => {
                return Err((
                    "bad_request",
                    format!("unknown LAN gateway method: {other}"),
                ));
            }
        };
        Ok((result, Vec::new()))
    }

    async fn cmd_update_snapshot(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let items = body
            .get("spaces")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let mut parsed = Vec::new();
        for item in items {
            let Some(space_id) = item.get("space_id").and_then(Value::as_str) else {
                return Err(bad_request("snapshot space_id missing"));
            };
            let space_id = space_id.trim().to_owned();
            if space_id.is_empty() {
                return Err(bad_request("snapshot space_id must not be empty"));
            }
            let local_vip = item.get("local_vip").and_then(parse_ipv4);
            let lan_discovery_enabled = item
                .get("lan_discovery_enabled")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            let conflicted = item
                .get("conflicted")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            let tun_effective = item
                .get("tun_effective")
                .and_then(Value::as_bool)
                .unwrap_or(true);
            let mut allowed_peer_vips = Vec::new();
            if let Some(vips) = item.get("allowed_peer_vips").and_then(Value::as_array) {
                for vip in vips {
                    if let Some(ip) = parse_ipv4(vip) {
                        allowed_peer_vips.push(ip);
                    }
                }
            }
            let mut host_devices = HashMap::new();
            if let Some(peers) = item.get("allowed_peers").and_then(Value::as_array) {
                for peer in peers {
                    let Some(device) = peer.get("device_key").and_then(Value::as_str) else {
                        continue;
                    };
                    let Some(vip) = peer.get("vip").and_then(parse_ipv4) else {
                        continue;
                    };
                    if !allowed_peer_vips.contains(&vip) {
                        allowed_peer_vips.push(vip);
                    }
                    host_devices.insert(device.to_owned(), vip);
                }
            }
            parsed.push(SpaceSnapshot {
                space_id,
                local_vip,
                lan_discovery_enabled,
                conflicted,
                tun_effective,
                allowed_peer_vips,
                host_devices,
            });
        }
        let mut state = self.state.lock().await;
        let previous_snapshots = state.spaces.clone();
        let previous_ids: HashSet<String> = previous_snapshots.keys().cloned().collect();
        state.spaces.clear();
        for snapshot in parsed {
            state.spaces.insert(snapshot.space_id.clone(), snapshot);
        }
        let current_ids: HashSet<String> = state.spaces.keys().cloned().collect();
        let mut all_space_ids: Vec<String> = previous_ids.union(&current_ids).cloned().collect();
        all_space_ids.sort();
        let mut changed_spaces: HashSet<String> = HashSet::new();
        let mut aborted_tasks: Vec<JoinHandle<()>> = Vec::new();
        for sid in &all_space_ids {
            let previous = previous_snapshots.get(sid);
            let current = state.spaces.get(sid);
            let removed = current.is_none();
            let vip_changed =
                previous.and_then(|item| item.local_vip) != current.and_then(|item| item.local_vip);
            let peers_changed = match (previous, current) {
                (Some(before), Some(after)) => {
                    before.allowed_peer_vips != after.allowed_peer_vips
                        || before.host_devices != after.host_devices
                }
                _ => false,
            };
            if peers_changed {
                changed_spaces.insert(sid.clone());
            }
            if removed || vip_changed {
                let keys: Vec<(String, String)> = state
                    .rooms
                    .keys()
                    .filter(|key| key.0 == *sid)
                    .cloned()
                    .collect();
                for key in keys {
                    let _ = remove_room(&mut state, &key);
                }
                if let Some(task) = state.udp_tasks.remove(sid) {
                    task.abort();
                    aborted_tasks.push(task);
                }
                state.udp_sockets.remove(sid);
                if removed {
                    if let Some(entry) = state.sniff_tasks.remove(sid) {
                        entry.task.abort();
                        aborted_tasks.push(entry.task);
                    }
                }
            }
        }
        for room in state.rooms.values() {
            if room.local && changed_spaces.contains(&room.space_id) {
                let _ = room.conn_kick.send(());
            }
        }
        if let Some(active) = state.active_publish_space.clone() {
            if !publish_allowed(&state, &active) {
                state.active_publish_space = None;
            }
        }
        let space_count = state.spaces.len();
        drop(state);
        for task in aborted_tasks {
            let _ = task.await;
        }
        for sid in all_space_ids {
            reconcile_space(&self.state, &sid).await;
        }
        Ok(json!({
            "success": true,
            "spaces": space_count,
        }))
    }

    async fn cmd_list_interfaces(&self) -> Result<Value, (&'static str, String)> {
        let state = self.state.lock().await;
        let mut interfaces = state.interfaces.clone();
        if interfaces.is_empty() {
            interfaces.push(json!({
                "name": "loopback",
                "ipv4": "127.0.0.1",
                "prefix_len": 8,
                "subnet_cidr": "127.0.0.0/8",
                "kind": "loopback",
            }));
        }
        Ok(json!({
            "success": true,
            "interfaces": interfaces,
        }))
    }

    async fn cmd_set_local_discovery(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let space_id = body
            .get("space_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|sid| !sid.is_empty())
            .ok_or_else(|| bad_request("space_id is required"))?
            .to_owned();
        let receive_enabled = body
            .get("receive_enabled")
            .and_then(Value::as_bool)
            .ok_or_else(|| bad_request("receive_enabled must be a boolean"))?;
        let publish_host = match body.get("publish_host") {
            None | Some(Value::Null) => false,
            Some(Value::Bool(value)) => *value,
            Some(_) => return Err(bad_request("publish_host must be a boolean")),
        };
        let announce_scope = match body.get("announce_scope") {
            None | Some(Value::Null) => "loopback".to_owned(),
            Some(Value::String(value)) if value == "loopback" || value == "lan" => value.clone(),
            Some(_) => return Err(bad_request("announce_scope must be loopback or lan")),
        };
        let lan_share_to_subnet = match body.get("lan_share_to_subnet") {
            None | Some(Value::Null) => false,
            Some(Value::Bool(value)) => *value,
            Some(_) => return Err(bad_request("lan_share_to_subnet must be a boolean")),
        };
        if lan_share_to_subnet && announce_scope != "lan" {
            return Err(bad_request(
                "lan_share_to_subnet requires announce_scope=lan",
            ));
        }
        let interface_ipv4 = body.get("interface_ipv4").and_then(parse_ipv4);
        if announce_scope == "lan" && interface_ipv4.is_none() {
            return Err(code_error(
                "interface_unavailable",
                "announce_scope=lan requires a selected interface_ipv4",
            ));
        }
        let host_device = body
            .get("host_device")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .unwrap_or("local")
            .to_owned();
        let interfaces = body
            .get("interfaces")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let mut state = self.state.lock().await;
        if !interfaces.is_empty() {
            state.interfaces = interfaces.clone();
        }
        let previous_settings = state.settings.get(&space_id).cloned();
        if publish_host {
            if let Some(current) = state.active_publish_space.as_deref() {
                if current != space_id.as_str() {
                    return Err(code_error(
                        "publish_space_conflict",
                        "another space is already publishing a local LAN room",
                    ));
                }
            }
        }
        let interface_prefix_len = lookup_interface_prefix_len(&state.interfaces, interface_ipv4);
        let settings = LocalSettings {
            space_id: space_id.clone(),
            receive_enabled,
            publish_host,
            interface_ipv4,
            interface_prefix_len,
            announce_scope: announce_scope.clone(),
            lan_share_to_subnet,
            host_device,
        };
        let binding_changed = previous_settings.as_ref().is_some_and(|old| {
            old.announce_scope != settings.announce_scope
                || old.interface_ipv4 != settings.interface_ipv4
                || old.lan_share_to_subnet != settings.lan_share_to_subnet
                || old.interface_prefix_len != settings.interface_prefix_len
        });
        state.settings.insert(space_id.clone(), settings.clone());
        if publish_host {
            state.active_publish_space = Some(space_id.clone());
        } else if state.active_publish_space.as_deref() == Some(space_id.as_str()) {
            state.active_publish_space = None;
        }
        if binding_changed {
            let keys: Vec<(String, String)> = state
                .rooms
                .keys()
                .filter(|key| key.0 == space_id)
                .cloned()
                .collect();
            for key in keys {
                let _ = remove_room(&mut state, &key);
            }
        }
        let snapshot = state.spaces.get(&space_id).cloned();
        let effective = effective_space(&state, &space_id);
        let state_text = if effective {
            "active"
        } else if snapshot.is_some() {
            "restricted"
        } else {
            "inactive"
        };
        drop(state);
        reconcile_space(&self.state, &space_id).await;
        Ok(json!({
            "success": true,
            "local": settings_to_json(&settings),
            "effective": effective,
            "state": state_text,
        }))
    }

    async fn cmd_publish_manual_room(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let space_id = body
            .get("space_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|sid| !sid.is_empty())
            .ok_or_else(|| bad_request("space_id is required"))?
            .to_owned();
        let game_port_u64 = body
            .get("game_port")
            .and_then(Value::as_u64)
            .ok_or_else(|| bad_request("game_port must be an integer"))?;
        if game_port_u64 > u16::MAX as u64 {
            return Err(code_error("port_invalid", "invalid game port"));
        }
        let game_port = game_port_u64 as u16;
        let mut extra_reserved = Vec::new();
        if let Some(ports) = body.get("reserved_ports").and_then(Value::as_array) {
            for port in ports {
                if let Some(value) = port.as_u64() {
                    if value <= u16::MAX as u64 {
                        extra_reserved.push(value as u16);
                    }
                }
            }
        }
        validate_game_port(game_port, &extra_reserved)?;
        let raw_motd = body
            .get("motd")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .unwrap_or("Cubby LAN Room");
        let clean_motd = sanitize_motd(raw_motd);
        let motd = if clean_motd.is_empty() {
            "Cubby LAN Room".to_owned()
        } else {
            clean_motd
        };
        let local_address = body
            .get("local_address")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .map(str::to_owned);
        let host_device = body
            .get("host_device")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .unwrap_or("local")
            .to_owned();
        let (initial_vip, target_ip) = {
            let state = self.state.lock().await;
            let Some(snapshot) = state.spaces.get(&space_id).cloned() else {
                return Err(code_error(
                    "tun_unavailable",
                    "space is not active on cubby0",
                ));
            };
            if snapshot.conflicted {
                return Err(code_error("space_conflicted", "space roster is conflicted"));
            }
            if !snapshot.lan_discovery_enabled {
                return Err(code_error(
                    "lan_disabled",
                    "space LAN discovery is disabled in the effective roster",
                ));
            }
            if !snapshot.tun_effective {
                return Err(code_error(
                    "tun_unavailable",
                    "space virtual LAN is not effective",
                ));
            }
            let Some(local_vip) = snapshot.local_vip else {
                return Err(code_error(
                    "tun_unavailable",
                    "space has no local virtual IP",
                ));
            };
            if !state
                .settings
                .get(&space_id)
                .is_some_and(|settings| settings.publish_host)
                || !publish_allowed(&state, &space_id)
            {
                return Err(code_error(
                    "lan_disabled",
                    "local LAN publishing is not enabled for this space",
                ));
            }
            if state
                .active_publish_space
                .as_deref()
                .is_some_and(|sid| sid != space_id.as_str())
            {
                return Err(code_error(
                    "publish_space_conflict",
                    "another space is already publishing a local LAN room",
                ));
            }
            let target_ip: Ipv4Addr = if let Some(raw_addr) = local_address.as_deref() {
                let parsed = raw_addr.parse::<Ipv4Addr>().map_err(|_| {
                    bad_request("local_address must be a local IPv4 address without port")
                })?;
                if !parsed.is_loopback() {
                    let allowed_local = state
                        .interfaces
                        .iter()
                        .any(|entry| entry.get("ipv4").and_then(Value::as_str) == Some(raw_addr));
                    if !allowed_local {
                        return Err(bad_request(
                            "local_address must be loopback or a known local interface IPv4",
                        ));
                    }
                }
                parsed
            } else {
                Ipv4Addr::LOCALHOST
            };
            (local_vip, target_ip)
        };
        let probe_target = format!("{target_ip}:{game_port}");
        if tokio::time::timeout(
            Duration::from_millis(800),
            TcpStream::connect(&probe_target),
        )
        .await
        .ok()
        .and_then(Result::ok)
        .is_none()
        {
            return Err(code_error(
                "host_forward_failed",
                format!("无法连接本机游戏端点 {probe_target}"),
            ));
        }
        let listener = bind_vip_tcp(initial_vip).await.map_err(|error| {
            code_error(
                "host_forward_failed",
                format!("绑定 {initial_vip}:0 失败: {error}"),
            )
        })?;
        let forward_port = listener
            .local_addr()
            .map_err(|error| {
                code_error("host_forward_failed", format!("读取转发端口失败: {error}"))
            })?
            .port();
        let room_random = random_bytes::<8>().map_err(|error| {
            code_error("host_forward_failed", format!("生成 room_id 失败: {error}"))
        })?;
        let room_id = hex_encode(&room_random);
        let mut state = self.state.lock().await;
        let Some(snapshot) = state.spaces.get(&space_id).cloned() else {
            return Err(code_error(
                "tun_unavailable",
                "space is not active on cubby0",
            ));
        };
        if snapshot.conflicted {
            return Err(code_error("space_conflicted", "space roster is conflicted"));
        }
        if !snapshot.lan_discovery_enabled {
            return Err(code_error(
                "lan_disabled",
                "space LAN discovery is disabled in the effective roster",
            ));
        }
        if !snapshot.tun_effective || snapshot.local_vip != Some(initial_vip) {
            return Err(code_error(
                "tun_unavailable",
                "space virtual LAN is not effective",
            ));
        }
        if !publish_allowed(&state, &space_id) {
            return Err(code_error(
                "lan_disabled",
                "local LAN publishing is not enabled for this space",
            ));
        }
        if state
            .active_publish_space
            .as_deref()
            .is_some_and(|sid| sid != space_id.as_str())
        {
            return Err(code_error(
                "publish_space_conflict",
                "another space is already publishing a local LAN room",
            ));
        }
        let local_room_count = state
            .rooms
            .values()
            .filter(|room| room.local && room.space_id == space_id)
            .count();
        if local_room_count >= MAX_LOCAL_ROOMS_PER_SPACE {
            return Err(code_error(
                "room_limit",
                "too many local rooms in this space",
            ));
        }
        let space_room_count = state
            .rooms
            .values()
            .filter(|room| room.space_id == space_id)
            .count();
        if space_room_count >= MAX_ROOMS_PER_SPACE {
            return Err(code_error("room_limit", "space room limit reached"));
        }
        if state.rooms.len() >= MAX_ROOMS_GLOBAL {
            return Err(code_error("room_limit", "global room limit reached"));
        }
        let (shutdown_tx, shutdown_rx) = watch::channel(false);
        let conn_kick = broadcast::channel(4).0;
        let accept_conn_kick = conn_kick.clone();
        let shared = Arc::clone(&self.state);
        let space_for_task = space_id.clone();
        let target_for_task = probe_target.clone();
        let accept_task = tokio::spawn(async move {
            let mut shutdown = shutdown_rx;
            let totals = Arc::new(Mutex::new(ConnCounts::default()));
            loop {
                let accepted = tokio::select! {
                    accepted = listener.accept() => accepted,
                    changed = shutdown.changed() => {
                        if changed.is_err() || *shutdown.borrow() {
                            break;
                        }
                        continue;
                    }
                };
                let Ok((mut inbound, peer)) = accepted else {
                    break;
                };
                let allowed = {
                    let state = shared.lock().await;
                    host_forward_peer_allowed(&state, &space_for_task, peer.ip())
                };
                if !allowed {
                    let mut state = shared.lock().await;
                    state.counters.connections_rejected += 1;
                    continue;
                }
                let permit = {
                    let mut guard = totals.lock().await;
                    let current = guard.per_peer.get(&peer.ip()).copied().unwrap_or(0);
                    if current >= MAX_PEERS_PER_ROOM || guard.total >= MAX_CONNS_PER_ROOM {
                        false
                    } else {
                        *guard.per_peer.entry(peer.ip()).or_insert(0) += 1;
                        guard.total += 1;
                        true
                    }
                };
                if !permit {
                    let mut state = shared.lock().await;
                    state.counters.connections_rejected += 1;
                    continue;
                }
                let totals = Arc::clone(&totals);
                let target = target_for_task.clone();
                let mut kick_rx = accept_conn_kick.subscribe();
                let peer_ip = peer.ip();
                tokio::spawn(async move {
                    if let Ok(mut upstream) = TcpStream::connect(&target).await {
                        let _ = tokio::select! {
                            result = copy_bidirectional(&mut inbound, &mut upstream) => result,
                            _ = kick_rx.recv() => {
                                Ok((0, 0))
                            }
                        };
                    }
                    let mut guard = totals.lock().await;
                    if let Some(entry) = guard.per_peer.get_mut(&peer_ip) {
                        *entry = entry.saturating_sub(1);
                    }
                    guard.total = guard.total.saturating_sub(1);
                });
            }
        });
        let mut room = RoomRecord {
            space_id: space_id.clone(),
            host_device: host_device.clone(),
            room_id: room_id.clone(),
            source: "manual".to_owned(),
            forward_port,
            game_port,
            motd: motd.clone(),
            expires_at_ms: now_ms() + ADV_TTL_MS,
            state: "advertising".to_owned(),
            local: true,
            local_address: Some(probe_target),
            host_vip: Some(initial_vip),
            seq: 0,
            accept_shutdown: Some(shutdown_tx),
            accept_task: Some(accept_task),
            adv_task: None,
            proxies: Vec::new(),
            conn_kick,
        };
        let key = (space_id.clone(), room_id.clone());
        if let Err(error) = attach_local_proxy(&self.state, &mut state, &mut room, now_ms()).await {
            room.stop_tasks();
            return Err(code_error("host_forward_failed", error));
        }
        let adv_task = spawn_host_advertiser(&self.state, space_id.clone(), room_id.clone());
        room.adv_task = adv_task;
        let room_json = room_to_json(&room);
        state.rooms.insert(key, room);
        state.active_publish_space = Some(space_id.clone());
        drop(state);
        reconcile_space(&self.state, &space_id).await;
        Ok(json!({
            "success": true,
            "room": room_json,
        }))
    }

    async fn cmd_withdraw_room(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let space_id = body
            .get("space_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|sid| !sid.is_empty())
            .ok_or_else(|| bad_request("space_id is required"))?
            .to_owned();
        let room_id = body
            .get("room_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|rid| !rid.is_empty())
            .ok_or_else(|| bad_request("room_id is required"))?
            .to_owned();
        let mut state = self.state.lock().await;
        let key = (space_id.clone(), room_id.clone());
        let removed = state.rooms.get(&key).map(|room| {
            (
                room.local,
                room.host_device.clone(),
                room.forward_port,
                room.motd.clone(),
                room.host_vip,
                room.seq,
            )
        });
        if removed.is_none() {
            return Ok(json!({ "success": true, "withdrawn": false }));
        }
        let existing_udp = state.udp_sockets.get(&space_id).cloned();
        let _ = remove_room(&mut state, &key);
        if let Some((true, host_device, forward_port, motd, Some(vip), seq)) = removed {
            // Best-effort immediate revocation datagram reusing the space UDP socket when available.
            let peers: Vec<Ipv4Addr> = state
                .spaces
                .get(&space_id)
                .map(|snapshot| snapshot.allowed_peer_vips.clone())
                .unwrap_or_default();
            let revoke = AdvPacket {
                v: 1,
                kind: "lan_adv".to_owned(),
                space_id: space_id.clone(),
                room_id,
                host_device,
                seq: seq.wrapping_add(1),
                game: "minecraft".to_owned(),
                motd,
                forward_port,
                ttl_ms: ADV_TTL_MS,
                revoked: true,
            };
            if let Ok(bytes) = serde_json::to_vec(&revoke) {
                tokio::spawn(async move {
                    if let Some(socket) = existing_udp {
                        for peer in peers {
                            let _ = socket
                                .send_to(&bytes, SocketAddr::from((peer, LAN_UDP_PORT)))
                                .await;
                        }
                    } else if let Ok(socket) = bind_vip_udp(vip, 0).await {
                        for peer in peers {
                            let _ = socket
                                .send_to(&bytes, SocketAddr::from((peer, LAN_UDP_PORT)))
                                .await;
                        }
                    }
                });
            }
        }
        Ok(json!({ "success": true, "withdrawn": true }))
    }

    async fn cmd_get_status(&self, body: &Value) -> Result<Value, (&'static str, String)> {
        let filter_space = body
            .get("space_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|sid| !sid.is_empty())
            .map(str::to_owned);
        let mut state = self.state.lock().await;
        prune_expired(&mut state, now_ms());
        let settings: Vec<LocalSettings> = state
            .settings
            .values()
            .filter(|settings| {
                filter_space
                    .as_deref()
                    .is_none_or(|sid| settings.space_id == sid)
            })
            .cloned()
            .collect();
        let settings_json: HashMap<String, Value> = settings
            .into_iter()
            .map(|item| (item.space_id.clone(), settings_to_json(&item)))
            .collect();
        let rooms: Vec<Value> = state
            .rooms
            .values()
            .filter(|room| {
                filter_space
                    .as_deref()
                    .is_none_or(|sid| room.space_id == sid)
            })
            .map(room_to_json)
            .collect();
        let interfaces: Vec<Value> = state
            .interfaces
            .iter()
            .cloned()
            .map(|mut entry| {
                if let Some(obj) = entry.as_object_mut() {
                    obj.entry("multicast_joined".to_owned())
                        .or_insert(json!(false));
                    obj.entry("loopback_seen".to_owned())
                        .or_insert(json!(false));
                    obj.entry("last_error".to_owned()).or_insert(json!(null));
                }
                entry
            })
            .collect();
        Ok(json!({
            "success": true,
            "local_settings": settings_json,
            "interfaces": interfaces,
            "rooms": rooms,
            "counters": {
                "adv_sent": state.counters.adv_sent,
                "adv_received": state.counters.adv_received,
                "malformed": state.counters.malformed,
                "duplicate_seq": state.counters.duplicate_seq,
                "rate_dropped": state.counters.rate_dropped,
                "echo_dropped": state.counters.echo_dropped,
                "rooms_evicted": state.counters.rooms_evicted,
                "proxies_opened": state.counters.proxies_opened,
                "proxies_closed": state.counters.proxies_closed,
                "connections_rejected": state.counters.connections_rejected,
            },
            "last_error": state.last_error,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn snapshot(space_id: &str) -> SpaceSnapshot {
        SpaceSnapshot {
            space_id: space_id.to_owned(),
            local_vip: Some(Ipv4Addr::new(100, 64, 1, 2)),
            lan_discovery_enabled: true,
            conflicted: false,
            tun_effective: true,
            allowed_peer_vips: vec![Ipv4Addr::new(100, 64, 1, 3)],
            host_devices: HashMap::from([("peer-device".to_owned(), Ipv4Addr::new(100, 64, 1, 3))]),
        }
    }

    fn settings(space_id: &str, receive_enabled: bool, publish_host: bool) -> LocalSettings {
        LocalSettings {
            space_id: space_id.to_owned(),
            receive_enabled,
            publish_host,
            interface_ipv4: Some(Ipv4Addr::new(192, 168, 1, 20)),
            interface_prefix_len: 24,
            announce_scope: "loopback".to_owned(),
            lan_share_to_subnet: false,
            host_device: "local-device".to_owned(),
        }
    }

    #[test]
    fn receive_and_publish_are_independent_and_require_policy_snapshot() {
        let mut state = GatewayState::default();
        state
            .spaces
            .insert("space-a".to_owned(), snapshot("space-a"));
        state
            .settings
            .insert("space-a".to_owned(), settings("space-a", false, true));
        assert!(!receive_allowed(&state, "space-a"));
        assert!(publish_allowed(&state, "space-a"));
        assert!(effective_space(&state, "space-a"));

        state
            .settings
            .insert("space-a".to_owned(), settings("space-a", true, false));
        assert!(receive_allowed(&state, "space-a"));
        assert!(!publish_allowed(&state, "space-a"));

        state.spaces.get_mut("space-a").unwrap().tun_effective = false;
        assert!(!receive_allowed(&state, "space-a"));
        assert!(!publish_allowed(&state, "space-a"));
        assert!(!effective_space(&state, "space-a"));

        let restored = state.spaces.get_mut("space-a").unwrap();
        restored.tun_effective = true;
        restored.conflicted = true;
        assert!(!receive_allowed(&state, "space-a"));
        assert!(!publish_allowed(&state, "space-a"));
        assert!(!space_policy_ready(&state, "space-a"));
    }

    #[test]
    fn advertisements_cannot_touch_local_or_other_hosts_rooms() {
        assert!(!advertisement_owns_existing_room(true, "owner", "owner"));
        assert!(advertisement_owns_existing_room(false, "owner", "owner"));
        assert!(!advertisement_owns_existing_room(false, "owner", "other"));
    }

    #[test]
    fn sanitized_motd_keeps_echo_tag_inside_parser_limit() {
        let raw = format!(
            "{}[/MOTD][MOTD][AD]9[/AD]\n{}",
            "房间".repeat(30),
            "x".repeat(100)
        );
        let clean = sanitize_motd(&raw);
        assert!(clean.chars().count() <= MAX_MOTD_CHARS);
        assert!(!clean.contains("[MOTD]"));
        assert!(!clean.contains("[/MOTD]"));
        assert!(!clean.contains("[AD]"));
        assert!(!clean.contains('\n'));

        let tag = "cubby-1234abcd";
        let payload = format!("[MOTD]{clean} {tag}[/MOTD][AD]25565[/AD]");
        let (motd, port) =
            parse_mc_lan_packet(payload.as_bytes()).expect("parse synthetic payload");
        assert!(motd.contains(tag), "parsed motd was {motd:?}");
        assert!(is_echo_packet(
            &HashSet::from([(25565, tag.to_owned())]),
            port,
            &motd
        ));
    }

    #[test]
    fn sequence_marks_survive_removal_until_ttl_and_stay_bounded() {
        let mut state = GatewayState::default();
        let key = ("space-a".to_owned(), "peer".to_owned(), "room".to_owned());
        state.last_seq.insert(
            key.clone(),
            SeqMark {
                seq: 9,
                seen_at_ms: 1_000,
            },
        );
        prune_seq_marks(&mut state, 1_000 + SEQ_MARK_TTL_MS);
        assert_eq!(state.last_seq.get(&key).map(|mark| mark.seq), Some(9));
        prune_seq_marks(&mut state, 1_000 + SEQ_MARK_TTL_MS + 1);
        assert!(state.last_seq.is_empty());

        let now = 5_000;
        for index in 0..(MAX_SEQ_MARKS + 32) {
            state.last_seq.insert(
                (
                    "space-a".to_owned(),
                    "peer".to_owned(),
                    format!("room-{index}"),
                ),
                SeqMark {
                    seq: 1,
                    seen_at_ms: now + index as u64,
                },
            );
        }
        prune_seq_marks(&mut state, now + MAX_SEQ_MARKS as u64 + 32);
        assert!(state.last_seq.len() <= MAX_SEQ_MARKS);
    }
}
