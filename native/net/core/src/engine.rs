use std::fmt;
use std::io;
use std::net::{Ipv4Addr, SocketAddr};
use std::time::Duration;

use async_trait::async_trait;
use boringtun::noise::handshake::parse_handshake_anon;
use boringtun::noise::{Packet, Tunn, TunnResult};
use boringtun::x25519::{PublicKey, StaticSecret};
use tokio::net::UdpSocket;
use tokio::sync::{mpsc, oneshot};

use crate::config::{ConfigError, TunnelConfig};
use crate::ipc::TunnelStatus;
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
        let bind_addr = SocketAddr::from((Ipv4Addr::new(0, 0, 0, 0), config.listen_port));
        let socket = UdpSocket::bind(bind_addr).await?;
        let local_addr = socket.local_addr()?;
        let (commands_tx, commands_rx) = mpsc::channel(64);
        Ok(Self {
            config,
            socket,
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
            mut peer_table,
            packet_io,
            mut commands_rx,
            mut static_secret,
            mut static_public,
            ..
        } = self;
        let mut udp_buf = vec![0u8; BUFFER_SIZE];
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
                        virtual_ip: config.virtual_ip,
                        enable_forward: config.enable_forward,
                    };
                    plane.handle_outbound(&packet).await;
                }
                EngineEvent::Packet(Err(_)) => break 'engine,
                EngineEvent::Udp(Ok((len, src_addr))) => {
                    let datagram = udp_buf[..len].to_vec();
                    let mut plane = DataPlane {
                        socket: &socket,
                        peer_table: &mut peer_table,
                        packet_io: packet_io.as_ref(),
                        static_secret: &static_secret,
                        static_public: &static_public,
                        virtual_ip: config.virtual_ip,
                        enable_forward: config.enable_forward,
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
                        virtual_ip: config.virtual_ip,
                        enable_forward: config.enable_forward,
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
                    let _ = reply.send(result);
                }
                EngineEvent::Command(Some(EngineCommand::Status(reply))) => {
                    let status = build_status(&config, &peer_table, &socket);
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

fn build_status(config: &TunnelConfig, peer_table: &PeerTable, socket: &UdpSocket) -> TunnelStatus {
    let listen_port = socket
        .local_addr()
        .map(|addr| addr.port())
        .unwrap_or(config.listen_port);
    TunnelStatus {
        running: true,
        interface_name: config.interface_name.clone(),
        virtual_ip: config.virtual_ip,
        prefix_len: config.prefix_len,
        mtu: config.mtu,
        listen_port,
        enable_forward: config.enable_forward,
        peers: peer_table.stats(),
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
    virtual_ip: Ipv4Addr,
    enable_forward: bool,
}

impl DataPlane<'_> {
    async fn handle_outbound(&mut self, packet: &[u8]) {
        let Some(dst_ip) = ipv4_destination(packet) else {
            return;
        };
        let Some(key) = self.peer_table.key_for_ip(dst_ip) else {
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
            let _ = self.socket.send_to(&data, endpoint).await;
        }
    }

    async fn handle_udp(&mut self, datagram: &[u8], src_addr: SocketAddr) {
        let key = {
            let packet = match Tunn::parse_incoming_packet(datagram) {
                Ok(packet) => packet,
                Err(_) => return,
            };
            match &packet {
                Packet::HandshakeInit(init) => {
                    match parse_handshake_anon(self.static_secret, self.static_public, init) {
                        Ok(half) => {
                            let public_key = half.peer_static_public;
                            self.peer_table
                                .contains_public_key(&public_key)
                                .then_some(public_key)
                        }
                        Err(_) => None,
                    }
                }
                Packet::HandshakeResponse(response) => {
                    self.peer_table.key_by_sender_index(response.receiver_idx)
                }
                Packet::PacketCookieReply(reply) => {
                    self.peer_table.key_by_sender_index(reply.receiver_idx)
                }
                Packet::PacketData(data) => self.peer_table.key_by_sender_index(data.receiver_idx),
            }
        };
        let Some(key) = key else {
            return;
        };

        match self.decapsulate(&key, datagram, src_addr) {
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
                let _ = self.socket.send_to(&reply, src_addr).await;
                self.flush_queued(&key, src_addr).await;
            }
            DecapOutcome::WriteToTunnelV4(packet, source_ip) => {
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
                let Some(dst_ip) = ipv4_destination(&packet) else {
                    return;
                };
                if dst_ip == self.virtual_ip {
                    let _ = self.packet_io.send_packet(&packet).await;
                } else if self.enable_forward {
                    self.forward_packet(&key, dst_ip, &packet).await;
                }
            }
        }
    }

    fn decapsulate(
        &mut self,
        key: &[u8; 32],
        datagram: &[u8],
        src_addr: SocketAddr,
    ) -> DecapOutcome {
        let Some(peer) = self.peer_table.peer_mut(key) else {
            return DecapOutcome::Error;
        };
        let mut buffer = vec![0u8; BUFFER_SIZE];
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
            if self.socket.send_to(&data, endpoint).await.is_err() {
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
            let _ = self.socket.send_to(&data, endpoint).await;
        }
    }

    async fn process_timers(&mut self) {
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
                let _ = self.socket.send_to(&data, endpoint).await;
            }
        }
    }
}

fn ipv4_destination(packet: &[u8]) -> Option<Ipv4Addr> {
    if packet.len() < 20 || packet[0] >> 4 != 4 {
        return None;
    }
    let octets: [u8; 4] = packet[16..20].try_into().ok()?;
    Some(Ipv4Addr::from(octets))
}
