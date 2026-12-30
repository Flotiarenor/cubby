"""虚拟网卡隧道控制面（路线 A）的单元测试。"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

from shell.backend.plugin_utils import load_sibling
from shell.groupmesh import crypto_prims as cp
from shell.groupmesh import identity as identity_mod
from shell.groupmesh.identity import Device, Identity, Principal
from shell.groupmesh.records import RecordError, encode_fields
from shell.groupmesh.registry import Registration, Registry, new_registration
from shell.groupmesh.roster import Roster, RosterEntry, next_roster
from shell.groupmesh.tun_config import (
    assign_next_vip,
    build_tun_config,
    discover_hubs,
)

PLUGIN_DIR = Path(__file__).resolve().parents[1] / 'plugins' / 'group-mesh'
NET_CLIENT_PATH = PLUGIN_DIR / 'backend' / 'net_client.py'
TUN_PATH = PLUGIN_DIR / 'backend' / 'tun.py'
GROUP_PATH = PLUGIN_DIR / 'backend' / 'group.py'
PEERS_PATH = PLUGIN_DIR / 'backend' / 'peers.py'


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'无法加载 {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


net_client_mod = _load_module('groupmesh_net_client_test', NET_CLIENT_PATH)
tun_mod = _load_module('groupmesh_tun_test', TUN_PATH)
group_mod = _load_module('groupmesh_group_test', GROUP_PATH)
peers_mod = _load_module('groupmesh_peers_test', PEERS_PATH)
NetDaemonClient = net_client_mod.NetDaemonClient
NetDaemonError = net_client_mod.NetDaemonError
NetDaemonUnavailableError = net_client_mod.NetDaemonUnavailableError
TunManager = tun_mod.TunManager
encode_device_card = group_mod.encode_device_card
decode_device_card = group_mod.decode_device_card
parse_endpoint = peers_mod.Peers.parse_endpoint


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


class RegistrationCompatTest(unittest.TestCase):
    def setUp(self) -> None:
        self.private, self.public = cp.generate_sign_keypair()

    def test_old_registration_fields_bytes_and_signature_unchanged(self):
        record = new_registration(
            self.public, self.private, 1, [('::1', 19443)], ['docs'], ts=1000)
        self.assertFalse(record.tun_hub)
        self.assertEqual(record.wg_public, '')
        expected = {
            'device': cp.b64(self.public),
            'seq': 1,
            'endpoints': [['::1', 19443]],
            'shares': ['docs'],
            'ts': 1000,
        }
        self.assertEqual(record._to_fields(), expected)
        self.assertEqual(record.signature,
                         cp.sign(self.private, encode_fields(expected)))
        self.assertTrue(record.verify_signature())
        serialized = record.to_dict()
        self.assertNotIn('tun_hub', serialized)
        self.assertNotIn('wg_public', serialized)
        loaded = Registration.from_dict(serialized)
        self.assertFalse(loaded.tun_hub)
        self.assertEqual(loaded.wg_public, '')
        self.assertTrue(loaded.verify_signature())

    def test_new_fields_serialize_round_trip_and_verify(self):
        wg_public = cp.b64(b'\x22' * 32)
        record = new_registration(
            self.public, self.private, 1, [('192.168.1.2', 19443)], [],
            ts=1000, tun_hub=True, wg_public=wg_public)
        serialized = record.to_dict()
        self.assertIs(serialized['tun_hub'], True)
        self.assertEqual(serialized['wg_public'], wg_public)
        self.assertTrue(record.verify_signature())
        loaded = Registration.from_dict(serialized)
        self.assertTrue(loaded.tun_hub)
        self.assertEqual(loaded.wg_public, wg_public)
        self.assertTrue(loaded.verify_signature())

        only_wg = new_registration(
            self.public, self.private, 2, [('192.168.1.2', 19443)], [],
            ts=1000, wg_public=wg_public)
        self.assertNotIn('tun_hub', only_wg.to_dict())
        self.assertEqual(only_wg.to_dict()['wg_public'], wg_public)
        self.assertTrue(only_wg.verify_signature())

    def test_invalid_new_field_types_are_rejected(self):
        record = new_registration(
            self.public, self.private, 1, [('::1', 19443)], [], ts=1000)
        bad_hub = record.to_dict()
        bad_hub['tun_hub'] = 'yes'
        with self.assertRaises(RecordError):
            Registration.from_dict(bad_hub)
        bad_wg = record.to_dict()
        bad_wg['wg_public'] = 123
        with self.assertRaises(RecordError):
            Registration.from_dict(bad_wg)
        with self.assertRaises(RecordError):
            new_registration(self.public, self.private, 2,
                             [('::1', 19443)], [], ts=1000, tun_hub='yes')


class DeviceCardTest(unittest.TestCase):
    def _identity(self) -> Identity:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Identity.init(Path(tmp.name), 'alice', 'laptop')

    @staticmethod
    def _raw_card(payload: Any) -> str:
        raw = json.dumps(payload, ensure_ascii=False,
                         separators=(',', ':')).encode('utf-8')
        return 'gmcard1:' + base64.urlsafe_b64encode(raw).decode('ascii')

    def test_encode_decode_round_trip_and_optional_wg_public(self):
        identity = self._identity()
        card = encode_device_card(identity)
        self.assertTrue(card.startswith('gmcard1:'))
        self.assertEqual(decode_device_card(card), {
            'name': identity.principal.name,
            'principal': cp.b64(identity.principal.public_key),
            'device': cp.b64(identity.device.public_key),
            'wg_public': cp.b64(identity.device.wg_public),
        })
        legacy = self._raw_card({
            'v': 1,
            'name': 'bob',
            'principal': cp.b64(identity.principal.public_key),
            'device': cp.b64(identity.device.public_key),
        })
        decoded = decode_device_card(legacy)
        self.assertEqual(decoded['name'], 'bob')
        self.assertEqual(decoded['wg_public'], '')

    def test_invalid_cards_are_rejected(self):
        identity = self._identity()
        principal = cp.b64(identity.principal.public_key)
        device = cp.b64(identity.device.public_key)
        wg_public = cp.b64(identity.device.wg_public)
        cases = [
            'gm1:not-a-card',
            'gmcard1:!!!not-base64!!!',
            'gmcard1:' + base64.urlsafe_b64encode(
                b'not-json').decode('ascii'),
            self._raw_card([1, 2, 3]),
            self._raw_card({'principal': principal, 'device': device}),
            self._raw_card({'principal': principal}),
            self._raw_card({
                'principal': cp.b64(b'short'),
                'device': device,
            }),
            self._raw_card({
                'principal': principal,
                'device': cp.b64(b'\x01' * 32),
                'wg_public': cp.b64(b'short'),
            }),
            self._raw_card({
                'principal': principal,
                'device': device,
                'wg_public': 123,
            }),
            self._raw_card({
                'name': 123,
                'principal': principal,
                'device': device,
                'wg_public': wg_public,
            }),
        ]
        for card in cases:
            with self.subTest(card=card), self.assertRaises(RecordError):
                decode_device_card(card)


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

    def test_auto_hub_role_configures_all_peers_and_enables_forward(self):
        config = build_tun_config(
            self.hub, self.roster, self.registry,
            mode='auto', local_role='hub')
        self.assertTrue(config['enable_forward'])
        peers = self._peers_by_id(config)
        self.assertEqual(set(peers), {self.spoke.device.id, self.third.device.id})
        self.assertEqual(peers[self.spoke.device.id]['allowed_ips'],
                         ['10.144.200.2/32'])
        self.assertEqual(peers[self.spoke.device.id]['endpoint'],
                         '192.168.1.20:51820')
        self.assertEqual(peers[self.third.device.id]['allowed_ips'],
                         ['10.144.200.3/32'])

    def test_auto_dynamic_uses_discovered_hub_and_registry_wg_fallback(self):
        hub_key_b64 = cp.b64(self.hub.device.public_key)
        hub_entry_no_wg = RosterEntry(
            name='hub',
            principal_key=self.hub.principal.public_key,
            device_keys=[self.hub.device.public_key],
            device_vips={hub_key_b64: '10.144.200.1'},
        )
        roster = self._roster(
            [hub_entry_no_wg, self.spoke_entry, self.third_entry])
        registry = Registry()
        self.assertTrue(registry.add(new_registration(
            self.hub.device.public_key, self.hub.device.private_key, 1,
            [('2001:db8::10', 19443)], [], ts=1000,
            tun_hub=True, wg_public=cp.b64(self.hub.device.wg_public))))
        self.assertTrue(registry.add(new_registration(
            self.third.device.public_key, self.third.device.private_key, 1,
            [('192.168.1.30', 19443)], [], ts=1000)))

        config = build_tun_config(
            self.spoke, roster, registry, mode='auto',
            local_role='dynamic', wg_port=51999)
        self.assertFalse(config['enable_forward'])
        self.assertEqual(len(config['peers']), 1)
        peer = config['peers'][0]
        self.assertEqual(peer['device_id'], self.hub.device.id)
        self.assertEqual(peer['public_key'],
                         cp.b64(self.hub.device.wg_public))
        self.assertEqual(peer['allowed_ips'], ['10.144.200.0/24'])
        self.assertEqual(peer['endpoint'], '[2001:db8::10]:51999')

        hubs = discover_hubs(roster, registry)
        self.assertEqual(len(hubs), 1)
        self.assertEqual(hubs[0]['device_id'], self.hub.device.id)
        self.assertEqual(hubs[0]['name'], 'hub')
        self.assertEqual(hubs[0]['virtual_ip'], '10.144.200.1')
        self.assertEqual(hubs[0]['endpoint'], '[2001:db8::10]:51820')
        self.assertEqual(hubs[0]['pubkey'], cp.b64(self.hub.device.public_key))
        self.assertEqual(discover_hubs(
            roster, registry, exclude_device_key=self.hub.device.public_key), [])

    def test_auto_dynamic_without_hub_falls_back_to_direct_endpoints(self):
        registry = Registry()
        self.assertTrue(registry.add(new_registration(
            self.hub.device.public_key, self.hub.device.private_key, 1,
            [('2001:db8::10', 19443)], [], ts=1000)))
        config = build_tun_config(
            self.spoke, self.roster, registry,
            mode='auto', local_role='dynamic')
        self.assertFalse(config['enable_forward'])
        peers = self._peers_by_id(config)
        self.assertEqual(set(peers), {self.hub.device.id})
        self.assertEqual(peers[self.hub.device.id]['allowed_ips'],
                         ['10.144.200.1/32'])

    def test_peer_endpoints_exclude_virtual_subnet_addresses(self):
        registry = Registry()
        self.assertTrue(registry.add(new_registration(
            self.hub.device.public_key, self.hub.device.private_key, 1,
            [('10.144.200.1', 19443), ('203.0.113.9', 19443)], [],
            ts=1000, tun_hub=True,
            wg_public=cp.b64(self.hub.device.wg_public))))
        config = build_tun_config(
            self.spoke, self.roster, registry,
            mode='auto', local_role='dynamic')
        peer = config['peers'][0]
        self.assertEqual(peer['endpoint'], '203.0.113.9:51820')
        hubs = discover_hubs(self.roster, registry)
        self.assertEqual(hubs[0]['endpoint'], '203.0.113.9:51820')

        virtual_only = Registry()
        self.assertTrue(virtual_only.add(new_registration(
            self.hub.device.public_key, self.hub.device.private_key, 1,
            [('10.144.200.1', 19443)], [], ts=1000, tun_hub=True,
            wg_public=cp.b64(self.hub.device.wg_public))))
        self.assertEqual(discover_hubs(self.roster, virtual_only), [])
        fallback = build_tun_config(
            self.spoke, self.roster, virtual_only,
            mode='auto', local_role='dynamic')
        self.assertEqual(fallback['peers'], [])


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


class ShellNodeRegistryMergerTest(unittest.TestCase):
    def test_registry_push_prefers_registry_merger(self):
        from shell.groupmesh.node import Node

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        identity = Identity.init(Path(tmp.name), 'owner', 'owner-pc')
        host_registry = Registry()
        incoming = Registry()
        peer_private, peer_public = cp.generate_sign_keypair()
        self.assertTrue(incoming.add(new_registration(
            peer_public, peer_private, 1, [('192.168.1.9', 19443)], [],
            ts=1000)))
        calls: List[Registry] = []

        def merger(records: Registry) -> int:
            calls.append(records)
            return host_registry.merge(records)

        node = Node(identity=identity, roster=None, registry=host_registry,
                    registry_merger=merger)
        result = node._op_registry({
            'action': 'push', 'records': incoming.snapshot_dicts(),
        }, None)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['accepted'], 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(host_registry), 1)


class PeersParseEndpointTest(unittest.TestCase):
    def test_parse_endpoint_accepts_multiline_my_endpoint_text(self):
        text = (
            '设备名: alice\n'
            '设备公钥: AAAA\n'
            '地址:\n'
            '  192.168.31.16:19443\n'
            '  [2409:8a60:2abf:f5c0:94b8:7fff:fe0a:e9f0]:19443\n'
        )
        self.assertEqual(
            parse_endpoint(text),
            ('2409:8a60:2abf:f5c0:94b8:7fff:fe0a:e9f0', 19443))
        lan_only = '设备名: bob\n地址:\n  192.168.31.16:19443\n'
        self.assertEqual(parse_endpoint(lan_only),
                         ('192.168.31.16', 19443))
        self.assertEqual(parse_endpoint('  192.168.31.16:19443 '),
                         ('192.168.31.16', 19443))
        with self.assertRaises(ValueError):
            parse_endpoint('设备名: nobody\n地址:\n  （无）\n')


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


class _FakeSettings:
    def __init__(self, values: Optional[Dict[str, Any]] = None) -> None:
        self.values = dict(values or {})
        self.saved: List[Dict[str, Any]] = []

    def setting(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def save_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        self.saved.append(dict(settings))
        self.values.update(settings)
        return {'success': True}


class _FakeNode:
    def __init__(self) -> None:
        self.republished = 0

    def republish(self) -> None:
        self.republished += 1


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
            'role': 'dynamic', 'can_assign_vip': False,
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

    def test_set_role_persists_republishes_and_hot_syncs(self):
        settings = _FakeSettings({'tun_role': 'dynamic'})
        node = _FakeNode()
        self.client.running = True
        manager = TunManager(
            self.storage, self.registry, settings, _Rules(),
            client_factory=lambda: self.client, node=node)
        result = manager.set_role({'role': 'hub'})
        self.assertTrue(result['success'], result)
        self.assertEqual(result['role'], 'hub')
        self.assertEqual(settings.saved, [{'tun_role': 'hub'}])
        self.assertEqual(node.republished, 1)
        self.assertEqual(result['status']['local']['role'], 'hub')
        self.assertFalse(result['status']['local']['can_assign_vip'])
        self.assertTrue(self.client.applied)
        self.assertTrue(self.client.applied[-1]['enable_forward'])
        self.assertTrue(result['sync']['success'])

    def test_start_with_changed_local_role_republishes_node(self):
        settings = _FakeSettings({'tun_role': 'dynamic'})
        node = _FakeNode()
        manager = TunManager(
            self.storage, self.registry, settings, _Rules(),
            client_factory=lambda: self.client, node=node)
        result = manager.start({'local_role': 'hub'})
        self.assertTrue(result['success'], result)
        self.assertEqual(node.republished, 1)
        self.assertEqual(settings.saved, [{'tun_role': 'hub'}])
        again = manager.start({'local_role': 'hub'})
        self.assertTrue(again['success'], again)
        self.assertEqual(node.republished, 1)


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
        self.plugin.node.auto_start = mock.MagicMock(
            return_value={'success': True})
        self.addCleanup(self.plugin.on_unload)

    def test_plugin_exposes_tun_api_and_delegates_to_manager(self):
        initial_api = self.plugin.register_api()
        for name in ('get_tun_status', 'start_tun', 'stop_tun',
                     'install_tun_service', 'uninstall_tun_service',
                     'leave_group'):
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
        service_calls: List[tuple[Path, List[str]]] = []

        def service_runner(binary: Path, args: List[str]) -> int:
            service_calls.append((binary, list(args)))
            return 42

        self.plugin.tun = TunManager(
            self.plugin.storage, self.plugin.registry_store,
            self.plugin, _Rules(), client_factory=lambda: client,
            service_runner=service_runner)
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

        fake_binary = Path(r'C:\Program Files\Cubby\net\cubby-netd.exe')
        with mock.patch.object(tun_mod.os, 'name', 'nt'), \
             mock.patch.object(tun_mod, 'find_netd_binary',
                               return_value=fake_binary), \
             mock.patch.object(tun_mod, 'find_wintun_dll',
                               return_value=None):
            installed = api['install_tun_service']({
                'poll_timeout': 0.2, 'poll_interval': 0.01,
            })
            client.available = False
            uninstalled = api['uninstall_tun_service']({
                'poll_timeout': 0.2, 'poll_interval': 0.01,
            })
        self.assertTrue(installed['success'], installed)
        self.assertTrue(uninstalled['success'], uninstalled)
        self.assertEqual([args for _binary, args in service_calls], [
            ['--install-service'], ['--uninstall-service'],
        ])


class TunServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _FakeTunClient()
        self.calls: List[tuple[Path, List[str]]] = []
        self.fake_binary = Path(r'C:\Program Files\Cubby\net\cubby-netd.exe')
        self.fake_dll = Path(r'C:\Program Files\Cubby\net\wintun.dll')

    def _manager(self, runner):
        return TunManager(
            _FakeStorage(None, None), _FakeRegistry(), object(), _Rules(),
            client_factory=lambda: self.client, service_runner=runner)

    def test_get_status_reports_service_capability(self):
        manager = self._manager(lambda binary, args: 42)
        with mock.patch.object(tun_mod, 'find_netd_binary',
                               return_value=self.fake_binary), \
             mock.patch.object(tun_mod.os, 'name', 'nt'):
            found = manager.get_status()
        self.assertEqual(found['service'], {
            'binary_found': True, 'can_install': True,
        })
        with mock.patch.object(tun_mod, 'find_netd_binary',
                               return_value=None):
            missing = manager.get_status()
        self.assertEqual(missing['service'], {
            'binary_found': False, 'can_install': False,
        })

    def test_install_service_launches_with_wintun_and_waits_for_ready(self):
        def runner(binary: Path, args: List[str]) -> int:
            self.calls.append((binary, list(args)))
            self.client.available = True
            return 42

        manager = self._manager(runner)
        with mock.patch.object(tun_mod.os, 'name', 'nt'), \
             mock.patch.object(tun_mod, 'find_netd_binary',
                               return_value=self.fake_binary), \
             mock.patch.object(tun_mod, 'find_wintun_dll',
                               return_value=self.fake_dll):
            result = manager.install_service(
                poll_timeout=0.5, poll_interval=0.01)
        self.assertTrue(result['success'], result)
        self.assertEqual(self.calls, [(
            self.fake_binary,
            ['--install-service', '--wintun', str(self.fake_dll)],
        )])
        self.assertEqual(result['status']['service'], {
            'binary_found': True, 'can_install': True,
        })

    def test_install_service_reports_cancelled_uac(self):
        def runner(binary: Path, args: List[str]) -> int:
            self.calls.append((binary, list(args)))
            return 5

        manager = self._manager(runner)
        with mock.patch.object(tun_mod.os, 'name', 'nt'), \
             mock.patch.object(tun_mod, 'find_netd_binary',
                               return_value=self.fake_binary), \
             mock.patch.object(tun_mod, 'find_wintun_dll',
                               return_value=None):
            result = manager.install_service(
                poll_timeout=0.2, poll_interval=0.01)
        self.assertFalse(result['success'])
        self.assertEqual(result['code'], 'cancelled')
        self.assertTrue(result['error'])
        self.assertEqual(len(self.calls), 1)

    def test_install_service_not_found_when_binary_missing(self):
        manager = self._manager(lambda binary, args: 42)
        with mock.patch.object(tun_mod.os, 'name', 'nt'), \
             mock.patch.object(tun_mod, 'find_netd_binary',
                               return_value=None):
            result = manager.install_service()
        self.assertEqual(result, {
            'success': False, 'code': 'not_found',
            'error': '未找到 cubby-netd.exe，请先构建或重新安装 Cubby',
        })

    def test_install_service_times_out_and_uninstall_launches(self):
        def runner(binary: Path, args: List[str]) -> int:
            self.calls.append((binary, list(args)))
            return 42

        manager = self._manager(runner)
        self.client.available = False
        with mock.patch.object(tun_mod.os, 'name', 'nt'), \
             mock.patch.object(tun_mod, 'find_netd_binary',
                               return_value=self.fake_binary), \
             mock.patch.object(tun_mod, 'find_wintun_dll',
                               return_value=None):
            timed_out = manager.install_service(
                {'poll_timeout': 0.03, 'poll_interval': 0.01})
            uninstalled = manager.uninstall_service()
        self.assertFalse(timed_out['success'])
        self.assertEqual(timed_out['code'], 'timeout')
        self.assertIn('status', timed_out)
        self.assertTrue(uninstalled['success'])
        self.assertEqual([args for _binary, args in self.calls], [
            ['--install-service'], ['--uninstall-service'],
        ])


class PluginGroupTunnelFieldsTest(unittest.TestCase):
    def _plugin(self, label: str):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        module = load_sibling(str(PLUGIN_DIR / 'backend' / 'main.py'),
                              'main', 'group-mesh')
        manifest = json.loads(
            (PLUGIN_DIR / 'manifest.json').read_text(encoding='utf-8'))
        config = {'directories': {
            'data_root': str(Path(tmp.name) / f'data-{label}'),
        }}
        plugin = module.GroupMeshPlugin(manifest, config)
        plugin.node.auto_start = mock.MagicMock(
            return_value={'success': True})
        self.addCleanup(plugin.on_unload)
        return plugin

    def test_create_group_assigns_local_vip_and_wg_public(self):
        plugin = self._plugin('owner')
        self.assertTrue(
            plugin.identity.init_identity({'name': 'owner'})['success'])
        identity = plugin.storage.load_identity()
        keys = plugin.identity.get_device_keys()
        self.assertTrue(keys['success'])
        self.assertEqual(keys['principal'],
                         cp.b64(identity.principal.public_key))
        self.assertEqual(keys['device'], cp.b64(identity.device.public_key))
        self.assertEqual(keys['wg_public'],
                         cp.b64(identity.device.wg_public))
        self.assertEqual(keys['card'], encode_device_card(identity))
        self.assertEqual(decode_device_card(keys['card'])['device'],
                         keys['device'])
        self.assertEqual(keys['name'], 'owner')

        created = plugin.identity.create_group({'group': 'demo'})
        self.assertTrue(created['success'], created)
        roster = plugin.storage.load_roster()
        dev_b64 = cp.b64(identity.device.public_key)
        entry = roster.members[0]
        self.assertEqual(entry.device_vips[dev_b64], '10.144.200.1')
        self.assertEqual(entry.device_wg_keys[dev_b64],
                         cp.b64(identity.device.wg_public))
        self.assertTrue(roster.verify_signature())

    def test_add_member_assigns_unique_vips_and_preserves_existing(self):
        owner = self._plugin('owner')
        first = self._plugin('first')
        second = self._plugin('second')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(first.identity.init_identity({'name': 'first'})['success'])
        self.assertTrue(second.identity.init_identity({'name': 'second'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])

        owner_identity = owner.storage.load_identity()
        owner_key_b64 = cp.b64(owner_identity.device.public_key)
        first_identity = first.storage.load_identity()
        first_keys = first.identity.get_device_keys()
        first_added = owner.identity.add_member({
            'principal': first_keys['principal'],
            'device': first_keys['device'],
            'wg_public': first_keys['wg_public'],
            'name': 'first',
        })
        self.assertTrue(first_added['success'], first_added)
        self.assertEqual(first_added['version'], 2)

        second_identity = second.storage.load_identity()
        second_keys = second.identity.get_device_keys()
        second_added = owner.identity.add_member({
            'principal': second_keys['principal'],
            'device': second_keys['device'],
            'name': 'second',
        })
        self.assertTrue(second_added['success'], second_added)
        self.assertEqual(second_added['version'], 3)

        roster = owner.storage.load_roster()
        self.assertTrue(roster.verify_signature())
        entries = {m.name: m for m in roster.members}
        first_dev_b64 = cp.b64(first_identity.device.public_key)
        second_dev_b64 = cp.b64(second_identity.device.public_key)
        self.assertEqual(entries['owner'].device_vips[owner_key_b64],
                         '10.144.200.1')
        self.assertEqual(entries['first'].device_vips[first_dev_b64],
                         '10.144.200.2')
        self.assertEqual(entries['first'].device_wg_keys[first_dev_b64],
                         first_keys['wg_public'])
        self.assertEqual(entries['second'].device_vips[second_dev_b64],
                         '10.144.200.3')
        self.assertNotIn(second_dev_b64, entries['second'].device_wg_keys)

        extra_device = Device.create('first-extra',
                                     first_identity.principal)
        extra_dev_b64 = cp.b64(extra_device.public_key)
        extra_wg = cp.b64(extra_device.wg_public)
        extra_added = owner.identity.add_member({
            'principal': first_keys['principal'],
            'device': extra_dev_b64,
            'wg_public': extra_wg,
            'name': 'first',
        })
        self.assertTrue(extra_added['success'], extra_added)
        roster2 = owner.storage.load_roster()
        updated_first = next(m for m in roster2.members if m.name == 'first')
        self.assertEqual(updated_first.device_vips[first_dev_b64],
                         '10.144.200.2')
        self.assertEqual(updated_first.device_vips[extra_dev_b64],
                         '10.144.200.4')
        self.assertEqual(updated_first.device_wg_keys[extra_dev_b64],
                         extra_wg)
        self.assertTrue(roster2.verify_signature())

    def test_get_status_exposes_devices_detail_with_virtual_ip(self):
        owner = self._plugin('owner')
        member = self._plugin('member')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(member.identity.init_identity({'name': 'member'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])
        keys = member.identity.get_device_keys()
        added = owner.identity.add_member({
            'principal': keys['principal'],
            'device': keys['device'],
            'wg_public': keys['wg_public'],
            'name': 'member',
        })
        self.assertTrue(added['success'], added)

        status = owner.report.get_status()
        members = {m['name']: m for m in status['roster']['members']}
        owner_identity = owner.storage.load_identity()
        owner_member = members['owner']
        self.assertEqual(owner_member['principal_id'],
                         owner_identity.principal.id)
        self.assertEqual(owner_member['device_count'], 1)
        self.assertEqual(owner_member['virtual_ips'], ['10.144.200.1'])
        owner_short = owner_identity.device.public_key[:8].hex()
        owner_pub_b64 = cp.b64(owner_identity.device.public_key)
        self.assertEqual(owner_member['device_vips'],
                         {owner_short: '10.144.200.1'})
        self.assertEqual(owner_member['devices_detail'], [{
            'id': owner_short,
            'pubkey': owner_pub_b64,
            'virtual_ip': '10.144.200.1',
            'wg_public': cp.b64(owner_identity.device.wg_public),
        }])

        member_member = members['member']
        self.assertEqual(member_member['virtual_ips'], ['10.144.200.2'])
        member_detail = member_member['devices_detail'][0]
        self.assertEqual(member_detail['id'],
                         member.storage.load_identity().device.public_key[:8].hex())
        self.assertEqual(member_detail['pubkey'], keys['device'])
        self.assertEqual(member_detail['virtual_ip'], '10.144.200.2')
        self.assertEqual(member_detail['wg_public'], keys['wg_public'])

    def test_owner_start_repairs_legacy_roster_without_vip(self):
        owner = self._plugin('owner')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])
        identity = owner.storage.load_identity()
        legacy = owner.storage.load_roster()
        entry = legacy.members[0]
        entry.device_vips.clear()
        entry.device_wg_keys.clear()
        legacy.sign(identity.principal.private_key)
        owner.storage.save_roster(legacy)
        legacy_version = legacy.version

        client = _FakeTunClient()
        manager = TunManager(
            owner.storage, owner.registry_store, owner, _Rules(),
            client_factory=lambda: client)
        result = manager.start()
        self.assertTrue(result['success'], result)
        self.assertEqual(len(client.applied), 1)
        updated = owner.storage.load_roster()
        self.assertEqual(updated.version, legacy_version + 1)
        dev_b64 = cp.b64(identity.device.public_key)
        updated_entry = updated.members[0]
        self.assertEqual(updated_entry.device_vips[dev_b64], '10.144.200.1')
        self.assertEqual(updated_entry.device_wg_keys[dev_b64],
                         cp.b64(identity.device.wg_public))
        self.assertTrue(updated.verify_signature())

    def test_member_start_without_vip_returns_friendly_error(self):
        owner = self._plugin('owner')
        member = self._plugin('member')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(member.identity.init_identity({'name': 'member'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])
        keys = member.identity.get_device_keys()
        added = owner.identity.add_member({
            'principal': keys['principal'],
            'device': keys['device'],
            'wg_public': keys['wg_public'],
            'name': 'member',
        })
        self.assertTrue(added['success'], added)

        owner_identity = owner.storage.load_identity()
        roster = owner.storage.load_roster()
        member_entry = next(m for m in roster.members if m.name == 'member')
        member_b64 = cp.b64(member.storage.load_identity().device.public_key)
        member_entry.device_vips.pop(member_b64, None)
        member_entry.device_wg_keys.pop(member_b64, None)
        roster.sign(owner_identity.principal.private_key)
        owner.storage.save_roster(roster)
        invite = owner.identity.get_invite()['invite']
        joined = member.identity.join_group({'invite': invite})
        self.assertTrue(joined['success'], joined)
        self.assertTrue(joined['in_roster'])

        client = _FakeTunClient()
        manager = TunManager(
            member.storage, member.registry_store, member, _Rules(),
            client_factory=lambda: client)
        result = manager.start()
        self.assertFalse(result['success'])
        self.assertEqual(result['code'], 'bad_request')
        self.assertIn('团体名单尚未给本机分配虚拟 IP', result['error'])
        self.assertIn('请群主开启一次虚拟局域网', result['error'])
        self.assertEqual(client.applied, [])

    def test_add_member_with_device_card_assigns_vip_and_wg(self):
        owner = self._plugin('owner')
        first = self._plugin('first')
        second = self._plugin('second')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(first.identity.init_identity({'name': 'first'})['success'])
        self.assertTrue(second.identity.init_identity({'name': 'second'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])

        first_card = first.identity.get_device_keys()['card']
        first_added = owner.identity.add_member({'card': first_card})
        self.assertTrue(first_added['success'], first_added)
        self.assertEqual(first_added['virtual_ip'], '10.144.200.2')
        self.assertIn('invite', first_added)
        roster = owner.storage.load_roster()
        first_entry = next(m for m in roster.members if m.name == 'first')
        first_identity = first.storage.load_identity()
        first_dev_b64 = cp.b64(first_identity.device.public_key)
        self.assertEqual(first_entry.device_vips[first_dev_b64],
                         '10.144.200.2')
        self.assertEqual(first_entry.device_wg_keys[first_dev_b64],
                         cp.b64(first_identity.device.wg_public))

        second_card = second.identity.get_device_keys()['card']
        second_added = owner.identity.add_member({
            'card': second_card,
            'name': 'card-override',
        })
        self.assertTrue(second_added['success'], second_added)
        self.assertEqual(second_added['virtual_ip'], '10.144.200.3')
        roster2 = owner.storage.load_roster()
        second_entry = next(
            m for m in roster2.members if m.name == 'card-override')
        second_identity = second.storage.load_identity()
        second_dev_b64 = cp.b64(second_identity.device.public_key)
        self.assertEqual(second_entry.device_vips[second_dev_b64],
                         '10.144.200.3')
        self.assertEqual(second_entry.device_wg_keys[second_dev_b64],
                         cp.b64(second_identity.device.wg_public))
        self.assertTrue(roster2.verify_signature())

    def test_leave_group_cleans_group_files_and_preserves_identity(self):
        owner = self._plugin('owner')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])
        owner.report.get_status()
        self.assertEqual(owner.node.auto_start.call_args,
                         mock.call(True, True))
        identity = owner.storage.load_identity()
        identity_dir = owner.storage.identity_dir
        owner.registry_store.ensure()
        owner.registry_store.add_and_save(new_registration(
            identity.device.public_key, identity.device.private_key, 1,
            [('192.168.1.2', 19443)], [], ts=1000))
        self.assertEqual(owner.registry_store.size(), 1)
        for name in ('state.json', 'shares.json', 'share_roots.json'):
            (identity_dir / name).write_text('{}', encoding='utf-8')
        owner.storage.save_manual_peers([
            {'host': '192.168.1.9', 'port': 19443, 'name': 'peer'},
        ])
        owner.facts.mark_unreachable(('192.168.1.9', 19443), 'timeout')
        owner.facts.set_notice({'version': 1})
        owner.node._auto_start_attempted = True
        owner.node.stop = mock.MagicMock(return_value={'success': True})
        owner.pulse.request(roster_dirty=True, registry_dirty=True)
        self.assertEqual(owner.pulse.dirty(), (True, True))
        self.assertTrue((identity_dir / 'roster.json').is_file())
        self.assertTrue((identity_dir / 'roster-history.json').is_file())
        self.assertTrue((identity_dir / 'registry.json').is_file())
        principal_file = identity_dir / 'principal.json'
        device_files = sorted((identity_dir / 'devices').glob('*.json'))

        left = owner.identity.leave_group()
        self.assertEqual(left, {'success': True, 'left': True})
        for name in ('roster.json', 'roster-history.json', 'registry.json',
                     'state.json', 'shares.json', 'share_roots.json'):
            self.assertFalse((identity_dir / name).exists())
        self.assertTrue(principal_file.is_file())
        self.assertTrue(device_files)
        for path in device_files:
            self.assertTrue(path.is_file())
        self.assertIsNone(owner.storage.load_roster())
        self.assertIsNotNone(owner.storage.load_identity())
        self.assertEqual(owner.storage.load_identity().device.id,
                         identity.device.id)
        self.assertEqual(owner.registry_store.size(), 0)
        self.assertIsNotNone(owner.registry_store.registry)
        self.assertEqual(owner.storage.load_manual_peers(), [])
        self.assertEqual(owner.facts.unreachable_list(), [])
        self.assertIsNone(owner.facts.notice)
        self.assertTrue(owner.node.stop.called)
        self.assertFalse(owner.node._auto_start_attempted)
        self.assertEqual(owner.pulse.dirty(), (False, False))

    def test_join_group_cross_group_requires_replace_and_switches(self):
        owner_a = self._plugin('owner-a')
        owner_b = self._plugin('owner-b')
        member = self._plugin('member')
        self.assertTrue(owner_a.identity.init_identity({'name': 'owner-a'})['success'])
        self.assertTrue(owner_b.identity.init_identity({'name': 'owner-b'})['success'])
        self.assertTrue(member.identity.init_identity({'name': 'member'})['success'])
        created_a = owner_a.identity.create_group({'group': 'alpha'})
        created_b = owner_b.identity.create_group({'group': 'beta'})
        self.assertTrue(created_a['success'], created_a)
        self.assertTrue(created_b['success'], created_b)
        joined_a = member.identity.join_group({'invite': created_a['invite']})
        self.assertTrue(joined_a['success'], joined_a)

        blocked = member.identity.join_group({'invite': created_b['invite']})
        self.assertFalse(blocked['success'])
        self.assertEqual(blocked['code'], 'already_in_group')
        self.assertEqual(blocked['current_group'], 'alpha')
        self.assertEqual(blocked['target_group'], 'beta')
        self.assertEqual(
            blocked['error'],
            '本机当前已在团体「alpha」中，请先退出当前团体，'
            '或勾选“退出原团体并加入新团体”')
        self.assertEqual(member.storage.load_roster().group, 'alpha')

        member_identity = member.storage.load_identity()
        switched = member.identity.join_group({
            'invite': created_b['invite'],
            'replace': True,
        })
        self.assertTrue(switched['success'], switched)
        self.assertEqual(switched['group'], 'beta')
        self.assertFalse(switched['updated'])
        roster = member.storage.load_roster()
        self.assertEqual(roster.group, 'beta')
        self.assertEqual(roster.owner_key,
                         owner_b.storage.load_identity().principal.public_key)
        self.assertEqual(member.storage.load_identity().device.id,
                         member_identity.device.id)

    def test_topology_callbacks_fire_for_group_and_node_updates(self):
        owner = self._plugin('owner')
        member = self._plugin('member')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(member.identity.init_identity({'name': 'member'})['success'])
        owner_sync = mock.MagicMock(return_value={'success': True})
        owner.tun.sync_if_running = owner_sync
        member_sync = mock.MagicMock(return_value={'success': True})
        member.tun.sync_if_running = member_sync

        created = owner.identity.create_group({'group': 'demo'})
        self.assertTrue(created['success'], created)
        owner.report.get_status()
        self.assertEqual(owner.node.auto_start.call_args,
                         mock.call(True, True))
        keys = member.identity.get_device_keys()
        added = owner.identity.add_member({
            'principal': keys['principal'],
            'device': keys['device'],
            'name': 'member',
        })
        self.assertTrue(added['success'], added)
        self.assertTrue(owner_sync.called)

        owner_sync.reset_mock()
        owner.node._save_roster_and_notify(owner.storage.load_roster())
        self.assertEqual(owner_sync.call_count, 1)
        incoming = Registry()
        peer_private, peer_public = cp.generate_sign_keypair()
        self.assertTrue(incoming.add(new_registration(
            peer_public, peer_private, 1, [('192.168.1.9', 19443)], [],
            ts=1000)))
        owner.registry_store.ensure()
        self.assertEqual(
            owner.node._merge_registry_and_notify(incoming), 1)
        self.assertEqual(owner_sync.call_count, 2)

        joined = member.identity.join_group({'invite': added['invite']})
        self.assertTrue(joined['success'], joined)
        self.assertTrue(member_sync.called)
        member.report.get_status()
        self.assertEqual(member.node.auto_start.call_args,
                         mock.call(True, True))

    def test_fetch_registry_from_fetches_roster_before_registry(self):
        owner = self._plugin('owner')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])
        identity = owner.storage.load_identity()
        roster = owner.storage.load_roster()
        owner.registry_store.ensure()
        sync = mock.MagicMock(return_value={'success': True})
        owner.tun.sync_if_running = sync
        calls: List[str] = []

        class _Conn:
            def close(self) -> None:
                calls.append('close')

        owner.discovery._connections.open_dedicated = (
            lambda *args, **kwargs: _Conn())
        incoming = Registry()
        peer_private, peer_public = cp.generate_sign_keypair()
        self.assertTrue(incoming.add(new_registration(
            peer_public, peer_private, 1, [('192.168.1.9', 19443)], [],
            ts=1000)))
        from shell.groupmesh import client as mesh_client

        def fake_roster(*args, **kwargs):
            calls.append('roster')
            return

        def fake_registry(*args, **kwargs):
            calls.append('registry')
            return incoming

        with mock.patch.object(mesh_client, 'fetch_roster',
                               side_effect=fake_roster), \
             mock.patch.object(mesh_client, 'fetch_registry',
                               side_effect=fake_registry):
            accepted = owner.discovery.fetch_registry_from(
                ('192.168.1.9', 19443), identity, roster)
        self.assertEqual(accepted, 1)
        self.assertEqual(calls[:2], ['roster', 'registry'])
        self.assertIn('close', calls)
        self.assertTrue(sync.called)

    def test_adopt_remote_roster_notifies_topology(self):
        owner = self._plugin('owner')
        member = self._plugin('member')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(member.identity.init_identity({'name': 'member'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])
        roster = owner.storage.load_roster()
        sync = mock.MagicMock(return_value={'success': True})
        member.tun.sync_if_running = sync
        from shell.groupmesh import client as mesh_client

        class _Conn:
            pass

        with mock.patch.object(mesh_client, 'fetch_roster',
                               return_value=roster):
            member.discovery.adopt_remote_roster(
                _Conn(), ('192.168.1.9', 19443))
        self.assertTrue(sync.called)
        self.assertEqual(member.storage.load_roster().group, 'demo')

    def test_gm2_invite_carries_bootstrap_and_writes_manual_peers(self):
        owner = self._plugin('owner')
        member = self._plugin('member')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(
            owner.identity.create_group({'group': 'demo'})['success'])
        roster = owner.storage.load_roster()
        invite = owner.identity.invite_string(roster, [
            ['10.144.200.5', 19443],
            ['127.0.0.1', 19443],
            ['203.0.113.7', 19443],
        ])
        self.assertTrue(invite.startswith('gm2:'))
        raw = base64.urlsafe_b64decode(invite[4:].encode('ascii'))
        payload = json.loads(raw.decode('utf-8'))
        self.assertEqual(payload['v'], 2)
        self.assertEqual(payload['bootstrap']['endpoints'],
                         [['203.0.113.7', 19443]])
        gm1 = owner.identity.invite_string(roster)
        self.assertTrue(gm1.startswith('gm1:'))

        pending = mock.MagicMock()
        member.identity._on_join_pending = pending
        joined = member.identity.join_group({'invite': invite})
        self.assertTrue(joined['success'], joined)
        self.assertEqual(joined['group'], 'demo')
        peers = member.storage.load_manual_peers()
        self.assertEqual(len(peers), 1)
        self.assertEqual((peers[0]['host'], peers[0]['port']),
                         ('203.0.113.7', 19443))
        pending.assert_called_once()

        other = self._plugin('other')
        old_joined = other.identity.join_group({'invite': gm1})
        self.assertTrue(old_joined['success'], old_joined)
        self.assertEqual(other.storage.load_roster().group, 'demo')

    def test_create_and_join_auto_initialize_identity(self):
        creator = self._plugin('creator')
        self.assertIsNone(creator.storage.load_identity())
        created = creator.identity.create_group({'group': 'auto-create'})
        self.assertTrue(created['success'], created)
        self.assertIsNotNone(creator.storage.load_identity())
        self.assertEqual(creator.storage.load_roster().group, 'auto-create')

        joiner = self._plugin('joiner')
        self.assertIsNone(joiner.storage.load_identity())
        joined = joiner.identity.join_group({'invite': created['invite']})
        self.assertTrue(joined['success'], joined)
        self.assertIsNotNone(joiner.storage.load_identity())
        self.assertEqual(joiner.storage.load_roster().group, 'auto-create')


class JoinRequestE2ETest(unittest.TestCase):
    def _real_plugin(self, label: str):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        from shell.backend.settings_store import SettingsStore
        module = load_sibling(str(PLUGIN_DIR / 'backend' / 'main.py'),
                              'main', 'group-mesh')
        manifest = json.loads(
            (PLUGIN_DIR / 'manifest.json').read_text(encoding='utf-8'))
        plugin = module.GroupMeshPlugin(manifest, {
            'directories': {
                'data_root': str(Path(tmp.name) / f'data-{label}'),
            },
        })
        plugin._settings_store = SettingsStore(
            str(Path(tmp.name) / f'settings-{label}'))
        plugin.update_setting('port', 0)
        plugin.update_setting('bind', '127.0.0.1')
        self.addCleanup(plugin.on_unload)
        return plugin

    def test_non_member_join_request_approval_grants_vip(self):
        owner = self._real_plugin('owner')
        member = self._real_plugin('member')
        self.assertTrue(owner.identity.init_identity({'name': 'owner'})['success'])
        self.assertTrue(member.identity.init_identity({'name': 'member'})['success'])
        created = owner.identity.create_group({'group': 'e2e-group'})
        self.assertTrue(created['success'], created)
        owner.report.get_status()
        self.assertTrue(owner.node.status()['running'])
        owner_listening = owner.node.listening
        self.assertIsNotNone(owner_listening)
        owner_host, owner_port = owner_listening

        joined = member.identity.join_group({'invite': created['invite']})
        self.assertTrue(joined['success'], joined)
        member.report.get_status()
        self.assertTrue(member.node.status()['running'])
        member_listening = member.node.listening
        self.assertIsNotNone(member_listening)
        b_identity = member.storage.load_identity()
        b_roster = member.storage.load_roster()

        from shell.groupmesh import client as mesh_client
        payload = {
            'name': 'member',
            'principal': cp.b64(b_identity.principal.public_key),
            'device': cp.b64(b_identity.device.public_key),
            'wg_public': cp.b64(b_identity.device.wg_public),
            'endpoints': [['127.0.0.1', int(member_listening[1])]],
        }
        connection = mesh_client.open_connection(
            str(owner_host), int(owner_port), b_identity, b_roster, timeout=5.0)
        try:
            response = mesh_client.send_join_request(connection, payload)
        finally:
            connection.close()
        self.assertTrue(response.get('accepted'))

        status = owner.report.get_status()
        pending = status['roster']['pending_requests']
        self.assertEqual(len(pending), 1)
        device_id = pending[0]['device_id']
        self.assertEqual(device_id, b_identity.device.id)
        api = owner.register_api()
        approved = api['approve_join_request']({'device_id': device_id})
        self.assertTrue(approved['success'], approved)
        self.assertEqual(approved['virtual_ip'], '10.144.200.2')
        owner_roster = owner.storage.load_roster()
        self.assertEqual(owner_roster.version, 2)
        b_entry = owner_roster.entry_of_device(b_identity.device.public_key)
        self.assertIsNotNone(b_entry)
        self.assertEqual(
            b_entry.device_vips[cp.b64(b_identity.device.public_key)],
            '10.144.200.2')
        self.assertEqual(
            owner.report.get_status()['roster']['pending_requests'], [])
        manual = owner.storage.load_manual_peers()
        self.assertTrue(any(
            p.get('host') == '127.0.0.1'
            and int(p.get('port') or 0) == int(member_listening[1])
            for p in manual))

        member.discovery.fetch_registry_from(
            (str(owner_host), int(owner_port)), b_identity, b_roster)
        b_updated = member.storage.load_roster()
        self.assertEqual(b_updated.version, 2)
        b_local = b_updated.entry_of_device(b_identity.device.public_key)
        self.assertIsNotNone(b_local)
        self.assertEqual(
            b_local.device_vips[cp.b64(b_identity.device.public_key)],
            '10.144.200.2')


if __name__ == '__main__':
    unittest.main()
