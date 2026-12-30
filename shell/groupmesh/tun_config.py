"""虚拟网卡隧道配置生成（纯函数）。

把本机身份、团体名单、注册表与本机选项翻译成数据面守护进程
`cubby-netd` 的 `apply_config` JSON 负载。这里不读写磁盘、不发网络请求，
因此可以直接用于单测与热更新收敛：

* 只纳入仍在名单里的设备，名单移除成员后输出对端表自然收敛；
* `mesh` 模式为每个对端配置 `/32` 直连路由；
* `hub-relay` 模式让 Spoke 只连 Hub 并把整个子网路由给 Hub，Hub 为每个
  Spoke 配置 `/32` 并打开转发。
"""

from __future__ import annotations

import ctypes
import ipaddress
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from . import crypto_prims as cp
from .identity import Identity
from .registry import Registry
from .roster import Roster, RosterEntry, next_roster

# WireGuard 对端的持久保活间隔（秒）。
KEEPALIVE_SECONDS = 25

# WireGuard 默认监听端口。
DEFAULT_WG_PORT = 51820

# 默认虚拟网卡子网。
DEFAULT_SUBNET_CIDR = '10.144.200.0/24'


def _ipv4_network(subnet_cidr: str) -> ipaddress.IPv4Network:
    try:
        network = ipaddress.ip_network(subnet_cidr, strict=False)
    except ValueError as e:
        raise ValueError(f'子网 CIDR 非法: {subnet_cidr!r}') from e
    if not isinstance(network, ipaddress.IPv4Network):
        raise ValueError(f'子网必须是 IPv4 CIDR: {subnet_cidr!r}')
    return network


def _parse_vip(value: str, field_name: str = '虚拟 IP') -> str:
    if not isinstance(value, str):
        raise ValueError(f'{field_name} 必须是 IPv4 字符串')
    text = value.strip()
    try:
        if '/' in text:
            interface = ipaddress.ip_interface(text)
            parsed: Union[ipaddress.IPv4Address, ipaddress.IPv6Address] = interface.ip
        else:
            parsed = ipaddress.ip_address(text)
    except ValueError as e:
        raise ValueError(f'{field_name} 非法: {value!r}') from e
    if not isinstance(parsed, ipaddress.IPv4Address):
        raise ValueError(f'{field_name} 必须是 IPv4 地址: {value!r}')
    return str(parsed)


def _validate_wg_key(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f'{field_name} 缺失')
    return value


def _resolve_device_key(value: Union[bytes, str]) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        key = bytes(value)
        if len(key) != 32:
            raise ValueError('hub_device_pub 必须是 32 字节设备公钥')
        return key
    if isinstance(value, str):
        text = value.strip()
        try:
            decoded = cp.b64d(text)
        except cp.CryptoError:
            decoded = b''
        if len(decoded) == 32:
            return decoded
        try:
            key = bytes.fromhex(text)
        except ValueError as e:
            raise ValueError('hub_device_pub 不是合法的 base64 或十六进制设备公钥') from e
        if len(key) != 32:
            raise ValueError('hub_device_pub 必须是 32 字节设备公钥')
        return key
    raise ValueError('hub_device_pub 类型非法')


def _format_endpoint(address: str, port: int) -> str:
    if ':' in address and not address.startswith('['):
        return f'[{address}]:{port}'
    return f'{address}:{port}'


_IPV6_ULA = ipaddress.IPv6Network('fc00::/7')


def _endpoint_rank(address: str, subnet: Optional[ipaddress.IPv4Network]) -> Optional[int]:
    """为物理端点排优先级，过滤掉虚拟子网自身、链路本地、环回与 ULA（如 Radmin fdfd::）。"""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return None
    if isinstance(ip, ipaddress.IPv4Address):
        if subnet is not None and ip in subnet:
            return None
        return 1 if ip.is_global else 2
    if ip in _IPV6_ULA:
        return None
    return 0


def _peer_endpoint(registry: Optional[Registry], device_key: bytes,
                   wg_port: int,
                   subnet: Optional[ipaddress.IPv4Network] = None) -> Optional[str]:
    if registry is None:
        return None
    record = registry.get(device_key)
    if record is None:
        return None
    ranked: List[Tuple[int, str]] = []
    for item in record.endpoints:
        address, port = item
        if not isinstance(address, str) or not address.strip():
            continue
        if not 1 <= port <= 65535:
            continue
        rank = _endpoint_rank(address.strip(), subnet)
        if rank is not None:
            ranked.append((rank, address.strip()))
    if not ranked:
        return None
    ranked.sort(key=lambda pair: pair[0])
    return _format_endpoint(ranked[0][1], wg_port)


def _iter_roster_devices(roster: Roster) -> Iterable[bytes]:
    seen: set[bytes] = set()
    for member in roster.members:
        for device_key in member.device_keys:
            if device_key in seen:
                continue
            seen.add(device_key)
            yield device_key


def _device_info(roster: Roster, registry: Optional[Registry],
                 device_key: bytes) -> Optional[Tuple[RosterEntry, str, str]]:
    entry = roster.entry_of_device(device_key)
    if entry is None:
        return None
    key_b64 = cp.b64(device_key)
    vip_raw = entry.device_vips.get(key_b64)
    wg_raw = entry.device_wg_keys.get(key_b64)
    if not wg_raw and registry is not None:
        record = registry.get(device_key)
        fallback = getattr(record, 'wg_public', '') if record is not None else ''
        if isinstance(fallback, str) and fallback:
            wg_raw = fallback
    if not vip_raw or not wg_raw:
        return None
    vip = _parse_vip(vip_raw, f'设备 {key_b64} 的虚拟 IP')
    wg_key = _validate_wg_key(wg_raw, f'设备 {key_b64} 的 WG 公钥')
    return entry, vip, wg_key


def _find_auto_hub_key(roster: Roster, registry: Optional[Registry],
                       local_key: bytes,
                       subnet: Optional[ipaddress.IPv4Network] = None) -> Optional[bytes]:
    if registry is None:
        return None
    network = subnet if subnet is not None else _ipv4_network(DEFAULT_SUBNET_CIDR)
    for device_key in _iter_roster_devices(roster):
        if device_key == local_key:
            continue
        record = registry.get(device_key)
        if record is None or not bool(getattr(record, 'tun_hub', False)):
            continue
        if _peer_endpoint(registry, device_key, DEFAULT_WG_PORT,
                          subnet=network) is None:
            continue
        if _device_info(roster, registry, device_key) is None:
            continue
        return device_key
    return None


def discover_hubs(roster: Roster, registry: Optional[Registry],
                  exclude_device_key: Optional[bytes] = None) -> List[Dict[str, Any]]:
    """返回团内声明为 Hub 且地址/虚拟 IP/WG 公钥齐全的设备。"""
    if registry is None:
        return []
    network = _ipv4_network(DEFAULT_SUBNET_CIDR)
    hubs: List[Dict[str, Any]] = []
    for device_key in _iter_roster_devices(roster):
        if exclude_device_key is not None and device_key == exclude_device_key:
            continue
        record = registry.get(device_key)
        if record is None or not bool(getattr(record, 'tun_hub', False)):
            continue
        endpoint = _peer_endpoint(registry, device_key, DEFAULT_WG_PORT,
                                  subnet=network)
        if endpoint is None:
            continue
        info = _device_info(roster, registry, device_key)
        if info is None:
            continue
        entry, vip, _wg_key = info
        hubs.append({
            'device_id': device_key[:8].hex(),
            'name': entry.name,
            'virtual_ip': vip,
            'endpoint': endpoint,
            'pubkey': cp.b64(device_key),
        })
    return hubs


def _lookup_preshared_key(preshared_keys: Optional[Dict[str, str]],
                          device_key_b64: str, wg_key_b64: str,
                          device_id: str) -> Optional[str]:
    if not preshared_keys:
        return None
    value: Any = None
    if device_key_b64 in preshared_keys:
        value = preshared_keys[device_key_b64]
    elif wg_key_b64 in preshared_keys:
        value = preshared_keys[wg_key_b64]
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f'设备 {device_id} 的 preshared_key 必须是 base64 字符串')
    if not value:
        raise ValueError(f'设备 {device_id} 的 preshared_key 不得为空')
    return value


def _make_peer(device_key: bytes, info: Tuple[RosterEntry, str, str],
               allowed_ips: List[str], endpoint: Optional[str],
               preshared_keys: Optional[Dict[str, str]]) -> Dict[str, Any]:
    _entry, _vip, wg_key_b64 = info
    device_key_b64 = cp.b64(device_key)
    device_id = device_key[:8].hex()
    peer: Dict[str, Any] = {
        'device_id': device_id,
        'public_key': wg_key_b64,
        'endpoint': endpoint,
        'allowed_ips': list(allowed_ips),
        'persistent_keepalive_secs': KEEPALIVE_SECONDS,
    }
    psk = _lookup_preshared_key(preshared_keys, device_key_b64, wg_key_b64, device_id)
    if psk is not None:
        peer['preshared_key'] = psk
    return peer


def build_tun_config(identity: Identity, roster: Roster,
                     registry: Optional[Registry] = None, *,
                     mode: str = 'mesh',
                     local_role: str = 'dynamic',
                     hub_device_pub: Optional[Union[bytes, str]] = None,
                     subnet_cidr: str = DEFAULT_SUBNET_CIDR,
                     interface_name: str = 'cubby0',
                     listen_port: int = 51820,
                     mtu: int = 1420,
                     enable_forward: bool = False,
                     preshared_keys: Optional[Dict[str, str]] = None,
                     wg_port: int = 51820) -> Dict[str, Any]:
    """生成 `cubby-netd` 的 `apply_config` 期望态负载。"""
    if mode not in ('auto', 'mesh', 'hub-relay'):
        raise ValueError(f'不支持的隧道模式: {mode!r}')
    if local_role not in ('dynamic', 'hub'):
        raise ValueError(f'不支持的虚拟网本机角色: {local_role!r}')
    network = _ipv4_network(subnet_cidr)
    if preshared_keys is not None and not isinstance(preshared_keys, dict):
        raise ValueError('preshared_keys 必须是字典')

    device = identity.device
    local_key = device.public_key
    local_entry = roster.entry_of_device(local_key)
    if local_entry is None:
        raise ValueError('本机设备不在团体名单中，无法生成隧道配置')
    local_key_b64 = cp.b64(local_key)
    local_vip_raw = local_entry.device_vips.get(local_key_b64)
    if not local_vip_raw:
        raise ValueError('本机设备尚未在团体名单中分配虚拟 IP')
    local_vip = _parse_vip(local_vip_raw, '本机虚拟 IP')

    wg_private = device.wg_private
    if len(wg_private) != 32:
        wg_private, _derived_public = cp.wg_keypair_from_sign_seed(device.private_key)

    peers: List[Dict[str, Any]] = []
    if mode == 'mesh':
        effective_forward = enable_forward
        for peer_key in _iter_roster_devices(roster):
            if peer_key == local_key:
                continue
            info = _device_info(roster, registry, peer_key)
            if info is None:
                continue
            _entry, peer_vip, _wg_key = info
            endpoint = _peer_endpoint(registry, peer_key, wg_port,
                                      subnet=network)
            peers.append(_make_peer(peer_key, info, [f'{peer_vip}/32'],
                                    endpoint, preshared_keys))
    elif mode == 'hub-relay':
        if hub_device_pub is None:
            raise ValueError('hub-relay 模式必须提供 hub_device_pub')
        hub_key = _resolve_device_key(hub_device_pub)
        if roster.entry_of_device(hub_key) is None:
            raise ValueError('hub-relay 模式的 Hub 设备不在团体名单中')
        if local_key == hub_key:
            effective_forward = True
            for peer_key in _iter_roster_devices(roster):
                if peer_key == local_key:
                    continue
                info = _device_info(roster, registry, peer_key)
                if info is None:
                    continue
                _entry, peer_vip, _wg_key = info
                endpoint = _peer_endpoint(registry, peer_key, wg_port,
                                          subnet=network)
                peers.append(_make_peer(peer_key, info, [f'{peer_vip}/32'],
                                        endpoint, preshared_keys))
        else:
            effective_forward = False
            hub_info = _device_info(roster, registry, hub_key)
            if hub_info is None:
                raise ValueError('hub-relay 模式的 Hub 设备缺少虚拟 IP 或 WG 公钥')
            endpoint = _peer_endpoint(registry, hub_key, wg_port,
                                      subnet=network)
            peers.append(_make_peer(hub_key, hub_info, [str(network)],
                                    endpoint, preshared_keys))
    elif local_role == 'hub':
        effective_forward = True
        for peer_key in _iter_roster_devices(roster):
            if peer_key == local_key:
                continue
            info = _device_info(roster, registry, peer_key)
            if info is None:
                continue
            _entry, peer_vip, _wg_key = info
            endpoint = _peer_endpoint(registry, peer_key, wg_port,
                                      subnet=network)
            peers.append(_make_peer(peer_key, info, [f'{peer_vip}/32'],
                                    endpoint, preshared_keys))
    else:
        effective_forward = False
        hub_key = _find_auto_hub_key(roster, registry, local_key, network)
        if hub_key is not None:
            hub_info = _device_info(roster, registry, hub_key)
            if hub_info is not None:
                endpoint = _peer_endpoint(registry, hub_key, wg_port,
                                          subnet=network)
                peers.append(_make_peer(hub_key, hub_info, [str(network)],
                                        endpoint, preshared_keys))
        else:
            for peer_key in _iter_roster_devices(roster):
                if peer_key == local_key:
                    continue
                info = _device_info(roster, registry, peer_key)
                if info is None:
                    continue
                endpoint = _peer_endpoint(registry, peer_key, wg_port,
                                          subnet=network)
                if endpoint is None:
                    continue
                _entry, peer_vip, _wg_key = info
                peers.append(_make_peer(peer_key, info, [f'{peer_vip}/32'],
                                        endpoint, preshared_keys))

    return {
        'interface_name': interface_name,
        'private_key': cp.b64(wg_private),
        'virtual_ip': local_vip,
        'prefix_len': network.prefixlen,
        'mtu': mtu,
        'listen_port': listen_port,
        'enable_forward': effective_forward,
        'peers': peers,
    }


def assign_next_vip(roster: Roster,
                    subnet_cidr: str = DEFAULT_SUBNET_CIDR) -> str:
    """在子网内分配下一个未被名单占用的主机 IPv4。"""
    network = _ipv4_network(subnet_cidr)
    used: set[str] = set()
    for entry in roster.members:
        for value in entry.device_vips.values():
            try:
                used.add(_parse_vip(value))
            except ValueError:
                continue
    for host in network.hosts():
        text = str(host)
        if text not in used:
            return text
    raise ValueError(f'子网 {network} 内没有可分配的虚拟 IP')


def backfill_roster_vips(identity: Identity, roster: Roster) -> Tuple[Roster, bool]:
    """若老名单缺少本机虚拟 IP 且本机为群主/管理员，自动补齐全部缺失设备 VIP 并签发新版名单。"""
    local_key = identity.device.public_key
    local_b64 = cp.b64(local_key)
    local_entry = roster.entry_of_device(local_key)
    if (local_entry is not None
            and local_entry.device_vips.get(local_b64)
            and local_entry.device_wg_keys.get(local_b64)):
        return roster, False
    if roster.role_of(identity.principal.public_key) not in ('owner', 'admin'):
        return roster, False
    members: List[RosterEntry] = [
        RosterEntry(m.name, m.principal_key, list(m.device_keys),
                    dict(m.device_vips), dict(m.device_wg_keys))
        for m in roster.members
    ]
    target = next((m for m in members if local_key in m.device_keys), None)
    if target is None:
        return roster, False

    def snapshot() -> Roster:
        return Roster(group=roster.group, version=roster.version,
                      prev=roster.prev, expires=roster.expires,
                      owner_key=roster.owner_key,
                      admin_keys=list(roster.admin_keys),
                      members=members)

    for member in members:
        for dev_key in member.device_keys:
            dev_b64 = cp.b64(dev_key)
            if not member.device_vips.get(dev_b64):
                member.device_vips[dev_b64] = assign_next_vip(snapshot())
    target.device_wg_keys[local_b64] = cp.b64(identity.device.wg_public)
    updated = next_roster(roster, group=roster.group,
                          owner_key=roster.owner_key, members=members,
                          admin_keys=list(roster.admin_keys))
    updated.sign(identity.principal.private_key)
    return updated, True


def _find_first_file(paths: List[Path]) -> Optional[Path]:
    for path in paths:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def find_netd_binary() -> Optional[Path]:
    """按安装目录、发布目录、开发构建目录的顺序查找 cubby-netd。"""
    if os.name == 'nt':
        name = 'cubby-netd.exe'
        platform_dir = 'windows-x86_64'
    else:
        name = 'cubby-netd'
        platform_dir = 'linux-x86_64'
    root = Path(__file__).resolve().parents[2]
    candidates: List[Path] = []
    if os.name == 'nt':
        candidates.append(Path(r'C:\Program Files\Cubby\net\cubby-netd.exe'))
    candidates.extend([
        root / 'native' / 'bin' / platform_dir / name,
        root / 'native' / 'net' / 'target' / 'release' / name,
        root / 'native' / 'net' / 'target' / 'debug' / name,
    ])
    return _find_first_file(candidates)


def find_wintun_dll(netd_path: Optional[Path] = None) -> Optional[Path]:
    """按 netd 同目录、安装目录、发布目录的顺序查找 wintun.dll。"""
    candidates: List[Path] = []
    if netd_path is not None:
        candidates.append(Path(netd_path).parent / 'wintun.dll')
    if os.name == 'nt':
        candidates.append(Path(r'C:\Program Files\Cubby\net\wintun.dll'))
    root = Path(__file__).resolve().parents[2]
    candidates.append(root / 'native' / 'bin' / 'windows-x86_64' / 'wintun.dll')
    return _find_first_file(candidates)


def default_service_runner(binary: Path, args: List[str]) -> int:
    """Windows 下经 ShellExecuteW(runas) 以管理员权限拉起服务安装/卸载命令。"""
    windll = getattr(ctypes, 'windll', None)
    if windll is None:
        return 0
    cmdline = subprocess.list2cmdline(args)
    return int(windll.shell32.ShellExecuteW(
        None, 'runas', str(binary), cmdline, None, 1))
