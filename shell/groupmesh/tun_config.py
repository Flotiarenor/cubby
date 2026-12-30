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

import ipaddress
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from . import crypto_prims as cp
from .identity import Identity
from .registry import Registry
from .roster import Roster, RosterEntry

# WireGuard 对端的持久保活间隔（秒）。
KEEPALIVE_SECONDS = 25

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


def _peer_endpoint(registry: Optional[Registry], device_key: bytes, wg_port: int) -> Optional[str]:
    if registry is None:
        return None
    record = registry.get(device_key)
    if record is None:
        return None
    endpoints: List[Tuple[str, int]] = []
    for item in record.endpoints:
        address, port = item
        if not isinstance(address, str) or not address.strip():
            continue
        if not 1 <= port <= 65535:
            continue
        endpoints.append((address, port))
    if not endpoints:
        return None
    endpoints.sort(key=lambda pair: 0 if ':' in pair[0] else 1)
    address, _published_port = endpoints[0]
    return _format_endpoint(address, wg_port)


def _iter_roster_devices(roster: Roster) -> Iterable[bytes]:
    seen: set[bytes] = set()
    for member in roster.members:
        for device_key in member.device_keys:
            if device_key in seen:
                continue
            seen.add(device_key)
            yield device_key


def _device_info(roster: Roster, device_key: bytes) -> Optional[Tuple[RosterEntry, str, str]]:
    entry = roster.entry_of_device(device_key)
    if entry is None:
        return None
    key_b64 = cp.b64(device_key)
    vip_raw = entry.device_vips.get(key_b64)
    wg_raw = entry.device_wg_keys.get(key_b64)
    if not vip_raw or not wg_raw:
        return None
    vip = _parse_vip(vip_raw, f'设备 {key_b64} 的虚拟 IP')
    wg_key = _validate_wg_key(wg_raw, f'设备 {key_b64} 的 WG 公钥')
    return entry, vip, wg_key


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
                     hub_device_pub: Optional[Union[bytes, str]] = None,
                     subnet_cidr: str = DEFAULT_SUBNET_CIDR,
                     interface_name: str = 'cubby0',
                     listen_port: int = 51820,
                     mtu: int = 1420,
                     enable_forward: bool = False,
                     preshared_keys: Optional[Dict[str, str]] = None,
                     wg_port: int = 51820) -> Dict[str, Any]:
    """生成 `cubby-netd` 的 `apply_config` 期望态负载。"""
    if mode not in ('mesh', 'hub-relay'):
        raise ValueError(f'不支持的隧道模式: {mode!r}')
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
            info = _device_info(roster, peer_key)
            if info is None:
                continue
            _entry, peer_vip, _wg_key = info
            endpoint = _peer_endpoint(registry, peer_key, wg_port)
            peers.append(_make_peer(peer_key, info, [f'{peer_vip}/32'],
                                    endpoint, preshared_keys))
    else:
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
                info = _device_info(roster, peer_key)
                if info is None:
                    continue
                _entry, peer_vip, _wg_key = info
                endpoint = _peer_endpoint(registry, peer_key, wg_port)
                peers.append(_make_peer(peer_key, info, [f'{peer_vip}/32'],
                                        endpoint, preshared_keys))
        else:
            effective_forward = False
            hub_info = _device_info(roster, hub_key)
            if hub_info is None:
                raise ValueError('hub-relay 模式的 Hub 设备缺少虚拟 IP 或 WG 公钥')
            endpoint = _peer_endpoint(registry, hub_key, wg_port)
            peers.append(_make_peer(hub_key, hub_info, [str(network)],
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
