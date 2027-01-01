use std::fmt;
use std::io;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, SocketAddrV6};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use async_trait::async_trait;
use boringtun::noise::handshake::parse_handshake_anon;
use boringtun::noise::{Packet, Tunn, TunnResult};
use boringtun::x25519::{PublicKey, StaticSecret};
use socket2::{Domain, Protocol, Socket, Type};
use tokio::net::UdpSocket;
use tokio::sync::{mpsc, oneshot};

use crate::config::{ConfigError, Ipv4Cidr, TunnelConfig};
use crate::ipc::{TunnelStatus, VirtualSpaceStatus};
use crate::peer_table::PeerTable;

const BUFFER_SIZE: usize = 70_000;
const TIMER_TICK_INTERVAL: Duration = Duration::from_millis(250);
const MAX_FLUSH_PACKETS: usize = 256;

#[derive(Debug)]
pub enum EngineError {
    Config(ConfigError),
    Io(io::Error),
    Stopped,
}

impl fmt::Display for EngineError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Config(error) => write!(f, "configuration error: {error}"),
            Self::Io(error) => write!(f, "network I/O error: {error}"),
            Self::Stopped => f.write_str("tunnel engine is stopped"),
        }
    }
}

impl std::error::Error for EngineError {}

impl From<ConfigError> for EngineError {
    fn from(error: ConfigError) -> Self {
        Self::Config(error)
    }
}

impl From<io::Error> for EngineError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

#[async_trait]
pub trait PacketIo: Send + Sync {
    async fn recv_packet(&self) -> io::Result<Vec<u8>>;
    async fn send_packet(&self, packet: &[u8]) -> io::Result<()>;
}

pub struct MemoryPacketIo {
    inbound: tokio::sync::Mutex<mpsc::UnboundedReceiver<Vec<u8>>>,
    outbound: mpsc::UnboundedSender<Vec<u8>>,
}

pub struct MemoryPacketIoHandle {
    inbound: mpsc::UnboundedSender<Vec<u8>>,
    outbound: mpsc::UnboundedReceiver<Vec<u8>>,
}

impl MemoryPacketIo {
    pub fn pair() -> (Self, MemoryPacketIoHandle) {
        let (inbound_tx, inbound_rx) = mpsc::unbounded_channel();
        let (outbound_tx, outbound_rx) = mpsc::unbounded_channel();
        (
            Self {
                inbound: tokio::sync::Mutex::new(inbound_rx),
                outbound: outbound_tx,
            },
            MemoryPacketIoHandle {
                inbound: inbound_tx,
                outbound: outbound_rx,
            },
        )
    }
}

impl MemoryPacketIoHandle {
    pub fn inject(&self, packet: Vec<u8>) -> io::Result<()> {
        self.inbound.send(packet).map_err(|_| {
            io::Error::new(
                io::ErrorKind::BrokenPipe,
                "packet io receiver channel closed",
            )
        })
    }

    pub async fn recv(&mut self) -> Option<Vec<u8>> {
        self.outbound.recv().await
    }
}

#[async_trait]
impl PacketIo for MemoryPacketIo {
    async fn recv_packet(&self) -> io::Result<Vec<u8>> {
        let mut inbound = self.inbound.lock().await;
        inbound.recv().await.ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "packet io inbound channel closed",
            )
        })
    }

    async fn send_packet(&self, packet: &[u8]) -> io::Result<()> {
        self.outbound.send(packet.to_vec()).map_err(|_| {
            io::Error::new(
                io::ErrorKind::BrokenPipe,
                "packet io outbound channel closed",
            )
        })
    }
}

#[derive(Debug, Default, Clone, Copy)]
pub struct NullPacketIo;

#[async_trait]
impl PacketIo for NullPacketIo {
    async fn recv_packet(&self) -> io::Result<Vec<u8>> {
        std::future::pending::<io::Result<Vec<u8>>>().await
    }

    async fn send_packet(&self, _packet: &[u8]) -> io::Result<()> {
        Ok(())
    }
}

enum EngineCommand {
    Reconcile(Box<TunnelConfig>, oneshot::Sender<Result<(), EngineError>>),
    Status(oneshot::Sender<TunnelStatus>),
    Stop(oneshot::Sender<()>),
}

enum EngineEvent {
    Packet(io::Result<Vec<u8>>),
    Udp(io::Result<(usize, SocketAddr)>),
    Command(Option<EngineCommand>),
    Timer,
}

#[derive(Clone)]
pub struct EngineHandle {
    tx: mpsc::Sender<EngineCommand>,
    local_addr: SocketAddr,
}

impl EngineHandle {
    pub fn local_addr(&self) -> SocketAddr {
        self.local_addr
    }

    pub async fn reconcile(&self, config: TunnelConfig) -> Result<(), EngineError> {
        let (reply_tx, reply_rx) = oneshot::channel();
        self.tx
            .send(EngineCommand::Reconcile(Box::new(config), reply_tx))
            .await
            .map_err(|_| EngineError::Stopped)?;
        reply_rx.await.map_err(|_| EngineError::Stopped)?
    }

    pub async fn apply_config(&self, config: TunnelConfig) -> Result<(), EngineError> {
        self.reconcile(config).await
    }

    pub async fn status(&self) -> Result<TunnelStatus, EngineError> {
        let (reply_tx, reply_rx) = oneshot::channel();
        self.tx
            .send(EngineCommand::Status(reply_tx))
            .await
            .map_err(|_| EngineError::Stopped)?;
        reply_rx.await.map_err(|_| EngineError::Stopped)
    }

    pub async fn stop(&self) -> Result<(), EngineError> {
        let (reply_tx, reply_rx) = oneshot::channel();
        self.tx
            .send(EngineCommand::Stop(reply_tx))
            .await
            .map_err(|_| EngineError::Stopped)?;
        reply_rx.await.map_err(|_| EngineError::Stopped)
    }
}

pub struct TunnelEngine {
    config: TunnelConfig,
    socket: UdpSocket,
    is_dual_stack_v6: bool,
    peer_table: PeerTable,
    packet_io: Box<dyn PacketIo>,
    commands_tx: mpsc::Sender<EngineCommand>,
    commands_rx: mpsc::Receiver<EngineCommand>,
    static_secret: StaticSecret,
    static_public: PublicKey,
    local_addr: SocketAddr,
}

impl TunnelEngine {
    pub async fn bind(
        config: TunnelConfig,
        packet_io: Box<dyn PacketIo>,
    ) -> Result<Self, EngineError> {
        config.validate()?;
        let private_key = config.private_key_bytes()?;
        let static_secret = StaticSecret::from(private_key);
        let static_public = PublicKey::from(&static_secret);
        let mut peer_table = PeerTable::new();
        peer_table.reconcile(&private_key, &config.peers)?;
        let (socket, is_dual_stack_v6) = bind_udp_socket(config.listen_port).await?;
        let local_addr = socket.local_addr()?;
        let (commands_tx, commands_rx) = mpsc::channel(64);
        Ok(Self {
            config,
            socket,
            is_dual_stack_v6,
            peer_table,
            packet_io,
            commands_tx,
            commands_rx,
            static_secret,
            static_public,
            local_addr,
        })
    }

    pub fn local_addr(&self) -> SocketAddr {
        self.local_addr
    }

    pub fn handle(&self) -> EngineHandle {
        EngineHandle {
            tx: self.commands_tx.clone(),
            local_addr: self.local_addr,
        }
    }

    pub async fn run(self) {
        let TunnelEngine {
            mut config,
            socket,
            is_dual_stack_v6,
            mut peer_table,
            packet_io,
            mut commands_rx,
            mut static_secret,
            mut static_public,
            ..
        } = self;
        let mut udp_buf = vec![0u8; BUFFER_SIZE];
        let mut send_errors = AtomicU64::new(0);
        let mut applied_config_id: u64 = 1;
        let mut ticker = tokio::time::interval(TIMER_TICK_INTERVAL);
        ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        'engine: loop {
            let event = tokio::select! {
                packet = packet_io.recv_packet() => EngineEvent::Packet(packet),
                received = socket.recv_from(&mut udp_buf) => EngineEvent::Udp(received),
                command = commands_rx.recv() => EngineEvent::Command(command),
                _ = ticker.tick() => EngineEvent::Timer,
            };
            match event {
                EngineEvent::Packet(Ok(packet)) => {
                    let mut plane = DataPlane {
                        socket: &socket,
                        peer_table: &mut peer_table,
                        packet_io: packet_io.as_ref(),
                        static_secret: &static_secret,
                        static_public: &static_public,
                        config: &config,
                        is_dual_stack_v6,
                        send_errors: &mut send_errors,
                    };
                    plane.handle_outbound(&packet).await;
                }
                EngineEvent::Packet(Err(_)) => break 'engine,
                EngineEvent::Udp(Ok((len, src_addr))) => {
                    let datagram = udp_buf[..len].to_vec();
                    let src_addr = normalize_source(src_addr);
                    let mut plane = DataPlane {
                        socket: &socket,
                        peer_table: &mut peer_table,
                        packet_io: packet_io.as_ref(),
                        static_secret: &static_secret,
                        static_public: &static_public,
                        config: &config,
                        is_dual_stack_v6,
                        send_errors: &mut send_errors,
                    };
                    plane.handle_udp(&datagram, src_addr).await;
                }
                EngineEvent::Udp(Err(_)) => {}
                EngineEvent::Timer => {
                    let mut plane = DataPlane {
                        socket: &socket,
                        peer_table: &mut peer_table,
                        packet_io: packet_io.as_ref(),
                        static_secret: &static_secret,
                        static_public: &static_public,
                        config: &config,
                        is_dual_stack_v6,
                        send_errors: &mut send_errors,
                    };
                    plane.process_timers().await;
                }
                EngineEvent::Command(Some(EngineCommand::Reconcile(new_config, reply))) => {
                    let result = apply_reconcile(
                        new_config.as_ref(),
                        &mut config,
                        &mut peer_table,
                        &mut static_secret,
                        &mut static_public,
                    );
                    if result.is_ok() {
                        applied_config_id += 1;
                    }
                    let _ = reply.send(result);
                }
                EngineEvent::Command(Some(EngineCommand::Status(reply))) => {
                    let status = build_status(&config, &peer_table, &socket, applied_config_id);
                    let _ = reply.send(status);
                }
                EngineEvent::Command(Some(EngineCommand::Stop(reply))) => {
                    let _ = reply.send(());
                    break 'engine;
                }
                EngineEvent::Command(None) => break 'engine,
            }
        }
    }
}

fn create_dual_stack_socket(listen_port: u16) -> io::Result<std::net::UdpSocket> {
    let socket = Socket::new(Domain::IPV6, Type::DGRAM, Some(Protocol::UDP))?;
    socket.set_only_v6(false)?;
    socket.set_nonblocking(true)?;
    let addr = SocketAddr::new(IpAddr::V6(Ipv6Addr::UNSPECIFIED), listen_port);
    socket.bind(&addr.into())?;
    Ok(socket.into())
}

fn ipv6_unavailable(error: &io::Error) -> bool {
    if matches!(
        error.kind(),
        io::ErrorKind::AddrNotAvailable | io::ErrorKind::Unsupported
    ) {
        return true;
    }
    // ErrorKind may be Uncategorized for platform-specific socket errors.
    #[cfg(windows)]
    {
        matches!(error.raw_os_error(), Some(10042 | 10047 | 10049))
    }
    #[cfg(target_os = "linux")]
    {
        matches!(error.raw_os_error(), Some(93 | 97 | 99))
    }
    #[cfg(not(any(windows, target_os = "linux")))]
    {
        false
    }
}

async fn bind_udp_socket(listen_port: u16) -> io::Result<(UdpSocket, bool)> {
    match create_dual_stack_socket(listen_port) {
        Ok(std_socket) => {
            let socket = UdpSocket::from_std(std_socket)?;
            Ok((socket, true))
        }
        Err(error) if ipv6_unavailable(&error) => {
            let bind_addr = SocketAddr::from((Ipv4Addr::UNSPECIFIED, listen_port));
            let socket = UdpSocket::bind(bind_addr).await?;
            Ok((socket, false))
        }
        Err(error) => Err(error),
    }
}

fn normalize_source(addr: SocketAddr) -> SocketAddr {
    match addr {
        SocketAddr::V6(v6) => match v6.ip().to_ipv4_mapped() {
            Some(ip) => SocketAddr::new(IpAddr::V4(ip), v6.port()),
            None => addr,
        },
        SocketAddr::V4(_) => addr,
    }
}

fn apply_reconcile(
    new_config: &TunnelConfig,
    config: &mut TunnelConfig,
    peer_table: &mut PeerTable,
    static_secret: &mut StaticSecret,
    static_public: &mut PublicKey,
) -> Result<(), EngineError> {
    new_config.validate()?;
    let private_key = new_config.private_key_bytes()?;
    let new_secret = StaticSecret::from(private_key);
    let new_public = PublicKey::from(&new_secret);
    peer_table.reconcile(&private_key, &new_config.peers)?;
    *static_secret = new_secret;
    *static_public = new_public;
    *config = new_config.clone();
    Ok(())
}

fn build_status(
    config: &TunnelConfig,
    peer_table: &PeerTable,
    socket: &UdpSocket,
    applied_config_id: u64,
) -> TunnelStatus {
    let listen_port = socket
        .local_addr()
        .map(|addr| addr.port())
        .unwrap_or(config.listen_port);
    let peers = peer_table.stats();
    let data_plane_pq = !peers.is_empty() && peers.iter().all(|p| p.pq_psk_active);
    let virtual_spaces: Vec<VirtualSpaceStatus> = config
        .virtual_spaces
        .iter()
        .map(|space| VirtualSpaceStatus {
            space_id: space.space_id.clone(),
            subnet: space.subnet.clone(),
            local_vip: space.local_vip,
            enabled: space.enabled,
            address_present: space.enabled,
            forwarding_active: space.enabled && space.hub_forwarding,
        })
        .collect();
    let primary_vip = config
        .enabled_virtual_spaces()
        .first()
        .map(|s| s.local_vip)
        .unwrap_or(config.virtual_ip);
    TunnelStatus {
        running: true,
        degraded: false,
        data_plane_pq,
        applied_config_id,
        interface_name: config.interface_name.clone(),
        virtual_ip: primary_vip,
        prefix_len: config.prefix_len,
        mtu: config.mtu,
        listen_port,
        enable_forward: config.enable_forward
            || config
                .virtual_spaces
                .iter()
                .any(|s| s.enabled && s.hub_forwarding),
        virtual_spaces,
        peers,
    }
}

enum DecapOutcome {
    Done,
    Error,
    WriteToNetwork(Vec<u8>),
    WriteToTunnelV4(Vec<u8>, Ipv4Addr),
    WriteToTunnelV6,
}

struct DataPlane<'a> {
    socket: &'a UdpSocket,
    peer_table: &'a mut PeerTable,
    packet_io: &'a dyn PacketIo,
    static_secret: &'a StaticSecret,
    static_public: &'a PublicKey,
    config: &'a TunnelConfig,
    is_dual_stack_v6: bool,
    send_errors: &'a AtomicU64,
}

impl DataPlane<'_> {
    fn normalize_target(&self, addr: SocketAddr) -> SocketAddr {
        if !self.is_dual_stack_v6 {
            return addr;
        }
        match addr {
            SocketAddr::V4(v4) => {
                let mapped = v4.ip().to_ipv6_mapped();
                SocketAddr::V6(SocketAddrV6::new(mapped, v4.port(), 0, 0))
            }
            SocketAddr::V6(_) => addr,
        }
    }

    async fn send_datagram(&self, data: &[u8], endpoint: SocketAddr) -> bool {
        let target = self.normalize_target(endpoint);
        match self.socket.send_to(data, target).await {
            Ok(_) => true,
            Err(error) => {
                let failures = self.send_errors.fetch_add(1, Ordering::Relaxed) + 1;
                if failures <= 3 || failures.is_power_of_two() {
                    eprintln!("cubby-netd engine: UDP send failed ({failures} total): {error}");
                }
                false
            }
        }
    }

    async fn handle_outbound(&mut self, packet: &[u8]) {
        let Some((src_ip, dst_ip)) = ipv4_endpoints(packet) else {
            return;
        };
        let key = if self.config.is_v3() {
            // Strict same-space outbound isolation: both source and destination IPv4 must
            // belong to the same enabled virtual space.
            let Some(space) = self.config.enabled_virtual_spaces().into_iter().find(|s| {
                Ipv4Cidr::parse(&s.subnet)
                    .ok()
                    .is_some_and(|cidr| cidr.contains(dst_ip) && cidr.contains(src_ip))
            }) else {
                return;
            };
            if dst_ip == space.local_vip {
                return;
            }
            self.peer_table.key_for_space_ip(&space.space_id, dst_ip)
        } else {
            self.peer_table.key_for_ip(dst_ip)
        };
        let Some(key) = key else {
            return;
        };
        let (endpoint, outbound) = {
            let Some(peer) = self.peer_table.peer_mut(&key) else {
                return;
            };
            let mut buffer = vec![0u8; BUFFER_SIZE];
            let result = peer.tunn.encapsulate(packet, &mut buffer);
            let outbound = match result {
                TunnResult::WriteToNetwork(data) => Some(data.to_vec()),
                _ => None,
            };
            (peer.endpoint, outbound)
        };
        if let (Some(endpoint), Some(data)) = (endpoint, outbound) {
            let _ = self.send_datagram(&data, endpoint).await;
        }
    }

    async fn handle_udp(&mut self, datagram: &[u8], src_addr: SocketAddr) {
        self.peer_table.expire_retiring(Instant::now());
        let (key, receiver_prefix, is_data_packet) = {
            let packet = match Tunn::parse_incoming_packet(datagram) {
                Ok(packet) => packet,
                Err(_) => return,
            };
            match &packet {
                Packet::HandshakeInit(init) => {
                    let found =
                        match parse_handshake_anon(self.static_secret, self.static_public, init) {
                            Ok(half) => {
                                let public_key = half.peer_static_public;
                                self.peer_table
                                    .contains_public_key(&public_key)
                                    .then_some(public_key)
                            }
                            Err(_) => None,
                        };
                    (found, None, false)
                }
                Packet::HandshakeResponse(response) => (
                    self.peer_table.key_by_sender_index(response.receiver_idx),
                    Some(response.receiver_idx >> 8),
                    false,
                ),
                Packet::PacketCookieReply(reply) => (
                    self.peer_table.key_by_sender_index(reply.receiver_idx),
                    Some(reply.receiver_idx >> 8),
                    false,
                ),
                Packet::PacketData(data) => (
                    self.peer_table.key_by_sender_index(data.receiver_idx),
                    Some(data.receiver_idx >> 8),
                    true,
                ),
            }
        };
        let Some(key) = key else {
            return;
        };

        match self.decapsulate(&key, receiver_prefix, is_data_packet, datagram, src_addr) {
            DecapOutcome::Error | DecapOutcome::WriteToTunnelV6 => {}
            DecapOutcome::Done => {
                if let Some(peer) = self.peer_table.peer_mut(&key) {
                    peer.endpoint = Some(src_addr);
                }
            }
            DecapOutcome::WriteToNetwork(reply) => {
                if let Some(peer) = self.peer_table.peer_mut(&key) {
                    peer.endpoint = Some(src_addr);
                }
                let _ = self.send_datagram(&reply, src_addr).await;
                self.flush_queued(&key, src_addr).await;
            }
            DecapOutcome::WriteToTunnelV4(packet, source_ip) => {
                let Some((_pkt_src, dst_ip)) = ipv4_endpoints(&packet) else {
                    return;
                };
                if self.config.is_v3() {
                    let matched_space_id = self
                        .peer_table
                        .peer(&key)
                        .and_then(|peer| peer.matching_space_for_source_ip(source_ip))
                        .map(str::to_owned);
                    let Some(space_id) = matched_space_id else {
                        return;
                    };
                    let Some(space) = self
                        .config
                        .enabled_virtual_spaces()
                        .into_iter()
                        .find(|s| s.space_id == space_id)
                    else {
                        return;
                    };
                    let Ok(space_cidr) = Ipv4Cidr::parse(&space.subnet) else {
                        return;
                    };
                    // Cross-space isolation: drop immediately if dst_ip leaves `space_id`'s /24!
                    if !space_cidr.contains(dst_ip) {
                        return;
                    }
                    if let Some(peer) = self.peer_table.peer_mut(&key) {
                        peer.endpoint = Some(src_addr);
                    }
                    if dst_ip == space.local_vip {
                        let _ = self.packet_io.send_packet(&packet).await;
                    } else if space.hub_forwarding {
                        self.forward_packet_in_space(&key, &space_id, dst_ip, &packet)
                            .await;
                    }
                } else {
                    let allowed = self
                        .peer_table
                        .peer(&key)
                        .is_some_and(|peer| peer.allows_ip(source_ip));
                    if !allowed {
                        return;
                    }
                    if let Some(peer) = self.peer_table.peer_mut(&key) {
                        peer.endpoint = Some(src_addr);
                    }
                    if dst_ip == self.config.virtual_ip {
                        let _ = self.packet_io.send_packet(&packet).await;
                    } else if self.config.enable_forward {
                        self.forward_packet(&key, dst_ip, &packet).await;
                    }
                }
            }
        }
    }

    fn decapsulate(
        &mut self,
        key: &[u8; 32],
        receiver_prefix: Option<u32>,
        is_data_packet: bool,
        datagram: &[u8],
        src_addr: SocketAddr,
    ) -> DecapOutcome {
        let Some(peer) = self.peer_table.peer_mut(key) else {
            return DecapOutcome::Error;
        };
        let mut buffer = vec![0u8; BUFFER_SIZE];
        // Dual-Tunn 30s grace period: decrypt in-flight transport data packets addressed
        // to the retiring `Tunn` instance without initiating new handshakes on it.
        if is_data_packet {
            if let Some(retiring) = peer.retiring.as_mut() {
                if receiver_prefix == Some(retiring.index) {
                    return match retiring.tunn.decapsulate(
                        Some(src_addr.ip()),
                        datagram,
                        &mut buffer,
                    ) {
                        TunnResult::Done => DecapOutcome::Done,
                        TunnResult::WriteToTunnelV4(data, addr) => {
                            DecapOutcome::WriteToTunnelV4(data.to_vec(), addr)
                        }
                        TunnResult::WriteToTunnelV6(_, _) => DecapOutcome::WriteToTunnelV6,
                        TunnResult::Err(_) | TunnResult::WriteToNetwork(_) => DecapOutcome::Error,
                    };
                }
            }
        }
        match peer
            .tunn
            .decapsulate(Some(src_addr.ip()), datagram, &mut buffer)
        {
            TunnResult::Done => DecapOutcome::Done,
            TunnResult::Err(_) => DecapOutcome::Error,
            TunnResult::WriteToNetwork(data) => DecapOutcome::WriteToNetwork(data.to_vec()),
            TunnResult::WriteToTunnelV4(data, addr) => {
                DecapOutcome::WriteToTunnelV4(data.to_vec(), addr)
            }
            TunnResult::WriteToTunnelV6(_, _) => DecapOutcome::WriteToTunnelV6,
        }
    }

    async fn flush_queued(&mut self, key: &[u8; 32], fallback: SocketAddr) {
        for _ in 0..MAX_FLUSH_PACKETS {
            let next = {
                let Some(peer) = self.peer_table.peer_mut(key) else {
                    break;
                };
                let mut buffer = vec![0u8; BUFFER_SIZE];
                match peer.tunn.decapsulate(None, &[], &mut buffer) {
                    TunnResult::WriteToNetwork(data) => Some(data.to_vec()),
                    _ => None,
                }
            };
            let Some(data) = next else {
                break;
            };
            let endpoint = self
                .peer_table
                .peer(key)
                .and_then(|peer| peer.endpoint)
                .unwrap_or(fallback);
            if !self.send_datagram(&data, endpoint).await {
                break;
            }
        }
    }

    async fn forward_packet(&mut self, source_key: &[u8; 32], dst_ip: Ipv4Addr, packet: &[u8]) {
        let Some(dst_key) = self.peer_table.key_for_ip(dst_ip) else {
            return;
        };
        if dst_key == *source_key {
            return;
        }
        let (endpoint, outbound) = {
            let Some(peer) = self.peer_table.peer_mut(&dst_key) else {
                return;
            };
            let mut buffer = vec![0u8; BUFFER_SIZE];
            let result = peer.tunn.encapsulate(packet, &mut buffer);
            let outbound = match result {
                TunnResult::WriteToNetwork(data) => Some(data.to_vec()),
                _ => None,
            };
            (peer.endpoint, outbound)
        };
        if let (Some(endpoint), Some(data)) = (endpoint, outbound) {
            let _ = self.send_datagram(&data, endpoint).await;
        }
    }

    async fn forward_packet_in_space(
        &mut self,
        source_key: &[u8; 32],
        space_id: &str,
        dst_ip: Ipv4Addr,
        packet: &[u8],
    ) {
        let Some(dst_key) = self.peer_table.key_for_space_ip(space_id, dst_ip) else {
            return;
        };
        if dst_key == *source_key {
            return;
        }
        let (endpoint, outbound) = {
            let Some(peer) = self.peer_table.peer_mut(&dst_key) else {
                return;
            };
            let mut buffer = vec![0u8; BUFFER_SIZE];
            let result = peer.tunn.encapsulate(packet, &mut buffer);
            let outbound = match result {
                TunnResult::WriteToNetwork(data) => Some(data.to_vec()),
                _ => None,
            };
            (peer.endpoint, outbound)
        };
        if let (Some(endpoint), Some(data)) = (endpoint, outbound) {
            let _ = self.send_datagram(&data, endpoint).await;
        }
    }

    async fn process_timers(&mut self) {
        self.peer_table.expire_retiring(Instant::now());
        let keys = self.peer_table.keys();
        for key in keys {
            let (endpoint, outbound) = {
                let Some(peer) = self.peer_table.peer_mut(&key) else {
                    continue;
                };
                let endpoint = peer.endpoint;
                let mut buffer = vec![0u8; BUFFER_SIZE];
                let result = peer.tunn.update_timers(&mut buffer);
                let outbound = match result {
                    TunnResult::WriteToNetwork(data) => Some(data.to_vec()),
                    _ => None,
                };
                (endpoint, outbound)
            };
            if let (Some(endpoint), Some(data)) = (endpoint, outbound) {
                let _ = self.send_datagram(&data, endpoint).await;
            }
        }
    }
}

fn ipv4_endpoints(packet: &[u8]) -> Option<(Ipv4Addr, Ipv4Addr)> {
    if packet.len() < 20 || packet[0] >> 4 != 4 {
        return None;
    }
    let src: [u8; 4] = packet[12..16].try_into().ok()?;
    let dst: [u8; 4] = packet[16..20].try_into().ok()?;
    Some((Ipv4Addr::from(src), Ipv4Addr::from(dst)))
}
