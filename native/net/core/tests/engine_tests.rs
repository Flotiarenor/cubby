use std::net::{Ipv4Addr, Ipv6Addr, SocketAddr};
use std::time::Duration;

use base64::prelude::*;
use boringtun::x25519::{PublicKey, StaticSecret};
use cubby_net_core::config::{PeerConfig, TunnelConfig};
use cubby_net_core::engine::{EngineHandle, MemoryPacketIo, MemoryPacketIoHandle, TunnelEngine};
use tokio::task::JoinHandle;
use tokio::time::timeout;

const WAIT: Duration = Duration::from_secs(5);
const QUIET: Duration = Duration::from_millis(500);

fn encoded32(seed: u8) -> String {
    let mut bytes = [0u8; 32];
    for (index, byte) in bytes.iter_mut().enumerate() {
        *byte = seed
            .wrapping_mul(37)
            .wrapping_add((index as u8).wrapping_mul(11))
            .wrapping_add(1);
    }
    BASE64_STANDARD.encode(bytes)
}

fn keypair(seed: u8) -> (String, String) {
    let private_text = encoded32(seed);
    let decoded = BASE64_STANDARD
        .decode(private_text.as_bytes())
        .expect("decode private key");
    let mut private = [0u8; 32];
    private.copy_from_slice(&decoded);
    let secret = StaticSecret::from(private);
    let public = PublicKey::from(&secret);
    (private_text, BASE64_STANDARD.encode(public.to_bytes()))
}

fn base_config(private_key: &str, virtual_ip: Ipv4Addr) -> TunnelConfig {
    TunnelConfig {
        schema: None,
        interface_name: "cubby0".to_owned(),
        private_key: private_key.to_owned(),
        virtual_ip,
        prefix_len: 24,
        mtu: 1420,
        listen_port: 0,
        enable_forward: false,
        virtual_spaces: Vec::new(),
        peers: Vec::new(),
    }
}

fn peer_config(
    device_id: &str,
    public_key: &str,
    endpoint: Option<SocketAddr>,
    allowed_ips: &[&str],
    preshared_key: Option<&str>,
) -> PeerConfig {
    PeerConfig {
        device_id: device_id.to_owned(),
        device_key_fp: None,
        public_key: public_key.to_owned(),
        preshared_key: preshared_key.map(str::to_owned),
        psk_epoch: None,
        endpoint: endpoint.map(|addr| addr.to_string()),
        allowed_ips: allowed_ips.iter().map(|value| (*value).into()).collect(),
        persistent_keepalive_secs: None,
    }
}

fn ipv4_packet(source: Ipv4Addr, destination: Ipv4Addr, payload: &[u8]) -> Vec<u8> {
    let total_len = 20 + payload.len();
    let mut packet = vec![0u8; total_len];
    packet[0] = 0x45;
    packet[2..4].copy_from_slice(&(total_len as u16).to_be_bytes());
    packet[8] = 64;
    packet[9] = 17;
    packet[12..16].copy_from_slice(&source.octets());
    packet[16..20].copy_from_slice(&destination.octets());
    packet[20..].copy_from_slice(payload);
    packet
}

struct TestNode {
    handle: EngineHandle,
    packet_io: MemoryPacketIoHandle,
    task: JoinHandle<()>,
    local_addr: SocketAddr,
}

impl TestNode {
    async fn start(config: TunnelConfig) -> Self {
        let (io, packet_io) = MemoryPacketIo::pair();
        let engine = TunnelEngine::bind(config, Box::new(io))
            .await
            .expect("bind tunnel engine");
        let local_addr = engine.local_addr();
        let handle = engine.handle();
        let task = tokio::spawn(engine.run());
        Self {
            handle,
            packet_io,
            task,
            local_addr,
        }
    }

    fn loopback_addr(&self) -> SocketAddr {
        SocketAddr::from((Ipv4Addr::new(127, 0, 0, 1), self.local_addr.port()))
    }

    fn loopback_v6_addr(&self) -> SocketAddr {
        SocketAddr::from((Ipv6Addr::LOCALHOST, self.local_addr.port()))
    }

    async fn apply(&self, config: TunnelConfig) {
        self.handle.reconcile(config).await.expect("reconcile");
    }

    async fn stop(self) {
        let _ = self.handle.stop().await;
        let _ = self.task.await;
    }
}

#[tokio::test]
async fn two_nodes_handshake_and_exchange_packets() {
    let (private_a, public_a) = keypair(1);
    let (private_b, public_b) = keypair(2);
    let ip_a = Ipv4Addr::new(10, 0, 0, 1);
    let ip_b = Ipv4Addr::new(10, 0, 0, 2);

    let mut config_a = base_config(&private_a, ip_a);
    config_a.peers = vec![peer_config("b", &public_b, None, &["10.0.0.2/32"], None)];
    let mut config_b = base_config(&private_b, ip_b);
    config_b.peers = vec![peer_config("a", &public_a, None, &["10.0.0.1/32"], None)];

    let mut node_a = TestNode::start(config_a.clone()).await;
    let mut node_b = TestNode::start(config_b.clone()).await;
    let addr_a = node_a.loopback_addr();
    let addr_b = node_b.loopback_addr();

    config_a.peers[0].endpoint = Some(addr_b.to_string());
    node_a.apply(config_a).await;
    node_b.apply(config_b).await;

    let packet = ipv4_packet(ip_a, ip_b, b"hello-b");
    node_a
        .packet_io
        .inject(packet.clone())
        .expect("inject packet");
    let received = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("packet");
    assert_eq!(received, packet);

    let reply = ipv4_packet(ip_b, ip_a, b"hello-a");
    node_b
        .packet_io
        .inject(reply.clone())
        .expect("inject reply");
    let received = timeout(WAIT, node_a.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("reply");
    assert_eq!(received, reply);

    let status_a = node_a.handle.status().await.expect("status a");
    assert!(status_a.running);
    assert_eq!(status_a.listen_port, addr_a.port());
    assert_eq!(status_a.peers.len(), 1);
    assert_eq!(
        status_a.peers[0].endpoint.as_deref(),
        Some(addr_b.to_string().as_str())
    );
    assert!(status_a.peers[0].rx_bytes > 0);
    assert!(status_a.peers[0].tx_bytes > 0);
    assert!(status_a.peers[0].last_handshake_unix.is_some());

    let status_b = node_b.handle.status().await.expect("status b");
    assert_eq!(
        status_b.peers[0].endpoint.as_deref(),
        Some(addr_a.to_string().as_str())
    );

    let mut updated = base_config(&private_a, ip_a);
    updated.peers = vec![peer_config(
        "b",
        &public_b,
        Some(addr_b),
        &["10.0.0.0/24"],
        None,
    )];
    node_a.apply(updated).await;
    let after_reconcile = ipv4_packet(ip_a, ip_b, b"after-reconcile");
    node_a
        .packet_io
        .inject(after_reconcile.clone())
        .expect("inject after reconcile");
    let received = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("packet");
    assert_eq!(received, after_reconcile);

    node_a.stop().await;
    node_b.stop().await;
}

#[tokio::test]
async fn hub_forwards_between_peers_without_direct_endpoints() {
    let (private_a, public_a) = keypair(11);
    let (private_h, public_h) = keypair(12);
    let (private_b, public_b) = keypair(13);
    let ip_a = Ipv4Addr::new(10, 0, 0, 2);
    let ip_h = Ipv4Addr::new(10, 0, 0, 1);
    let ip_b = Ipv4Addr::new(10, 0, 0, 3);

    let mut config_a = base_config(&private_a, ip_a);
    config_a.peers = vec![peer_config("hub", &public_h, None, &["10.0.0.0/24"], None)];
    let mut config_b = base_config(&private_b, ip_b);
    config_b.peers = vec![peer_config("hub", &public_h, None, &["10.0.0.0/24"], None)];
    let mut config_h = base_config(&private_h, ip_h);
    config_h.enable_forward = true;
    config_h.peers = vec![
        peer_config("a", &public_a, None, &["10.0.0.2/32"], None),
        peer_config("b", &public_b, None, &["10.0.0.3/32"], None),
    ];

    let mut node_a = TestNode::start(config_a.clone()).await;
    let node_h = TestNode::start(config_h.clone()).await;
    let mut node_b = TestNode::start(config_b.clone()).await;
    let addr_a = node_a.loopback_addr();
    let addr_h = node_h.loopback_addr();
    let addr_b = node_b.loopback_addr();

    config_a.peers[0].endpoint = Some(addr_h.to_string());
    config_b.peers[0].endpoint = Some(addr_h.to_string());
    config_h.peers[0].endpoint = Some(addr_a.to_string());
    config_h.peers[1].endpoint = Some(addr_b.to_string());
    node_a.apply(config_a).await;
    node_h.apply(config_h).await;
    node_b.apply(config_b).await;

    let status_a = node_a.handle.status().await.expect("status a");
    let status_b = node_b.handle.status().await.expect("status b");
    assert_eq!(status_a.peers.len(), 1);
    assert_eq!(status_b.peers.len(), 1);
    assert_eq!(
        status_a.peers[0].endpoint.as_deref(),
        Some(addr_h.to_string().as_str())
    );
    assert_eq!(
        status_b.peers[0].endpoint.as_deref(),
        Some(addr_h.to_string().as_str())
    );

    let packet = ipv4_packet(ip_a, ip_b, b"through-hub");
    node_a
        .packet_io
        .inject(packet.clone())
        .expect("inject packet");
    let received = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("forwarded packet");
    assert_eq!(received, packet);

    let reply = ipv4_packet(ip_b, ip_a, b"back-through-hub");
    node_b
        .packet_io
        .inject(reply.clone())
        .expect("inject reply");
    let received = timeout(WAIT, node_a.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("forwarded reply");
    assert_eq!(received, reply);

    node_a.stop().await;
    node_h.stop().await;
    node_b.stop().await;
}

#[tokio::test]
async fn ipv6_loopback_handshake_and_ipv4_packets() {
    let (private_a, public_a) = keypair(61);
    let (private_b, public_b) = keypair(62);
    let ip_a = Ipv4Addr::new(10, 0, 4, 1);
    let ip_b = Ipv4Addr::new(10, 0, 4, 2);

    let mut config_a = base_config(&private_a, ip_a);
    config_a.peers = vec![peer_config("b", &public_b, None, &["10.0.4.2/32"], None)];
    let mut config_b = base_config(&private_b, ip_b);
    config_b.peers = vec![peer_config("a", &public_a, None, &["10.0.4.1/32"], None)];

    let mut node_a = TestNode::start(config_a.clone()).await;
    let mut node_b = TestNode::start(config_b.clone()).await;
    let addr_a = node_a.loopback_v6_addr();
    let addr_b = node_b.loopback_v6_addr();
    assert!(addr_a.is_ipv6());
    assert!(addr_b.is_ipv6());

    config_a.peers[0].endpoint = Some(addr_b.to_string());
    config_b.peers[0].endpoint = Some(addr_a.to_string());
    node_a.apply(config_a).await;
    node_b.apply(config_b).await;

    let packet = ipv4_packet(ip_a, ip_b, b"hello-over-v6");
    node_a
        .packet_io
        .inject(packet.clone())
        .expect("inject packet");
    let received = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("packet");
    assert_eq!(received, packet);

    let reply = ipv4_packet(ip_b, ip_a, b"reply-over-v6");
    node_b
        .packet_io
        .inject(reply.clone())
        .expect("inject reply");
    let received = timeout(WAIT, node_a.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("reply");
    assert_eq!(received, reply);

    let status_a = node_a.handle.status().await.expect("status a");
    assert_eq!(
        status_a.peers[0].endpoint.as_deref(),
        Some(addr_b.to_string().as_str())
    );
    let status_b = node_b.handle.status().await.expect("status b");
    assert_eq!(
        status_b.peers[0].endpoint.as_deref(),
        Some(addr_a.to_string().as_str())
    );

    node_a.stop().await;
    node_b.stop().await;
}

#[tokio::test]
async fn preshared_key_hot_update_rehandshakes_and_mismatch_fails() {
    let (private_a, public_a) = keypair(21);
    let (private_b, public_b) = keypair(22);
    let ip_a = Ipv4Addr::new(10, 0, 1, 1);
    let ip_b = Ipv4Addr::new(10, 0, 1, 2);
    let psk_one = encoded32(30);
    let psk_two = encoded32(31);
    let psk_three = encoded32(32);

    let mut config_a = base_config(&private_a, ip_a);
    config_a.peers = vec![peer_config(
        "b",
        &public_b,
        None,
        &["10.0.1.0/24"],
        Some(&psk_one),
    )];
    let mut config_b = base_config(&private_b, ip_b);
    config_b.peers = vec![peer_config(
        "a",
        &public_a,
        None,
        &["10.0.1.0/24"],
        Some(&psk_one),
    )];

    let node_a = TestNode::start(config_a.clone()).await;
    let mut node_b = TestNode::start(config_b.clone()).await;
    let addr_a = node_a.loopback_addr();
    let addr_b = node_b.loopback_addr();
    config_a.peers[0].endpoint = Some(addr_b.to_string());
    config_b.peers[0].endpoint = Some(addr_a.to_string());
    node_a.apply(config_a.clone()).await;
    node_b.apply(config_b.clone()).await;

    let first = ipv4_packet(ip_a, ip_b, b"psk-one");
    node_a
        .packet_io
        .inject(first.clone())
        .expect("inject first");
    let received = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("packet");
    assert_eq!(received, first);

    config_a.peers[0].preshared_key = Some(psk_two.clone());
    config_b.peers[0].preshared_key = Some(psk_two);
    node_a.apply(config_a.clone()).await;
    node_b.apply(config_b).await;

    let second = ipv4_packet(ip_a, ip_b, b"psk-two");
    node_a
        .packet_io
        .inject(second.clone())
        .expect("inject second");
    let received = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("packet");
    assert_eq!(received, second);

    config_a.peers[0].preshared_key = Some(psk_three);
    node_a.apply(config_a).await;
    let third = ipv4_packet(ip_a, ip_b, b"psk-mismatch");
    node_a
        .packet_io
        .inject(third)
        .expect("inject mismatch packet");
    let outcome = timeout(QUIET, node_b.packet_io.recv()).await;
    assert!(outcome.is_err(), "packet must not pass with mismatched PSK");

    node_a.stop().await;
    node_b.stop().await;
}

#[tokio::test]
async fn reconcile_revokes_peer_and_drops_packets() {
    let (private_a, public_a) = keypair(41);
    let (private_b, public_b) = keypair(42);
    let ip_a = Ipv4Addr::new(10, 0, 2, 1);
    let ip_b = Ipv4Addr::new(10, 0, 2, 2);

    let mut config_a = base_config(&private_a, ip_a);
    config_a.peers = vec![peer_config("b", &public_b, None, &["10.0.2.0/24"], None)];
    let mut config_b = base_config(&private_b, ip_b);
    config_b.peers = vec![peer_config("a", &public_a, None, &["10.0.2.0/24"], None)];

    let mut node_a = TestNode::start(config_a.clone()).await;
    let mut node_b = TestNode::start(config_b.clone()).await;
    let addr_a = node_a.loopback_addr();
    let addr_b = node_b.loopback_addr();
    config_a.peers[0].endpoint = Some(addr_b.to_string());
    config_b.peers[0].endpoint = Some(addr_a.to_string());
    node_a.apply(config_a.clone()).await;
    node_b.apply(config_b).await;

    let first = ipv4_packet(ip_a, ip_b, b"before-revoke");
    node_a
        .packet_io
        .inject(first.clone())
        .expect("inject first");
    let received = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("receive timeout")
        .expect("packet");
    assert_eq!(received, first);

    config_a.peers.clear();
    node_a.apply(config_a).await;
    let status_a = node_a.handle.status().await.expect("status a");
    assert!(status_a.peers.is_empty());

    let from_b = ipv4_packet(ip_b, ip_a, b"revoked-inbound");
    node_b
        .packet_io
        .inject(from_b)
        .expect("inject from revoked side");
    let from_a = ipv4_packet(ip_a, ip_b, b"revoked-outbound");
    node_a
        .packet_io
        .inject(from_a)
        .expect("inject without route");

    assert!(timeout(QUIET, node_a.packet_io.recv()).await.is_err());
    assert!(timeout(QUIET, node_b.packet_io.recv()).await.is_err());

    node_a.stop().await;
    node_b.stop().await;
}

#[tokio::test]
async fn get_status_and_debug_do_not_leak_secrets() {
    let (private_a, _) = keypair(51);
    let (_, public_b) = keypair(52);
    let psk = encoded32(53);
    let ip_a = Ipv4Addr::new(10, 0, 3, 1);

    let mut config_a = base_config(&private_a, ip_a);
    config_a.peers = vec![peer_config(
        "b",
        &public_b,
        None,
        &["10.0.3.0/24"],
        Some(&psk),
    )];
    let node_a = TestNode::start(config_a.clone()).await;

    let status = node_a.handle.status().await.expect("status");
    let status_json = serde_json::to_string(&status).expect("serialize status");
    assert!(!status_json.contains(private_a.as_str()));
    assert!(!status_json.contains(psk.as_str()));
    assert!(status_json.contains("\"has_preshared_key\":true"));
    assert_eq!(status.peers[0].device_id, "b");
    assert_eq!(status.peers[0].public_key, public_b);
    assert_eq!(config_a.peers[0].public_key, public_b);

    let debug_config = format!("{config_a:?}");
    assert!(!debug_config.contains(private_a.as_str()));
    assert!(!debug_config.contains(psk.as_str()));
    let peer = &config_a.peers[0];
    let debug_peer = format!("{peer:?}");
    assert!(!debug_peer.contains(psk.as_str()));
    let debug_status = format!("{status:?}");
    assert!(!debug_status.contains(private_a.as_str()));
    assert!(!debug_status.contains(psk.as_str()));

    node_a.stop().await;
}

#[tokio::test]
async fn dual_tunn_grace_period_decrypts_inflight_packets_during_async_psk_rotation() {
    let (private_a, public_a) = keypair(71);
    let (private_b, public_b) = keypair(72);
    let ip_a = Ipv4Addr::new(100, 64, 9, 1);
    let ip_b = Ipv4Addr::new(100, 64, 9, 2);
    let psk_one = encoded32(81);
    let psk_two = encoded32(82);

    let mut config_a = base_config(&private_a, ip_a);
    config_a.peers = vec![peer_config(
        "b",
        &public_b,
        None,
        &["100.64.9.2/32"],
        Some(&psk_one),
    )];
    let mut config_b = base_config(&private_b, ip_b);
    config_b.peers = vec![peer_config(
        "a",
        &public_a,
        None,
        &["100.64.9.1/32"],
        Some(&psk_one),
    )];

    let mut node_a = TestNode::start(config_a.clone()).await;
    let mut node_b = TestNode::start(config_b.clone()).await;
    let addr_a = node_a.loopback_addr();
    let addr_b = node_b.loopback_addr();
    config_a.peers[0].endpoint = Some(addr_b.to_string());
    config_b.peers[0].endpoint = Some(addr_a.to_string());
    node_a.apply(config_a.clone()).await;
    node_b.apply(config_b.clone()).await;

    // 1. Complete initial handshake under `psk_one`.
    let initial = ipv4_packet(ip_a, ip_b, b"before-rotation");
    node_a.packet_io.inject(initial.clone()).expect("inject 1");
    let got = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("timeout 1")
        .expect("pkt 1");
    assert_eq!(got, initial);

    // 2. Node B rotates to `psk_two` FIRST while Node A still uses its established `psk_one` session!
    config_b.peers[0].preshared_key = Some(psk_two.clone());
    node_b.apply(config_b).await;

    // 3. In-flight transport data packet encrypted by Node A under `psk_one` MUST still
    // be decrypted seamlessly by Node B's retiring `Tunn` within the 30s grace window!
    let inflight = ipv4_packet(ip_a, ip_b, b"in-flight-under-psk-one");
    node_a
        .packet_io
        .inject(inflight.clone())
        .expect("inject inflight");
    let got_inflight = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("inflight packet dropped during grace window")
        .expect("inflight pkt");
    assert_eq!(got_inflight, inflight);

    // 4. Node A now rotates to `psk_two` as well -> new handshake & bidirectional traffic under `psk_two`.
    config_a.peers[0].preshared_key = Some(psk_two);
    node_a.apply(config_a).await;

    let post = ipv4_packet(ip_a, ip_b, b"after-psk-two-rotation");
    node_a.packet_io.inject(post.clone()).expect("inject post");
    let got_post = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("timeout post")
        .expect("post pkt");
    assert_eq!(got_post, post);

    let reply = ipv4_packet(ip_b, ip_a, b"reply-under-psk-two");
    node_b
        .packet_io
        .inject(reply.clone())
        .expect("inject reply");
    let got_reply = timeout(WAIT, node_a.packet_io.recv())
        .await
        .expect("timeout reply")
        .expect("reply pkt");
    assert_eq!(got_reply, reply);

    node_a.stop().await;
    node_b.stop().await;
}

#[tokio::test]
async fn tunnel_v3_concurrent_multi_space_routing_and_strict_cross_space_isolation() {
    use cubby_net_core::config::{AllowedIpEntry, SCHEMA_TUNNEL_V4, VirtualSpaceConfig};

    let (private_a, public_a) = keypair(91);
    let (private_b, public_b) = keypair(92);
    let psk = encoded32(93);

    let sp1_a = Ipv4Addr::new(100, 88, 14, 1);
    let sp1_b = Ipv4Addr::new(100, 88, 14, 2);
    let sp2_a = Ipv4Addr::new(10, 140, 20, 1);
    let sp2_b = Ipv4Addr::new(10, 140, 20, 2);

    let make_v3 = |priv_key: &str,
                   peer_pub: &str,
                   vip1: Ipv4Addr,
                   peer_vip1: &str,
                   vip2: Ipv4Addr,
                   peer_vip2: &str| TunnelConfig {
        schema: Some(SCHEMA_TUNNEL_V4.to_owned()),
        interface_name: "cubby0".to_owned(),
        private_key: priv_key.to_owned(),
        virtual_ip: Ipv4Addr::UNSPECIFIED,
        prefix_len: 24,
        mtu: 1420,
        listen_port: 0,
        enable_forward: false,
        virtual_spaces: vec![
            VirtualSpaceConfig {
                space_id: "00000000000000000000000000000001".to_owned(),
                subnet: "100.88.14.0/24".to_owned(),
                local_vip: vip1,
                enabled: true,
                hub_forwarding: true,
                lan_broadcast_reflect: false,
            },
            VirtualSpaceConfig {
                space_id: "00000000000000000000000000000002".to_owned(),
                subnet: "10.140.20.0/24".to_owned(),
                local_vip: vip2,
                enabled: true,
                hub_forwarding: true,
                lan_broadcast_reflect: false,
            },
        ],
        peers: vec![PeerConfig {
            device_id: String::new(),
            device_key_fp: Some("peer_fp_01".to_owned()),
            public_key: peer_pub.to_owned(),
            preshared_key: Some(psk.clone()),
            psk_epoch: Some(1),
            endpoint: None,
            allowed_ips: vec![
                AllowedIpEntry::Scoped {
                    space_id: "00000000000000000000000000000001".to_owned(),
                    ip: peer_vip1.to_owned(),
                },
                AllowedIpEntry::Scoped {
                    space_id: "00000000000000000000000000000002".to_owned(),
                    ip: peer_vip2.to_owned(),
                },
            ],
            persistent_keepalive_secs: None,
        }],
    };

    let mut cfg_a = make_v3(
        &private_a,
        &public_b,
        sp1_a,
        "100.88.14.2/32",
        sp2_a,
        "10.140.20.2/32",
    );
    let mut cfg_b = make_v3(
        &private_b,
        &public_a,
        sp1_b,
        "100.88.14.1/32",
        sp2_b,
        "10.140.20.1/32",
    );

    let node_a = TestNode::start(cfg_a.clone()).await;
    let mut node_b = TestNode::start(cfg_b.clone()).await;
    cfg_a.peers[0].endpoint = Some(node_b.loopback_addr().to_string());
    cfg_b.peers[0].endpoint = Some(node_a.loopback_addr().to_string());
    node_a.apply(cfg_a).await;
    node_b.apply(cfg_b).await;

    let pkt_sp1 = ipv4_packet(sp1_a, sp1_b, b"space-1-ok");
    node_a
        .packet_io
        .inject(pkt_sp1.clone())
        .expect("inject sp1");
    assert_eq!(
        timeout(WAIT, node_b.packet_io.recv())
            .await
            .expect("sp1")
            .expect("pkt"),
        pkt_sp1
    );

    let pkt_sp2 = ipv4_packet(sp2_a, sp2_b, b"space-2-ok");
    node_a
        .packet_io
        .inject(pkt_sp2.clone())
        .expect("inject sp2");
    assert_eq!(
        timeout(WAIT, node_b.packet_io.recv())
            .await
            .expect("sp2")
            .expect("pkt"),
        pkt_sp2
    );

    // Cross-space traffic (Space 1 VIP -> Space 2 VIP) MUST be dropped!
    let cross_pkt = ipv4_packet(sp1_a, sp2_b, b"cross-space-forbidden");
    node_a.packet_io.inject(cross_pkt).expect("inject cross");
    assert!(
        timeout(QUIET, node_b.packet_io.recv()).await.is_err(),
        "cross-space packet must be dropped"
    );

    let st = node_a.handle.status().await.expect("status");
    assert!(st.data_plane_pq);
    assert_eq!(st.virtual_spaces.len(), 2);

    node_a.stop().await;
    node_b.stop().await;
}

fn ones_sum(bytes: &[u8]) -> u32 {
    let mut sum = 0u32;
    let mut index = 0usize;
    while index + 1 < bytes.len() {
        sum += u16::from_be_bytes([bytes[index], bytes[index + 1]]) as u32;
        index += 2;
    }
    if index < bytes.len() {
        sum += u16::from_be_bytes([bytes[index], 0]) as u32;
    }
    sum
}

fn raw_udp_packet(
    source: Ipv4Addr,
    destination: Ipv4Addr,
    source_port: u16,
    destination_port: u16,
    payload: &[u8],
) -> Vec<u8> {
    let udp_len = 8 + payload.len();
    let total_len = 20 + udp_len;
    let mut packet = vec![0u8; total_len];
    packet[0] = 0x45;
    packet[2..4].copy_from_slice(&(total_len as u16).to_be_bytes());
    packet[8] = 64;
    packet[9] = 17;
    packet[12..16].copy_from_slice(&source.octets());
    packet[16..20].copy_from_slice(&destination.octets());
    packet[20..22].copy_from_slice(&source_port.to_be_bytes());
    packet[22..24].copy_from_slice(&destination_port.to_be_bytes());
    packet[24..26].copy_from_slice(&(udp_len as u16).to_be_bytes());
    packet[28..].copy_from_slice(payload);
    let mut sum = ones_sum(&packet[12..20]);
    sum += 17;
    sum += udp_len as u32;
    sum += ones_sum(&packet[20..]);
    while sum >> 16 != 0 {
        sum = (sum & 0xffff) + (sum >> 16);
    }
    let checksum = !(sum as u16);
    let checksum = if checksum == 0 { 0xffff } else { checksum };
    packet[26..28].copy_from_slice(&checksum.to_be_bytes());
    packet
}

fn make_raw_node_config(
    private: &str,
    local_vip: Ipv4Addr,
    space_id: &str,
    subnet: &str,
    peer_public: &str,
    peer_vip: &str,
    raw_reflect: bool,
) -> TunnelConfig {
    use cubby_net_core::config::{AllowedIpEntry, SCHEMA_TUNNEL_V4, VirtualSpaceConfig};
    TunnelConfig {
        schema: Some(SCHEMA_TUNNEL_V4.to_owned()),
        interface_name: "cubby0".to_owned(),
        private_key: private.to_owned(),
        virtual_ip: Ipv4Addr::UNSPECIFIED,
        prefix_len: 24,
        mtu: 1420,
        listen_port: 0,
        enable_forward: false,
        virtual_spaces: vec![VirtualSpaceConfig {
            space_id: space_id.to_owned(),
            subnet: subnet.to_owned(),
            local_vip,
            enabled: true,
            hub_forwarding: false,
            lan_broadcast_reflect: raw_reflect,
        }],
        peers: vec![PeerConfig {
            device_id: String::new(),
            device_key_fp: Some("raw_peer_fp".to_owned()),
            public_key: peer_public.to_owned(),
            preshared_key: None,
            psk_epoch: None,
            endpoint: None,
            allowed_ips: vec![AllowedIpEntry::Scoped {
                space_id: space_id.to_owned(),
                ip: format!("{peer_vip}/32"),
            }],
            persistent_keepalive_secs: None,
        }],
    }
}

#[tokio::test]
async fn raw_reflect_fans_out_directed_limited_and_minecraft_multicast_with_original_destination() {
    let space_id = "000000000000000000000000000000aa";
    let subnet = "100.88.14.0/24";
    let (private_a, public_a) = keypair(101);
    let (private_b, public_b) = keypair(102);
    let (private_c, public_c) = keypair(103);
    let ip_a = Ipv4Addr::new(100, 88, 14, 1);
    let ip_b = Ipv4Addr::new(100, 88, 14, 2);
    let ip_c = Ipv4Addr::new(100, 88, 14, 3);

    let mut cfg_a = make_raw_node_config(
        &private_a,
        ip_a,
        space_id,
        subnet,
        &public_b,
        &ip_b.to_string(),
        true,
    );
    cfg_a
        .virtual_spaces
        .push(cubby_net_core::config::VirtualSpaceConfig {
            space_id: "000000000000000000000000000000bc".to_owned(),
            subnet: "100.88.16.0/24".to_owned(),
            local_vip: Ipv4Addr::new(100, 88, 16, 1),
            enabled: true,
            hub_forwarding: false,
            lan_broadcast_reflect: false,
        });
    let mut cfg_b = make_raw_node_config(
        &private_b,
        ip_b,
        space_id,
        subnet,
        &public_a,
        &ip_a.to_string(),
        true,
    );
    let mut cfg_c = make_raw_node_config(
        &private_c,
        ip_c,
        space_id,
        subnet,
        &public_a,
        &ip_a.to_string(),
        true,
    );
    // Add peer C to node A as a second scoped /32 member of the same space.
    cfg_a.peers.push(PeerConfig {
        device_id: String::new(),
        device_key_fp: Some("raw_peer_c_fp".to_owned()),
        public_key: public_c.clone(),
        preshared_key: None,
        psk_epoch: None,
        endpoint: None,
        allowed_ips: vec![cubby_net_core::config::AllowedIpEntry::Scoped {
            space_id: space_id.to_owned(),
            ip: format!("{ip_c}/32"),
        }],
        persistent_keepalive_secs: None,
    });

    let node_a = TestNode::start(cfg_a.clone()).await;
    let mut node_b = TestNode::start(cfg_b.clone()).await;
    let mut node_c = TestNode::start(cfg_c.clone()).await;
    cfg_a.peers[0].endpoint = Some(node_b.loopback_addr().to_string());
    cfg_a.peers[1].endpoint = Some(node_c.loopback_addr().to_string());
    cfg_b.peers[0].endpoint = Some(node_a.loopback_addr().to_string());
    cfg_c.peers[0].endpoint = Some(node_a.loopback_addr().to_string());
    node_a.apply(cfg_a).await;
    node_b.apply(cfg_b).await;
    node_c.apply(cfg_c).await;

    // Establish the WireGuard sessions with a normal unicast exchange first.
    let warmup = ipv4_packet(ip_a, ip_b, b"warmup");
    node_a.packet_io.inject(warmup).expect("inject warmup");
    assert_eq!(
        timeout(WAIT, node_b.packet_io.recv())
            .await
            .expect("warmup timeout")
            .expect("warmup packet"),
        ipv4_packet(ip_a, ip_b, b"warmup")
    );
    let warmup_c = ipv4_packet(ip_a, ip_c, b"warmup-c");
    node_a.packet_io.inject(warmup_c).expect("inject warmup c");
    assert_eq!(
        timeout(WAIT, node_c.packet_io.recv())
            .await
            .expect("warmup c timeout")
            .expect("warmup c packet"),
        ipv4_packet(ip_a, ip_c, b"warmup-c")
    );

    let directed = raw_udp_packet(
        ip_a,
        Ipv4Addr::new(100, 88, 14, 255),
        4445,
        4445,
        b"[MOTD]room[/MOTD][AD]25565[/AD]",
    );
    node_a
        .packet_io
        .inject(directed.clone())
        .expect("inject directed");
    let got_b = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("directed b timeout")
        .expect("directed b");
    assert_eq!(
        got_b, directed,
        "original destination/header must be preserved"
    );
    let got_c = timeout(WAIT, node_c.packet_io.recv())
        .await
        .expect("directed c timeout")
        .expect("directed c");
    assert_eq!(got_c, directed);

    let limited = raw_udp_packet(
        ip_a,
        Ipv4Addr::BROADCAST,
        4445,
        4445,
        b"[MOTD]limited[/MOTD][AD]25566[/AD]",
    );
    node_a
        .packet_io
        .inject(limited.clone())
        .expect("inject limited");
    assert_eq!(
        timeout(WAIT, node_b.packet_io.recv())
            .await
            .expect("limited b timeout")
            .expect("limited b"),
        limited
    );
    assert_eq!(
        timeout(WAIT, node_c.packet_io.recv())
            .await
            .expect("limited c timeout")
            .expect("limited c"),
        limited
    );

    let multicast = raw_udp_packet(
        ip_a,
        Ipv4Addr::new(224, 0, 2, 60),
        4445,
        4445,
        b"[MOTD]mc[/MOTD][AD]25567[/AD]",
    );
    node_a
        .packet_io
        .inject(multicast.clone())
        .expect("inject multicast");
    assert_eq!(
        timeout(WAIT, node_b.packet_io.recv())
            .await
            .expect("multicast b timeout")
            .expect("multicast b"),
        multicast
    );
    assert_eq!(
        timeout(WAIT, node_c.packet_io.recv())
            .await
            .expect("multicast c timeout")
            .expect("multicast c"),
        multicast
    );

    let status = node_a.handle.status().await.expect("status");
    assert!(status.virtual_spaces[0].lan_broadcast_reflect);
    assert!(status.virtual_spaces[0].broadcast_reflected >= 6);
    assert_eq!(status.virtual_spaces[0].broadcast_dropped.total, 0);

    node_a.stop().await;
    node_b.stop().await;
    node_c.stop().await;
}

#[tokio::test]
async fn raw_reflect_rejects_bad_packets_and_never_echoes_back() {
    let space_id = "000000000000000000000000000000bb";
    let subnet = "100.88.15.0/24";
    let (private_a, public_a) = keypair(111);
    let (private_b, public_b) = keypair(112);
    let (private_c, public_c) = keypair(113);
    let ip_a = Ipv4Addr::new(100, 88, 15, 1);
    let ip_b = Ipv4Addr::new(100, 88, 15, 2);
    let ip_c = Ipv4Addr::new(100, 88, 15, 3);

    let mut cfg_a = make_raw_node_config(
        &private_a,
        ip_a,
        space_id,
        subnet,
        &public_b,
        &ip_b.to_string(),
        true,
    );
    cfg_a
        .virtual_spaces
        .push(cubby_net_core::config::VirtualSpaceConfig {
            space_id: "000000000000000000000000000000bd".to_owned(),
            subnet: "100.88.16.0/24".to_owned(),
            local_vip: Ipv4Addr::new(100, 88, 16, 1),
            enabled: true,
            hub_forwarding: false,
            lan_broadcast_reflect: false,
        });
    let mut cfg_b = make_raw_node_config(
        &private_b,
        ip_b,
        space_id,
        subnet,
        &public_a,
        &ip_a.to_string(),
        true,
    );
    cfg_b.peers.push(PeerConfig {
        device_id: String::new(),
        device_key_fp: Some("raw_c_fp".to_owned()),
        public_key: public_c.clone(),
        preshared_key: None,
        psk_epoch: None,
        endpoint: None,
        allowed_ips: vec![cubby_net_core::config::AllowedIpEntry::Scoped {
            space_id: space_id.to_owned(),
            ip: format!("{ip_c}/32"),
        }],
        persistent_keepalive_secs: None,
    });
    let mut cfg_c = make_raw_node_config(
        &private_c,
        ip_c,
        space_id,
        subnet,
        &public_b,
        &ip_b.to_string(),
        true,
    );
    let mut node_a = TestNode::start(cfg_a.clone()).await;
    let mut node_b = TestNode::start(cfg_b.clone()).await;
    let mut node_c = TestNode::start(cfg_c.clone()).await;
    cfg_a.peers[0].endpoint = Some(node_b.loopback_addr().to_string());
    cfg_b.peers[0].endpoint = Some(node_a.loopback_addr().to_string());
    cfg_b.peers[1].endpoint = Some(node_c.loopback_addr().to_string());
    cfg_c.peers[0].endpoint = Some(node_b.loopback_addr().to_string());
    node_a.apply(cfg_a.clone()).await;
    node_b.apply(cfg_b).await;
    node_c.apply(cfg_c).await;

    let warmup = ipv4_packet(ip_a, ip_b, b"warmup-raw-drop");
    node_a.packet_io.inject(warmup).expect("inject warmup");
    assert!(timeout(WAIT, node_b.packet_io.recv()).await.is_ok());

    // Invalid outbound broadcasts from A must be counted, never reflected.
    let cross = raw_udp_packet(ip_a, Ipv4Addr::new(100, 88, 16, 255), 4445, 4445, b"cross");
    let unknown_mc = raw_udp_packet(ip_a, Ipv4Addr::new(239, 1, 2, 3), 4445, 4445, b"mc");
    let unknown_port = raw_udp_packet(ip_a, Ipv4Addr::new(224, 0, 2, 60), 4445, 4444, b"port");
    let mut fragmented = raw_udp_packet(
        ip_a,
        Ipv4Addr::new(100, 88, 15, 255),
        4445,
        4445,
        b"fragment",
    );
    fragmented[6] = 0x20;
    let mut non_udp = raw_udp_packet(ip_a, Ipv4Addr::new(100, 88, 15, 255), 4445, 4445, b"tcp");
    non_udp[9] = 6;
    let big_payload = vec![0x41u8; 1401];
    let oversize = raw_udp_packet(
        ip_a,
        Ipv4Addr::new(100, 88, 15, 255),
        4445,
        4445,
        &big_payload[..1376],
    );
    for packet in [
        cross,
        unknown_mc,
        unknown_port,
        fragmented,
        non_udp,
        oversize,
    ] {
        node_a.packet_io.inject(packet).expect("inject bad");
    }
    assert!(
        timeout(QUIET, node_b.packet_io.recv()).await.is_err(),
        "invalid raw packets must not reach peers"
    );
    let status = node_a.handle.status().await.expect("status");
    let dropped = status.virtual_spaces[0].broadcast_dropped.clone();
    assert!(dropped.cross_space >= 1, "{dropped:?}");
    assert!(dropped.unknown_dest >= 2, "{dropped:?}");
    assert!(dropped.malformed >= 2, "{dropped:?}");
    assert!(dropped.too_large >= 1, "{dropped:?}");
    assert_eq!(status.virtual_spaces[0].broadcast_reflected, 0);

    // Single hop: A sends a valid broadcast; B delivers to its TUN and must not echo it to C.
    let valid = raw_udp_packet(
        ip_a,
        Ipv4Addr::new(100, 88, 15, 255),
        4445,
        4445,
        b"single-hop",
    );
    node_a
        .packet_io
        .inject(valid.clone())
        .expect("inject valid");
    let delivered_b = timeout(WAIT, node_b.packet_io.recv())
        .await
        .expect("b receive")
        .expect("b packet");
    assert_eq!(delivered_b, valid);
    assert!(
        timeout(QUIET, node_c.packet_io.recv()).await.is_err(),
        "received broadcast must not be forwarded again by B"
    );
    assert!(
        timeout(QUIET, node_a.packet_io.recv()).await.is_err(),
        "received broadcast must not loop back to A"
    );

    node_a.stop().await;
    node_b.stop().await;
    node_c.stop().await;
}

#[tokio::test]
async fn raw_reflect_rate_limits_and_reconcile_preserves_buckets() {
    let space_id = "000000000000000000000000000000cc";
    let subnet = "100.88.17.0/24";
    let (private_a, public_a) = keypair(121);
    let (private_b, public_b) = keypair(122);
    let ip_a = Ipv4Addr::new(100, 88, 17, 1);
    let ip_b = Ipv4Addr::new(100, 88, 17, 2);
    let mut cfg_a = make_raw_node_config(
        &private_a,
        ip_a,
        space_id,
        subnet,
        &public_b,
        &ip_b.to_string(),
        true,
    );
    let mut cfg_b = make_raw_node_config(
        &private_b,
        ip_b,
        space_id,
        subnet,
        &public_a,
        &ip_a.to_string(),
        false,
    );
    let node_a = TestNode::start(cfg_a.clone()).await;
    let mut node_b = TestNode::start(cfg_b.clone()).await;
    cfg_a.peers[0].endpoint = Some(node_b.loopback_addr().to_string());
    cfg_b.peers[0].endpoint = Some(node_a.loopback_addr().to_string());
    node_a.apply(cfg_a.clone()).await;
    node_b.apply(cfg_b).await;

    let warmup = ipv4_packet(ip_a, ip_b, b"warmup-rate");
    node_a.packet_io.inject(warmup).expect("inject warmup");
    assert!(timeout(WAIT, node_b.packet_io.recv()).await.is_ok());

    let burst: Vec<Vec<u8>> = (0..40)
        .map(|index| {
            raw_udp_packet(
                ip_a,
                Ipv4Addr::new(100, 88, 17, 255),
                4445,
                4445,
                format!("rate-{index}").as_bytes(),
            )
        })
        .collect();
    for packet in &burst {
        node_a
            .packet_io
            .inject(packet.clone())
            .expect("inject burst");
    }
    let mut received = 0usize;
    while timeout(Duration::from_millis(150), node_b.packet_io.recv())
        .await
        .is_ok()
    {
        received += 1;
        if received >= 40 {
            break;
        }
    }
    let status_before = node_a.handle.status().await.expect("status");
    let space_before = &status_before.virtual_spaces[0];
    assert!(
        space_before.broadcast_reflected <= 20,
        "per-peer burst must cap copies: {}",
        space_before.broadcast_reflected
    );
    assert!(space_before.broadcast_reflected >= 1);
    assert!(space_before.broadcast_dropped.rate >= 20);
    assert!(received as u64 <= space_before.broadcast_reflected);

    // Same space_id reconcile keeps the bucket/state rather than resetting the burst.
    node_a.apply(cfg_a).await;
    let reflected_before = status_before.virtual_spaces[0].broadcast_reflected;
    let dropped_before = status_before.virtual_spaces[0].broadcast_dropped.rate;
    for index in 0..6 {
        let extra = raw_udp_packet(
            ip_a,
            Ipv4Addr::new(100, 88, 17, 255),
            4445,
            4445,
            format!("after-reconcile-{index}").as_bytes(),
        );
        node_a.packet_io.inject(extra).expect("inject extra");
    }
    tokio::time::sleep(Duration::from_millis(40)).await;
    let status_after = node_a.handle.status().await.expect("status after");
    let space_after = &status_after.virtual_spaces[0];
    assert!(
        space_after.broadcast_reflected <= reflected_before + 3,
        "reconcile must preserve the exhausted token bucket"
    );
    assert!(
        space_after.broadcast_dropped.rate > dropped_before,
        "reconcile must preserve the exhausted token bucket and keep dropping"
    );

    node_a.stop().await;
    node_b.stop().await;
}
