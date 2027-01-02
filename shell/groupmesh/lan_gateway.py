"""按空间隔离的本地 LAN 网关状态、网卡发现、端口/SSRF 校验与本地 TCP 转发回退。"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import select
import socket
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, cast

from .agent_bridge import MeshError
from .space_dag import device_id_of

LAN_UDP_PORT = 19444
LAN_ADV_TTL_MS = 6000
LAN_MC_MULTICAST = '224.0.2.60'
LAN_MC_PORT = 4445
RESERVED_LAN_PORTS = frozenset({19443, 19444, 51820})
MAX_ROOMS_PER_SPACE = 8
MAX_ROOMS_GLOBAL = 16
MAX_LOCAL_ROOMS_PER_SPACE = 4
MAX_LOCAL_PROXIES_GLOBAL = 16
MAX_PEERS_PER_FORWARD = 32
MAX_CONNS_PER_FORWARD = 64
VALID_ANNOUNCE_SCOPES = frozenset({'loopback', 'lan'})

_VIRTUAL_IFACE_MARKERS = (
    'cubby',
    'vethernet',
    'hyper-v',
    'wsl',
    'docker',
    'vmware',
    'virtualbox',
    'vbox',
    'tailscale',
    'zerotier',
    'wireguard',
    'wintun',
    'tap-windows',
    'openvpn',
    'anyconnect',
    'clash',
    'mihomo',
)


def _is_virtual_interface_name(name: str) -> bool:
    lowered = name.strip().lower()
    if not lowered:
        return False
    if lowered in ('lo', 'loopback', 'loopback pseudo-interface 1'):
        return False
    return any(marker in lowered for marker in _VIRTUAL_IFACE_MARKERS)


def _parse_local_ipv4(value: Any) -> Optional[ipaddress.IPv4Address]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = ipaddress.ip_address(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, ipaddress.IPv4Address) else None


def discover_lan_interfaces() -> List[Dict[str, Any]]:
    """Enumerate usable non-virtual physical IPv4 interfaces plus loopback."""
    entries: List[Dict[str, Any]] = []
    seen: Set[str] = set()

    def add_entry(name: str, ipv4: str, prefix_len: int, kind: str) -> None:
        if kind == 'lan' and _is_virtual_interface_name(name):
            return
        try:
            ip = ipaddress.IPv4Address(ipv4)
            network = ipaddress.IPv4Network(f'{ipv4}/{int(prefix_len)}', strict=False)
        except ValueError:
            return
        if ip.is_loopback:
            kind = 'loopback'
        elif kind == 'lan' and (
            ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or ip in ipaddress.IPv4Network('100.64.0.0/10')
        ):
            return
        normalized = str(ip)
        if normalized in seen:
            return
        seen.add(normalized)
        entries.append({
            'name': name.strip() or normalized,
            'ipv4': normalized,
            'prefix_len': network.prefixlen,
            'subnet_cidr': str(network),
            'kind': kind,
        })

    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
    try:
        if os.name == 'nt':
            completed = subprocess.run(
                [
                    'powershell',
                    '-NoProfile',
                    '-NonInteractive',
                    '-Command',
                    'Get-NetIPAddress -AddressFamily IPv4 | '
                    'Select-Object InterfaceAlias,IPAddress,PrefixLength | ConvertTo-Json -Compress',
                ],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='ignore',
                timeout=3.0,
                check=False,
                creationflags=creationflags,
            )
            text = (completed.stdout or '').strip()
            if text:
                parsed = json.loads(text)
                rows = parsed if isinstance(parsed, list) else [parsed]
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    name = str(row.get('InterfaceAlias') or '')
                    ipv4 = str(row.get('IPAddress') or '')
                    prefix = int(row.get('PrefixLength') or 24)
                    kind = 'loopback' if ipv4.startswith('127.') else 'lan'
                    add_entry(name, ipv4, prefix, kind)
        else:
            completed = subprocess.run(
                ['ip', '-4', '-o', 'addr', 'show'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='ignore',
                timeout=3.0,
                check=False,
            )
            for line in (completed.stdout or '').splitlines():
                match = re.search(
                    r'inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)\b.*?\b(\S+)\s*$',
                    line.strip(),
                )
                if match:
                    ipv4, prefix_text, name = match.groups()
                    if ipv4 is None or prefix_text is None or name is None:
                        continue
                    kind = 'loopback' if ipv4.startswith('127.') else 'lan'
                    add_entry(name, ipv4, int(prefix_text), kind)
    except Exception:
        pass

    # Fallback: always expose loopback and best-effort primary local IPv4.
    add_entry('loopback', '127.0.0.1', 8, 'loopback')
    if not any(entry['kind'] == 'lan' for entry in entries):
        try:
            host = socket.gethostname()
            for info in socket.getaddrinfo(host, None, socket.AF_INET):
                sockaddr = info[4]
                if sockaddr and isinstance(sockaddr[0], str):
                    add_entry('lan', sockaddr[0], 24, 'lan')
        except OSError:
            pass
    return entries


class _LanForwardListener:
    """Small TCP forwarder used for HostForward/local proxies when no agent is built."""

    def __init__(
        self,
        bind_host: str,
        target: Tuple[str, int],
        allowed_ips: Optional[Set[str]] = None,
        announce_scope: str = 'loopback',
        interface_ipv4: str = '',
        lan_share_to_subnet: bool = False,
        interface_prefix_len: int = 24,
    ) -> None:
        self._bind_host = bind_host
        self._target = target
        self._allowed_ips = allowed_ips
        self._announce_scope = announce_scope
        self._interface_ipv4 = interface_ipv4
        self._lan_share_to_subnet = lan_share_to_subnet
        self._interface_prefix_len = max(0, min(32, int(interface_prefix_len)))
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._per_peer: Dict[str, int] = {}
        self._total = 0

    def start(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self._bind_host, 0))
            sock.listen(64)
            sock.settimeout(0.5)
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise
        self._sock = sock
        port = int(sock.getsockname()[1])
        self._thread = threading.Thread(
            target=self._accept_loop,
            name='cubby-lan-forward',
            daemon=True,
        )
        self._thread.start()
        return port

    def close(self) -> None:
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.5)

    def _allow_peer(self, peer_ip: str) -> bool:
        if self._allowed_ips is not None:
            return peer_ip in self._allowed_ips
        if peer_ip == '127.0.0.1':
            return True
        if self._announce_scope != 'lan':
            return False
        if peer_ip == self._interface_ipv4:
            return True
        if self._lan_share_to_subnet and self._interface_ipv4:
            try:
                net = ipaddress.IPv4Network(
                    f'{self._interface_ipv4}/{self._interface_prefix_len}',
                    strict=False,
                )
                peer = ipaddress.IPv4Address(peer_ip)
                return peer in net
            except ValueError:
                return False
        return False

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                client, addr = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            peer_ip = str(addr[0])
            if not self._allow_peer(peer_ip):
                try:
                    client.close()
                except OSError:
                    pass
                continue
            with self._lock:
                count = self._per_peer.get(peer_ip, 0)
                if count >= MAX_PEERS_PER_FORWARD or self._total >= MAX_CONNS_PER_FORWARD:
                    try:
                        client.close()
                    except OSError:
                        pass
                    continue
                self._per_peer[peer_ip] = count + 1
                self._total += 1
            threading.Thread(
                target=self._relay,
                args=(client, peer_ip),
                name='cubby-lan-relay',
                daemon=True,
            ).start()

    def _relay(self, client: socket.socket, peer_ip: str) -> None:
        upstream: Optional[socket.socket] = None
        try:
            client.settimeout(0.5)
            connected = socket.create_connection(self._target, timeout=2.0)
            upstream = connected
            connected.settimeout(0.5)
            sockets: List[socket.socket] = [client, connected]
            while not self._stop.is_set():
                try:
                    readable, _, _ = select.select(sockets, [], [], 0.25)
                except (OSError, ValueError):
                    break
                if not readable:
                    continue
                for source in readable:
                    other = connected if source is client else client
                    try:
                        data = source.recv(65536)
                    except socket.timeout:
                        continue
                    except OSError:
                        return
                    if not data:
                        return
                    try:
                        other.sendall(data)
                    except OSError:
                        return
        except OSError:
            pass
        finally:
            for sock in (client, upstream):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            with self._lock:
                count = self._per_peer.get(peer_ip, 0)
                if count > 0:
                    self._per_peer[peer_ip] = count - 1
                if self._total > 0:
                    self._total -= 1


class LanGateway:
    """本地 LAN 网关状态机：本地发现配置、房间生命周期、回环过滤与转发回退。"""

    def __init__(
        self,
        coord: Any,
        rules: Any,
        *,
        interface_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
    ) -> None:
        self._coord = coord
        self._rules = rules
        self._interface_provider = interface_provider
        self._lan_lock = threading.RLock()
        self._lan_settings: Dict[str, Dict[str, Any]] = {}
        self._lan_rooms: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._lan_remote_rooms: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._lan_echo: Set[Tuple[int, str]] = set()
        self._lan_echo_events: List[Tuple[int, str]] = []
        self._lan_listeners: Dict[Tuple[str, str], List[_LanForwardListener]] = {}
        self._lan_publish_times: Dict[str, List[float]] = {}
        self._lan_publish_pending: Dict[str, int] = {}
        self._lan_counters: Dict[str, int] = {
            'echo_dropped': 0,
            'rooms_evicted': 0,
            'rooms_published': 0,
            'rooms_withdrawn': 0,
            'rate_limited': 0,
            'host_forward_rejected': 0,
        }
        self._lan_last_error: Optional[str] = None
        self._lan_host_ports: Set[int] = set()
        self._lan_install_coord_hooks()

    # ── Coordinator hooks ─────────────────────────────────────────────────

    def _lan_install_coord_hooks(self) -> None:
        setter = getattr(self._coord, 'set_local_lan_opt_in_provider', None)
        if callable(setter):
            try:
                setter(self._lan_local_opt_in_for)
            except Exception:
                pass
        hook_setter = getattr(self._coord, 'set_lan_gateway_hook', None)
        if callable(hook_setter):
            try:
                hook_setter(self._lan_on_snapshot_changed)
            except Exception:
                pass

    def _lan_local_opt_in_for(self, space_id: str) -> bool:
        settings = self._lan_settings.get(str(space_id))
        if not isinstance(settings, dict):
            return False
        return bool(settings.get('receive_enabled') or settings.get('publish_host'))

    def _lan_on_snapshot_changed(self, _snapshots: Any = None) -> None:
        self._lan_sync_agent_snapshot(best_effort=True)
        self._lan_reconcile_room_lifecycle()

    # ── Agent bridge helpers ──────────────────────────────────────────────

    def _lan_agent_call(self, method: str, body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        agent = getattr(self._coord, 'agent', None)
        if agent is None:
            return None
        available = getattr(agent, 'available', None)
        if available is False:
            return None
        call_json = getattr(agent, 'call_json', None)
        try:
            if callable(call_json):
                result = call_json(method, body)
                if isinstance(result, dict) and result.get('success') is False:
                    raise MeshError(
                        str(result.get('code') or 'internal'),
                        str(result.get('error') or 'LAN agent error'),
                    )
                return result if isinstance(result, dict) else {}
            call: Any = getattr(agent, 'call', None)
            if callable(call):
                result, _payload = cast(Tuple[Any, Any], call(method, body))
                if isinstance(result, dict) and result.get('success') is False:
                    raise MeshError(
                        str(result.get('code') or 'internal'),
                        str(result.get('error') or 'LAN agent error'),
                    )
                return result if isinstance(result, dict) else {}
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('tun_unavailable', f'LAN agent unavailable: {exc}') from exc
        return None

    def _lan_try_agent(self, method: str, body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            return self._lan_agent_call(method, body)
        except MeshError as err:
            if err.code in ('not_found', 'unsupported'):
                return None
            if err.code == 'bad_request' and 'method' in err.message:
                return None
            raise

    def _lan_sync_agent_snapshot(self, *, best_effort: bool) -> None:
        payload = self._lan_snapshot_payload()
        try:
            self._lan_agent_call('lan.update_snapshot', {'spaces': payload})
        except MeshError as err:
            if not best_effort:
                raise
            self._lan_last_error = err.message

    # ── Local snapshot / account helpers ──────────────────────────────────

    def _lan_account(self) -> Dict[str, Any]:
        getter = getattr(self._coord, 'get_account', None)
        if callable(getter):
            try:
                acct = getter()
                if isinstance(acct, dict):
                    return acct
            except Exception:
                pass
        return {}

    def _lan_host_device(self) -> str:
        acct = self._lan_account()
        dkey = str(acct.get('device_key') or '').strip()
        if not dkey:
            return 'local-device'
        try:
            return device_id_of(dkey)
        except Exception:
            return 'local-device'

    @staticmethod
    def _lan_devices_map(effective_roster: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for member in effective_roster.get('members') or []:
            if not isinstance(member, dict):
                continue
            for dev in member.get('devices') or []:
                if not isinstance(dev, dict):
                    continue
                dkey = str(dev.get('device_key') or '')
                if dkey:
                    out[dkey] = dev
        return out

    def _lan_room_host_vip(
        self,
        space_id: str,
        host_device: str,
        *,
        is_owner_room: bool,
    ) -> str:
        snap = self._lan_snapshot_for(space_id)
        if not isinstance(snap, dict):
            return ''
        if is_owner_room:
            return str(snap.get('local_vip') or '')
        for item in snap.get('allowed_peers') or []:
            if not isinstance(item, dict):
                continue
            if str(item.get('device_key') or '') == host_device:
                return str(item.get('vip') or '')
        return ''

    def _lan_space_summaries(self) -> Dict[str, Dict[str, Any]]:
        lister = getattr(self._coord, 'list_spaces', None)
        if not callable(lister):
            return {}
        try:
            result = lister()
        except Exception:
            return {}
        spaces = result.get('spaces') if isinstance(result, dict) else None
        if not isinstance(spaces, list):
            return {}
        return {
            str(item.get('id') or ''): item
            for item in spaces
            if isinstance(item, dict) and item.get('id')
        }

    def _lan_tun_effective(self, space_id: str, summary: Dict[str, Any]) -> bool:
        if 'tun_effective' in summary:
            return summary.get('tun_effective') is True
        getter = getattr(self._coord, 'get_tun_status', None)
        if callable(getter):
            try:
                status = getter(space_id)
            except Exception:
                status = {}
            if isinstance(status, dict):
                if isinstance(status.get('tun_effective'), bool):
                    return bool(status['tun_effective'])
                candidates: List[Any] = []
                if isinstance(status.get('daemon'), dict):
                    candidates.append(status['daemon'].get('virtual_spaces'))
                candidates.append(status.get('virtual_spaces'))
                for maybe in candidates:
                    if not isinstance(maybe, list):
                        continue
                    for item in maybe:
                        if isinstance(item, dict) and str(item.get('space_id') or '') == space_id:
                            return bool(item.get('enabled')) and bool(
                                item.get('address_present', True)
                            )
        getter = getattr(self._coord, 'lan_gateway_snapshot', None)
        if callable(getter):
            try:
                snap = getter(space_id)
                if isinstance(snap, dict) and isinstance(snap.get('tun_effective'), bool):
                    return bool(snap['tun_effective'])
            except Exception:
                pass
        return False

    def _lan_snapshot_for(self, space_id: str) -> Optional[Dict[str, Any]]:
        sid = str(space_id or '').strip()
        if not sid:
            return None
        summaries = self._lan_space_summaries()
        summary = summaries.get(sid, {})
        snap: Optional[Dict[str, Any]] = None
        getter = getattr(self._coord, 'lan_gateway_snapshot', None)
        if callable(getter):
            try:
                value = getter(sid)
                if isinstance(value, dict):
                    snap = dict(value)
            except Exception:
                snap = None
        if snap is None:
            lister = getattr(self._coord, 'lan_gateway_snapshots', None)
            if callable(lister):
                try:
                    values = lister()
                    if isinstance(values, list):
                        for item in values:
                            if isinstance(item, dict) and str(item.get('space_id') or '') == sid:
                                snap = dict(item)
                                break
                except Exception:
                    snap = None
        if snap is None:
            store = getattr(self._coord, 'store', None)
            loader = getattr(store, 'load_space_snapshot', None)
            if callable(loader):
                try:
                    raw = loader(sid)
                except Exception:
                    raw = None
                if isinstance(raw, dict):
                    eff = raw.get('effective_roster')
                    policy = raw.get('policy')
                    if isinstance(eff, dict) and isinstance(policy, dict):
                        acct = self._lan_account()
                        local_dkey = str(acct.get('device_key') or '')
                        dev_map = self._lan_devices_map(eff)
                        local_vip = ''
                        if local_dkey and local_dkey in dev_map:
                            local_vip = str(dev_map[local_dkey].get('vip') or '')
                        allowed_peers = [
                            {
                                'device_key': device_id_of(dkey),
                                'vip': str(dev.get('vip') or ''),
                            }
                            for dkey, dev in dev_map.items()
                            if dkey != local_dkey and str(dev.get('vip') or '')
                        ]
                        conflicted = bool(raw.get('conflicted', False))
                        snap = {
                            'space_id': sid,
                            'local_vip': local_vip,
                            'lan_discovery_enabled': bool(eff.get('lan_discovery_enabled')),
                            'allowed_peer_vips': sorted(
                                {item['vip'] for item in allowed_peers}
                            ),
                            'allowed_peers': allowed_peers,
                            'conflicted': conflicted,
                            'role': (
                                'owner'
                                if str(policy.get('owner_account') or '')
                                == str(acct.get('account_pub') or '')
                                else 'member'
                            ),
                        }
        if snap is None:
            return None
        existing_tun = snap.get('tun_effective')
        if 'conflicted' not in snap and isinstance(summary, dict):
            snap['conflicted'] = bool(summary.get('conflicted', False))
        if 'lan_discovery_enabled' not in snap and isinstance(summary, dict):
            snap['lan_discovery_enabled'] = bool(
                summary.get('lan_discovery_enabled', False)
            )
        if isinstance(summary, dict) and isinstance(summary.get('tun_effective'), bool):
            snap['tun_effective'] = bool(summary['tun_effective'])
        else:
            snap['tun_effective'] = self._lan_tun_effective(sid, summary) or (
                existing_tun is True
            )
        if isinstance(summary, dict):
            snap['role'] = str(summary.get('role') or snap.get('role') or 'member')
        else:
            snap.setdefault('role', 'member')
        allowed_peers = snap.get('allowed_peers')
        if not isinstance(allowed_peers, list):
            allowed_peers = []
        allowed_vips = snap.get('allowed_peer_vips')
        if not isinstance(allowed_vips, list):
            allowed_vips = [item['vip'] for item in allowed_peers if item.get('vip')]
        if not allowed_vips:
            allowed_vips = [item['vip'] for item in allowed_peers if item.get('vip')]
        snap['allowed_peer_vips'] = [str(v) for v in allowed_vips if str(v).strip()]
        snap['allowed_peers'] = allowed_peers
        with self._lan_lock:
            settings = self._lan_settings.get(sid)
            settings_copy = dict(settings) if isinstance(settings, dict) else None
        if settings_copy is not None:
            receive_effective, publish_effective = self._lan_effective_flags(
                snap, settings_copy
            )
            snap['receive_enabled'] = bool(settings_copy.get('receive_enabled'))
            snap['publish_host'] = bool(settings_copy.get('publish_host'))
            snap['receive_effective'] = receive_effective
            snap['publish_effective'] = publish_effective
            snap['effective'] = bool(receive_effective or publish_effective)
        return snap

    def _lan_snapshot_payload(self) -> List[Dict[str, Any]]:
        space_ids: Set[str] = set()
        lister = getattr(self._coord, 'lan_gateway_snapshots', None)
        if callable(lister):
            try:
                values = lister()
                if isinstance(values, list):
                    for item in values:
                        if isinstance(item, dict) and item.get('space_id'):
                            space_ids.add(str(item['space_id']))
            except Exception:
                pass
        space_ids.update(self._lan_settings.keys())
        payload: List[Dict[str, Any]] = []
        for sid in sorted(space_ids):
            snap = self._lan_snapshot_for(sid)
            if snap is not None:
                payload.append(snap)
        return payload

    def _lan_interfaces(self) -> List[Dict[str, Any]]:
        if self._interface_provider is not None:
            return self._interface_provider()
        return discover_lan_interfaces()

    def _lan_valid_interface_ips(self) -> Dict[str, Dict[str, Any]]:
        return {
            str(item['ipv4']): item
            for item in self._lan_interfaces()
            if isinstance(item, dict) and item.get('ipv4')
        }

    def _lan_reserved_ports(self) -> Set[int]:
        reserved = set(RESERVED_LAN_PORTS)
        coord = self._coord
        for key in ('flask_port', 'web_port', 'server_port', 'http_port', 'port'):
            getter = getattr(coord, 'setting', None)
            if callable(getter):
                try:
                    value = getter(key, None)
                    if isinstance(value, int) and not isinstance(value, bool):
                        reserved.add(value)
                except Exception:
                    pass
            attr = getattr(coord, key, None)
            if isinstance(attr, int) and not isinstance(attr, bool):
                reserved.add(attr)
        for env_key in ('CUBBY_PORT', 'CUBBY_WEB_PORT', 'CUBBY_FLASK_PORT', 'PORT'):
            raw = os.environ.get(env_key, '').strip()
            if raw.isdigit():
                reserved.add(int(raw))
        port_attr = getattr(coord, 'port', None)
        if isinstance(port_attr, int) and not isinstance(port_attr, bool):
            reserved.add(port_attr)
        return {port for port in reserved if 0 < port <= 65535}

    def _lan_validate_game_port(self, raw_port: Any) -> int:
        if isinstance(raw_port, bool) or not isinstance(raw_port, int):
            raise MeshError('port_invalid', '游戏端口必须是整数')
        if raw_port < 1024 or raw_port > 65535:
            raise MeshError('port_invalid', '游戏端口必须在 1024..=65535 之间')
        if raw_port in self._lan_reserved_ports():
            raise MeshError('port_reserved', '该端口属于 Cubby 保留或活跃端口')
        return raw_port

    # ── Echo filtering helpers ────────────────────────────────────────────

    def _lan_register_echo(self, local_proxy_port: int, tag: str) -> None:
        with self._lan_lock:
            self._lan_echo.add((int(local_proxy_port), str(tag)))
            self._lan_echo_events.append((int(local_proxy_port), str(tag)))

    def _lan_clear_echo_for_port(self, local_proxy_port: int) -> None:
        with self._lan_lock:
            self._lan_echo = {
                entry for entry in self._lan_echo if entry[0] != int(local_proxy_port)
            }

    def _lan_is_echo_packet(self, announced_port: int, motd: str) -> bool:
        """Return True when a local multicast announcement is our own synthetic echo."""
        text = str(motd or '')
        with self._lan_lock:
            for port, tag in self._lan_echo:
                if int(port) == int(announced_port) and tag and tag in text:
                    self._lan_counters['echo_dropped'] += 1
                    return True
        return False

    def _lan_echo_entries(self) -> Set[Tuple[int, str]]:
        with self._lan_lock:
            return set(self._lan_echo)

    @staticmethod
    def _lan_synthetic_tag() -> str:
        return f'cubby-{secrets.token_hex(4)}'

    # ── Local validation helpers ──────────────────────────────────────────

    def _lan_validate_local_address(self, value: Any) -> Optional[str]:
        if value is None or value == '':
            return None
        if not isinstance(value, str) or len(value.strip()) > 64:
            raise MeshError('bad_request', 'local_address 非法')
        text = value.strip()
        # Reject hostnames and non-local addresses to close SSRF probing.
        parsed = _parse_local_ipv4(text)
        if parsed is None:
            raise MeshError('bad_request', 'local_address 必须是本机 IPv4 地址')
        if not parsed.is_loopback:
            interfaces = self._lan_interfaces()
            local_ips = {str(item.get('ipv4')) for item in interfaces if isinstance(item, dict)}
            if str(parsed) not in local_ips:
                raise MeshError('bad_request', 'local_address 必须是本机网卡地址或回环地址')
        return str(parsed)

    def _lan_probe_target(self, game_port: int, local_address: Optional[str]) -> Tuple[str, int]:
        candidates: List[str] = []
        if local_address:
            candidates.append(local_address)
        candidates.append('127.0.0.1')
        last_error: Optional[Exception] = None
        for host in candidates:
            try:
                sock = socket.create_connection((host, game_port), timeout=0.6)
                sock.close()
                return host, game_port
            except OSError as exc:
                last_error = exc
        raise MeshError(
            'host_forward_failed',
            f'无法连接本机游戏端点 127.0.0.1:{game_port}: {last_error}',
        )

    def _lan_prune_rooms(self) -> None:
        now_ms = int(time.time() * 1000)
        with self._lan_lock:
            expired_remote = [
                key
                for key, room in self._lan_rooms.items()
                if not room.get('local', True)
                and int(room.get('expires_at') or 0) < now_ms
            ]
            for key in expired_remote:
                self._lan_drop_room_locked(key)
            expired_cached = [
                key
                for key, room in self._lan_remote_rooms.items()
                if int(room.get('expires_at') or 0) < now_ms
            ]
            for key in expired_cached:
                self._lan_remote_rooms.pop(key, None)

    def _lan_drop_room_locked(self, key: Tuple[str, str]) -> Optional[Dict[str, Any]]:
        self._lan_remote_rooms.pop(key, None)
        room = self._lan_rooms.pop(key, None)
        if room is None:
            return None
        for listener in self._lan_listeners.pop(key, []):
            try:
                listener.close()
            except Exception:
                pass
        for proxy in room.get('local_proxies') or []:
            if isinstance(proxy, dict) and proxy.get('port'):
                self._lan_clear_echo_for_port(int(proxy['port']))
                self._lan_host_ports.discard(int(proxy['port']))
        return room

    @staticmethod
    def _lan_effective_flags(
        snap: Optional[Dict[str, Any]],
        settings: Optional[Dict[str, Any]],
    ) -> Tuple[bool, bool]:
        if not isinstance(snap, dict) or not isinstance(settings, dict):
            return False, False
        base = bool(
            snap.get('lan_discovery_enabled')
            and snap.get('tun_effective')
            and snap.get('local_vip')
            and not snap.get('conflicted')
        )
        return (
            base and bool(settings.get('receive_enabled')),
            base and bool(settings.get('publish_host')),
        )

    @staticmethod
    def _lan_network_settings(settings: Optional[Dict[str, Any]]) -> Tuple[Any, ...]:
        if not isinstance(settings, dict):
            return ('', '', False)
        return (
            str(settings.get('announce_scope') or 'loopback'),
            str(settings.get('interface_ipv4') or ''),
            bool(settings.get('lan_share_to_subnet')),
        )

    def _lan_reconcile_rooms_locked(
        self,
        space_id: str,
        snap: Optional[Dict[str, Any]],
        *,
        old_settings: Optional[Dict[str, Any]] = None,
        rebuild_bindings: bool = False,
    ) -> None:
        settings = self._lan_settings.get(space_id)
        receive_effective, publish_effective = self._lan_effective_flags(snap, settings)
        rebuild = bool(
            rebuild_bindings
            or (
                isinstance(old_settings, dict)
                and isinstance(settings, dict)
                and self._lan_network_settings(old_settings)
                != self._lan_network_settings(settings)
            )
        )
        keys = [
            key
            for key in list(self._lan_rooms.keys())
            if key[0] == space_id
        ]
        for key in keys:
            room = self._lan_rooms.get(key)
            if not isinstance(room, dict):
                continue
            is_local = bool(room.get('local', True))
            if (
                rebuild
                or (is_local and not publish_effective)
                or (not is_local and not receive_effective)
            ):
                self._lan_drop_room_locked(key)
        for key in [key for key in list(self._lan_remote_rooms.keys()) if key[0] == space_id]:
            if rebuild or not receive_effective:
                self._lan_remote_rooms.pop(key, None)

    def _lan_reconcile_room_lifecycle(self) -> None:
        with self._lan_lock:
            space_ids = set(self._lan_settings.keys())
            space_ids.update(key[0] for key in self._lan_rooms)
            space_ids.update(key[0] for key in self._lan_remote_rooms)
        for sid in sorted(space_ids):
            snap = self._lan_snapshot_for(sid)
            with self._lan_lock:
                self._lan_reconcile_rooms_locked(sid, snap)

    def _lan_publish_rate_check(self, space_id: str) -> None:
        now = time.monotonic()
        with self._lan_lock:
            window = [
                stamp
                for stamp in self._lan_publish_times.get(space_id, [])
                if now - stamp < 2.0
            ]
            if len(window) >= 6:
                self._lan_counters['rate_limited'] += 1
                self._lan_publish_times[space_id] = window
                raise MeshError('rate_limited', '发布 LAN 房间过于频繁，请稍后再试')
            window.append(now)
            self._lan_publish_times[space_id] = window

    def _lan_bump(self) -> None:
        notifier = getattr(self._coord, 'notifier', None)
        bumper = getattr(notifier, 'bump', None)
        if callable(bumper):
            try:
                bumper()
            except Exception:
                pass

    # ── LAN gateway APIs ──────────────────────────────────────────────────

    def list_lan_interfaces(self, _opts: Any = None) -> Dict[str, Any]:
        def _act() -> Dict[str, Any]:
            return {'success': True, 'interfaces': self._lan_interfaces()}

        return self._rules.run(_act)

    def set_local_lan_discovery(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            space_id = self._rules.require_space_id(o)
            if 'receive_enabled' not in o or not isinstance(o.get('receive_enabled'), bool):
                raise MeshError('bad_request', 'receive_enabled 必须是布尔值')
            receive_enabled = bool(o['receive_enabled'])
            publish_host = o.get('publish_host', False)
            if not isinstance(publish_host, bool):
                raise MeshError('bad_request', 'publish_host 必须是布尔值')
            announce_scope = o.get('announce_scope', 'loopback')
            if announce_scope is None:
                announce_scope = 'loopback'
            if not isinstance(announce_scope, str) or announce_scope not in VALID_ANNOUNCE_SCOPES:
                raise MeshError('bad_request', 'announce_scope 必须是 loopback 或 lan')
            lan_share_to_subnet = o.get('lan_share_to_subnet', False)
            if not isinstance(lan_share_to_subnet, bool):
                raise MeshError('bad_request', 'lan_share_to_subnet 必须是布尔值')
            if lan_share_to_subnet and announce_scope != 'lan':
                raise MeshError(
                    'bad_request',
                    'lan_share_to_subnet=true 仅可与 announce_scope="lan" 一起使用',
                )
            interface_ipv4_raw = o.get('interface_ipv4')
            interface_ipv4: Optional[str] = None
            if interface_ipv4_raw is not None and interface_ipv4_raw != '':
                parsed = _parse_local_ipv4(interface_ipv4_raw)
                if parsed is None:
                    raise MeshError('interface_unavailable', 'interface_ipv4 非法')
                interface_ipv4 = str(parsed)
            if announce_scope == 'lan':
                if not interface_ipv4:
                    raise MeshError(
                        'interface_unavailable',
                        'announce_scope="lan" 需要有效的 interface_ipv4',
                    )
                interfaces = self._lan_valid_interface_ips()
                chosen = interfaces.get(interface_ipv4)
                if chosen is None or chosen.get('kind') != 'lan':
                    raise MeshError(
                        'interface_unavailable',
                        f'本机没有可用的物理网卡 {interface_ipv4}',
                    )
            elif interface_ipv4:
                interfaces = self._lan_valid_interface_ips()
                if interface_ipv4 not in interfaces:
                    raise MeshError(
                        'interface_unavailable',
                        f'本机没有可用网卡 {interface_ipv4}',
                    )
            snap = self._lan_snapshot_for(space_id)
            if snap is None:
                raise MeshError('not_found', '空间不存在或本机不是该空间成员')
            if not str(snap.get('local_vip') or '').strip():
                raise MeshError('policy_permission_denied', '本机设备不在该空间有效名单中')
            with self._lan_lock:
                if publish_host:
                    for other_sid, other in self._lan_settings.items():
                        if other_sid != space_id and bool(other.get('publish_host')):
                            raise MeshError(
                                'publish_space_conflict',
                                '本机已有另一个空间处于 LAN 房间发布模式',
                            )
                settings = {
                    'space_id': space_id,
                    'receive_enabled': receive_enabled,
                    'publish_host': publish_host,
                    'interface_ipv4': interface_ipv4,
                    'announce_scope': announce_scope,
                    'lan_share_to_subnet': lan_share_to_subnet,
                    'host_device': self._lan_host_device(),
                }
                old_settings = self._lan_settings.get(space_id)
                old_copy = dict(old_settings) if isinstance(old_settings, dict) else None
                self._lan_settings[space_id] = settings
                receive_effective, publish_effective = self._lan_effective_flags(
                    snap, settings
                )
                effective = bool(receive_effective or publish_effective)
                self._lan_reconcile_rooms_locked(
                    space_id,
                    snap,
                    old_settings=old_copy,
                )
                state = (
                    'active'
                    if effective
                    else (
                        'restricted'
                        if snap is not None
                        and (
                            not snap.get('lan_discovery_enabled')
                            or not snap.get('tun_effective')
                            or bool(snap.get('conflicted'))
                        )
                        else 'inactive'
                    )
                )
            opt_in_setter = getattr(self._coord, 'set_local_lan_opt_in', None)
            if callable(opt_in_setter):
                try:
                    opt_in_setter(space_id, bool(receive_enabled or publish_host))
                except Exception:
                    pass
            self._lan_sync_agent_snapshot(best_effort=True)
            body = {
                'space_id': space_id,
                'receive_enabled': receive_enabled,
                'publish_host': publish_host,
                'interface_ipv4': interface_ipv4,
                'announce_scope': announce_scope,
                'lan_share_to_subnet': lan_share_to_subnet,
                'host_device': settings['host_device'],
                'interfaces': self._lan_interfaces(),
            }
            try:
                self._lan_try_agent('lan.set_local_discovery', body)
            except MeshError as err:
                self._lan_last_error = err.message
            self._lan_bump()
            return {
                'success': True,
                'local': dict(settings),
                'effective': effective,
                'receive_effective': receive_effective,
                'publish_effective': publish_effective,
                'state': state,
            }

        return self._rules.run(_act)

    def publish_manual_lan_room(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            space_id = self._rules.require_space_id(o)
            if 'game_port' not in o:
                raise MeshError('bad_request', '必须提供 game_port')
            game_port = self._lan_validate_game_port(o.get('game_port'))
            motd_raw = o.get('motd')
            if motd_raw is not None and not isinstance(motd_raw, str):
                raise MeshError('bad_request', 'motd 必须是字符串')
            motd = (str(motd_raw or '').strip() or 'Cubby LAN Room')[:64]
            local_address = self._lan_validate_local_address(o.get('local_address'))
            snap = self._lan_snapshot_for(space_id)
            if snap is None:
                raise MeshError('tun_unavailable', '空间不存在或虚拟网不可用')
            if not str(snap.get('local_vip') or '').strip():
                raise MeshError('policy_permission_denied', '本机设备不在该空间有效名单中')
            if snap.get('conflicted'):
                raise MeshError('space_conflicted', '空间存在分叉冲突，解决前禁止发布 LAN 房间')
            if not snap.get('lan_discovery_enabled'):
                raise MeshError(
                    'policy_permission_denied',
                    '空间未开启局域网发现，无法发布本机房间',
                )
            if not snap.get('tun_effective') or not snap.get('local_vip'):
                raise MeshError('tun_unavailable', '该空间虚拟网络尚未生效')
            reserved = False
            listeners: List[_LanForwardListener] = []
            echo_registered: Optional[Tuple[int, str]] = None
            inserted = False
            agent_result: Optional[Dict[str, Any]] = None
            room_id = ''
            try:
                with self._lan_lock:
                    settings = self._lan_settings.get(space_id)
                    if not isinstance(settings, dict) or not settings.get('publish_host'):
                        raise MeshError('lan_disabled', '请先在本机开启该空间的 LAN 发布模式')
                    self._lan_prune_rooms()
                    pending_here = int(self._lan_publish_pending.get(space_id) or 0)
                    pending_total = sum(
                        int(value or 0) for value in self._lan_publish_pending.values()
                    )
                    local_room_count = pending_here + sum(
                        1
                        for (sid, _rid), room in self._lan_rooms.items()
                        if sid == space_id and room.get('local', True)
                    )
                    if local_room_count >= MAX_LOCAL_ROOMS_PER_SPACE:
                        raise MeshError('room_limit', '该空间本机发布房间数已达上限')
                    space_room_count = pending_here + sum(
                        1
                        for (sid, _rid), room in self._lan_rooms.items()
                        if sid == space_id
                    ) + sum(
                        1
                        for (sid, _rid) in self._lan_remote_rooms
                        if sid == space_id
                    )
                    if space_room_count >= MAX_ROOMS_PER_SPACE:
                        raise MeshError('room_limit', '该空间 LAN 房间缓存已达上限')
                    total_rooms = (
                        len(self._lan_rooms)
                        + len(self._lan_remote_rooms)
                        + pending_total
                    )
                    if total_rooms >= MAX_ROOMS_GLOBAL:
                        raise MeshError('room_limit', '本机 LAN 房间总数已达上限')
                    self._lan_publish_pending[space_id] = pending_here + 1
                    reserved = True
                    settings_copy = dict(settings)

                self._lan_publish_rate_check(space_id)
                host_device = self._lan_host_device()
                try:
                    agent_result = self._lan_try_agent(
                        'lan.publish_manual_room',
                        {
                            'space_id': space_id,
                            'game_port': game_port,
                            'motd': motd,
                            'local_address': local_address,
                            'host_device': host_device,
                            'reserved_ports': sorted(self._lan_reserved_ports()),
                        },
                    )
                except MeshError as err:
                    self._lan_last_error = err.message
                    raise
                room_id = secrets.token_hex(8)
                forward_port = 0
                expires_at = int(time.time() * 1000) + LAN_ADV_TTL_MS
                if isinstance(agent_result, dict) and isinstance(agent_result.get('room'), dict):
                    room_obj = agent_result['room']
                    room_id = str(room_obj.get('room_id') or room_id)
                    forward_port = int(room_obj.get('forward_port') or 0)
                    expires_at = int(room_obj.get('expires_at') or expires_at)
                if not room_id or len(room_id) != 16:
                    room_id = secrets.token_hex(8)
                local_vip = str(snap.get('local_vip') or '')
                allowed_peer_vips = {
                    str(ip) for ip in (snap.get('allowed_peer_vips') or []) if str(ip).strip()
                }
                interface_ip = str(settings_copy.get('interface_ipv4') or '127.0.0.1')
                announce_scope = str(settings_copy.get('announce_scope') or 'loopback')
                share_to_subnet = bool(settings_copy.get('lan_share_to_subnet', False))
                local_proxies: List[Dict[str, Any]] = []
                if forward_port == 0:
                    target_host, target_port = self._lan_probe_target(game_port, local_address)
                    target = (target_host, target_port)
                    # Local fallback HostForward: always an independent ephemeral port on local_vip.
                    host_forward = _LanForwardListener(
                        local_vip,
                        target,
                        allowed_ips=allowed_peer_vips,
                    )
                    try:
                        forward_port = host_forward.start()
                    except OSError as exc:
                        raise MeshError(
                            'host_forward_failed',
                            f'绑定 {local_vip}:0 失败: {exc}',
                        ) from exc
                    listeners.append(host_forward)
                    proxy_host = '127.0.0.1' if announce_scope == 'loopback' else interface_ip
                    iface_info = self._lan_valid_interface_ips().get(interface_ip) or {}
                    iface_prefix = int(iface_info.get('prefix_len', 24) or 24)
                    try:
                        local_proxy = _LanForwardListener(
                            proxy_host,
                            target,
                            allowed_ips=None,
                            announce_scope=announce_scope,
                            interface_ipv4=interface_ip,
                            lan_share_to_subnet=share_to_subnet,
                            interface_prefix_len=iface_prefix,
                        )
                        proxy_port = local_proxy.start()
                        listeners.append(local_proxy)
                    except OSError as exc:
                        raise MeshError(
                            'host_forward_failed',
                            f'绑定本地代理 {proxy_host}:0 失败: {exc}',
                        ) from exc
                    local_proxies.append({
                        'interface_ip': proxy_host,
                        'port': proxy_port,
                        'state': 'listening',
                    })
                else:
                    for proxy in (agent_result or {}).get('room', {}).get('local_proxies') or []:
                        if isinstance(proxy, dict) and proxy.get('port'):
                            local_proxies.append({
                                'interface_ip': str(proxy.get('interface_ip') or '127.0.0.1'),
                                'port': int(proxy.get('port') or 0),
                                'state': str(proxy.get('state') or 'listening'),
                            })
                    if not local_proxies:
                        local_proxies.append({
                            'interface_ip': '127.0.0.1'
                            if announce_scope == 'loopback'
                            else interface_ip,
                            'port': forward_port,
                            'state': 'listening',
                        })
                synthetic_tag = self._lan_synthetic_tag()
                echo_port = int(local_proxies[0]['port']) if local_proxies else forward_port
                room_internal = {
                    'space_id': space_id,
                    'host_device': host_device,
                    'host_vip': local_vip,
                    'owner': True,
                    'room_id': room_id,
                    'source': 'manual',
                    'forward_port': int(forward_port),
                    'game_port': game_port,
                    'motd': motd,
                    'expires_at': int(expires_at),
                    'local_proxies': local_proxies,
                    'state': 'advertising',
                    'local': True,
                    'synthetic_tag': synthetic_tag,
                }
                with self._lan_lock:
                    current_settings = self._lan_settings.get(space_id)
                    if not isinstance(current_settings, dict) or not current_settings.get('publish_host'):
                        raise MeshError('lan_disabled', 'LAN 发布设置已关闭')
                    if self._lan_network_settings(current_settings) != self._lan_network_settings(settings_copy):
                        raise MeshError('lan_disabled', 'LAN 网络设置已变更，请重试')
                    self._lan_register_echo(echo_port, synthetic_tag)
                    echo_registered = (echo_port, synthetic_tag)
                    self._lan_rooms[(space_id, room_id)] = room_internal
                    self._lan_listeners[(space_id, room_id)] = listeners
                    self._lan_counters['rooms_published'] += 1
                    inserted = True
                self._lan_bump()
                return {
                    'success': True,
                    'room': {
                        'room_id': room_id,
                        'forward_port': int(forward_port),
                        'game_port': game_port,
                        'source': 'manual',
                        'expires_at': int(expires_at),
                        'state': 'advertising',
                    },
                }
            except Exception:
                if not inserted:
                    for listener in listeners:
                        try:
                            listener.close()
                        except Exception:
                            pass
                    listeners.clear()
                    if echo_registered is not None:
                        self._lan_clear_echo_for_port(echo_registered[0])
                        echo_registered = None
                    if (
                        room_id
                        and isinstance(agent_result, dict)
                        and isinstance(agent_result.get('room'), dict)
                    ):
                        try:
                            self._lan_try_agent(
                                'lan.withdraw_room',
                                {'space_id': space_id, 'room_id': room_id},
                            )
                        except Exception:
                            pass
                raise
            finally:
                if reserved:
                    with self._lan_lock:
                        remaining = int(self._lan_publish_pending.get(space_id) or 0) - 1
                        if remaining > 0:
                            self._lan_publish_pending[space_id] = remaining
                        else:
                            self._lan_publish_pending.pop(space_id, None)

        return self._rules.run(_act)

    def withdraw_lan_room(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            space_id = self._rules.require_space_id(o)
            room_id = str(o.get('room_id') or '').strip()
            if not room_id:
                raise MeshError('bad_request', '必须提供 room_id')
            with self._lan_lock:
                room = self._lan_drop_room_locked((space_id, room_id))
                self._lan_remote_rooms.pop((space_id, room_id), None)
            if room is None:
                # Idempotent even when already gone.
                try:
                    self._lan_try_agent(
                        'lan.withdraw_room',
                        {'space_id': space_id, 'room_id': room_id},
                    )
                except MeshError:
                    pass
                return {'success': True}
            self._lan_counters['rooms_withdrawn'] += 1
            try:
                self._lan_try_agent(
                    'lan.withdraw_room',
                    {'space_id': space_id, 'room_id': room_id},
                )
            except MeshError as err:
                self._lan_last_error = err.message
            self._lan_bump()
            return {'success': True}

        return self._rules.run(_act)

    def get_lan_gateway_status(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            space_id = str(o.get('space_id') or '').strip()
            self._lan_prune_rooms()
            interfaces = self._lan_interfaces()
            interfaces_status = [
                {
                    'name': str(item.get('name') or ''),
                    'ipv4': str(item.get('ipv4') or ''),
                    'multicast_joined': False,
                    'loopback_seen': False,
                    'last_error': None,
                }
                for item in interfaces
            ]
            with self._lan_lock:
                local_settings = {
                    sid: dict(settings)
                    for sid, settings in self._lan_settings.items()
                    if not space_id or sid == space_id
                }
                filtered = self._lan_settings.get(space_id) if space_id else None
                if filtered is not None:
                    local_settings[space_id] = dict(filtered)
                for settings in self._lan_settings.values():
                    if settings.get('announce_scope') != 'lan':
                        continue
                    chosen = str(settings.get('interface_ipv4') or '')
                    for entry in interfaces_status:
                        if entry['ipv4'] == chosen:
                            entry['multicast_joined'] = True
                rooms: List[Dict[str, Any]] = []
                for (sid, _rid), room in self._lan_rooms.items():
                    if space_id and sid != space_id:
                        continue
                    host_device = str(room.get('host_device') or '')
                    is_owner_room = bool(room.get('owner', room.get('local', True)))
                    host_vip = str(room.get('host_vip') or '') or self._lan_room_host_vip(
                        sid,
                        host_device,
                        is_owner_room=is_owner_room,
                    )
                    rooms.append({
                        'space_id': sid,
                        'host_device': host_device,
                        'host_vip': host_vip,
                        'vip': host_vip,
                        'owner': is_owner_room,
                        'room_id': str(room.get('room_id') or ''),
                        'source': str(room.get('source') or 'manual'),
                        'forward_port': int(room.get('forward_port') or 0),
                        'motd': str(room.get('motd') or ''),
                        'expires_at': int(room.get('expires_at') or 0),
                        'local_proxies': list(room.get('local_proxies') or []),
                        'state': str(room.get('state') or 'advertising'),
                    })
                for (sid, _rid), room in self._lan_remote_rooms.items():
                    if space_id and sid != space_id:
                        continue
                    item = dict(room)
                    host_device = str(item.get('host_device') or '')
                    is_owner_room = bool(item.get('owner', False))
                    host_vip = str(item.get('host_vip') or item.get('vip') or '')
                    if not host_vip:
                        host_vip = self._lan_room_host_vip(
                            sid,
                            host_device,
                            is_owner_room=is_owner_room,
                        )
                    item['host_vip'] = host_vip
                    item['vip'] = host_vip
                    item['owner'] = is_owner_room
                    rooms.append(item)
                counters = dict(self._lan_counters)
            last_error = self._lan_last_error
            try:
                agent_status = self._lan_try_agent(
                    'lan.get_status',
                    {'space_id': space_id} if space_id else {},
                )
            except MeshError as err:
                agent_status = None
                last_error = last_error or err.message
            if isinstance(agent_status, dict):
                agent_counters = agent_status.get('counters')
                if isinstance(agent_counters, dict):
                    for key, value in agent_counters.items():
                        if isinstance(value, int) and not isinstance(value, bool):
                            counters[str(key)] = int(counters.get(str(key), 0)) + int(value)
                agent_rooms = agent_status.get('rooms')
                if isinstance(agent_rooms, list):
                    known = {(room['space_id'], room['room_id']) for room in rooms}
                    for item in agent_rooms:
                        if not isinstance(item, dict):
                            continue
                        sid = str(item.get('space_id') or '')
                        rid = str(item.get('room_id') or '')
                        if space_id and sid != space_id:
                            continue
                        if (sid, rid) in known:
                            continue
                        host_device = str(item.get('host_device') or '')
                        is_owner_room = bool(item.get('owner', False))
                        host_vip = str(item.get('host_vip') or item.get('vip') or '')
                        if not host_vip:
                            host_vip = self._lan_room_host_vip(
                                sid,
                                host_device,
                                is_owner_room=is_owner_room,
                            )
                        rooms.append({
                            'space_id': sid,
                            'host_device': host_device,
                            'host_vip': host_vip,
                            'vip': host_vip,
                            'owner': is_owner_room,
                            'room_id': rid,
                            'source': str(item.get('source') or 'auto'),
                            'forward_port': int(item.get('forward_port') or 0),
                            'motd': str(item.get('motd') or ''),
                            'expires_at': int(item.get('expires_at') or 0),
                            'local_proxies': list(item.get('local_proxies') or []),
                            'state': str(item.get('state') or 'advertised'),
                        })
                agent_interfaces = agent_status.get('interfaces')
                if isinstance(agent_interfaces, list) and agent_interfaces:
                    merged: List[Dict[str, Any]] = []
                    for entry in interfaces_status:
                        merged.append(entry)
                    if not any(str(entry.get('ipv4')) == '127.0.0.1' for entry in merged):
                        for item in agent_interfaces:
                            if isinstance(item, dict):
                                merged.append(dict(item))
                    interfaces_status = merged
                if agent_status.get('last_error'):
                    last_error = str(agent_status.get('last_error'))
            result: Dict[str, Any] = {
                'success': True,
                'local_settings': local_settings,
                'interfaces': interfaces_status,
                'rooms': rooms,
                'counters': counters,
            }
            if last_error:
                result['last_error'] = last_error
            return result

        return self._rules.run(_act)
