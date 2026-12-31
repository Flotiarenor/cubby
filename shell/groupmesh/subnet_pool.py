"""Three-tier non-conflicting IPv4 `/24` virtual subnet allocator and OS route checker.

Legal virtual subnet union:
- `100.64.0.0/10` (CGNAT, 16,384 `/24`s)
- `10.0.0.0/8` (RFC 1918, 65,536 `/24`s)
- `172.16.0.0/12` (RFC 1918, 4,096 `/24`s)
(`192.168.0.0/16`, loopback, link-local, multicast, broadcast permanently excluded.)

Automatic selection probes cold-first pools in order:
1. Tier 1 (Primary): `100.64.0.0/10`
2. Tier 2 (Tailscale / CGNAT wide-route fallback): `10.128.0.0/9`
3. Tier 3 (Secondary fallback, avoiding Docker/WSL 172.17..23): `172.24.0.0/13`
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import subprocess
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .agent_bridge import MeshError

POOL_CGNAT = ipaddress.IPv4Network('100.64.0.0/10')
POOL_RFC10 = ipaddress.IPv4Network('10.0.0.0/8')
POOL_RFC172 = ipaddress.IPv4Network('172.16.0.0/12')
LEGAL_POOLS = (POOL_CGNAT, POOL_RFC10, POOL_RFC172)

TIER_POOLS: Tuple[Tuple[ipaddress.IPv4Network, int], ...] = (
    (ipaddress.IPv4Network('100.64.0.0/10'), 16384),
    (ipaddress.IPv4Network('10.128.0.0/9'), 32768),
    (ipaddress.IPv4Network('172.24.0.0/13'), 2048),
)

_ROUTE_CACHE: Tuple[float, List[ipaddress.IPv4Network]] = (0.0, [])
_ROUTE_CACHE_TTL = 10.0


def validate_virtual_subnet(subnet_cidr: str) -> ipaddress.IPv4Network:
    """Validate that `subnet_cidr` is a strict `/24` inside one of the three legal pools."""
    if not isinstance(subnet_cidr, str) or '/' not in subnet_cidr:
        raise MeshError('bad_request', f'子网格式非法: {subnet_cidr!r}')
    try:
        net = ipaddress.ip_network(subnet_cidr.strip(), strict=True)
    except ValueError as exc:
        raise MeshError('bad_request', f'子网必须为对齐的 IPv4 /24 网络: {subnet_cidr!r}') from exc
    if not isinstance(net, ipaddress.IPv4Network) or net.prefixlen != 24:
        raise MeshError('bad_request', f'虚拟空间子网必须是 IPv4 /24: {subnet_cidr!r}')
    if not any(net.subnet_of(pool) for pool in LEGAL_POOLS):
        raise MeshError(
            'bad_request',
            f'子网 {net} 不在允许的虚拟地址池 (100.64.0.0/10, 10.0.0.0/8, 172.16.0.0/12) 内',
        )
    return net


def _nth_slash24(base_pool: ipaddress.IPv4Network, index: int) -> ipaddress.IPv4Network:
    base_int = int(base_pool.network_address)
    net_addr = ipaddress.IPv4Address(base_int + (index << 8))
    return ipaddress.IPv4Network((net_addr, 24))


def list_local_os_ipv4_networks(
    *,
    ignore_interface: str = 'cubby0',
    force_refresh: bool = False,
) -> List[ipaddress.IPv4Network]:
    """Read active local OS IPv4 routes/interfaces (excluding `cubby0`, default route, loopback, multicast)."""
    global _ROUTE_CACHE
    now = time.monotonic()
    if not force_refresh and (now - _ROUTE_CACHE[0]) < _ROUTE_CACHE_TTL:
        return list(_ROUTE_CACHE[1])

    networks: List[ipaddress.IPv4Network] = []
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
    try:
        if os.name == 'nt':
            # Use PowerShell Get-NetRoute / netsh or route print; netsh interface ipv4 show route is fast and includes interface names.
            completed = subprocess.run(
                ['netsh', 'interface', 'ipv4', 'show', 'route'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='ignore',
                timeout=3.0,
                check=False,
                creationflags=creationflags,
            )
            for line in completed.stdout.splitlines():
                if ignore_interface.lower() in line.lower():
                    continue
                match = re.search(r'(\d+\.\d+\.\d+\.\d+/\d+)', line)
                if match:
                    _append_filtered_net(networks, match.group(1))
            if not networks:
                # Fallback to `route print -4`
                rp = subprocess.run(
                    ['route', 'print', '-4'],
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='ignore',
                    timeout=3.0,
                    check=False,
                    creationflags=creationflags,
                )
                for line in rp.stdout.splitlines():
                    parts = line.split()
                    if len(parts) >= 4 and _looks_ipv4(parts[0]) and _looks_ipv4(parts[1]):
                        try:
                            net = ipaddress.IPv4Network(f'{parts[0]}/{parts[1]}', strict=False)
                        except ValueError:
                            continue
                        _append_filtered_obj(networks, net)
        else:
            completed = subprocess.run(
                ['ip', '-4', '-o', 'route', 'show'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='ignore',
                timeout=3.0,
                check=False,
            )
            for line in completed.stdout.splitlines():
                tokens = line.split()
                if not tokens or tokens[0] == 'default':
                    continue
                if 'dev' in tokens:
                    dev_idx = tokens.index('dev')
                    if dev_idx + 1 < len(tokens) and tokens[dev_idx + 1] == ignore_interface:
                        continue
                target = tokens[0] if '/' in tokens[0] else f'{tokens[0]}/32'
                _append_filtered_net(networks, target)
    except Exception:
        pass

    _ROUTE_CACHE = (now, networks)
    return list(networks)


def _looks_ipv4(text: str) -> bool:
    parts = text.split('.')
    return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)


def _append_filtered_net(out: List[ipaddress.IPv4Network], cidr_text: str) -> None:
    try:
        net = ipaddress.IPv4Network(cidr_text, strict=False)
    except ValueError:
        return
    _append_filtered_obj(out, net)


def _append_filtered_obj(out: List[ipaddress.IPv4Network], net: ipaddress.IPv4Network) -> None:
    if net.prefixlen == 0:
        return  # Ignore 0.0.0.0/0 default route
    if net.is_loopback or net.is_multicast or net.is_link_local or net.is_unspecified:
        return
    if net.network_address == ipaddress.IPv4Address('255.255.255.255'):
        return
    out.append(net)


def subnet_conflicts_with_environment(
    candidate: ipaddress.IPv4Network,
    other_space_subnets: Iterable[str],
    os_networks: Optional[List[ipaddress.IPv4Network]] = None,
) -> bool:
    for other_str in other_space_subnets:
        try:
            other = ipaddress.IPv4Network(other_str, strict=False)
        except ValueError:
            continue
        if isinstance(other, ipaddress.IPv4Network) and candidate.overlaps(other):
            return True
    routes = list_local_os_ipv4_networks() if os_networks is None else os_networks
    return any(candidate.overlaps(route) for route in routes)


def pick_free_subnet(
    space_id: str,
    subnet_epoch: int,
    used_space_subnets: Iterable[str],
    *,
    explicit_subnet: Optional[str] = None,
    os_networks: Optional[List[ipaddress.IPv4Network]] = None,
) -> str:
    """Select a non-conflicting IPv4 `/24` deterministically across the 3-tier cold-first pools."""
    used_list = list(used_space_subnets)
    routes = list_local_os_ipv4_networks() if os_networks is None else os_networks

    if explicit_subnet:
        cand = validate_virtual_subnet(explicit_subnet)
        if subnet_conflicts_with_environment(cand, used_list, routes):
            raise MeshError(
                'prefix_conflict',
                f'指定子网 {cand} 与本机已有空间或系统路由冲突',
            )
        return str(cand)

    for tier_idx, (pool, count) in enumerate(TIER_POOLS):
        # Probe up to 512 deterministic hashes per tier, then linear sweep if needed.
        probed: Set[int] = set()
        for probe in range(min(512, count)):
            digest = hashlib.sha256(
                b'cubby.subnet/1\x00'
                + space_id.encode('ascii', errors='ignore')
                + b'\x00'
                + str(subnet_epoch).encode('ascii')
                + b'\x00'
                + f'{tier_idx}:{probe}'.encode('ascii')
            ).digest()
            slot = int.from_bytes(digest[:4], 'big') % count
            if slot in probed:
                continue
            probed.add(slot)
            cand = _nth_slash24(pool, slot)
            if not subnet_conflicts_with_environment(cand, used_list, routes):
                return str(cand)
        for slot in range(count):
            if slot in probed:
                continue
            cand = _nth_slash24(pool, slot)
            if not subnet_conflicts_with_environment(cand, used_list, routes):
                return str(cand)

    raise MeshError('prefix_conflict', '本机路由表与全部可用虚拟私网地址池均存在冲突')


def allocate_next_vip(subnet_cidr: str, used_vips: Iterable[str]) -> str:
    """Allocate the lowest unused `.1`..`.253` IPv4 host address inside `subnet_cidr`."""
    net = validate_virtual_subnet(subnet_cidr)
    taken: Set[str] = {v.strip() for v in used_vips if isinstance(v, str) and v.strip()}
    base_int = int(net.network_address)
    for host_offset in range(1, 254):
        ip_str = str(ipaddress.IPv4Address(base_int + host_offset))
        if ip_str not in taken:
            return ip_str
    raise MeshError('prefix_conflict', f'子网 {net} 内可用虚拟 IP (.1~.253) 已耗尽')


def reassign_members_vips(
    members: List[Dict[str, Any]],
    new_subnet_cidr: str,
) -> List[Dict[str, Any]]:
    """Deterministically reassign `.1`..`.253` VIPs across all devices when rotating subnet."""
    validate_virtual_subnet(new_subnet_cidr)
    used: List[str] = []
    updated: List[Dict[str, Any]] = []
    for member in members:
        new_devices: List[Dict[str, Any]] = []
        for dev in member.get('devices') or []:
            vip = allocate_next_vip(new_subnet_cidr, used)
            used.append(vip)
            dev_copy = dict(dev)
            dev_copy['vip'] = vip
            new_devices.append(dev_copy)
        m_copy = dict(member)
        m_copy['devices'] = new_devices
        updated.append(m_copy)
    return updated
