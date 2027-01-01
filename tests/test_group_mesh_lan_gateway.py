"""M2-A LAN gateway contract tests.

Exercises the plugin-facing §5.3 API surface without needing a built native
agent: interface listing, opt-in/scope orthogonality, single active publishing
space, reserved/SSRF port rejection, manual room lifecycle, echo filtering and
room/proxy quotas.
"""

from __future__ import annotations

import base64
import importlib.util
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.space_dag import device_id_of


def _load_backend_module(name: str, filename: str):
    path = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'backend' / filename
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_CONST = _load_backend_module('test_gm_lan_const', 'const.py')
_TUN = _load_backend_module('test_gm_lan_tun_api', 'tun_api.py')
RULES = _CONST.RULES


class _Notifier:
    def __init__(self) -> None:
        self.revision = 0

    def bump(self) -> None:
        self.revision += 1


class _FakeAgent:
    def __init__(self, available: bool = False) -> None:
        self.available = available
        self.calls: List[Tuple[str, Dict[str, Any]]] = []

    def call_json(self, method: str, body: Dict[str, Any]) -> Dict[str, Any]:
        self.calls.append((method, body))
        raise MeshError('unsupported', f'LAN gateway method {method} is not implemented yet')


class _FakeCoordinator:
    def __init__(self, spaces: Dict[str, Dict[str, Any]]) -> None:
        self.spaces = spaces
        self.agent = _FakeAgent(available=False)
        self.notifier = _Notifier()
        self.local_opt_in: Dict[str, bool] = {}
        self.lan_hook: Any = None
        self.opt_in_provider: Any = None
        self.flask_port: Optional[int] = None

    def get_account(self) -> Dict[str, Any]:
        return {'initialized': True, 'device_key': 'local_dev', 'account_pub': 'acct'}

    def list_spaces(self) -> Dict[str, Any]:
        return {
            'success': True,
            'spaces': [
                {
                    'id': sid,
                    'tun_effective': bool(cfg.get('tun_effective', True)),
                    'conflicted': bool(cfg.get('conflicted', False)),
                    'lan_discovery_enabled': bool(cfg.get('lan_discovery_enabled', True)),
                    'role': str(cfg.get('role') or 'owner'),
                }
                for sid, cfg in self.spaces.items()
            ],
        }

    def lan_gateway_snapshot(self, space_id: str) -> Optional[Dict[str, Any]]:
        cfg = self.spaces.get(space_id)
        if cfg is None:
            return None
        return {
            'space_id': space_id,
            'local_vip': str(cfg.get('local_vip') or '127.0.0.1'),
            'lan_discovery_enabled': bool(cfg.get('lan_discovery_enabled', True)),
            'allowed_peer_vips': list(cfg.get('allowed_peer_vips') or []),
            'allowed_peers': list(cfg.get('allowed_peers') or []),
            'conflicted': bool(cfg.get('conflicted', False)),
            'role': str(cfg.get('role') or 'owner'),
        }

    def lan_gateway_snapshots(self) -> List[Dict[str, Any]]:
        snapshots = []
        for sid in self.spaces:
            snap = self.lan_gateway_snapshot(sid)
            if snap is not None:
                snapshots.append(snap)
        return snapshots

    def set_local_lan_opt_in_provider(self, provider: Any) -> None:
        self.opt_in_provider = provider

    def set_lan_gateway_hook(self, hook: Any) -> None:
        self.lan_hook = hook

    def set_local_lan_opt_in(self, space_id: str, enabled: bool) -> None:
        self.local_opt_in[space_id] = bool(enabled)

    def setting(self, key: str, default: Any = None) -> Any:
        if (
            key in ('flask_port', 'web_port', 'server_port', 'http_port')
            and self.flask_port is not None
        ):
            return self.flask_port
        return default

    def get_tun_status(self, space_id: str = '') -> Dict[str, Any]:
        cfg = self.spaces.get(space_id)
        enabled = bool(cfg and cfg.get('tun_effective', True))
        return {'daemon': {'running': enabled, 'virtual_spaces': [
            {'space_id': space_id, 'enabled': enabled, 'address_present': enabled}
        ]}}

    def get_status(self, space_id: str = '') -> Dict[str, Any]:
        return {'success': True, 'space_id': space_id}


def _interface_payload() -> List[Dict[str, Any]]:
    return [
        {
            'name': 'loopback',
            'ipv4': '127.0.0.1',
            'prefix_len': 8,
            'subnet_cidr': '127.0.0.0/8',
            'kind': 'loopback',
        },
        {
            'name': 'Ethernet',
            'ipv4': '192.168.31.10',
            'prefix_len': 24,
            'subnet_cidr': '192.168.31.0/24',
            'kind': 'lan',
        },
    ]


def _listening_tcp_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(('127.0.0.1', 0))
    sock.listen(8)
    return sock


class LanGatewayApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix='cubby-lan-gw-'))
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.sockets: List[socket.socket] = []
        self.spaces: Dict[str, Dict[str, Any]] = {
            'a' * 32: {
                'local_vip': '127.0.0.1',
                'lan_discovery_enabled': True,
                'tun_effective': True,
                'allowed_peer_vips': ['127.0.0.2'],
            },
            'b' * 32: {
                'local_vip': '127.0.0.1',
                'lan_discovery_enabled': True,
                'tun_effective': True,
                'allowed_peer_vips': ['127.0.0.3'],
            },
            'c' * 32: {
                'local_vip': '127.0.0.1',
                'lan_discovery_enabled': False,
                'tun_effective': True,
            },
            'd' * 32: {
                'local_vip': '127.0.0.1',
                'lan_discovery_enabled': True,
                'tun_effective': False,
            },
            'e' * 32: {
                'local_vip': '127.0.0.1',
                'lan_discovery_enabled': True,
                'tun_effective': True,
                'conflicted': True,
            },
        }
        self.coord = _FakeCoordinator(self.spaces)
        self.api = _TUN.TunApi(self.coord, RULES)
        patcher = mock.patch.object(_TUN, 'discover_lan_interfaces', side_effect=_interface_payload)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._cleanup_rooms)

    def _cleanup_rooms(self) -> None:
        with self.api._lan_lock:
            keys = list(self.api._lan_rooms.keys())
        for space_id, room_id in keys:
            self.api.withdraw_lan_room({'space_id': space_id, 'room_id': room_id})
        for sock in self.sockets:
            try:
                sock.close()
            except OSError:
                pass

    def _enable_space(
        self,
        space_id: str,
        *,
        publish_host: bool = True,
        announce_scope: str = 'loopback',
        interface_ipv4: str = '',
        lan_share_to_subnet: bool = False,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            'space_id': space_id,
            'receive_enabled': True,
            'publish_host': publish_host,
            'announce_scope': announce_scope,
            'lan_share_to_subnet': lan_share_to_subnet,
        }
        if interface_ipv4:
            payload['interface_ipv4'] = interface_ipv4
        return self.api.set_local_lan_discovery(payload)

    def test_lan_host_device_is_short_fingerprint(self) -> None:
        long_key = base64.b64encode(b'k' * 1952).decode('ascii')
        self.coord.get_account = lambda: {
            'initialized': True,
            'device_key': long_key,
            'account_pub': 'acct',
        }
        host_device = self.api._lan._lan_host_device()
        self.assertEqual(host_device, device_id_of(long_key))
        self.assertLessEqual(len(host_device), 24)

    def test_list_lan_interfaces_contract(self) -> None:
        res = self.api.list_lan_interfaces()
        self.assertTrue(res['success'], res)
        interfaces = res['interfaces']
        self.assertIsInstance(interfaces, list)
        self.assertTrue(any(item['ipv4'] == '127.0.0.1' for item in interfaces))
        for item in interfaces:
            self.assertEqual(
                set(item.keys()),
                {'name', 'ipv4', 'prefix_len', 'subnet_cidr', 'kind'},
            )
            self.assertIsInstance(item['prefix_len'], int)
            self.assertIn(item['kind'], ('lan', 'loopback'))
            self.assertRegex(item['subnet_cidr'], r'^\d+\.\d+\.\d+\.\d+/\d+$')

    def test_set_local_lan_discovery_scope_validation_and_single_publish_space(self) -> None:
        sid_a = 'a' * 32
        sid_b = 'b' * 32
        ok = self._enable_space(sid_a)
        self.assertTrue(ok['success'], ok)
        self.assertTrue(ok['effective'])
        self.assertEqual(ok['state'], 'active')
        self.assertEqual(ok['local']['announce_scope'], 'loopback')
        self.assertIs(ok['local']['lan_share_to_subnet'], False)
        self.assertTrue(self.coord.local_opt_in.get(sid_a))

        bad_bool = self.api.set_local_lan_discovery(
            {'space_id': sid_a, 'receive_enabled': 'yes'}
        )
        self.assertFalse(bad_bool['success'])
        self.assertEqual(bad_bool['code'], 'bad_request')
        bad_scope = self.api.set_local_lan_discovery(
            {'space_id': sid_a, 'receive_enabled': True, 'announce_scope': 'public'}
        )
        self.assertFalse(bad_scope['success'])
        self.assertEqual(bad_scope['code'], 'bad_request')
        bad_share = self.api.set_local_lan_discovery(
            {
                'space_id': sid_a,
                'receive_enabled': True,
                'announce_scope': 'loopback',
                'lan_share_to_subnet': True,
            }
        )
        self.assertFalse(bad_share['success'])
        self.assertEqual(bad_share['code'], 'bad_request')
        missing_iface = self.api.set_local_lan_discovery(
            {'space_id': sid_a, 'receive_enabled': True, 'announce_scope': 'lan'}
        )
        self.assertFalse(missing_iface['success'])
        self.assertEqual(missing_iface['code'], 'interface_unavailable')
        bogus_iface = self.api.set_local_lan_discovery(
            {
                'space_id': sid_a,
                'receive_enabled': True,
                'announce_scope': 'lan',
                'interface_ipv4': '10.99.99.99',
            }
        )
        self.assertFalse(bogus_iface['success'])
        self.assertEqual(bogus_iface['code'], 'interface_unavailable')

        lan_ok = self._enable_space(
            sid_a,
            announce_scope='lan',
            interface_ipv4='192.168.31.10',
        )
        self.assertTrue(lan_ok['success'], lan_ok)
        self.assertEqual(lan_ok['local']['announce_scope'], 'lan')
        share_ok = self._enable_space(
            sid_a,
            announce_scope='lan',
            interface_ipv4='192.168.31.10',
            lan_share_to_subnet=True,
        )
        self.assertTrue(share_ok['success'], share_ok)
        self.assertIs(share_ok['local']['lan_share_to_subnet'], True)

        # Publishing space conflict: only one space may stay in publishing mode.
        conflict = self._enable_space(sid_b, publish_host=True)
        self.assertFalse(conflict['success'])
        self.assertEqual(conflict['code'], 'publish_space_conflict')
        self._enable_space(sid_a, publish_host=False)
        switched = self._enable_space(sid_b, publish_host=True)
        self.assertTrue(switched['success'], switched)

        missing = self.api.set_local_lan_discovery(
            {'space_id': 'f' * 32, 'receive_enabled': True}
        )
        self.assertFalse(missing['success'])
        self.assertEqual(missing['code'], 'not_found')

        restricted = self._enable_space('c' * 32, publish_host=False)
        self.assertTrue(restricted['success'], restricted)
        self.assertFalse(restricted['effective'])
        self.assertEqual(restricted['state'], 'restricted')
        tun_restricted = self._enable_space('d' * 32, publish_host=False)
        self.assertFalse(tun_restricted['effective'])
        self.assertEqual(tun_restricted['state'], 'restricted')
        self._enable_space('b' * 32, publish_host=False)
        conflicted = self._enable_space('e' * 32, publish_host=True)
        self.assertTrue(conflicted['success'], conflicted)
        self.assertFalse(conflicted['effective'])
        self.assertEqual(conflicted['state'], 'restricted')

    def test_publish_manual_room_success_withdraw_and_status(self) -> None:
        sid = 'a' * 32
        self.assertTrue(self._enable_space(sid)['success'])
        game_sock = _listening_tcp_socket()
        self.sockets.append(game_sock)
        game_port = int(game_sock.getsockname()[1])
        published = self.api.publish_manual_lan_room(
            {'space_id': sid, 'game_port': game_port, 'motd': 'Test LAN Room'}
        )
        self.assertTrue(published['success'], published)
        room = published['room']
        self.assertEqual(room['game_port'], game_port)
        self.assertEqual(room['source'], 'manual')
        self.assertNotEqual(room['forward_port'], game_port)
        self.assertEqual(room['state'], 'advertising')
        self.assertRegex(room['room_id'], r'^[0-9a-f]{16}$')
        self.assertGreater(room['expires_at'], int(time.time() * 1000))

        status = self.api.get_lan_gateway_status({'space_id': sid})
        self.assertTrue(status['success'], status)
        self.assertIn(sid, status['local_settings'])
        self.assertEqual(status['local_settings'][sid]['announce_scope'], 'loopback')
        self.assertTrue(any(item['ipv4'] == '127.0.0.1' for item in status['interfaces']))
        self.assertTrue(
            any(item['room_id'] == room['room_id'] for item in status['rooms'])
        )
        self.assertGreaterEqual(status['counters']['rooms_published'], 1)
        listed_room = next(
            item for item in status['rooms'] if item['room_id'] == room['room_id']
        )
        self.assertTrue(listed_room['local_proxies'])

        withdrawn = self.api.withdraw_lan_room(
            {'space_id': sid, 'room_id': room['room_id']}
        )
        self.assertTrue(withdrawn['success'], withdrawn)
        status_after = self.api.get_lan_gateway_status({'space_id': sid})
        self.assertFalse(
            any(item['room_id'] == room['room_id'] for item in status_after['rooms'])
        )
        idempotent = self.api.withdraw_lan_room(
            {'space_id': sid, 'room_id': room['room_id']}
        )
        self.assertTrue(idempotent['success'], idempotent)
        missing_room = self.api.withdraw_lan_room({'space_id': sid})
        self.assertFalse(missing_room['success'])
        self.assertEqual(missing_room['code'], 'bad_request')

    def test_ssrf_and_reserved_port_rejection(self) -> None:
        sid = 'a' * 32
        self.assertTrue(self._enable_space(sid)['success'])
        self.coord.flask_port = 18123
        for port in (80, 1023, 65536, -1, '25565', True):
            res = self.api.publish_manual_lan_room(
                {'space_id': sid, 'game_port': port}
            )
            self.assertFalse(res['success'])
            self.assertEqual(res['code'], 'port_invalid', res)
        for port in (19443, 19444, 51820, 18123):
            res = self.api.publish_manual_lan_room(
                {'space_id': sid, 'game_port': port}
            )
            self.assertFalse(res['success'])
            self.assertEqual(res['code'], 'port_reserved', res)
        missing = self.api.publish_manual_lan_room({'space_id': sid})
        self.assertFalse(missing['success'])
        self.assertEqual(missing['code'], 'bad_request')

        game_sock = _listening_tcp_socket()
        self.sockets.append(game_sock)
        game_port = int(game_sock.getsockname()[1])
        for local_address in ('8.8.8.8', '169.254.169.254', 'example.com', '127.1.2.3.nip.io'):
            res = self.api.publish_manual_lan_room(
                {
                    'space_id': sid,
                    'game_port': game_port,
                    'local_address': local_address,
                }
            )
            self.assertFalse(res['success'], local_address)
            self.assertEqual(res['code'], 'bad_request', res)
        # Non-listening local endpoint must fail host_forward_failed (no fake success).
        closed_sock = _listening_tcp_socket()
        closed_port = int(closed_sock.getsockname()[1])
        closed_sock.close()
        unreachable = self.api.publish_manual_lan_room(
            {
                'space_id': sid,
                'game_port': closed_port,
                'local_address': '127.0.0.1',
            }
        )
        self.assertFalse(unreachable['success'])
        self.assertEqual(unreachable['code'], 'host_forward_failed')

    def test_publish_manual_unauthorized_and_preconditions(self) -> None:
        game_sock = _listening_tcp_socket()
        self.sockets.append(game_sock)
        game_port = int(game_sock.getsockname()[1])
        # Not in local publishing mode yet.
        not_enabled = self.api.publish_manual_lan_room(
            {'space_id': 'a' * 32, 'game_port': game_port}
        )
        self.assertFalse(not_enabled['success'])
        self.assertEqual(not_enabled['code'], 'lan_disabled')

        self._enable_space('c' * 32, publish_host=False)
        denied = self.api.publish_manual_lan_room(
            {'space_id': 'c' * 32, 'game_port': game_port}
        )
        self.assertFalse(denied['success'])
        self.assertEqual(denied['code'], 'policy_permission_denied')
        self._enable_space('d' * 32, publish_host=False)
        tun_down = self.api.publish_manual_lan_room(
            {'space_id': 'd' * 32, 'game_port': game_port}
        )
        self.assertFalse(tun_down['success'])
        self.assertEqual(tun_down['code'], 'tun_unavailable')
        self._enable_space('e' * 32, publish_host=False)
        conflicted = self.api.publish_manual_lan_room(
            {'space_id': 'e' * 32, 'game_port': game_port}
        )
        self.assertFalse(conflicted['success'])
        self.assertEqual(conflicted['code'], 'space_conflicted')
        unknown = self.api.publish_manual_lan_room(
            {'space_id': '9' * 32, 'game_port': game_port}
        )
        self.assertFalse(unknown['success'])
        self.assertEqual(unknown['code'], 'tun_unavailable')

    def test_echo_filtering_drops_synthetic_announcements_without_cross_space_forward(self) -> None:
        sid_a = 'a' * 32
        sid_b = 'b' * 32
        self.assertTrue(self._enable_space(sid_a)['success'])
        self._enable_space(sid_b, publish_host=False)
        game_sock = _listening_tcp_socket()
        self.sockets.append(game_sock)
        game_port = int(game_sock.getsockname()[1])
        published = self.api.publish_manual_lan_room(
            {'space_id': sid_a, 'game_port': game_port, 'motd': 'Echo Room'}
        )
        self.assertTrue(published['success'], published)
        port = published['room']['forward_port']
        status = self.api.get_lan_gateway_status({'space_id': sid_a})
        room = next(
            item for item in status['rooms']
            if item['room_id'] == published['room']['room_id']
        )
        proxy_port = int(room['local_proxies'][0]['port'])
        entries = self.api._lan_echo_entries()
        tags = [tag for entry_port, tag in entries if entry_port == proxy_port]
        self.assertTrue(tags, f'missing echo entry for proxy port {proxy_port}: {entries}')
        tag = tags[0]
        synthesized = f'[MOTD]Echo Room {tag}[/MOTD][AD]{proxy_port}[/AD]'
        dropped_before = self.api.get_lan_gateway_status()['counters']['echo_dropped']
        self.assertTrue(self.api._lan_is_echo_packet(proxy_port, synthesized))
        # Same tag/port observed while another space is active is still filtered globally.
        self.assertTrue(self.api._lan_is_echo_packet(proxy_port, synthesized))
        self.assertFalse(
            self.api._lan_is_echo_packet(proxy_port, '[MOTD]Echo Room[/MOTD][AD]25565[/AD]')
        )
        self.assertFalse(
            self.api._lan_is_echo_packet(proxy_port + 1, synthesized)
        )
        after = self.api.get_lan_gateway_status()['counters']['echo_dropped']
        self.assertGreaterEqual(after, dropped_before + 2)
        self.assertGreater(port, 0)

    def test_room_quota_limit_and_port_recycling(self) -> None:
        sid = 'a' * 32
        self.assertTrue(self._enable_space(sid)['success'])
        game_socks = [_listening_tcp_socket() for _ in range(5)]
        self.sockets.extend(game_socks)
        published: List[Dict[str, Any]] = []
        for sock in game_socks[:4]:
            port = int(sock.getsockname()[1])
            res = self.api.publish_manual_lan_room(
                {'space_id': sid, 'game_port': port, 'motd': f'Room {port}'}
            )
            self.assertTrue(res['success'], res)
            published.append(res['room'])
        fifth_port = int(game_socks[4].getsockname()[1])
        limited = self.api.publish_manual_lan_room(
            {'space_id': sid, 'game_port': fifth_port, 'motd': 'Too Many'}
        )
        self.assertFalse(limited['success'])
        self.assertEqual(limited['code'], 'room_limit')
        # Withdrawing one room frees a quota slot and closes its listeners.
        self.assertTrue(
            self.api.withdraw_lan_room(
                {'space_id': sid, 'room_id': published[0]['room_id']}
            )['success']
        )
        replacement = self.api.publish_manual_lan_room(
            {'space_id': sid, 'game_port': fifth_port, 'motd': 'Replacement'}
        )
        self.assertTrue(replacement['success'], replacement)
        status = self.api.get_lan_gateway_status({'space_id': sid})
        self.assertEqual(
            len([room for room in status['rooms'] if room['space_id'] == sid]),
            4,
        )
        self.assertGreaterEqual(status['counters']['rooms_withdrawn'], 1)

    def test_local_switches_and_scope_changes_revoke_old_rooms(self) -> None:
        sid = 'a' * 32
        self.assertTrue(self._enable_space(sid)['success'])
        game_sock = _listening_tcp_socket()
        self.sockets.append(game_sock)
        game_port = int(game_sock.getsockname()[1])
        first = self.api.publish_manual_lan_room(
            {'space_id': sid, 'game_port': game_port, 'motd': 'first'}
        )
        self.assertTrue(first['success'], first)
        first_key = (sid, first['room']['room_id'])
        with self.api._lan._lan_lock:
            first_listeners = list(self.api._lan._lan_listeners.get(first_key, []))
        self.assertTrue(first_listeners)

        publish_off = self.api.set_local_lan_discovery({
            'space_id': sid,
            'receive_enabled': True,
            'publish_host': False,
            'announce_scope': 'loopback',
        })
        self.assertTrue(publish_off['success'], publish_off)
        self.assertTrue(publish_off['effective'])
        self.assertTrue(publish_off['receive_effective'])
        self.assertFalse(publish_off['publish_effective'])
        with self.api._lan._lan_lock:
            self.assertNotIn(first_key, self.api._lan._lan_rooms)
            self.assertNotIn(first_key, self.api._lan._lan_listeners)
        self.assertTrue(all(listener._stop.is_set() for listener in first_listeners))

        self.assertTrue(self._enable_space(sid, publish_host=True)['success'])
        second = self.api.publish_manual_lan_room(
            {'space_id': sid, 'game_port': game_port, 'motd': 'second'}
        )
        self.assertTrue(second['success'], second)
        second_key = (sid, second['room']['room_id'])

        class _DummyListener:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        remote_key = (sid, 'f' * 16)
        remote_listener = _DummyListener()
        with self.api._lan._lan_lock:
            self.api._lan._lan_rooms[remote_key] = {
                'space_id': sid,
                'room_id': 'f' * 16,
                'local': False,
                'local_proxies': [],
            }
            self.api._lan._lan_remote_rooms[remote_key] = {
                'space_id': sid,
                'room_id': 'f' * 16,
            }
            self.api._lan._lan_listeners[remote_key] = [remote_listener]
        receive_off = self.api.set_local_lan_discovery({
            'space_id': sid,
            'receive_enabled': False,
            'publish_host': True,
            'announce_scope': 'loopback',
        })
        self.assertTrue(receive_off['success'], receive_off)
        self.assertTrue(receive_off['publish_effective'])
        self.assertFalse(receive_off['receive_effective'])
        with self.api._lan._lan_lock:
            self.assertIn(second_key, self.api._lan._lan_rooms)
            self.assertNotIn(remote_key, self.api._lan._lan_rooms)
            self.assertNotIn(remote_key, self.api._lan._lan_remote_rooms)
        self.assertTrue(remote_listener.closed)

        with self.api._lan._lan_lock:
            second_listeners = list(self.api._lan._lan_listeners.get(second_key, []))
        lan_scope = self.api.set_local_lan_discovery({
            'space_id': sid,
            'receive_enabled': True,
            'publish_host': True,
            'announce_scope': 'lan',
            'interface_ipv4': '192.168.31.10',
        })
        self.assertTrue(lan_scope['success'], lan_scope)
        with self.api._lan._lan_lock:
            self.assertNotIn(second_key, self.api._lan._lan_rooms)
            self.assertNotIn(second_key, self.api._lan._lan_listeners)
        self.assertTrue(all(listener._stop.is_set() for listener in second_listeners))

        self.assertTrue(self._enable_space(sid, publish_host=True)['success'])
        third = self.api.publish_manual_lan_room(
            {'space_id': sid, 'game_port': game_port, 'motd': 'third'}
        )
        self.assertTrue(third['success'], third)
        third_key = (sid, third['room']['room_id'])
        with self.api._lan._lan_lock:
            third_listeners = list(self.api._lan._lan_listeners.get(third_key, []))
        self.spaces[sid]['tun_effective'] = False
        self.api._lan._lan_on_snapshot_changed()
        with self.api._lan._lan_lock:
            self.assertNotIn(third_key, self.api._lan._lan_rooms)
            self.assertNotIn(third_key, self.api._lan._lan_listeners)
        self.assertTrue(all(listener._stop.is_set() for listener in third_listeners))

    def test_concurrent_manual_publish_respects_local_room_quota(self) -> None:
        sid = 'a' * 32
        self.assertTrue(self._enable_space(sid)['success'])
        game_socks = [_listening_tcp_socket() for _ in range(8)]
        self.sockets.extend(game_socks)
        ports = [int(sock.getsockname()[1]) for sock in game_socks]
        barrier = threading.Barrier(len(ports))

        def publish_one(port: int) -> Dict[str, Any]:
            barrier.wait(timeout=5.0)
            return self.api.publish_manual_lan_room(
                {'space_id': sid, 'game_port': port, 'motd': f'parallel-{port}'}
            )

        with ThreadPoolExecutor(max_workers=len(ports)) as pool:
            results = list(pool.map(publish_one, ports))
        successes = [item['room'] for item in results if item.get('success')]
        self.assertEqual(len(successes), 4, results)
        with self.api._lan._lan_lock:
            local_count = sum(
                1
                for (space_id, _room_id), room in self.api._lan._lan_rooms.items()
                if space_id == sid and room.get('local', True)
            )
        self.assertEqual(local_count, 4)


if __name__ == '__main__':
    unittest.main()
