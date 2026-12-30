"""虚拟网卡隧道控制面（路线 A）的单元测试。"""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from shell.backend.plugin_utils import load_sibling
from shell.groupmesh import crypto_prims as cp
from shell.groupmesh import identity as identity_mod
from shell.groupmesh.identity import Device, Identity, Principal
from shell.groupmesh.records import RecordError, encode_fields
from shell.groupmesh.registry import Registry, new_registration
from shell.groupmesh.roster import Roster, RosterEntry, next_roster
from shell.groupmesh.tun_config import assign_next_vip, build_tun_config

PLUGIN_DIR = Path(__file__).resolve().parents[1] / 'plugins' / 'group-mesh'
NET_CLIENT_PATH = PLUGIN_DIR / 'backend' / 'net_client.py'
TUN_PATH = PLUGIN_DIR / 'backend' / 'tun.py'


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'无法加载 {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


net_client_mod = _load_module('groupmesh_net_client_test', NET_CLIENT_PATH)
tun_mod = _load_module('groupmesh_tun_test', TUN_PATH)
NetDaemonClient = net_client_mod.NetDaemonClient
NetDaemonError = net_client_mod.NetDaemonError
NetDaemonUnavailableError = net_client_mod.NetDaemonUnavailableError
TunManager = tun_mod.TunManager


class WgKeyDerivationTest(unittest.TestCase):
    def test_wg_keypair_is_deterministic_and_clamped(self):
        seed = bytes(range(32))
        first = cp.wg_keypair_from_sign_seed(seed)
        second = cp.wg_keypair_from_sign_seed(seed)
        self.assertEqual(first, second)
        self.assertEqual(len(first[0]), 32)
        self.assertEqual(len(first[1]), 32)

        expected = bytearray(cp.blake2s(cp._WG_DERIVE_LABEL, seed))
        expected[0] &= 248
        expected[31] = (expected[31] & 127) | 64
        self.assertEqual(first[0], bytes(expected))
        self.assertEqual(first[0][0] & 0x07, 0)
        self.assertEqual(first[0][31] & 0x80, 0)
        self.assertEqual(first[0][31] & 0x40, 0x40)
        self.assertEqual(first[1], cp.dh_public_from_private(first[0]))
        self.assertEqual(cp._WG_DERIVE_LABEL, b'cubby-groupmesh-wg-x25519-v1')

    def test_wg_keypair_is_domain_separated_from_noise_dh_keypair(self):
        seed = bytes([0x5a]) * 32
        wg_private, wg_public = cp.wg_keypair_from_sign_seed(seed)
        dh_private, dh_public = cp.dh_keypair_from_sign_seed(seed)
        self.assertNotEqual(wg_private, dh_private)
        self.assertNotEqual(wg_public, dh_public)

    def test_wg_keypair_rejects_wrong_seed_length(self):
        with self.assertRaises(cp.CryptoError):
            cp.wg_keypair_from_sign_seed(b'too-short')

    def test_device_create_and_from_dict_fill_wg_keys(self):
        principal = Principal.create('alice')
        device = Device.create('laptop', principal)
        expected = cp.wg_keypair_from_sign_seed(device.private_key)
        self.assertEqual((device.wg_private, device.wg_public), expected)

        data = device.to_dict()
        self.assertNotIn('wg_private', data)
        self.assertNotIn('wg_public', data)
        loaded = Device.from_dict(data)
        self.assertEqual(loaded.wg_private, device.wg_private)
        self.assertEqual(loaded.wg_public, device.wg_public)

    def test_identity_init_and_load_fill_wg_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            created = Identity.init(root, 'alice', 'laptop')
            loaded = Identity.load(root)
            self.assertEqual(loaded.device.wg_private, created.device.wg_private)
            self.assertEqual(loaded.device.wg_public, created.device.wg_public)
            self.assertEqual(loaded.device.wg_public,
                             cp.wg_keypair_from_sign_seed(loaded.device.private_key)[1])
            self.assertEqual(identity_mod.short_id(loaded.device.public_key),
                             loaded.device.id)


class RosterCompatibilityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.owner_private, self.owner_public = cp.generate_sign_keypair()
        self.device_private, self.device_public = cp.generate_sign_keypair()
        self.base_entry = {
            'name': 'alice',
            'pubkey': cp.b64(self.owner_public),
            'devices': [cp.b64(self.device_public)],
        }

    def _legacy_roster(self) -> Roster:
        entry = RosterEntry.from_dict(dict(self.base_entry))
        roster = next_roster(None, group='demo', owner_key=self.owner_public,
                             members=[entry], admin_keys=[], now=1000)
        roster.sign(self.owner_private)
        return roster

    def test_legacy_roster_serialization_and_hash_are_unchanged(self):
        roster = self._legacy_roster()
        expected_fields = {
            'group': 'demo',
            'version': 1,
            'prev': None,
            'expires': roster.expires,
            'owner': cp.b64(self.owner_public),
            'admins': [],
            'members': [dict(self.base_entry)],
        }
        self.assertEqual(roster._to_fields(), expected_fields)
        self.assertEqual(roster.content_hash,
                         cp.blake2s(encode_fields(expected_fields)))
        self.assertEqual(roster.signature,
                         cp.sign(self.owner_private, encode_fields(expected_fields)))
        serialized = roster.to_dict()
        self.assertNotIn('device_vips', serialized['members'][0])
        self.assertNotIn('device_wg_keys', serialized['members'][0])

        reloaded = Roster.from_dict(serialized)
        self.assertEqual(reloaded.to_dict(), serialized)
        self.assertEqual(reloaded.members[0].device_vips, {})
        self.assertEqual(reloaded.members[0].device_wg_keys, {})
        self.assertTrue(reloaded.verify_signature())

    def test_new_maps_serialize_round_trip_and_verify(self):
        vips = {cp.b64(self.device_public): '10.144.200.2'}
        wg_public = cp.wg_keypair_from_sign_seed(self.device_private)[1]
        wg_keys = {cp.b64(self.device_public): cp.b64(wg_public)}
        entry = RosterEntry(name='alice', principal_key=self.owner_public,
                            device_keys=[self.device_public],
                            device_vips=dict(vips), device_wg_keys=dict(wg_keys))
        roster = next_roster(None, group='demo', owner_key=self.owner_public,
                             members=[entry], admin_keys=[], now=1000)
        roster.sign(self.owner_private)
        serialized = roster.to_dict()
        self.assertEqual(serialized['members'][0]['device_vips'], vips)
        self.assertEqual(serialized['members'][0]['device_wg_keys'], wg_keys)

        reloaded = Roster.from_dict(serialized)
        self.assertEqual(reloaded.members[0].device_vips, vips)
        self.assertEqual(reloaded.members[0].device_wg_keys, wg_keys)
        self.assertTrue(reloaded.verify_signature())
        self.assertEqual(reloaded.content_hash, roster.content_hash)
        self.assertNotEqual(reloaded.content_hash, self._legacy_roster().content_hash)

    def test_invalid_map_types_are_rejected(self):
        for field_name in ('device_vips', 'device_wg_keys'):
            bad_values: List[Any] = [
                [], 'not-a-map', None, {'k': 1}, {'k': None}, {1: 'v'},
            ]
            for bad in bad_values:
                with self.subTest(field=field_name, bad=bad):
                    data = dict(self.base_entry)
                    data[field_name] = bad
                    with self.assertRaises(RecordError):
                        RosterEntry.from_dict(data)


class TunConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.hub = self._identity('hub', 'hub-pc')
        self.spoke = self._identity('spoke', 'spoke-pc')
        self.third = self._identity('third', 'third-pc')
        self.hub_entry = self._entry(self.hub, 'hub', '10.144.200.1')
        self.spoke_entry = self._entry(self.spoke, 'spoke', '10.144.200.2')
        self.third_entry = self._entry(self.third, 'third', '10.144.200.3')
        self.roster = self._roster([self.hub_entry, self.spoke_entry, self.third_entry])
        self.registry = Registry()
        self._register(self.hub, [('2001:db8::10', 19443)])
        self._register(self.spoke, [('192.168.1.20', 19443)])
        self._register(self.third, [('192.168.1.30', 19443)])

    def _identity(self, principal_name: str, device_name: str) -> Identity:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Identity.init(Path(tmp.name), principal_name, device_name)

    def _entry(self, identity: Identity, name: str, vip: str) -> RosterEntry:
        key_b64 = cp.b64(identity.device.public_key)
        return RosterEntry(
            name=name,
            principal_key=identity.principal.public_key,
            device_keys=[identity.device.public_key],
            device_vips={key_b64: vip},
            device_wg_keys={key_b64: cp.b64(identity.device.wg_public)},
        )

    def _roster(self, members: List[RosterEntry],
                current: Optional[Roster] = None) -> Roster:
        roster = next_roster(current, group='demo',
                             owner_key=self.hub.principal.public_key,
                             members=members, admin_keys=[], now=1000)
        roster.sign(self.hub.principal.private_key)
        return roster

    def _register(self, identity: Identity, endpoints: List[tuple[str, int]]) -> None:
        record = new_registration(identity.device.public_key,
                                  identity.device.private_key, seq=1,
                                  endpoints=endpoints, shares=[], ts=1000)
        self.assertTrue(self.registry.add(record))

    def _peers_by_id(self, config: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        return {peer['device_id']: peer for peer in config['peers']}

    def test_mesh_mode_builds_direct_peers_and_replaces_port(self):
        config = build_tun_config(
            self.spoke, self.roster, self.registry,
            interface_name='gm0', listen_port=51900, mtu=1380,
            wg_port=51999, enable_forward=True)
        self.assertEqual(set(config), {
            'interface_name', 'private_key', 'virtual_ip', 'prefix_len',
            'mtu', 'listen_port', 'enable_forward', 'peers',
        })
        self.assertEqual(config['interface_name'], 'gm0')
        self.assertEqual(config['private_key'], cp.b64(self.spoke.device.wg_private))
        self.assertEqual(config['private_key'],
                         cp.b64(cp.wg_keypair_from_sign_seed(self.spoke.device.private_key)[0]))
        self.assertEqual(config['virtual_ip'], '10.144.200.2')
        self.assertEqual(config['prefix_len'], 24)
        self.assertEqual(config['mtu'], 1380)
        self.assertEqual(config['listen_port'], 51900)
        self.assertTrue(config['enable_forward'])

        peers = self._peers_by_id(config)
        self.assertEqual(set(peers), {self.hub.device.id, self.third.device.id})
        self.assertNotIn(self.spoke.device.id, peers)

        hub_peer = peers[self.hub.device.id]
        self.assertEqual(hub_peer['public_key'], cp.b64(self.hub.device.wg_public))
        self.assertEqual(hub_peer['endpoint'], '[2001:db8::10]:51999')
        self.assertEqual(hub_peer['allowed_ips'], ['10.144.200.1/32'])
        self.assertEqual(hub_peer['persistent_keepalive_secs'], 25)
        self.assertNotIn('preshared_key', hub_peer)

        third_peer = peers[self.third.device.id]
        self.assertEqual(third_peer['endpoint'], '192.168.1.30:51999')
        self.assertEqual(third_peer['allowed_ips'], ['10.144.200.3/32'])

    def test_mesh_mode_without_registry_has_null_endpoints(self):
        config = build_tun_config(self.spoke, self.roster, None)
        self.assertFalse(config['enable_forward'])
        for peer in config['peers']:
            self.assertIsNone(peer['endpoint'])

    def test_hub_relay_spoke_only_configures_hub_with_subnet_route(self):
        config = build_tun_config(
            self.spoke, self.roster, self.registry,
            mode='hub-relay', hub_device_pub=self.hub.device.public_key,
            enable_forward=True, wg_port=51821)
        self.assertFalse(config['enable_forward'])
        self.assertEqual(config['virtual_ip'], '10.144.200.2')
        self.assertEqual(len(config['peers']), 1)
        peer = config['peers'][0]
        self.assertEqual(peer['device_id'], self.hub.device.id)
        self.assertEqual(peer['public_key'], cp.b64(self.hub.device.wg_public))
        self.assertEqual(peer['allowed_ips'], ['10.144.200.0/24'])
        self.assertEqual(peer['endpoint'], '[2001:db8::10]:51821')

        as_text = build_tun_config(
            self.spoke, self.roster, self.registry,
            mode='hub-relay',
            hub_device_pub=cp.b64(self.hub.device.public_key),
            enable_forward=True, wg_port=51821)
        self.assertEqual(as_text, config)

    def test_hub_relay_hub_configures_spokes_and_enables_forward(self):
        config = build_tun_config(
            self.hub, self.roster, self.registry,
            mode='hub-relay', hub_device_pub=self.hub.device.public_key)
        self.assertTrue(config['enable_forward'])
        self.assertEqual(config['virtual_ip'], '10.144.200.1')
        peers = self._peers_by_id(config)
        self.assertEqual(set(peers), {self.spoke.device.id, self.third.device.id})
        self.assertEqual(peers[self.spoke.device.id]['allowed_ips'],
                         ['10.144.200.2/32'])
        self.assertEqual(peers[self.spoke.device.id]['endpoint'], '192.168.1.20:51820')
        self.assertEqual(peers[self.third.device.id]['allowed_ips'],
                         ['10.144.200.3/32'])

        no_registry = build_tun_config(
            self.hub, self.roster, None,
            mode='hub-relay', hub_device_pub=self.hub.device.public_key)
        for peer in no_registry['peers']:
            self.assertIsNone(peer['endpoint'])

    def test_preshared_keys_are_injected_for_matching_peer(self):
        psk = cp.b64(bytes(range(32)))
        hub_key_b64 = cp.b64(self.hub.device.public_key)
        hub_wg_b64 = cp.b64(self.hub.device.wg_public)
        for lookup in (hub_key_b64, hub_wg_b64):
            with self.subTest(lookup=lookup):
                config = build_tun_config(
                    self.spoke, self.roster, self.registry,
                    preshared_keys={lookup: psk})
                peers = self._peers_by_id(config)
                self.assertEqual(peers[self.hub.device.id]['preshared_key'], psk)
                self.assertNotIn('preshared_key', peers[self.third.device.id])

    def test_removed_member_disappears_from_peer_table(self):
        updated = self._roster([self.hub_entry, self.spoke_entry],
                               current=self.roster)
        self.assertEqual(updated.version, 2)
        config = build_tun_config(self.spoke, updated, self.registry)
        self.assertEqual(set(self._peers_by_id(config)), {self.hub.device.id})

        hub_config = build_tun_config(
            self.hub, updated, self.registry,
            mode='hub-relay', hub_device_pub=self.hub.device.public_key)
        self.assertEqual(set(self._peers_by_id(hub_config)), {self.spoke.device.id})

    def test_local_device_must_be_in_roster_and_have_vip(self):
        outsider = self._identity('outsider', 'outsider-pc')
        with self.assertRaisesRegex(ValueError, '不在团体名单'):
            build_tun_config(outsider, self.roster, self.registry)

        broken_entry = RosterEntry(
            name='spoke',
            principal_key=self.spoke.principal.public_key,
            device_keys=[self.spoke.device.public_key],
        )
        broken_roster = self._roster([self.hub_entry, broken_entry])
        with self.assertRaisesRegex(ValueError, '虚拟 IP'):
            build_tun_config(self.spoke, broken_roster, self.registry)

    def test_hub_relay_requires_hub_and_valid_mode(self):
        with self.assertRaisesRegex(ValueError, 'hub_device_pub'):
            build_tun_config(self.spoke, self.roster, self.registry,
                             mode='hub-relay')
        with self.assertRaisesRegex(ValueError, '不支持的隧道模式'):
            build_tun_config(self.spoke, self.roster, self.registry, mode='other')
        with self.assertRaisesRegex(ValueError, '不在团体名单'):
            build_tun_config(self.spoke, self.roster, self.registry,
                             mode='hub-relay',
                             hub_device_pub=cp.generate_sign_keypair()[1])

    def test_assign_next_vip_skips_occupied_addresses(self):
        self.assertEqual(assign_next_vip(self.roster), '10.144.200.4')

        sparse = self._roster([
            self._entry(self.hub, 'hub', '10.144.200.1'),
            self._entry(self.spoke, 'spoke', '10.144.200.3'),
        ])
        self.assertEqual(assign_next_vip(sparse), '10.144.200.2')

        empty = Roster(group='demo', version=0, prev=None, expires=0,
                       owner_key=b'', admin_keys=[], members=[])
        self.assertEqual(assign_next_vip(empty, '10.200.0.0/29'), '10.200.0.1')

        tiny = self._roster([
            self._entry(self.hub, 'hub', '10.200.0.1'),
            self._entry(self.spoke, 'spoke', '10.200.0.2'),
        ])
        with self.assertRaises(ValueError):
            assign_next_vip(tiny, '10.200.0.0/30')


class _MockDaemon:
    def __init__(self) -> None:
        self.running = False
        self.config: Optional[Dict[str, Any]] = None
        self.reject_config = False
        self.raw_requests: List[bytes] = []

    @staticmethod
    def _reply(request_id: str, result: Dict[str, Any]) -> bytes:
        return (json.dumps({'id': request_id, 'ok': True, 'result': result},
                           separators=(',', ':')) + '\n').encode('utf-8')

    @staticmethod
    def _error(request_id: str, code: str, message: str) -> bytes:
        payload = {'id': request_id, 'ok': False,
                   'error': {'code': code, 'message': message}}
        return (json.dumps(payload, separators=(',', ':')) + '\n').encode('utf-8')

    def handle(self, payload: bytes) -> bytes:
        self.raw_requests.append(payload)
        request = json.loads(payload.decode('utf-8'))
        request_id = request['id']
        method = request['method']
        params = request['params']

        if method == 'ping':
            return self._reply(request_id, {
                'version': '0.1.0', 'protocol': 1,
                'platform': 'test', 'running': self.running,
            })
        if method == 'apply_config':
            if self.reject_config:
                secret = str(params.get('private_key', ''))
                peers = params.get('peers') or []
                psk = ''
                if peers and isinstance(peers[0], dict):
                    psk = str(peers[0].get('preshared_key', ''))
                return self._error(request_id, 'bad_request',
                                   f'拒绝 {secret} 与 {psk}')
            self.config = dict(params)
            self.running = True
            peers = params.get('peers') or []
            return self._reply(request_id, {
                'running': True,
                'listen_port': params.get('listen_port', 51820),
                'peer_count': len(peers),
            })
        if method == 'get_status':
            config = self.config or {}
            peers = []
            for peer in config.get('peers') or []:
                peers.append({
                    'device_id': peer['device_id'],
                    'public_key': peer['public_key'],
                    'endpoint': peer['endpoint'],
                    'allowed_ips': peer['allowed_ips'],
                    'last_handshake_unix': 0,
                    'rx_bytes': 0,
                    'tx_bytes': 0,
                    'has_preshared_key': 'preshared_key' in peer,
                })
            return self._reply(request_id, {
                'running': self.running,
                'interface_name': config.get('interface_name', ''),
                'virtual_ip': config.get('virtual_ip', ''),
                'prefix_len': config.get('prefix_len', 0),
                'listen_port': config.get('listen_port', 0),
                'peers': peers,
            })
        if method == 'stop_tunnel':
            self.running = False
            return self._reply(request_id, {'running': False})
        return self._error(request_id, 'bad_request', f'未知方法 {method}')


class _MockNetDaemonClient(NetDaemonClient):
    def __init__(self, daemon: _MockDaemon) -> None:
        super().__init__(address=r'\\.\pipe\mock-netd')
        self.daemon = daemon

    def _exchange_bytes(self, payload: bytes) -> bytes:
        return self.daemon.handle(payload)


class NetDaemonClientTest(unittest.TestCase):
    def test_default_address_matches_platform(self):
        expected = (NetDaemonClient.DEFAULT_PIPE_PATH if os.name == 'nt'
                    else NetDaemonClient.DEFAULT_SOCKET_PATH)
        self.assertEqual(NetDaemonClient().address, expected)
        self.assertEqual(NetDaemonClient(path='/tmp/custom.sock').address,
                         '/tmp/custom.sock')
        self.assertEqual(NetDaemonClient(pipe_path=r'\\.\pipe\custom').address,
                         r'\\.\pipe\custom')

    def test_unavailable_daemon_degrades_gracefully(self):
        if os.name == 'nt':
            address = rf'\\.\pipe\cubby-netd-test-missing-{uuid.uuid4().hex}'
        else:
            with tempfile.TemporaryDirectory() as tmp:
                address = str(Path(tmp) / 'missing.sock')
        self._assert_unavailable(address)

    def _assert_unavailable(self, address: str) -> None:
        client = NetDaemonClient(address=address, timeout=0.5)
        status = client.safe_status()
        self.assertFalse(status['available'])
        self.assertFalse(status['running'])
        self.assertIn('error', status)
        self.assertTrue(status['error'])
        with self.assertRaises(NetDaemonUnavailableError):
            client.ping()
        with self.assertRaises(NetDaemonUnavailableError):
            client.get_status()

    def test_ndjson_protocol_round_trip(self):
        daemon = _MockDaemon()
        client = _MockNetDaemonClient(daemon)

        ping = client.ping()
        self.assertEqual(ping['version'], '0.1.0')
        self.assertEqual(ping['protocol'], 1)
        self.assertFalse(ping['running'])

        config = {
            'interface_name': 'cubby0',
            'private_key': cp.b64(b'\x11' * 32),
            'virtual_ip': '10.144.200.1',
            'prefix_len': 24,
            'mtu': 1420,
            'listen_port': 51820,
            'enable_forward': False,
            'peers': [{
                'device_id': 'c71918c1cc88',
                'public_key': cp.b64(b'\x22' * 32),
                'preshared_key': cp.b64(b'\x33' * 32),
                'endpoint': '192.168.31.16:51820',
                'allowed_ips': ['10.144.200.2/32'],
                'persistent_keepalive_secs': 25,
            }],
        }
        applied = client.apply_config(config)
        self.assertEqual(applied, {
            'running': True, 'listen_port': 51820, 'peer_count': 1,
        })
        self.assertEqual(daemon.config, config)

        status = client.get_status()
        self.assertTrue(status['running'])
        self.assertEqual(status['interface_name'], 'cubby0')
        self.assertEqual(status['virtual_ip'], '10.144.200.1')
        self.assertTrue(status['peers'][0]['has_preshared_key'])
        self.assertNotIn('preshared_key', status['peers'][0])

        safe = client.safe_status()
        self.assertTrue(safe['available'])
        self.assertTrue(safe['running'])

        stopped = client.stop_tunnel()
        self.assertEqual(stopped, {'running': False})
        self.assertFalse(client.get_status()['running'])

        self.assertEqual(len(daemon.raw_requests), 6)
        methods = []
        seen_ids = set()
        for raw in daemon.raw_requests:
            self.assertTrue(raw.endswith(b'\n'))
            self.assertEqual(raw.count(b'\n'), 1)
            request = json.loads(raw.decode('utf-8'))
            self.assertEqual(set(request), {'id', 'method', 'params'})
            self.assertNotIn(request['id'], seen_ids)
            seen_ids.add(request['id'])
            methods.append(request['method'])
        self.assertEqual(methods, [
            'ping', 'apply_config', 'get_status', 'get_status',
            'stop_tunnel', 'get_status',
        ])

    def test_server_error_redacts_private_key_and_psk(self):
        daemon = _MockDaemon()
        daemon.reject_config = True
        client = _MockNetDaemonClient(daemon)
        private_secret = 'PRIVATE-KEY-SECRET-0123456789'
        psk_secret = 'PSK-SECRET-9876543210'
        config = {
            'interface_name': 'cubby0',
            'private_key': private_secret,
            'peers': [{'preshared_key': psk_secret}],
        }
        with self.assertRaises(NetDaemonError) as ctx:
            client.apply_config(config)
        error = ctx.exception
        self.assertEqual(error.code, 'bad_request')
        self.assertIn('<redacted>', error.message)
        self.assertNotIn(private_secret, error.message)
        self.assertNotIn(psk_secret, error.message)
        self.assertNotIn(private_secret, str(error))
        self.assertNotIn(psk_secret, str(error))


class _FakeStorage:
    def __init__(self, identity: Optional[Identity],
                 roster: Optional[Roster]) -> None:
        self.identity = identity
        self.roster = roster

    def load_identity(self) -> Optional[Identity]:
        return self.identity

    def load_roster(self) -> Optional[Roster]:
        return self.roster


class _FakeRegistry:
    def __init__(self, registry: Optional[Registry] = None) -> None:
        self.registry = registry
        self.ensured = False

    def ensure(self) -> None:
        self.ensured = True


class _Rules:
    @staticmethod
    def opts(value: Any) -> Dict[str, Any]:
        return value if isinstance(value, dict) else {}


class _FakeTunClient:
    def __init__(self) -> None:
        self.available = True
        self.running = False
        self.applied: List[Dict[str, Any]] = []
        self.stop_calls = 0
        self.apply_error: Optional[Exception] = None
        self.stop_error: Optional[Exception] = None

    def safe_status(self) -> Dict[str, Any]:
        return {'available': self.available, 'running': self.running, 'error': None}

    def apply_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        if self.apply_error is not None:
            raise self.apply_error
        self.applied.append(config)
        self.running = True
        return {'running': True, 'listen_port': config.get('listen_port', 51820),
                'peer_count': len(config.get('peers') or [])}

    def stop_tunnel(self) -> Dict[str, Any]:
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error
        self.running = False
        return {'running': False}


class TunManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.hub = self._identity('hub', 'hub-pc')
        self.spoke = self._identity('spoke', 'spoke-pc')
        self.hub_entry = self._entry(self.hub, 'hub', '10.144.200.1')
        self.spoke_entry = self._entry(self.spoke, 'spoke', '10.144.200.2')
        self.roster = self._roster([self.hub_entry, self.spoke_entry])
        self.registry_view = Registry()
        self._register(self.hub, [('2001:db8::10', 19443)])
        self._register(self.spoke, [('192.168.1.20', 19443)])
        self.storage = _FakeStorage(self.spoke, self.roster)
        self.registry = _FakeRegistry(self.registry_view)
        self.client = _FakeTunClient()
        self.manager = TunManager(
            self.storage, self.registry, object(), _Rules(),
            client_factory=lambda: self.client)

    def _identity(self, principal_name: str, device_name: str) -> Identity:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Identity.init(Path(tmp.name), principal_name, device_name)

    def _entry(self, identity: Identity, name: str, vip: str) -> RosterEntry:
        key_b64 = cp.b64(identity.device.public_key)
        return RosterEntry(
            name=name,
            principal_key=identity.principal.public_key,
            device_keys=[identity.device.public_key],
            device_vips={key_b64: vip},
            device_wg_keys={key_b64: cp.b64(identity.device.wg_public)},
        )

    def _roster(self, members: List[RosterEntry],
                current: Optional[Roster] = None) -> Roster:
        roster = next_roster(current, group='demo',
                             owner_key=self.hub.principal.public_key,
                             members=members, admin_keys=[], now=1000)
        roster.sign(self.hub.principal.private_key)
        return roster

    def _register(self, identity: Identity,
                  endpoints: List[tuple[str, int]]) -> None:
        record = new_registration(identity.device.public_key,
                                  identity.device.private_key, seq=1,
                                  endpoints=endpoints, shares=[], ts=1000)
        self.assertTrue(self.registry_view.add(record))

    def test_get_status_reports_daemon_and_local_without_secrets(self):
        status = self.manager.get_status()
        self.assertTrue(status['supported'])
        self.assertEqual(status['daemon']['available'], True)
        self.assertEqual(status['daemon']['running'], False)
        local = status['local']
        self.assertEqual(local['device_id'], self.spoke.device.id)
        self.assertEqual(local['wg_public'], cp.b64(self.spoke.device.wg_public))
        self.assertEqual(local['virtual_ip'], '10.144.200.2')
        self.assertTrue(local['in_roster'])
        text = json.dumps(status, ensure_ascii=False)
        self.assertNotIn(cp.b64(self.spoke.device.wg_private), text)
        self.assertNotIn(cp.b64(self.spoke.device.private_key), text)
        self.assertNotIn('wg_private', text)
        self.assertNotIn('private_key', text)
        self.assertNotIn('preshared_key', text)

    def test_get_status_without_identity_uses_null_local(self):
        manager = TunManager(_FakeStorage(None, None), _FakeRegistry(),
                             object(), _Rules(),
                             client_factory=lambda: self.client)
        status = manager.get_status()
        self.assertTrue(status['supported'])
        self.assertEqual(status['local'], {
            'device_id': None, 'wg_public': None,
            'virtual_ip': None, 'in_roster': False,
        })

    def test_start_builds_and_applies_state_without_echoing_secrets(self):
        psk = cp.b64(b'\x77' * 32)
        result = self.manager.start({
            'mode': 'mesh',
            'interface_name': 'gm0',
            'listen_port': '51900',
            'wg_port': 51999,
            'preshared_keys': {cp.b64(self.hub.device.public_key): psk},
        })
        self.assertTrue(result['success'])
        self.assertTrue(result['status']['running'])
        self.assertEqual(result['apply']['listen_port'], 51900)
        self.assertEqual(result['apply']['peer_count'], 1)
        self.assertTrue(self.registry.ensured)
        self.assertEqual(len(self.client.applied), 1)
        config = self.client.applied[0]
        self.assertEqual(config['interface_name'], 'gm0')
        self.assertEqual(config['virtual_ip'], '10.144.200.2')
        self.assertEqual(config['private_key'],
                         cp.b64(self.spoke.device.wg_private))
        self.assertEqual(config['peers'][0]['preshared_key'], psk)
        self.assertEqual(config['peers'][0]['endpoint'], '[2001:db8::10]:51999')
        self.assertEqual(config['peers'][0]['allowed_ips'],
                         ['10.144.200.1/32'])
        result_text = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(cp.b64(self.spoke.device.wg_private), result_text)
        self.assertNotIn(psk, result_text)
        self.assertNotIn('private_key', result_text)
        self.assertNotIn('preshared_key', result_text)

    def test_start_returns_structured_failures(self):
        self.client.apply_error = NetDaemonUnavailableError('管道不存在')
        unavailable = self.manager.start()
        self.assertFalse(unavailable['success'])
        self.assertEqual(unavailable['code'], 'not_running')
        self.assertIn('管道不存在', unavailable['error'])

        self.client.apply_error = NetDaemonError('tun_error', '虚拟网卡创建失败')
        daemon_error = self.manager.start()
        self.assertFalse(daemon_error['success'])
        self.assertEqual(daemon_error['code'], 'tun_error')
        self.assertIn('虚拟网卡创建失败', daemon_error['error'])

        self.client.apply_error = None
        self.storage.identity = None
        missing_identity = self.manager.start()
        self.assertFalse(missing_identity['success'])
        self.assertEqual(missing_identity['code'], 'bad_request')
        self.assertIn('身份', missing_identity['error'])
        self.assertEqual(self.client.applied, [])

        self.storage.identity = self.spoke
        self.storage.roster = None
        missing_roster = self.manager.start()
        self.assertFalse(missing_roster['success'])
        self.assertEqual(missing_roster['code'], 'bad_request')
        self.assertIn('团体', missing_roster['error'])

        self.storage.roster = self.roster
        key_b64 = cp.b64(self.spoke.device.public_key)
        saved_vip = self.spoke_entry.device_vips.pop(key_b64)
        no_vip = self.manager.start()
        self.assertFalse(no_vip['success'])
        self.assertEqual(no_vip['code'], 'bad_request')
        self.assertIn('虚拟 IP', no_vip['error'])
        self.spoke_entry.device_vips[key_b64] = saved_vip

        no_client = TunManager(self.storage, self.registry, object(),
                               _Rules()).start()
        self.assertFalse(no_client['success'])
        self.assertEqual(no_client['code'], 'not_running')

    def test_stop_success_and_unavailable_idempotent(self):
        self.client.running = True
        stopped = self.manager.stop()
        self.assertEqual(stopped, {
            'success': True, 'running': False, 'available': True,
        })
        self.assertEqual(self.client.stop_calls, 1)

        self.client.stop_error = NetDaemonUnavailableError('服务未运行')
        unavailable = self.manager.stop()
        self.assertEqual(unavailable, {
            'success': True, 'running': False, 'available': False,
        })
        self.assertEqual(self.client.stop_calls, 2)

        self.client.stop_error = NetDaemonError('tun_error', '停止失败')
        failed = self.manager.stop()
        self.assertFalse(failed['success'])
        self.assertEqual(failed['code'], 'tun_error')

        no_client = TunManager(self.storage, self.registry, object(), _Rules())
        self.assertEqual(no_client.stop(), {
            'success': True, 'running': False, 'available': False,
        })

    def test_sync_if_running_only_applies_when_daemon_running(self):
        idle = self.manager.sync_if_running({'interface_name': 'ignored'})
        self.assertTrue(idle['success'])
        self.assertFalse(idle['synced'])
        self.assertTrue(idle['available'])
        self.assertFalse(idle['running'])
        self.assertEqual(self.client.applied, [])

        self.client.available = False
        unavailable = self.manager.sync_if_running()
        self.assertTrue(unavailable['success'])
        self.assertFalse(unavailable['synced'])
        self.assertFalse(unavailable['available'])
        self.assertEqual(self.client.applied, [])

        self.client.available = True
        self.client.running = True
        synced = self.manager.sync_if_running({'interface_name': 'sync0'})
        self.assertTrue(synced['success'])
        self.assertTrue(synced['synced'])
        self.assertEqual(len(self.client.applied), 1)
        self.assertEqual(self.client.applied[0]['interface_name'], 'sync0')
        self.assertTrue(synced['status']['running'])

        self.client.apply_error = NetDaemonError('tun_error', '同步失败')
        failed = self.manager.sync_if_running()
        self.assertFalse(failed['success'])
        self.assertFalse(failed['synced'])
        self.assertEqual(failed['code'], 'tun_error')


class PluginTunIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        module = load_sibling(str(PLUGIN_DIR / 'backend' / 'main.py'),
                              'main', 'group-mesh')
        manifest = json.loads(
            (PLUGIN_DIR / 'manifest.json').read_text(encoding='utf-8'))
        config = {'directories': {
            'data_root': str(Path(self._tmp.name) / 'data'),
        }}
        self.plugin = module.GroupMeshPlugin(manifest, config)
        self.addCleanup(self.plugin.on_unload)

    def test_plugin_exposes_tun_api_and_delegates_to_manager(self):
        initial_api = self.plugin.register_api()
        for name in ('get_tun_status', 'start_tun', 'stop_tun'):
            self.assertIn(name, initial_api)
            self.assertTrue(callable(initial_api[name]))
        self.assertTrue(callable(getattr(self.plugin.tun, 'get_status', None)))
        self.assertTrue(callable(getattr(self.plugin.tun, 'sync_if_running', None)))

        self.plugin.identity.init_identity({'name': 'plug'})
        self.plugin.identity.create_group({'group': 'demo'})
        identity = self.plugin.storage.load_identity()
        current = self.plugin.storage.load_roster()
        key_b64 = cp.b64(identity.device.public_key)
        entry = current.members[0]
        entry.device_vips[key_b64] = '10.144.200.1'
        entry.device_wg_keys[key_b64] = cp.b64(identity.device.wg_public)
        roster = next_roster(current, group=current.group,
                             owner_key=current.owner_key,
                             members=[entry],
                             admin_keys=list(current.admin_keys))
        roster.sign(identity.principal.private_key)
        self.plugin.storage.save_roster(roster)

        client = _FakeTunClient()
        self.plugin.tun = TunManager(
            self.plugin.storage, self.plugin.registry_store,
            self.plugin, _Rules(), client_factory=lambda: client)
        api = self.plugin.register_api()

        status = api['get_tun_status']()
        self.assertTrue(status['supported'])
        self.assertEqual(status['local']['device_id'], identity.device.id)
        self.assertEqual(status['local']['virtual_ip'], '10.144.200.1')
        self.assertTrue(status['local']['in_roster'])

        started = api['start_tun']({'interface_name': 'plug0'})
        self.assertTrue(started['success'], started)
        self.assertEqual(client.applied[0]['interface_name'], 'plug0')
        self.assertEqual(client.applied[0]['virtual_ip'], '10.144.200.1')
        self.assertEqual(started['apply']['peer_count'], 0)

        stopped = api['stop_tun']()
        self.assertEqual(stopped, {
            'success': True, 'running': False, 'available': True,
        })


if __name__ == '__main__':
    unittest.main()
