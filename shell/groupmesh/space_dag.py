"""Normative M1 multi-space Git-style lightweight DAG, paired policy+roster atomic commits,
LCA conflict projection, bounded pending join queue, and two-phase WAL auto-invite ledger.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import ipaddress
import json
import os
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .agent_bridge import AgentBridge, MeshError
from .space_roles import (
    MAX_ROLES_PER_MEMBER,
    ROLE_ID_RE,
    SYSTEM_BASELINE_DEFAULTS,
    SYSTEM_BASELINE_ROLE_IDS,
    admin_perms_from_roles,
    assignments_to_map,
    default_space_roles,
    normalize_role_assignments,
    normalize_role_definition,
    normalize_role_definitions,
    role_definitions_by_id,
)
from .subnet_pool import (
    allocate_next_vip,
    pick_free_subnet,
    reassign_members_vips,
    subnet_conflicts_with_environment,
    validate_virtual_subnet,
)

INVITE_PREFIX = 'cubby:'
TIER1_INVITE_MAX_BYTES = 2 * 1024
TIER2_INVITE_MAX_BYTES = 16 * 1024
MAX_PENDING_REQUESTS = 32
MAX_PENDING_ITEM_BYTES = 16 * 1024
PENDING_TTL_SECONDS = 7 * 86400
_ADMIN_FIELD_PERMISSIONS: Dict[str, str] = {
    'announcement': 'announcement',
    'channels': 'manage_channels',
    'lan_discovery_enabled': 'manage_network',
}

_ADMIN_METADATA_FIELDS = frozenset({
    'schema',
    'space_id',
    'roster_id',
    'version',
    'parents',
    'writer_account',
    'writer_device',
    'created_at',
    'resolution',
    'sig',
})


def default_space_channels(created_at: int) -> List[Dict[str, Any]]:
    return [{
        'channel_id': 'general',
        'kind': 'text',
        'name': 'general',
        'topic': '',
        'archived': False,
        'created_at': int(created_at),
    }]

_WRITE_LOCKS_GUARD = threading.Lock()
_WRITE_LOCKS: Dict[str, threading.Lock] = {}


def now_ts() -> int:
    return int(time.time())


def raw_key_fp_hex(b64_key: str) -> str:
    try:
        raw = base64.b64decode(b64_key, validate=True)
    except Exception as exc:
        raise MeshError('bad_request', f'公钥 Base64 非法: {exc}') from exc
    return hashlib.sha256(raw).hexdigest()


def device_id_of(device_key_b64: str) -> str:
    return f'dev_{raw_key_fp_hex(device_key_b64)[:16]}'


def _write_lock_for(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _WRITE_LOCKS[key] = lock
        return lock


def atomic_write_json(path: Path, payload: Any) -> None:
    """Atomically write UTF-8 JSON with fsync before rename; raises `storage_error` on failure."""
    tmp: Optional[Path] = None
    with _write_lock_for(path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            tmp = path.with_name(f'.{path.name}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp')
            with open(tmp, 'wb') as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            last_replace_error: Optional[OSError] = None
            for attempt in range(9):
                try:
                    os.replace(tmp, path)
                    last_replace_error = None
                    break
                except OSError as exc:
                    if os.name != 'nt' or not (
                        isinstance(exc, PermissionError)
                        or getattr(exc, 'winerror', None) in (5, 32)
                    ):
                        raise
                    last_replace_error = exc
                    if attempt < 8:
                        time.sleep(0.005 * (attempt + 1))
            if last_replace_error is not None:
                raise last_replace_error
        except OSError as exc:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            raise MeshError('storage_error', f'写入存储失败 ({path.name}): {exc}') from exc


def read_json_or(path: Path, default: Any) -> Any:
    if not path.is_file():
        return copy.deepcopy(default)
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return copy.deepcopy(default)


def discover_local_ips() -> List[str]:
    """Best-effort local physical IPv6/IPv4 addresses (excluding loopback, link-local, ULA, CGNAT/cubby)."""
    found: List[str] = []
    seen: Set[str] = set()

    def consider(addr_str: str) -> None:
        text = addr_str.split('%', 1)[0].strip()
        if not text or text in seen:
            return
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            return
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return
        if isinstance(ip, ipaddress.IPv6Address):
            if ip in ipaddress.IPv6Network('fc00::/7'):
                return
        elif isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.IPv4Network('100.64.0.0/10'):
            return
        seen.add(text)
        found.append(text)

    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None):
            sockaddr = info[4]
            if sockaddr and isinstance(sockaddr[0], str):
                consider(sockaddr[0])
    except OSError:
        pass
    for probe_target, family in (('2400:3200::1', socket.AF_INET6), ('223.5.5.5', socket.AF_INET)):
        try:
            sock = socket.socket(family, socket.SOCK_DGRAM)
            try:
                sock.connect((probe_target, 53))
                consider(sock.getsockname()[0])
            finally:
                sock.close()
        except OSError:
            continue
    return found


def compute_lca_roster_id(
    rosters: Dict[str, Dict[str, Any]],
    head_ids: List[str],
) -> Optional[str]:
    """Compute Lowest Common Ancestor across `head_ids` in the SpaceRoster DAG."""
    valid_heads = [hid for hid in head_ids if hid in rosters]
    if not valid_heads:
        return None
    if len(valid_heads) == 1:
        return valid_heads[0]

    ancestor_maps: List[Dict[str, int]] = []
    for hid in valid_heads:
        dist: Dict[str, int] = {hid: 0}
        queue = [hid]
        idx = 0
        while idx < len(queue):
            cur = queue[idx]
            idx += 1
            cur_d = dist[cur]
            node = rosters.get(cur)
            if not isinstance(node, dict):
                continue
            for parent_id in node.get('parents') or []:
                if isinstance(parent_id, str) and parent_id in rosters and parent_id not in dist:
                    dist[parent_id] = cur_d + 1
                    queue.append(parent_id)
        ancestor_maps.append(dist)

    common = set(ancestor_maps[0].keys())
    for amap in ancestor_maps[1:]:
        common &= set(amap.keys())
    if not common:
        return None

    def rank_key(cid: str) -> Tuple[int, int, str]:
        ver = int(rosters[cid].get('version') or 0)
        max_dist = max(amap[cid] for amap in ancestor_maps)
        return (ver, -max_dist, cid)

    return max(common, key=rank_key)


def _dag_head_ids(rosters_by_id: Dict[str, Dict[str, Any]]) -> Set[str]:
    referenced: Set[str] = set()
    for roster in rosters_by_id.values():
        if not isinstance(roster, dict):
            continue
        for parent_id in roster.get('parents') or []:
            referenced.add(str(parent_id))
    return {rid for rid in rosters_by_id if rid not in referenced}


def _policy_head_ids(rosters_by_id: Dict[str, Dict[str, Any]], policy_id: str) -> Set[str]:
    if not policy_id:
        return set()
    scoped = {
        rid: roster
        for rid, roster in rosters_by_id.items()
        if isinstance(roster, dict)
        and str(roster.get('policy_hash') or '') == policy_id
    }
    return _dag_head_ids(scoped)


def _members_by_account(roster: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    for entry in roster.get('members') or []:
        if isinstance(entry, dict) and isinstance(entry.get('account_pub'), str):
            result[entry['account_pub']] = entry
    return result


def _all_devices_map(roster: Dict[str, Any]) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    out: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for entry in roster.get('members') or []:
        acct = str(entry.get('account_pub') or '')
        for dev in entry.get('devices') or []:
            dkey = str(dev.get('device_key') or '')
            if acct and dkey:
                out[dkey] = (acct, dev)
    return out


def _admin_perms_map(
    policy: Dict[str, Any],
    roster: Optional[Dict[str, Any]] = None,
) -> Dict[str, Set[str]]:
    if not isinstance(roster, dict):
        return {}
    return {
        acct: perms
        for acct, perms in admin_perms_from_roles(
            policy,
            roster.get('role_assignments') or [],
        ).items()
        if acct != str(policy.get('owner_account') or '')
    }


class SpaceStore:
    """Thread-safe multi-space storage, DAG verifier, WAL auto-invite ledger, and P2P state engine."""

    def __init__(self, data_root: Path, agent: AgentBridge) -> None:
        self.root = Path(data_root).resolve()
        self.agent = agent
        self._lock = threading.RLock()
        self._space_locks: Dict[str, threading.RLock] = {}

    @property
    def account_dir(self) -> Path:
        return self.root / 'account'

    @property
    def spaces_dir(self) -> Path:
        return self.root / 'spaces'

    @property
    def legacy_identity_dir(self) -> Path:
        return self.root / 'identity'

    @property
    def legacy_unused(self) -> bool:
        return self.legacy_identity_dir.exists()

    def space_dir(self, space_id: str) -> Path:
        if not isinstance(space_id, str) or len(space_id) != 32 or not all(
            c in '0123456789abcdef' for c in space_id
        ):
            raise MeshError('bad_request', f'非法的 space_id: {space_id!r}')
        return self.spaces_dir / space_id

    def lock_for(self, space_id: str) -> threading.RLock:
        with self._lock:
            lk = self._space_locks.get(space_id)
            if lk is None:
                lk = threading.RLock()
                self._space_locks[space_id] = lk
            return lk

    # ── Account Metadata (`account/account.json`) ──────────────────────────

    def load_account_meta(self) -> Dict[str, Any]:
        return read_json_or(self.account_dir / 'account.json', {})

    def save_account_meta(self, meta: Dict[str, Any]) -> None:
        atomic_write_json(self.account_dir / 'account.json', meta)

    def list_space_ids(self) -> List[str]:
        if not self.spaces_dir.is_dir():
            return []
        ids: List[str] = []
        for entry in sorted(self.spaces_dir.iterdir(), key=lambda p: p.name):
            if (
                entry.is_dir()
                and len(entry.name) == 32
                and all(c in '0123456789abcdef' for c in entry.name)
                and ((entry / 'state-heads.json').is_file() or (entry / 'join-request.json').is_file())
            ):
                ids.append(entry.name)
        return ids

    def used_subnets(self, exclude_space_id: Optional[str] = None) -> List[str]:
        subnets: List[str] = []
        for sid in self.list_space_ids():
            if sid == exclude_space_id:
                continue
            snap = self.load_space_snapshot(sid)
            eff = snap.get('effective_roster')
            if isinstance(eff, dict) and isinstance(eff.get('subnet'), str):
                subnets.append(eff['subnet'])
        return subnets

    # ── Space Disk Helpers ─────────────────────────────────────────────────

    def load_space_meta(self, space_id: str) -> Dict[str, Any]:
        return read_json_or(
            self.space_dir(space_id) / 'meta.json',
            {'icon': '', 'tun_desired': False, 'last_selected': False},
        )

    def save_space_meta(self, space_id: str, meta: Dict[str, Any]) -> None:
        atomic_write_json(self.space_dir(space_id) / 'meta.json', meta)

    def _removed_devices_path(self, space_id: str) -> Path:
        return self.space_dir(space_id) / 'removed-devices.json'

    def load_removed_devices(self, space_id: str) -> Set[str]:
        """已从空间显式移除的设备公钥集合，用于阻止同账号自动重入。"""
        raw = read_json_or(self._removed_devices_path(space_id), {})
        devices: Any = raw
        if isinstance(raw, dict):
            devices = raw.get('devices', {})
        if isinstance(devices, dict):
            return {
                str(key) for key in devices
                if isinstance(key, str) and key
            }
        if isinstance(devices, list):
            return {
                str(item) for item in devices
                if isinstance(item, str) and item
            }
        return set()

    def _save_removed_devices_locked(self, space_id: str, devices: Set[str]) -> None:
        atomic_write_json(
            self._removed_devices_path(space_id),
            {
                'schema': 'cubby.removed-devices/1',
                'devices': {key: now_ts() for key in sorted(devices)},
            },
        )

    def _record_removed_device_locked(self, space_id: str, device_key: str) -> None:
        if not device_key:
            return
        removed = self.load_removed_devices(space_id)
        removed.add(device_key)
        self._save_removed_devices_locked(space_id, removed)

    def _clear_removed_device_locked(self, space_id: str, device_key: str) -> None:
        if not device_key:
            return
        removed = self.load_removed_devices(space_id)
        if device_key not in removed:
            return
        removed.discard(device_key)
        self._save_removed_devices_locked(space_id, removed)

    def load_certs(self, space_id: str) -> Dict[str, Dict[str, Any]]:
        cdir = self.space_dir(space_id) / 'certs'
        certs: Dict[str, Dict[str, Any]] = {}
        if not cdir.is_dir():
            return certs
        for path in sorted(cdir.glob('*.json')):
            obj = read_json_or(path, None)
            if isinstance(obj, dict) and isinstance(obj.get('device_key'), str):
                certs[obj['device_key']] = obj
        return certs

    def save_cert(self, space_id: str, cert: Dict[str, Any]) -> None:
        dkey = str(cert.get('device_key') or '')
        if not dkey:
            return
        dev_id = device_id_of(dkey)
        path = self.space_dir(space_id) / 'certs' / f'{dev_id}.json'
        if not path.is_file():
            atomic_write_json(path, cert)

    def load_policies(self, space_id: str) -> Dict[str, Dict[str, Any]]:
        pdir = self.space_dir(space_id) / 'policies'
        out: Dict[str, Dict[str, Any]] = {}
        if not pdir.is_dir():
            return out
        for path in sorted(pdir.glob('*.json')):
            obj = read_json_or(path, None)
            if isinstance(obj, dict):
                schema = obj.get('schema')
                if isinstance(schema, str) and schema != 'cubby.space-policy/3':
                    raise MeshError(
                        'unsupported_schema',
                        f'策略 schema 不受支持: {schema}',
                    )
                out[path.stem] = obj
        return out

    def load_rosters(self, space_id: str) -> Dict[str, Dict[str, Any]]:
        rdir = self.space_dir(space_id) / 'rosters'
        out: Dict[str, Dict[str, Any]] = {}
        if not rdir.is_dir():
            return out
        for path in sorted(rdir.glob('*.json')):
            obj = read_json_or(path, None)
            if isinstance(obj, dict):
                schema = obj.get('schema')
                if isinstance(schema, str) and schema != 'cubby.space-roster/3':
                    raise MeshError(
                        'unsupported_schema',
                        f'名单 schema 不受支持: {schema}',
                    )
                out[path.stem] = obj
        return out

    def load_state_heads(self, space_id: str) -> Dict[str, Any]:
        return read_json_or(
            self.space_dir(space_id) / 'state-heads.json',
            {'policy_head': '', 'roster_heads': []},
        )

    def _paired_commit(
        self,
        space_id: str,
        *,
        policy_id: str,
        policy_obj: Optional[Dict[str, Any]],
        roster_id: str,
        roster_obj: Dict[str, Any],
        certs: Iterable[Dict[str, Any]],
        new_roster_heads: List[str],
    ) -> None:
        sdir = self.space_dir(space_id)
        for cert in certs:
            self.save_cert(space_id, cert)
        if policy_obj is not None:
            ppath = sdir / 'policies' / f'{policy_id}.json'
            if not ppath.is_file():
                atomic_write_json(ppath, policy_obj)
        rpath = sdir / 'rosters' / f'{roster_id}.json'
        if not rpath.is_file():
            atomic_write_json(rpath, roster_obj)
        atomic_write_json(
            sdir / 'state-heads.json',
            {
                'policy_head': policy_id,
                'roster_heads': sorted(set(new_roster_heads)),
            },
        )

    def load_space_snapshot(self, space_id: str) -> Dict[str, Any]:
        with self.lock_for(space_id):
            heads_doc = self.load_state_heads(space_id)
            policies = self.load_policies(space_id)
            rosters = self.load_rosters(space_id)
            certs = self.load_certs(space_id)
            meta = self.load_space_meta(space_id)
            join_req = read_json_or(self.space_dir(space_id) / 'join-request.json', None)

            policy_head_id = str(heads_doc.get('policy_head') or '')
            roster_heads = [
                str(h) for h in (heads_doc.get('roster_heads') or []) if str(h) in rosters
            ]
            policy = policies.get(policy_head_id)
            conflicted = len(roster_heads) > 1
            lca_id = compute_lca_roster_id(rosters, roster_heads)
            effective_roster = rosters.get(lca_id) if lca_id else None
            head_subnets = {
                str(rosters[h].get('subnet') or '')
                for h in roster_heads
                if isinstance(rosters.get(h), dict)
            }
            subnet_diverged = len(head_subnets) > 1

            return {
                'space_id': space_id,
                'meta': meta,
                'policy_head': policy_head_id,
                'policy': policy,
                'policies': policies,
                'roster_heads': roster_heads,
                'rosters': rosters,
                'certs': certs,
                'lca_roster_id': lca_id,
                'effective_roster': effective_roster,
                'conflicted': conflicted,
                'subnet_diverged': subnet_diverged,
                'join_request': join_req,
            }

    # ── Candidate Signature & Diff Permission Verification ──────────────────

    def verify_roster_candidate(
        self,
        roster: Dict[str, Any],
        rosters_by_id: Dict[str, Dict[str, Any]],
        policy: Dict[str, Any],
        policy_id: str,
        certs_by_dev: Dict[str, Dict[str, Any]],
        *,
        policies_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> str:
        """Verify cryptographic signature, writer DeviceCert chain, and diff permissions."""
        verified = self.agent.call_json('crypto.verify_space_roster', roster)
        roster_id = str(verified['roster_id'])

        if str(roster.get('policy_hash') or '') != policy_id or int(
            roster.get('policy_version') or 0
        ) != int(policy.get('version') or 0):
            raise MeshError('policy_stale', '名单绑定的策略版本与当前生效策略不一致')

        subnet_net = validate_virtual_subnet(str(roster.get('subnet') or ''))
        owner_account = str(policy.get('owner_account') or '')
        if str(roster.get('owner_account') or '') != owner_account:
            raise MeshError('forbidden_writer_device', '名单 owner_account 与空间策略不一致')

        writer_account = str(roster.get('writer_account') or '')
        writer_device = str(roster.get('writer_device') or '')
        writer_cert = certs_by_dev.get(writer_device)
        if not isinstance(writer_cert, dict):
            raise MeshError('forbidden_writer_device', '缺少写者设备的 DeviceCert')
        self.agent.call_json('crypto.verify_device_cert', writer_cert)
        if (
            str(writer_cert.get('account_pub') or '') != writer_account
            or str(writer_cert.get('device_key') or '') != writer_device
        ):
            raise MeshError('forbidden_writer_device', '写者证书账号或设备公钥不匹配')

        # Validate member uniqueness, cert consistency, and VIP range.
        seen_accounts: Set[str] = set()
        seen_devices: Set[str] = set()
        seen_vips: Set[str] = set()
        for member in roster.get('members') or []:
            if not isinstance(member, dict):
                raise MeshError('bad_request', '成员条目格式非法')
            acct = str(member.get('account_pub') or '')
            if not acct or acct in seen_accounts:
                raise MeshError('bad_request', '名单存在重复或空账号')
            seen_accounts.add(acct)
            for dev in member.get('devices') or []:
                if not isinstance(dev, dict):
                    raise MeshError('bad_request', '设备条目格式非法')
                dkey = str(dev.get('device_key') or '')
                vip_str = str(dev.get('vip') or '')
                if not dkey or dkey in seen_devices:
                    raise MeshError('bad_request', '名单存在重复设备公钥')
                seen_devices.add(dkey)
                try:
                    vip_ip = ipaddress.IPv4Address(vip_str)
                except ValueError as exc:
                    raise MeshError('bad_request', f'设备 VIP 非法: {vip_str!r}') from exc
                if vip_ip not in subnet_net or not (1 <= vip_ip.packed[3] <= 253) or vip_str in seen_vips:
                    raise MeshError('bad_request', f'设备 VIP 冲突或越界: {vip_str!r}')
                seen_vips.add(vip_str)
                c = certs_by_dev.get(dkey)
                if not isinstance(c, dict):
                    raise MeshError('invalid_proof', f'缺少成员设备 {dkey[:12]} 的有效 DeviceCert')
                if dkey != writer_device:
                    self.agent.call_json('crypto.verify_device_cert', c)
                if (
                    str(c.get('account_pub') or '') != acct
                    or str(c.get('device_key') or '') != dkey
                    or str(c.get('tls_pub') or '') != str(dev.get('tls_pub') or '')
                    or str(c.get('wg_public') or '') != str(dev.get('wg_public') or '')
                ):
                    raise MeshError('invalid_proof', '设备条目公钥与已认证 DeviceCert 不一致')

        roles_by_id = role_definitions_by_id(policy)
        normalize_role_assignments(
            roster.get('role_assignments'),
            roles=roles_by_id,
            member_accounts=seen_accounts,
            owner_account=owner_account,
        )

        parents = [str(p) for p in (roster.get('parents') or [])]
        parent_objs: List[Dict[str, Any]] = []
        for pid in parents:
            pobj = rosters_by_id.get(pid)
            if not isinstance(pobj, dict):
                raise MeshError('stale_head', f'缺少父名单记录 {pid[:12]}')
            parent_objs.append(pobj)

        if len(parent_objs) == 1 and roster.get('resolution') is None:
            base_for_check = parent_objs[0]
            touches_channels_or_lan = (
                roster.get('channels') != base_for_check.get('channels')
                or roster.get('lan_discovery_enabled')
                != base_for_check.get('lan_discovery_enabled')
            )
            if touches_channels_or_lan and len(_policy_head_ids(rosters_by_id, policy_id)) > 1:
                raise MeshError(
                    'space_conflicted',
                    '空间存在名单分叉冲突，解决冲突前禁止修改频道或局域网发现开关',
                )

        is_owner = writer_account == owner_account
        writer_is_primary = str(writer_cert.get('role') or '') == 'primary'
        parent_roster = parent_objs[0] if len(parent_objs) == 1 else None
        admin_map = _admin_perms_map(policy, parent_roster) if parent_roster else {}
        is_admin = writer_account in admin_map

        if not parents:
            if policy.get('disbanded'):
                raise MeshError('space_disbanded', '创世名单不得直接处于解散终态')
            if not (is_owner and writer_is_primary and int(roster.get('version') or 0) == 1):
                raise MeshError('forbidden_writer_device', '创世名单仅允许群主主设备签发')
            return roster_id

        if policies_by_id:
            for pobj in parent_objs:
                ppol = policies_by_id.get(str(pobj.get('policy_hash') or ''))
                if isinstance(ppol, dict) and ppol.get('disbanded'):
                    raise MeshError('space_disbanded', '拒绝在已解散终态名单之后继续写入')

        if policy.get('disbanded'):
            if not (is_owner and writer_is_primary):
                raise MeshError('owner_primary_required', '只有群主主设备可签发解散终态名单')
            cur_pver_int = int(policy.get('version') or 0)
            for pobj in parent_objs:
                if (
                    str(pobj.get('policy_hash') or '') == policy_id
                    or int(pobj.get('policy_version') or 0) >= cur_pver_int
                ):
                    raise MeshError('space_disbanded', '解散终态名单已生效，拒绝后续扩展')

        max_parent_ver = max(int(p.get('version') or 0) for p in parent_objs)
        if int(roster.get('version') or 0) <= max_parent_ver:
            raise MeshError('bad_request', '名单 version 必须严格大于父节点')

        in_any_parent = any(
            _all_devices_map(p).get(writer_device, ('', {}))[0] == writer_account
            for p in parent_objs
        )

        if is_owner:
            if not writer_is_primary and not in_any_parent:
                raise MeshError('forbidden_writer_device', '群主从属设备不在父名单中，无权写入')
            return roster_id

        if not is_admin or not in_any_parent:
            raise MeshError('forbidden_writer_device', '写者不是空间授权管理员或其设备已被移出名单')

        # Admin restrictions: single parent only, no resolution, no owner/admin/meta/subnet mutation.
        if len(parent_objs) != 1 or roster.get('resolution') is not None:
            raise MeshError('forbidden_owner_only', '只有群主设备可以合并分叉冲突')
        base = parent_objs[0]
        perms = admin_map[writer_account]
        if not perms:
            raise MeshError('policy_permission_denied', '空权限管理员无权写入任何名单')

        # Explicit field -> permission whitelist for admin roster diffs. Metadata that normally
        # changes on every signed commit is exempt; every other field must be mapped.
        changed_fields = {
            key
            for key in (set(base.keys()) | set(roster.keys()))
            if base.get(key) != roster.get(key)
        }
        for field in sorted(changed_fields):
            if field in _ADMIN_METADATA_FIELDS or field == 'members':
                continue
            if field == 'role_assignments':
                continue
            required_perm = _ADMIN_FIELD_PERMISSIONS.get(field)
            if required_perm is None:
                raise MeshError('policy_permission_denied', f'管理员无权修改 {field}')
            if required_perm not in perms:
                raise MeshError(
                    'policy_permission_denied',
                    f'该管理员未被授予修改 {field} 的权限 ({required_perm})',
                )

        base_members = _members_by_account(base)
        new_members = _members_by_account(roster)
        protected_accounts = {owner_account} | set(admin_map.keys())
        for pacct in protected_accounts:
            if base_members.get(pacct) != new_members.get(pacct):
                raise MeshError('policy_permission_denied', '管理员无权增删或修改群主与管理员设备')

        base_assignments = assignments_to_map(base.get('role_assignments') or [])
        new_assignments = assignments_to_map(roster.get('role_assignments') or [])
        for assigned_acct in set(base_assignments) | set(new_assignments):
            old_ids = base_assignments.get(assigned_acct)
            new_ids = new_assignments.get(assigned_acct)
            if old_ids == new_ids:
                continue
            removed_with_member = (
                assigned_acct in base_members
                and assigned_acct not in new_members
                and new_ids is None
            )
            if not removed_with_member:
                raise MeshError(
                    'policy_permission_denied',
                    '只有频道主可以分配或撤销成员身份',
                )

        all_accts = (set(base_members.keys()) | set(new_members.keys())) - protected_accounts
        for acct in all_accts:
            old_m = base_members.get(acct)
            new_m = new_members.get(acct)
            if old_m == new_m:
                continue
            old_devs = {str(d['device_key']): d for d in (old_m.get('devices') or [])} if old_m else {}
            new_devs = {str(d['device_key']): d for d in (new_m.get('devices') or [])} if new_m else {}
            if set(new_devs.keys()) - set(old_devs.keys()) and 'approve_join' not in perms:
                raise MeshError('policy_permission_denied', '该管理员未被授予审批成员权限')
            if set(old_devs.keys()) - set(new_devs.keys()) and 'remove_member' not in perms:
                raise MeshError('policy_permission_denied', '该管理员未被授予移除成员权限')
            if old_m and new_m and old_m.get('name') != new_m.get('name') and 'approve_join' not in perms:
                raise MeshError('policy_permission_denied', '该管理员无权修改成员资料')
            for common_dk in set(old_devs.keys()) & set(new_devs.keys()):
                if old_devs[common_dk] != new_devs[common_dk] and 'approve_join' not in perms:
                    raise MeshError('policy_permission_denied', '该管理员无权修改既有设备的 VIP 或属性')

        return roster_id

    # ── Space Lifecycle Operations ─────────────────────────────────────────

    def _collect_same_account_devices(
        self,
        account_pub: str,
        local_device_key: str,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Known subordinate devices of the owner account, with their DeviceCerts."""
        devices: List[Dict[str, Any]] = []
        certs: List[Dict[str, Any]] = []
        seen = {local_device_key}
        for sid in self.list_space_ids():
            try:
                snap = self.load_space_snapshot(sid)
            except Exception:
                continue
            eff = snap.get('effective_roster')
            if not isinstance(eff, dict):
                continue
            certs_map = snap.get('certs') or {}
            for member in eff.get('members') or []:
                if not isinstance(member, dict) or member.get('account_pub') != account_pub:
                    continue
                for dev in member.get('devices') or []:
                    if not isinstance(dev, dict):
                        continue
                    dkey = str(dev.get('device_key') or '')
                    if not dkey or dkey in seen:
                        continue
                    cert = certs_map.get(dkey)
                    if (
                        not isinstance(cert, dict)
                        or str(cert.get('account_pub') or '') != account_pub
                        or str(cert.get('device_key') or '') != dkey
                    ):
                        continue
                    devices.append({
                        'device_key': dkey,
                        'tls_pub': str(dev.get('tls_pub') or ''),
                        'wg_public': str(dev.get('wg_public') or ''),
                        'device_name': str(dev.get('device_name') or 'Subordinate'),
                    })
                    certs.append(copy.deepcopy(cert))
                    seen.add(dkey)
        return devices, certs

    def create_space(
        self,
        *,
        name: str,
        icon: str = '',
        subnet: Optional[str] = None,
        roles: Optional[List[Dict[str, Any]]] = None,
        is_personal: bool = False,
    ) -> Dict[str, Any]:
        ident = self.agent.call_json('crypto.get_public_identity')
        if not ident.get('initialized'):
            raise MeshError('not_initialized', '请先初始化个人账号')
        if not ident.get('primary'):
            raise MeshError('owner_primary_required', '创建空间需要主设备 (primary)')

        clean_name = name.strip()
        if not (1 <= len(clean_name) <= 60):
            raise MeshError('bad_request', '空间名称长度需在 1~60 个字符之间')

        space_id = uuid.uuid4().hex
        chosen_subnet = pick_free_subnet(
            space_id,
            0,
            self.used_subnets(),
            explicit_subnet=subnet,
        )
        vip = allocate_next_vip(chosen_subnet, [])
        ts = now_ts()
        extra_devices, extra_certs = self._collect_same_account_devices(
            str(ident['account_pub']),
            str(ident.get('device_key') or ''),
        )

        norm_roles = normalize_role_definitions(
            roles if roles is not None else default_space_roles()
        )
        policy_res = self.agent.call_json(
            'crypto.sign_space_policy',
            {
                'schema': 'cubby.space-policy/3',
                'space_id': space_id,
                'version': 1,
                'prev_policy_id': '',
                'disbanded': False,
                'roles': norm_roles,
                'created_at': ts,
            },
        )
        policy = policy_res['policy']
        policy_id = str(policy_res['policy_id'])

        owner_devices = [{
            'device_key': ident['device_key'],
            'tls_pub': ident['tls_pub'],
            'wg_public': ident['wg_public'],
            'device_name': ident.get('device_name') or 'Primary',
            'vip': vip,
        }]
        used_vips = [vip]
        for dev in extra_devices:
            dev_vip = allocate_next_vip(chosen_subnet, used_vips)
            used_vips.append(dev_vip)
            owner_devices.append({**dev, 'vip': dev_vip})
        members = [
            {
                'account_pub': ident['account_pub'],
                'name': ident.get('name') or 'Owner',
                'devices': owner_devices,
            }
        ]
        roster_res = self.agent.call_json(
            'crypto.sign_space_roster',
            {
                'schema': 'cubby.space-roster/3',
                'space_id': space_id,
                'name': clean_name,
                'subnet': chosen_subnet,
                'subnet_epoch': 0,
                'version': 1,
                'parents': [],
                'policy_version': 1,
                'policy_hash': policy_id,
                'owner_account': ident['account_pub'],
                'announcement': '个人多设备专属互联空间' if is_personal else '',
                'members': members,
                'role_assignments': [],
                'lan_discovery_enabled': False,
                'channels': default_space_channels(ts),
                'writer_account': ident['account_pub'],
                'created_at': ts,
            },
        )
        roster = roster_res['roster']
        roster_id = str(roster_res['roster_id'])

        with self.lock_for(space_id):
            self._paired_commit(
                space_id,
                policy_id=policy_id,
                policy_obj=policy,
                roster_id=roster_id,
                roster_obj=roster,
                certs=[ident['device_cert'], *extra_certs],
                new_roster_heads=[roster_id],
            )
            self.save_space_meta(
                space_id,
                {
                    'icon': icon.strip()[:16] if isinstance(icon, str) else '',
                    'tun_desired': False,
                    'is_personal': is_personal,
                },
            )
        return {
            'space_id': space_id,
            'subnet': chosen_subnet,
            'vip': vip,
            'policy_id': policy_id,
            'roster_id': roster_id,
            'roster': roster,
            'policy': policy,
        }

    def _auto_enroll_subordinate_in_space(
        self,
        space_id: str,
        sub_cert: Dict[str, Any],
    ) -> bool:
        try:
            with self.lock_for(space_id):
                if not isinstance(sub_cert, dict):
                    return False
                snap = self.load_space_snapshot(space_id)
                policy = snap.get('policy')
                if not isinstance(policy, dict) or policy.get('disbanded') or snap.get('conflicted'):
                    return False
                heads = snap['roster_heads']
                if len(heads) != 1:
                    return False
                head_id = heads[0]
                base = copy.deepcopy(snap['rosters'][head_id])
                ident = self.agent.call_json('crypto.get_public_identity')
                owner_account = str(ident.get('account_pub') or '')
                if (
                    not ident.get('initialized')
                    or not owner_account
                    or owner_account != base.get('owner_account')
                    or owner_account != policy.get('owner_account')
                ):
                    return False

                sub_account = str(sub_cert.get('account_pub') or '')
                sub_dev_key = str(sub_cert.get('device_key') or '')
                sub_tls_pub = str(sub_cert.get('tls_pub') or '')
                sub_wg_public = str(sub_cert.get('wg_public') or '')
                if (
                    sub_account != owner_account
                    or not sub_dev_key
                    or not sub_tls_pub
                    or not sub_wg_public
                ):
                    return False
                if sub_dev_key in self.load_removed_devices(space_id):
                    return False
                self.agent.call_json('crypto.verify_device_cert', sub_cert)

                existing_devs = _all_devices_map(base)
                if sub_dev_key in existing_devs:
                    self.save_cert(space_id, sub_cert)
                    return True

                used_vips = [d['vip'] for _, d in existing_devs.values() if isinstance(d.get('vip'), str)]
                new_vip = allocate_next_vip(str(base['subnet']), used_vips)
                appended = False
                for member in base['members']:
                    if member.get('account_pub') == owner_account:
                        member.setdefault('devices', []).append({
                            'device_key': sub_dev_key,
                            'tls_pub': sub_tls_pub,
                            'wg_public': sub_wg_public,
                            'device_name': str(sub_cert.get('device_name') or 'Subordinate'),
                            'vip': new_vip,
                        })
                        appended = True
                        break
                if not appended:
                    return False

                draft = self._next_roster_draft(
                    base,
                    parents=[head_id],
                    writer_account=owner_account,
                )
                signed = self.agent.call_json('crypto.sign_space_roster', draft)
                new_roster = signed['roster']
                new_id = str(signed['roster_id'])
                self._paired_commit(
                    space_id,
                    policy_id=snap['policy_head'],
                    policy_obj=None,
                    roster_id=new_id,
                    roster_obj=new_roster,
                    certs=[sub_cert],
                    new_roster_heads=[new_id],
                )
                return True
        except Exception:
            return False

    def auto_enroll_subordinate_in_personal_space(
        self,
        sub_cert: Dict[str, Any],
    ) -> Optional[str]:
        acct_meta = self.load_account_meta()
        personal_id = acct_meta.get('personal_space_id')
        if not isinstance(personal_id, str) or len(personal_id) != 32:
            return None
        return personal_id if self._auto_enroll_subordinate_in_space(personal_id, sub_cert) else None

    def auto_enroll_subordinate_in_owned_spaces(
        self,
        sub_cert: Dict[str, Any],
    ) -> List[str]:
        """Append a paired device to every healthy space owned by this account."""
        ident = self.agent.call_json('crypto.get_public_identity')
        if not ident.get('initialized') or not ident.get('primary'):
            return []
        acct = str(ident.get('account_pub') or '')
        sub_dev_key = str(sub_cert.get('device_key') or '')
        enrolled: List[str] = []
        for space_id in self.list_space_ids():
            try:
                snap = self.load_space_snapshot(space_id)
                policy = snap.get('policy')
            except Exception:
                continue
            if (
                isinstance(policy, dict)
                and not policy.get('disbanded')
                and str(policy.get('owner_account') or '') == acct
                and sub_dev_key not in self.load_removed_devices(space_id)
                and self._auto_enroll_subordinate_in_space(space_id, sub_cert)
            ):
                enrolled.append(space_id)
        return enrolled

    def _next_roster_draft(
        self,
        base: Dict[str, Any],
        *,
        parents: List[str],
        writer_account: str,
        policy_version: Optional[int] = None,
        policy_hash: Optional[str] = None,
        version: Optional[int] = None,
        resolution: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        channels = base.get('channels')
        if not isinstance(channels, list):
            raise MeshError('bad_request', '基础名单缺少 channels')
        lan_discovery_enabled = base.get('lan_discovery_enabled')
        if not isinstance(lan_discovery_enabled, bool):
            raise MeshError('bad_request', '基础名单缺少 lan_discovery_enabled')
        role_assignments = base.get('role_assignments')
        if not isinstance(role_assignments, list):
            raise MeshError('bad_request', '基础名单缺少 role_assignments')
        draft: Dict[str, Any] = {
            'schema': 'cubby.space-roster/3',
            'space_id': base['space_id'],
            'name': base['name'],
            'subnet': base['subnet'],
            'subnet_epoch': int(base.get('subnet_epoch') or 0),
            'version': version if version is not None else (int(base['version']) + 1),
            'parents': parents,
            'policy_version': policy_version if policy_version is not None else int(base['policy_version']),
            'policy_hash': policy_hash if policy_hash is not None else str(base['policy_hash']),
            'owner_account': base['owner_account'],
            'announcement': base.get('announcement') or '',
            'members': base['members'],
            'role_assignments': copy.deepcopy(role_assignments),
            'lan_discovery_enabled': lan_discovery_enabled,
            'channels': copy.deepcopy(channels),
            'writer_account': writer_account,
            'created_at': now_ts(),
        }
        if base.get('hub_device_key'):
            draft['hub_device_key'] = base['hub_device_key']
        if resolution is not None:
            draft['resolution'] = resolution
        return draft

    def _require_writable_head(
        self,
        space_id: str,
        base_head_id: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any], str, Dict[str, Any]]:
        snap = self.load_space_snapshot(space_id)
        policy = snap.get('policy')
        if not isinstance(policy, dict):
            raise MeshError('not_found', '空间尚未同步策略与名单')
        if policy.get('disbanded'):
            raise MeshError('space_disbanded', '该空间已解散，禁止写入')
        if snap['conflicted']:
            raise MeshError('space_conflicted', '空间存在名单分叉冲突，请先由群主合并分支')
        heads = snap['roster_heads']
        if len(heads) != 1:
            raise MeshError('not_found', '空间缺少有效名单 head')
        head_id = heads[0]
        if base_head_id and base_head_id != head_id:
            raise MeshError('stale_head', '空间名单已更新，请刷新后重试')
        ident = self.agent.call_json('crypto.get_public_identity')
        if not ident.get('initialized'):
            raise MeshError('not_initialized', '尚未初始化账号')
        return snap, copy.deepcopy(snap['rosters'][head_id]), head_id, ident

    def load_space_governance(self, space_id: str) -> Dict[str, Any]:
        snap = self.load_space_snapshot(space_id)
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        if not isinstance(policy, dict) or not isinstance(eff, dict):
            raise MeshError('not_found', '空间尚未同步策略与名单')
        roles = normalize_role_definitions(policy.get('roles') or [])
        assignments = assignments_to_map(eff.get('role_assignments') or [])
        member_accounts = {
            str(member.get('account_pub') or '')
            for member in (eff.get('members') or [])
            if isinstance(member, dict) and member.get('account_pub')
        }
        clean_assignments: Dict[str, List[str]] = {}
        for acct, role_ids in assignments.items():
            if acct in member_accounts:
                clean_assignments[acct] = list(role_ids)
        out_roles: List[Dict[str, Any]] = []
        for role in roles:
            item = copy.deepcopy(role)
            item['is_system'] = False
            item['member_accounts'] = sorted(
                acct for acct, ids in clean_assignments.items()
                if item['role_id'] in ids
            )
            out_roles.append(item)
        out_roles.sort(key=lambda item: (int(item['position']), str(item['role_id'])))
        roster_heads = snap.get('roster_heads') or []
        return {
            'space_id': space_id,
            'policy_version': int(policy.get('version') or 0),
            'owner_account': str(policy.get('owner_account') or ''),
            'roles': out_roles,
            'assignments': self._assignments_as_entries(clean_assignments),
            'member_roles': clean_assignments,
            'head_id': roster_heads[0] if len(roster_heads) == 1 else '',
        }

    @staticmethod
    def _assignments_as_entries(assignment_map: Dict[str, List[str]]) -> List[Dict[str, Any]]:
        return [
            {'account_pub': acct, 'role_ids': sorted(set(ids))}
            for acct, ids in sorted(assignment_map.items())
            if ids
        ]

    def _sign_role_definitions(
        self,
        space_id: str,
        *,
        snap: Dict[str, Any],
        base_roster: Dict[str, Any],
        head_id: str,
        ident: Dict[str, Any],
        roles: List[Dict[str, Any]],
        assignments: Optional[List[Dict[str, Any]]] = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        policy = snap['policy']
        if ident.get('account_pub') != policy.get('owner_account'):
            raise MeshError('forbidden_owner_only', '只有频道主可以定义或修改权限身份')
        if not ident.get('primary'):
            raise MeshError('owner_primary_required', '只有频道主主设备可以定义或修改权限身份')
        if base_head_id is not None:
            # _require_writable_head already validated the requested head.
            pass
        norm_roles = normalize_role_definitions(roles)
        new_policy, new_policy_id, next_pver = self._sign_policy_with_roles(
            space_id, snap, ident, norm_roles
        )
        next_roster_base = copy.deepcopy(base_roster)
        if assignments is not None:
            next_roster_base['role_assignments'] = assignments
        draft = self._next_roster_draft(
            next_roster_base,
            parents=[head_id],
            writer_account=str(ident['account_pub']),
            policy_version=next_pver,
            policy_hash=new_policy_id,
        )
        ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
        new_roster = ros_res['roster']
        new_roster_id = str(ros_res['roster_id'])
        certs = dict(snap['certs'])
        certs[ident['device_key']] = ident['device_cert']
        self.verify_roster_candidate(
            new_roster,
            snap['rosters'],
            new_policy,
            new_policy_id,
            certs,
        )
        self._paired_commit(
            space_id,
            policy_id=new_policy_id,
            policy_obj=new_policy,
            roster_id=new_roster_id,
            roster_obj=new_roster,
            certs=[ident['device_cert']],
            new_roster_heads=[new_roster_id],
        )
        return {
            'policy': new_policy,
            'policy_version': next_pver,
            'policy_hash': new_policy_id,
            'roster': new_roster,
            'roster_id': new_roster_id,
            'version': new_roster['version'],
        }

    def _sign_policy_with_roles(
        self,
        space_id: str,
        snap: Dict[str, Any],
        ident: Dict[str, Any],
        roles: List[Dict[str, Any]],
    ) -> Tuple[Dict[str, Any], str, int]:
        policy = snap['policy']
        next_pver = int(policy['version']) + 1
        pol_res = self.agent.call_json(
            'crypto.sign_space_policy',
            {
                'schema': 'cubby.space-policy/3',
                'space_id': space_id,
                'version': next_pver,
                'prev_policy_id': snap['policy_head'],
                'disbanded': False,
                'roles': roles,
                'created_at': now_ts(),
            },
        )
        new_policy = pol_res['policy']
        new_policy_id = str(pol_res['policy_id'])
        return new_policy, new_policy_id, next_pver

    def upsert_space_role(
        self,
        space_id: str,
        *,
        role_id: Optional[str] = None,
        name: Any = None,
        kind: Any = None,
        permissions: Any = None,
        color: Any = None,
        icon: Any = None,
        position: Any = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap, base_roster, head_id, ident = self._require_writable_head(space_id, base_head_id)
            policy = snap['policy']
            if ident.get('account_pub') != policy.get('owner_account'):
                raise MeshError('forbidden_owner_only', '只有频道主可以定义或修改权限身份')
            if not ident.get('primary'):
                raise MeshError('owner_primary_required', '只有频道主主设备可以定义或修改权限身份')
            roles = normalize_role_definitions(policy.get('roles') or [])
            by_id = {role['role_id']: role for role in roles}
            rid = role_id.strip() if isinstance(role_id, str) else ''
            if role_id is not None and not isinstance(role_id, str):
                raise MeshError('bad_request', 'role_id 必须是字符串')
            if rid and not ROLE_ID_RE.fullmatch(rid):
                raise MeshError('bad_request', '非法身份标识')
            existing = by_id.get(rid) if rid else None
            if rid in SYSTEM_BASELINE_ROLE_IDS:
                base_def = existing or SYSTEM_BASELINE_DEFAULTS[rid]
                target_kind = 'display'
                target_name = base_def['name'] if name is None else name
                target_perms = []
                target_color = base_def['color'] if color is None else color
                target_icon = base_def['icon'] if icon is None else icon
                target_position = int(SYSTEM_BASELINE_DEFAULTS[rid]['position'])
            elif rid and existing is None:
                raise MeshError('not_found', f'身份不存在: {rid}')
            elif existing is not None:
                if kind is not None and kind != existing['kind']:
                    raise MeshError('bad_request', '身份类型创建后不可修改')
                target_kind = existing['kind']
                target_name = existing['name'] if name is None else name
                target_perms = existing['permissions'] if permissions is None else permissions
                target_color = existing['color'] if color is None else color
                target_icon = existing['icon'] if icon is None else icon
                target_position = existing['position'] if position is None else position
            else:
                target_kind = 'display' if kind is None else kind
                target_name = name
                target_perms = [] if permissions is None else permissions
                target_color = '' if color is None else color
                target_icon = '' if icon is None else icon
                target_position = 50 if position is None else position
                if target_kind == 'permission' and target_perms == []:
                    raise MeshError('bad_request', '权限身份至少需要一项权限')
                if not rid:
                    rid = f'role_{uuid.uuid4().hex[:8]}'
                    while rid in by_id:
                        rid = f'role_{uuid.uuid4().hex[:8]}'
            normalized = normalize_role_definition({
                'role_id': rid,
                'name': target_name,
                'kind': target_kind,
                'permissions': target_perms,
                'color': target_color,
                'icon': target_icon,
                'position': target_position,
            })
            if existing is None:
                roles.append(normalized)
            else:
                roles = [normalized if role['role_id'] == rid else role for role in roles]
            roles.sort(key=lambda item: (int(item['position']), str(item['role_id'])))
            committed = self._sign_role_definitions(
                space_id,
                snap=snap,
                base_roster=base_roster,
                head_id=head_id,
                ident=ident,
                roles=roles,
                base_head_id=base_head_id,
            )
            governance = self.load_space_governance(space_id)
            role = next(
                (item for item in governance['roles'] if item['role_id'] == rid),
                normalized,
            )
            return {
                'success': True,
                'space_id': space_id,
                'role': role,
                'roles': governance['roles'],
                'assignments': governance['assignments'],
                'policy_version': committed['policy_version'],
                'policy_hash': committed['policy_hash'],
                'roster_id': committed['roster_id'],
                'version': committed['version'],
            }

    def delete_space_role(
        self,
        space_id: str,
        role_id: Any,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap, base_roster, head_id, ident = self._require_writable_head(space_id, base_head_id)
            policy = snap['policy']
            if ident.get('account_pub') != policy.get('owner_account'):
                raise MeshError('forbidden_owner_only', '只有频道主可以删除权限身份')
            if not ident.get('primary'):
                raise MeshError('owner_primary_required', '只有频道主主设备可以删除权限身份')
            if not isinstance(role_id, str) or not role_id.strip():
                raise MeshError('bad_request', '缺少 role_id')
            rid = role_id.strip()
            if rid in SYSTEM_BASELINE_ROLE_IDS:
                raise MeshError('bad_request', '系统基线身份不可删除')
            roles = normalize_role_definitions(policy.get('roles') or [])
            if not any(role['role_id'] == rid for role in roles):
                raise MeshError('not_found', f'身份不存在: {rid}')
            kept_roles = [role for role in roles if role['role_id'] != rid]
            assignments: List[Dict[str, Any]] = []
            for entry in base_roster.get('role_assignments') or []:
                ids = [item for item in entry.get('role_ids') or [] if item != rid]
                if ids:
                    assignments.append({'account_pub': entry['account_pub'], 'role_ids': sorted(ids)})
            committed = self._sign_role_definitions(
                space_id,
                snap=snap,
                base_roster=base_roster,
                head_id=head_id,
                ident=ident,
                roles=kept_roles,
                assignments=assignments,
                base_head_id=base_head_id,
            )
            governance = self.load_space_governance(space_id)
            return {
                'success': True,
                'space_id': space_id,
                'role_id': rid,
                'deleted': True,
                'roles': governance['roles'],
                'assignments': governance['assignments'],
                'policy_version': committed['policy_version'],
                'policy_hash': committed['policy_hash'],
                'roster_id': committed['roster_id'],
                'version': committed['version'],
            }

    def _set_member_roles_locked(
        self,
        space_id: str,
        account_pub: Any,
        role_ids: Any,
        base_head_id: Optional[str],
    ) -> Dict[str, Any]:
        snap, base_roster, head_id, ident = self._require_writable_head(space_id, base_head_id)
        policy = snap['policy']
        if ident.get('account_pub') != policy.get('owner_account'):
            raise MeshError('forbidden_owner_only', '只有频道主可以分配成员身份')
        if not ident.get('primary'):
            raise MeshError('owner_primary_required', '只有频道主主设备可以分配成员身份')
        if not isinstance(account_pub, str) or not account_pub.strip():
            raise MeshError('bad_request', '缺少 account_pub')
        acct = account_pub.strip()
        if not isinstance(role_ids, list):
            raise MeshError('bad_request', 'role_ids 必须是数组')
        if len(role_ids) > MAX_ROLES_PER_MEMBER:
            raise MeshError('bad_request', f'单成员最多分配 {MAX_ROLES_PER_MEMBER} 个身份')
        member_accounts = {
            str(member.get('account_pub') or '')
            for member in (base_roster.get('members') or [])
            if isinstance(member, dict)
        }
        if acct not in member_accounts:
            raise MeshError('not_found', '目标账号不是当前空间成员')
        roles = role_definitions_by_id(policy)
        assignment_map = assignments_to_map(base_roster.get('role_assignments') or [])
        old_ids = list(assignment_map.get(acct, []))
        cleaned = [str(item).strip() for item in role_ids if isinstance(item, str) and item.strip()]
        if cleaned:
            assignment_map[acct] = cleaned
        else:
            assignment_map.pop(acct, None)
        normalized = normalize_role_assignments(
            self._assignments_as_entries(assignment_map),
            roles=roles,
            member_accounts=member_accounts,
            owner_account=str(policy.get('owner_account') or ''),
        )
        new_ids = list(assignment_map.get(acct, []))
        permission_ids = {
            rid for rid, role in roles.items()
            if role.get('kind') == 'permission'
        }
        touches_authority = (
            old_ids != new_ids
            and bool((set(old_ids) | set(new_ids)) & permission_ids)
        )
        if touches_authority:
            active_policy, active_policy_id, active_pver = self._sign_policy_with_roles(
                space_id,
                snap,
                ident,
                normalize_role_definitions(policy.get('roles') or []),
            )
        else:
            active_policy = policy
            active_policy_id = snap['policy_head']
            active_pver = int(policy['version'])
        draft = self._next_roster_draft(
            {**base_roster, 'role_assignments': normalized},
            parents=[head_id],
            writer_account=str(ident['account_pub']),
            policy_version=active_pver,
            policy_hash=active_policy_id,
        )
        ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
        new_roster = ros_res['roster']
        new_id = self.verify_roster_candidate(
            new_roster,
            snap['rosters'],
            active_policy,
            active_policy_id,
            {**snap['certs'], ident['device_key']: ident['device_cert']},
        )
        self._paired_commit(
            space_id,
            policy_id=active_policy_id,
            policy_obj=active_policy if touches_authority else None,
            roster_id=new_id,
            roster_obj=new_roster,
            certs=[ident['device_cert']],
            new_roster_heads=[new_id],
        )
        return {
            'success': True,
            'space_id': space_id,
            'account_pub': acct,
            'role_ids': list(assignment_map.get(acct, [])),
            'assignments': self._assignments_as_entries(assignment_map),
            'member_roles': assignment_map,
            'policy_version': active_pver,
            'roster_id': new_id,
            'version': new_roster['version'],
        }

    def set_member_roles(
        self,
        space_id: str,
        account_pub: Any,
        role_ids: Any,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            return self._set_member_roles_locked(space_id, account_pub, role_ids, base_head_id)

    def add_member_role(
        self,
        space_id: str,
        account_pub: Any,
        role_id: Any,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            if not isinstance(role_id, str) or not role_id.strip():
                raise MeshError('bad_request', '缺少 role_id')
            snap, base_roster, head_id, ident = self._require_writable_head(space_id, base_head_id)
            policy = snap['policy']
            if ident.get('account_pub') != policy.get('owner_account'):
                raise MeshError('forbidden_owner_only', '只有频道主可以分配成员身份')
            if not ident.get('primary'):
                raise MeshError('owner_primary_required', '只有频道主主设备可以分配成员身份')
            if not isinstance(account_pub, str) or not account_pub.strip():
                raise MeshError('bad_request', '缺少 account_pub')
            acct = account_pub.strip()
            assignment_map = assignments_to_map(base_roster.get('role_assignments') or [])
            current = list(assignment_map.get(acct, []))
            rid = role_id.strip()
            if rid in current:
                return {
                    'success': True,
                    'space_id': space_id,
                    'account_pub': acct,
                    'role_ids': current,
                    'already_assigned': True,
                    'roster_id': head_id,
                    'version': int(base_roster.get('version') or 0),
                }
            current.append(rid)
            return self._set_member_roles_locked(space_id, acct, current, base_head_id)

    def remove_member(
        self,
        space_id: str,
        account_pub: Any,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap, base_roster, head_id, ident = self._require_writable_head(space_id, base_head_id)
            policy = snap['policy']
            if not isinstance(account_pub, str) or not account_pub.strip():
                raise MeshError('bad_request', '缺少 account_pub')
            acct = account_pub.strip()
            owner_account = str(policy.get('owner_account') or '')
            caller = str(ident.get('account_pub') or '')
            is_owner = caller == owner_account
            admin_map = _admin_perms_map(policy, base_roster)
            if not is_owner and 'remove_member' not in admin_map.get(caller, set()):
                raise MeshError('policy_permission_denied', '没有移除成员的权限')
            if acct == owner_account:
                raise MeshError('bad_request', '不能移除频道主')
            members = base_roster.get('members') or []
            if not any(isinstance(m, dict) and m.get('account_pub') == acct for m in members):
                raise MeshError('not_found', '目标账号不是当前空间成员')
            if not is_owner and acct in admin_map:
                raise MeshError('policy_permission_denied', '管理员不能移除其他权限身份持有者')
            new_members = [
                member for member in members
                if not (isinstance(member, dict) and member.get('account_pub') == acct)
            ]
            assignment_map = assignments_to_map(base_roster.get('role_assignments') or [])
            old_ids = list(assignment_map.get(acct, []))
            assignment_map.pop(acct, None)
            roles = role_definitions_by_id(policy)
            permission_ids = {
                rid for rid, role in roles.items()
                if role.get('kind') == 'permission'
            }
            removed_authority = bool(set(old_ids) & permission_ids)
            if removed_authority and not ident.get('primary'):
                raise MeshError('owner_primary_required', '只有频道主主设备可以移除权限身份持有者')
            remaining_accounts = {
                str(member.get('account_pub') or '')
                for member in new_members
                if isinstance(member, dict) and member.get('account_pub')
            }
            normalized = normalize_role_assignments(
                self._assignments_as_entries(assignment_map),
                roles=roles,
                member_accounts=remaining_accounts,
                owner_account=owner_account,
            )
            if removed_authority:
                active_policy, active_policy_id, active_pver = self._sign_policy_with_roles(
                    space_id,
                    snap,
                    ident,
                    normalize_role_definitions(policy.get('roles') or []),
                )
            else:
                active_policy = policy
                active_policy_id = snap['policy_head']
                active_pver = int(policy['version'])
            draft = self._next_roster_draft(
                {**base_roster, 'members': new_members, 'role_assignments': normalized},
                parents=[head_id],
                writer_account=caller,
                policy_version=active_pver,
                policy_hash=active_policy_id,
            )
            ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
            new_roster = ros_res['roster']
            new_id = self.verify_roster_candidate(
                new_roster,
                snap['rosters'],
                active_policy,
                active_policy_id,
                {**snap['certs'], ident['device_key']: ident['device_cert']},
            )
            self._paired_commit(
                space_id,
                policy_id=active_policy_id,
                policy_obj=active_policy if removed_authority else None,
                roster_id=new_id,
                roster_obj=new_roster,
                certs=[ident['device_cert']],
                new_roster_heads=[new_id],
            )
            return {
                'success': True,
                'space_id': space_id,
                'account_pub': acct,
                'removed': True,
                'policy_version': active_pver,
                'roster_id': new_id,
                'version': new_roster['version'],
            }

    def update_space_meta(
        self,
        space_id: str,
        *,
        announcement: Optional[str] = None,
        icon: Optional[str] = None,
        name: Optional[str] = None,
        hub_device_key: Optional[str] = None,
        lan_discovery_enabled: Optional[bool] = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            if icon is not None:
                meta = self.load_space_meta(space_id)
                meta['icon'] = str(icon).strip()[:16]
                self.save_space_meta(space_id, meta)
                if (
                    announcement is None
                    and name is None
                    and hub_device_key is None
                    and lan_discovery_enabled is None
                ):
                    return {'success': True, 'space_id': space_id, 'icon': meta['icon']}

            snap, base, head_id, ident = self._require_writable_head(space_id, base_head_id)
            if name is not None:
                clean = str(name).strip()
                if not (1 <= len(clean) <= 60):
                    raise MeshError('bad_request', '空间名称长度需为 1~60 个字符')
                if ident['account_pub'] != base['owner_account']:
                    raise MeshError('forbidden_owner_only', '只有群主可以修改空间名称')
                base['name'] = clean
            if hub_device_key is not None:
                if ident['account_pub'] != base['owner_account']:
                    raise MeshError('forbidden_owner_only', '只有群主可以指定空间 Hub 节点')
                if hub_device_key == '':
                    base.pop('hub_device_key', None)
                else:
                    if hub_device_key not in _all_devices_map(base):
                        raise MeshError('bad_request', '指定的 Hub 设备不在空间名单中')
                    base['hub_device_key'] = hub_device_key
            if announcement is not None:
                if len(announcement) > 2000:
                    raise MeshError('bad_request', '空间公告不能超过 2000 字符')
                base['announcement'] = announcement
            if lan_discovery_enabled is not None:
                if not isinstance(lan_discovery_enabled, bool):
                    raise MeshError('bad_request', 'lan_discovery_enabled 必须是布尔值')
                acct = str(ident.get('account_pub') or '')
                is_owner = acct == str(base.get('owner_account') or '')
                admin_perms = _admin_perms_map(snap.get('policy') or {}, base).get(acct, set())
                if not is_owner and 'manage_network' not in admin_perms:
                    raise MeshError(
                        'policy_permission_denied',
                        '该账号未被授予管理空间局域网发现开关的权限',
                    )
                base['lan_discovery_enabled'] = lan_discovery_enabled

            draft = self._next_roster_draft(
                base,
                parents=[head_id],
                writer_account=str(ident['account_pub']),
            )
            ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
            new_roster = ros_res['roster']
            certs = dict(snap['certs'])
            certs[ident['device_key']] = ident['device_cert']
            new_id = self.verify_roster_candidate(
                new_roster,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                certs,
            )
            self._paired_commit(
                space_id,
                policy_id=snap['policy_head'],
                policy_obj=None,
                roster_id=new_id,
                roster_obj=new_roster,
                certs=[ident['device_cert']],
                new_roster_heads=[new_id],
            )
            return {'success': True, 'roster_id': new_id, 'version': new_roster['version']}

    def rotate_space_subnet(
        self,
        space_id: str,
        subnet: Optional[str] = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap, base, head_id, ident = self._require_writable_head(space_id, base_head_id)
            if ident['account_pub'] != base['owner_account']:
                raise MeshError('forbidden_owner_only', '只有群主设备可以轮换空间虚拟网段')
            next_epoch = int(base.get('subnet_epoch') or 0) + 1
            other_subnets = self.used_subnets(exclude_space_id=space_id)
            if subnet is None:
                other_subnets.append(str(base['subnet']))
            new_subnet = pick_free_subnet(
                space_id,
                next_epoch,
                other_subnets,
                explicit_subnet=subnet,
            )
            base['subnet'] = new_subnet
            base['subnet_epoch'] = next_epoch
            base['members'] = reassign_members_vips(base['members'], new_subnet)

            draft = self._next_roster_draft(
                base,
                parents=[head_id],
                writer_account=str(ident['account_pub']),
            )
            ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
            new_roster = ros_res['roster']
            certs = dict(snap['certs'])
            certs[ident['device_key']] = ident['device_cert']
            new_id = self.verify_roster_candidate(
                new_roster,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                certs,
            )
            self._paired_commit(
                space_id,
                policy_id=snap['policy_head'],
                policy_obj=None,
                roster_id=new_id,
                roster_obj=new_roster,
                certs=[ident['device_cert']],
                new_roster_heads=[new_id],
            )
            return {
                'success': True,
                'subnet': new_subnet,
                'subnet_epoch': next_epoch,
                'roster_id': new_id,
                'version': new_roster['version'],
            }

    def remove_device(
        self,
        space_id: str,
        target_device_key: str,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap, base, head_id, ident = self._require_writable_head(space_id, base_head_id)
            policy = snap['policy']
            found = False
            new_members: List[Dict[str, Any]] = []
            removed_accounts: Set[str] = set()
            for m in base['members']:
                devs = [d for d in (m.get('devices') or []) if d.get('device_key') != target_device_key]
                if len(devs) != len(m.get('devices') or []):
                    found = True
                    if m.get('account_pub') == base['owner_account'] and not devs:
                        raise MeshError('bad_request', '不能移除群主在空间中的最后一台设备')
                    if not devs:
                        removed_accounts.add(str(m.get('account_pub') or ''))
                if devs:
                    mc = dict(m)
                    mc['devices'] = devs
                    new_members.append(mc)
            if not found:
                raise MeshError('not_found', '目标设备不在空间名单中')
            base['members'] = new_members
            if base.get('hub_device_key') == target_device_key:
                base.pop('hub_device_key', None)

            assignment_map = assignments_to_map(base.get('role_assignments') or [])
            roles = role_definitions_by_id(policy)
            permission_ids = {
                rid for rid, role in roles.items()
                if role.get('kind') == 'permission'
            }
            removed_authority = False
            for acct in removed_accounts:
                old_ids = list(assignment_map.pop(acct, []))
                if set(old_ids) & permission_ids:
                    removed_authority = True
            if removed_authority and not ident.get('primary'):
                raise MeshError('owner_primary_required', '只有频道主主设备可以移除权限身份持有者')
            remaining_accounts = {
                str(member.get('account_pub') or '')
                for member in new_members
                if isinstance(member, dict) and member.get('account_pub')
            }
            normalized = normalize_role_assignments(
                self._assignments_as_entries(assignment_map),
                roles=roles,
                member_accounts=remaining_accounts,
                owner_account=str(policy.get('owner_account') or ''),
            )
            base['role_assignments'] = normalized
            if removed_authority:
                active_policy, active_policy_id, active_pver = self._sign_policy_with_roles(
                    space_id,
                    snap,
                    ident,
                    normalize_role_definitions(policy.get('roles') or []),
                )
            else:
                active_policy = policy
                active_policy_id = snap['policy_head']
                active_pver = int(policy.get('version') or 0)

            draft = self._next_roster_draft(
                base,
                parents=[head_id],
                writer_account=str(ident['account_pub']),
                policy_version=active_pver,
                policy_hash=active_policy_id,
            )
            ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
            new_roster = ros_res['roster']
            certs = dict(snap['certs'])
            certs[ident['device_key']] = ident['device_cert']
            new_id = self.verify_roster_candidate(
                new_roster,
                snap['rosters'],
                active_policy,
                active_policy_id,
                certs,
            )
            self._paired_commit(
                space_id,
                policy_id=active_policy_id,
                policy_obj=active_policy if removed_authority else None,
                roster_id=new_id,
                roster_obj=new_roster,
                certs=[ident['device_cert']],
                new_roster_heads=[new_id],
            )
            self._record_removed_device_locked(space_id, target_device_key)
            return {
                'success': True,
                'space_id': space_id,
                'roster_id': new_id,
                'version': new_roster['version'],
                'policy_version': active_pver,
            }

    def resolve_space_conflict(
        self,
        space_id: str,
        keep_head_id: str,
        expected_head_ids: List[str],
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap = self.load_space_snapshot(space_id)
            policy = snap.get('policy')
            if not isinstance(policy, dict):
                raise MeshError('not_found', '空间不存在')
            if policy.get('disbanded'):
                raise MeshError('space_disbanded', '该空间已解散')
            current_heads = sorted(snap['roster_heads'])
            if len(current_heads) <= 1:
                raise MeshError('bad_request', '当前空间没有分叉冲突')
            if sorted(set(expected_head_ids)) != current_heads:
                raise MeshError('heads_changed', '冲突分支集合已变化，请重新查看最新分支后选择')
            if keep_head_id not in current_heads:
                raise MeshError('bad_request', 'keep_head_id 必须在当前冲突分支集合内')

            ident = self.agent.call_json('crypto.get_public_identity')
            if not ident.get('initialized'):
                raise MeshError('not_initialized', '尚未初始化账号')
            if ident['account_pub'] != policy['owner_account']:
                raise MeshError('forbidden_owner_only', '只有群主设备可以合并空间分叉冲突')
            if not ident.get('primary'):
                eff = snap.get('effective_roster') or {}
                if ident['device_key'] not in _all_devices_map(eff):
                    raise MeshError('forbidden_writer_device', '群主从属设备不在共同祖先 (LCA) 名单内')

            chosen = copy.deepcopy(snap['rosters'][keep_head_id])
            max_ver = max(int(snap['rosters'][h]['version']) for h in current_heads)
            draft = self._next_roster_draft(
                chosen,
                parents=current_heads,
                writer_account=str(ident['account_pub']),
                policy_version=int(policy['version']),
                policy_hash=snap['policy_head'],
                version=max_ver + 1,
                resolution={
                    'selected_head_id': keep_head_id,
                    'resolved_heads': current_heads,
                },
            )
            ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
            new_roster = ros_res['roster']
            certs = dict(snap['certs'])
            certs[ident['device_key']] = ident['device_cert']
            new_id = self.verify_roster_candidate(
                new_roster,
                snap['rosters'],
                policy,
                snap['policy_head'],
                certs,
            )
            self._paired_commit(
                space_id,
                policy_id=snap['policy_head'],
                policy_obj=None,
                roster_id=new_id,
                roster_obj=new_roster,
                certs=[ident['device_cert']],
                new_roster_heads=[new_id],
            )
            return {'success': True, 'roster_id': new_id, 'version': new_roster['version']}

    def disband_space(
        self,
        space_id: str,
        expected_head_ids: Optional[List[str]] = None,
        selected_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap = self.load_space_snapshot(space_id)
            policy = snap.get('policy')
            if not isinstance(policy, dict):
                raise MeshError('not_found', '空间不存在')
            if policy.get('disbanded'):
                raise MeshError('space_disbanded', '空间已处于解散终态')
            ident = self.agent.call_json('crypto.get_public_identity')
            if not ident.get('initialized') or ident['account_pub'] != policy['owner_account'] or not ident.get('primary'):
                raise MeshError('owner_primary_required', '只有群主主设备可以解散空间')

            current_heads = sorted(snap['roster_heads'])
            if len(current_heads) == 1:
                if expected_head_ids is not None and sorted(set(expected_head_ids)) != current_heads:
                    raise MeshError('heads_changed', '名单 head 已变化')
                chosen_id = selected_head_id or current_heads[0]
                if chosen_id != current_heads[0]:
                    raise MeshError('heads_changed', 'selected_head_id 与当前 head 不匹配')
                resolution = None
            else:
                if not expected_head_ids or not selected_head_id:
                    raise MeshError('space_conflicted', '多分支冲突下解散空间必须显式提供 expected_head_ids 与 selected_head_id')
                if sorted(set(expected_head_ids)) != current_heads or selected_head_id not in current_heads:
                    raise MeshError('heads_changed', '冲突分支集合不匹配')
                chosen_id = selected_head_id
                resolution = {
                    'selected_head_id': chosen_id,
                    'resolved_heads': current_heads,
                }

            next_pver = int(policy['version']) + 1
            pol_res = self.agent.call_json(
                'crypto.sign_space_policy',
                {
                    'schema': 'cubby.space-policy/3',
                    'space_id': space_id,
                    'version': next_pver,
                    'prev_policy_id': snap['policy_head'],
                    'disbanded': True,
                    'roles': policy.get('roles') or [],
                    'created_at': now_ts(),
                },
            )
            new_policy = pol_res['policy']
            new_policy_id = str(pol_res['policy_id'])

            chosen = copy.deepcopy(snap['rosters'][chosen_id])
            max_ver = max(int(snap['rosters'][h]['version']) for h in current_heads)
            draft = self._next_roster_draft(
                chosen,
                parents=current_heads,
                writer_account=str(ident['account_pub']),
                policy_version=next_pver,
                policy_hash=new_policy_id,
                version=max_ver + 1,
                resolution=resolution,
            )
            ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
            new_roster = ros_res['roster']
            new_roster_id = str(ros_res['roster_id'])

            meta = self.load_space_meta(space_id)
            meta['tun_desired'] = False
            self.save_space_meta(space_id, meta)

            self._paired_commit(
                space_id,
                policy_id=new_policy_id,
                policy_obj=new_policy,
                roster_id=new_roster_id,
                roster_obj=new_roster,
                certs=[ident['device_cert']],
                new_roster_heads=[new_roster_id],
            )
            return {
                'success': True,
                'disbanded': True,
                'policy_version': next_pver,
                'roster_id': new_roster_id,
            }

    def leave_space(self, space_id: str) -> Dict[str, Any]:
        import shutil

        sdir = self.space_dir(space_id)
        if not sdir.exists():
            raise MeshError('not_found', '未加入该空间')
        with self.lock_for(space_id):
            snap = self.load_space_snapshot(space_id)
            ident = self.agent.call_json('crypto.get_public_identity')
            policy = snap.get('policy')
            if (
                isinstance(policy, dict)
                and not policy.get('disbanded')
                and ident.get('account_pub') == policy.get('owner_account')
                and ident.get('primary')
            ):
                raise MeshError('forbidden_owner_only', '群主主设备不可直接退出未解散的空间，请使用解散空间')
            try:
                shutil.rmtree(sdir)
            except OSError as exc:
                raise MeshError('storage_error', f'清理空间数据失败: {exc}') from exc
        return {'success': True, 'space_id': space_id}

    # ── Pending Requests (`MAX_PENDING = 32`, 7d TTL) & WAL Auto-Invites ───

    def list_pending_requests(self, space_id: str) -> List[Dict[str, Any]]:
        with self.lock_for(space_id):
            path = self.space_dir(space_id) / 'pending-requests.json'
            items = read_json_or(path, [])
            if not isinstance(items, list):
                return []
            now = now_ts()
            snap = self.load_space_snapshot(space_id)
            eff = snap.get('effective_roster')
            in_roster = set(_all_devices_map(eff).keys()) if isinstance(eff, dict) else set()
            kept = [
                it for it in items
                if isinstance(it, dict)
                and int(it.get('expires_at') or 0) > now
                and str(it.get('device_key') or '') not in in_roster
            ]
            if len(kept) != len(items):
                atomic_write_json(path, kept)
            return kept

    def record_pending_request(
        self,
        space_id: str,
        *,
        peer_cert: Dict[str, Any],
        account_name: str,
        endpoints: List[List[Any]],
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            self.agent.call_json('crypto.verify_device_cert', peer_cert)
            dkey = str(peer_cert['device_key'])
            now = now_ts()
            entry = {
                'device_id': device_id_of(dkey),
                'device_key': dkey,
                'account_pub': str(peer_cert['account_pub']),
                'name': (account_name.strip() or str(peer_cert['device_name']))[:60],
                'device_name': str(peer_cert['device_name'])[:60],
                'tls_pub': str(peer_cert['tls_pub']),
                'wg_public': str(peer_cert['wg_public']),
                'cert': peer_cert,
                'endpoints': endpoints[:8],
                'requested_at': now,
                'expires_at': now + PENDING_TTL_SECONDS,
            }
            encoded_len = len(json.dumps(entry, ensure_ascii=False).encode('utf-8'))
            if encoded_len > MAX_PENDING_ITEM_BYTES:
                raise MeshError('bad_request', '入团申请超过 16 KiB 上限')

            current = self.list_pending_requests(space_id)
            replaced = False
            for idx, existing in enumerate(current):
                if existing.get('device_key') == dkey:
                    current[idx] = entry
                    replaced = True
                    break
            if not replaced:
                if len(current) >= MAX_PENDING_REQUESTS:
                    raise MeshError('queue_full', '待审批入团队列已满 (32 条上限)')
                current.append(entry)

            atomic_write_json(self.space_dir(space_id) / 'pending-requests.json', current)
            self.save_cert(space_id, peer_cert)
            return entry

    def reconcile_auto_invite_wal(self, space_id: str) -> Dict[str, Any]:
        """Reconcile `reserved` WAL intents against committed `rosters/<target_roster_id>.json`."""
        with self.lock_for(space_id):
            path = self.space_dir(space_id) / 'auto-invites.json'
            ledger = read_json_or(path, {'tokens': {}})
            if not isinstance(ledger, dict) or not isinstance(ledger.get('tokens'), dict):
                ledger = {'tokens': {}}
            rosters = self.load_rosters(space_id)
            dirty = False
            for _tid, rec in ledger['tokens'].items():
                if not isinstance(rec, dict):
                    continue
                used_by: List[str] = list(rec.get('used_by') or [])
                intents: List[Dict[str, Any]] = list(rec.get('intents') or [])
                new_intents: List[Dict[str, Any]] = []
                for intent in intents:
                    if intent.get('state') != 'reserved':
                        new_intents.append(intent)
                        continue
                    target_id = str(intent.get('target_roster_id') or '')
                    dkey = str(intent.get('device_key') or '')
                    committed = rosters.get(target_id)
                    if isinstance(committed, dict) and dkey in _all_devices_map(committed):
                        intent_copy = dict(intent)
                        intent_copy['state'] = 'granted'
                        new_intents.append(intent_copy)
                        if dkey not in used_by:
                            used_by.append(dkey)
                        dirty = True
                    else:
                        # Candidate never hit disk before crash -> release reservation!
                        dirty = True
                rec['used_by'] = used_by
                rec['intents'] = new_intents
            if dirty:
                atomic_write_json(path, ledger)
            return ledger

    def create_invite(
        self,
        space_id: str,
        *,
        endpoints: List[Tuple[str, int]],
        auto_approve: bool = False,
        ttl_minutes: int = 60,
        max_uses: int = 8,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap = self.load_space_snapshot(space_id)
            policy = snap.get('policy')
            eff = snap.get('effective_roster')
            if not isinstance(policy, dict) or not isinstance(eff, dict):
                raise MeshError('not_found', '空间尚未就绪')
            if policy.get('disbanded'):
                raise MeshError('space_disbanded', '已解散的空间不能生成邀请码')
            ident = self.agent.call_json('crypto.get_public_identity')
            if not ident.get('initialized'):
                raise MeshError('not_initialized', '尚未初始化账号')

            clamped_ttl = min(max(1, int(ttl_minutes)), 7 * 24 * 60)
            now = now_ts()
            not_after = now + clamped_ttl * 60
            owner_fp = raw_key_fp_hex(str(policy['owner_account']))
            inviter_tls_fp = raw_key_fp_hex(str(ident['tls_pub']))
            ep_list = [[str(h), int(p)] for h, p in endpoints[:8]]

            invite_obj: Dict[str, Any] = {
                'schema': 'cubby.invite/1',
                'space_id': space_id,
                'space_name': eff.get('name') or '',
                'owner_account_fp': owner_fp,
                'inviter_tls_fp': inviter_tls_fp,
                'endpoints': ep_list,
                'not_after': not_after,
            }

            if auto_approve:
                if snap['conflicted']:
                    raise MeshError('space_conflicted', '空间处于分叉冲突期间无法签发免审口令')
                acct = str(ident['account_pub'])
                is_owner = acct == str(policy['owner_account'])
                admin_perms = _admin_perms_map(policy, eff).get(acct, set())
                if not is_owner and not ({'issue_auto_invite', 'approve_join'} <= admin_perms):
                    raise MeshError('policy_permission_denied', '签发免审自动加入邀请码需同时具备 issue_auto_invite 与 approve_join 权限')
                clamped_uses = min(max(1, int(max_uses)), 32)
                token_id = f'ai_{uuid.uuid4().hex}'
                tok_res = self.agent.call_json(
                    'crypto.sign_auto_token',
                    {
                        'schema': 'cubby.auto-invite/1',
                        'token_id': token_id,
                        'space_id': space_id,
                        'issuer_account': acct,
                        'issued_at': now,
                        'expires_at': not_after,
                        'max_uses': clamped_uses,
                    },
                )
                auto_token = tok_res['auto_token']
                ledger = self.reconcile_auto_invite_wal(space_id)
                ledger['tokens'][token_id] = {
                    'token': auto_token,
                    'max_uses': clamped_uses,
                    'expires_at': not_after,
                    'used_by': [],
                    'intents': [],
                }
                atomic_write_json(self.space_dir(space_id) / 'auto-invites.json', ledger)
                invite_obj['auto_token'] = auto_token

            raw_json = json.dumps(invite_obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            b64 = base64.urlsafe_b64encode(raw_json).decode('ascii').rstrip('=')
            code = f'{INVITE_PREFIX}{b64}'
            limit = TIER2_INVITE_MAX_BYTES if auto_approve else TIER1_INVITE_MAX_BYTES
            if len(code.encode('ascii')) > limit:
                raise MeshError('invite_too_large', f'邀请码体积超过上限 ({limit} B)')
            return {
                'success': True,
                'invite': code,
                'space_id': space_id,
                'auto_approve': auto_approve,
                'expires_at': not_after,
            }

    @staticmethod
    def parse_invite(invite_code: str) -> Dict[str, Any]:
        text = (invite_code or '').strip()
        if not text.startswith(INVITE_PREFIX):
            raise MeshError('invalid_invite', '邀请码必须以 cubby: 开头')
        if len(text.encode('utf-8')) > TIER2_INVITE_MAX_BYTES:
            raise MeshError('invite_too_large', '邀请码超过 16 KiB 上限')
        b64_body = text[len(INVITE_PREFIX):]
        pad = '=' * ((4 - len(b64_body) % 4) % 4)
        try:
            decoded = base64.urlsafe_b64decode(b64_body + pad)
            obj = json.loads(decoded.decode('utf-8'))
        except Exception as exc:
            raise MeshError('invalid_invite', f'邀请码无法解析: {exc}') from exc
        if not isinstance(obj, dict) or obj.get('schema') != 'cubby.invite/1':
            raise MeshError('invalid_invite', '邀请码 schema 不受支持')
        if 'auto_token' not in obj and len(text.encode('utf-8')) > TIER1_INVITE_MAX_BYTES:
            raise MeshError('invite_too_large', '普通短邀请码超过 2 KiB 上限')
        sid = str(obj.get('space_id') or '')
        if len(sid) != 32 or not all(c in '0123456789abcdef' for c in sid):
            raise MeshError('invalid_invite', '邀请码 space_id 非法')
        for fp_key in ('owner_account_fp', 'inviter_tls_fp'):
            fp = str(obj.get(fp_key) or '')
            if len(fp) != 64 or not all(c in '0123456789abcdef' for c in fp.lower()):
                raise MeshError('invalid_invite', f'邀请码缺少有效 {fp_key}')
        if int(obj.get('not_after') or 0) <= now_ts():
            raise MeshError('token_expired', '邀请码已过期')
        return obj

    def approve_member_device(
        self,
        space_id: str,
        *,
        peer_cert: Dict[str, Any],
        member_name: str,
        base_head_id: Optional[str] = None,
        auto_token_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Approve a join request (or redeem a local WAL auto-invite token) and commit a new SpaceRoster."""
        with self.lock_for(space_id):
            self.agent.call_json('crypto.verify_device_cert', peer_cert)
            snap, base, head_id, ident = self._require_writable_head(space_id, base_head_id)
            target_dev_key = str(peer_cert['device_key'])
            target_acct = str(peer_cert['account_pub'])

            existing_devs = _all_devices_map(base)
            if target_dev_key in existing_devs:
                self._remove_pending_item(space_id, target_dev_key)
                self._clear_removed_device_locked(space_id, target_dev_key)
                return {
                    'success': True,
                    'roster_id': head_id,
                    'roster': base,
                    'policy': snap['policy'],
                    'already_member': True,
                }

            used_vips = [d['vip'] for _, d in existing_devs.values() if isinstance(d.get('vip'), str)]
            new_vip = allocate_next_vip(str(base['subnet']), used_vips)
            dev_entry = {
                'device_key': target_dev_key,
                'tls_pub': peer_cert['tls_pub'],
                'wg_public': peer_cert['wg_public'],
                'device_name': str(peer_cert.get('device_name') or 'Device')[:60],
                'vip': new_vip,
            }
            appended = False
            for m in base['members']:
                if m.get('account_pub') == target_acct:
                    m.setdefault('devices', []).append(dev_entry)
                    appended = True
                    break
            if not appended:
                base['members'].append({
                    'account_pub': target_acct,
                    'name': (member_name.strip() or dev_entry['device_name'])[:60],
                    'devices': [dev_entry],
                })

            draft = self._next_roster_draft(
                base,
                parents=[head_id],
                writer_account=str(ident['account_pub']),
            )
            # Needed by `crypto.compute_roster_id` prior to signing:
            draft_for_id = dict(draft)
            draft_for_id['writer_device'] = ident['device_key']

            ledger: Optional[Dict[str, Any]] = None
            target_roster_id: Optional[str] = None
            if auto_token_id:
                ledger = self.reconcile_auto_invite_wal(space_id)
                rec = ledger['tokens'].get(auto_token_id)
                if not isinstance(rec, dict):
                    raise MeshError('token_invalid', '免审口令不存在或非本设备签发')
                if int(rec.get('expires_at') or 0) <= now_ts():
                    raise MeshError('token_expired', '免审口令已过期')
                used_by: List[str] = list(rec.get('used_by') or [])
                intents: List[Dict[str, Any]] = list(rec.get('intents') or [])
                reserved_count = sum(1 for it in intents if it.get('state') == 'reserved')
                if target_dev_key not in used_by and (len(used_by) + reserved_count) >= int(rec.get('max_uses') or 1):
                    raise MeshError('token_exhausted', '免审口令可用名额已耗尽')

                target_roster_id = str(
                    self.agent.call_json('crypto.compute_roster_id', draft_for_id)['roster_id']
                )
                intents.append({
                    'token_id': auto_token_id,
                    'device_key': target_dev_key,
                    'state': 'reserved',
                    'target_roster_id': target_roster_id,
                    'target_version': draft['version'],
                })
                rec['intents'] = intents
                atomic_write_json(self.space_dir(space_id) / 'auto-invites.json', ledger)

            try:
                ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
                new_roster = ros_res['roster']
                certs = dict(snap['certs'])
                certs[ident['device_key']] = ident['device_cert']
                certs[target_dev_key] = peer_cert
                new_id = self.verify_roster_candidate(
                    new_roster,
                    snap['rosters'],
                    snap['policy'],
                    snap['policy_head'],
                    certs,
                    policies_by_id=snap['policies'],
                )
                self._paired_commit(
                    space_id,
                    policy_id=snap['policy_head'],
                    policy_obj=None,
                    roster_id=new_id,
                    roster_obj=new_roster,
                    certs=[ident['device_cert'], peer_cert],
                    new_roster_heads=[new_id],
                )
            except Exception:
                if auto_token_id and ledger is not None and target_roster_id is not None:
                    rec = ledger['tokens'].get(auto_token_id)
                    if isinstance(rec, dict):
                        rec['intents'] = [
                            it for it in (rec.get('intents') or [])
                            if not (
                                it.get('state') == 'reserved'
                                and it.get('device_key') == target_dev_key
                                and it.get('target_roster_id') == target_roster_id
                            )
                        ]
                        try:
                            atomic_write_json(self.space_dir(space_id) / 'auto-invites.json', ledger)
                        except MeshError:
                            pass
                raise

            if auto_token_id and ledger is not None:
                rec = ledger['tokens'][auto_token_id]
                for it in rec.get('intents') or []:
                    if it.get('target_roster_id') == new_id and it.get('device_key') == target_dev_key:
                        it['state'] = 'granted'
                if target_dev_key not in rec['used_by']:
                    rec['used_by'].append(target_dev_key)
                atomic_write_json(self.space_dir(space_id) / 'auto-invites.json', ledger)

            self._remove_pending_item(space_id, target_dev_key)
            self._clear_removed_device_locked(space_id, target_dev_key)
            return {
                'success': True,
                'roster_id': new_id,
                'version': new_roster['version'],
                'vip': new_vip,
                'roster': new_roster,
                'policy': snap['policy'],
            }

    def reject_join_request(self, space_id: str, target_device_key: str) -> Dict[str, Any]:
        with self.lock_for(space_id):
            snap = self.load_space_snapshot(space_id)
            policy = snap.get('policy')
            if not isinstance(policy, dict):
                raise MeshError('not_found', '空间不存在')
            if policy.get('disbanded'):
                raise MeshError('space_disbanded', '空间已解散')
            eff = snap.get('effective_roster')
            if not isinstance(eff, dict):
                raise MeshError('not_found', '空间名单尚未同步')
            ident = self.agent.call_json('crypto.get_public_identity')
            acct = str(ident.get('account_pub') or '')
            is_owner = acct == str(policy['owner_account'])
            admin_perms = _admin_perms_map(policy, eff).get(acct, set())
            if not is_owner and 'reject_join' not in admin_perms:
                raise MeshError('policy_permission_denied', '没有拒绝入团申请的权限')
            removed = self._remove_pending_item(space_id, target_device_key)
            if not removed:
                raise MeshError('not_found', '未找到对应的待审批申请')
            return {'success': True, 'device_key': target_device_key}

    def _remove_pending_item(self, space_id: str, target_device_key: str) -> bool:
        path = self.space_dir(space_id) / 'pending-requests.json'
        items = read_json_or(path, [])
        if not isinstance(items, list):
            return False
        kept = [it for it in items if isinstance(it, dict) and it.get('device_key') != target_device_key]
        if len(kept) == len(items):
            return False
        atomic_write_json(path, kept)
        return True

    # ── Remote Bundle Ingestion (DAG Convergence & Fork Detection) ─────────

    def export_space_bundle(self, space_id: str) -> Dict[str, Any]:
        snap = self.load_space_snapshot(space_id)
        return {
            'space_id': space_id,
            'policy_head': snap['policy_head'],
            'roster_heads': snap['roster_heads'],
            'policies': snap['policies'],
            'rosters': snap['rosters'],
            'certs': list(snap['certs'].values()),
        }

    def ingest_space_bundle(
        self,
        space_id: str,
        bundle: Dict[str, Any],
        *,
        pinned_owner_account_fp: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Verify and merge remote `certs`, `policies`, and `rosters` into local DAG."""
        with self.lock_for(space_id):
            snap = self.load_space_snapshot(space_id)
            cur_policy_id = snap['policy_head']
            cur_policy = snap['policies'].get(cur_policy_id)
            cur_pver = int(cur_policy['version']) if isinstance(cur_policy, dict) else 0
            if isinstance(cur_policy, dict) and cur_policy.get('disbanded'):
                raise MeshError('space_disbanded', '该空间已解散，拒绝接收任何后续状态写入')

            local_certs = dict(snap['certs'])
            pending_certs: List[Dict[str, Any]] = []
            for cert in bundle.get('certs') or []:
                if isinstance(cert, dict) and isinstance(cert.get('device_key'), str):
                    self.agent.call_json('crypto.verify_device_cert', cert)
                    local_certs[cert['device_key']] = cert
                    pending_certs.append(cert)

            local_policies = dict(snap['policies'])
            cand_policies: Dict[str, Dict[str, Any]] = dict(local_policies)
            newly_verified_policies: Dict[str, Dict[str, Any]] = {}
            ver_to_pid: Dict[int, str] = {
                int(p.get('version') or 0): pid
                for pid, p in local_policies.items()
                if isinstance(p, dict)
            }
            incoming_policies = bundle.get('policies') or {}
            if isinstance(incoming_policies, dict):
                for _pid, pol in sorted(
                    incoming_policies.items(),
                    key=lambda kv: int(kv[1].get('version') or 0) if isinstance(kv[1], dict) else 0,
                ):
                    if not isinstance(pol, dict) or pol.get('space_id') != space_id:
                        continue
                    vpol_id = str(self.agent.call_json('crypto.verify_space_policy', pol)['policy_id'])
                    if (
                        pinned_owner_account_fp
                        and raw_key_fp_hex(str(pol.get('owner_account') or '')) != pinned_owner_account_fp.lower()
                    ):
                        raise MeshError('invalid_proof', '远端空间群主账号指纹与预期不匹配')
                    if snap['policy'] is not None and pol.get('owner_account') != snap['policy'].get('owner_account'):
                        raise MeshError('invalid_proof', '远端策略试图篡改 owner_account')
                    pver = int(pol.get('version') or 0)
                    prev_pid = str(pol.get('prev_policy_id') or '')
                    if pver == 1:
                        if prev_pid != '':
                            raise MeshError('invalid_proof', '创世策略 prev_policy_id 必须为空')
                    else:
                        prev_pol = cand_policies.get(prev_pid)
                        if not isinstance(prev_pol, dict) or int(prev_pol.get('version') or 0) != pver - 1:
                            raise MeshError('policy_stale', '远端策略未沿 prev_policy_id 单链链接到前驱策略')
                        if prev_pol.get('disbanded'):
                            raise MeshError('space_disbanded', '已解散终态策略之后不得再追加新策略')
                    existing_at_ver = ver_to_pid.get(pver)
                    if existing_at_ver is not None and existing_at_ver != vpol_id:
                        raise MeshError('invalid_proof', f'拒绝同版本分叉策略 v{pver}')
                    ver_to_pid[pver] = vpol_id
                    if vpol_id not in local_policies:
                        cand_policies[vpol_id] = pol
                        newly_verified_policies[vpol_id] = pol

            def _chains_to_current_policy(target_pid: str) -> bool:
                if not cur_policy_id:
                    return target_pid in cand_policies
                walk = target_pid
                seen: Set[str] = set()
                while walk and walk not in seen:
                    if walk == cur_policy_id:
                        return True
                    seen.add(walk)
                    pol_obj = cand_policies.get(walk)
                    if not isinstance(pol_obj, dict):
                        return False
                    if int(pol_obj.get('version') or 0) <= cur_pver:
                        return False
                    walk = str(pol_obj.get('prev_policy_id') or '')
                return False

            # Sort incoming rosters topologically by `version` ascending.
            local_rosters = dict(snap['rosters'])
            incoming_rosters = bundle.get('rosters') or {}
            candidates: List[Dict[str, Any]] = []
            if isinstance(incoming_rosters, dict):
                candidates = [r for r in incoming_rosters.values() if isinstance(r, dict)]
            elif isinstance(incoming_rosters, list):
                candidates = [r for r in incoming_rosters if isinstance(r, dict)]
            candidates.sort(key=lambda r: int(r.get('version') or 0))

            accepted_count = 0
            accepted_policy_ids: Set[str] = set()
            for ros in candidates:
                if ros.get('space_id') != space_id:
                    continue
                v_res = self.agent.call_json('crypto.verify_space_roster', ros)
                cand_id = str(v_res['roster_id'])
                if cand_id in local_rosters:
                    continue
                if isinstance(cur_policy, dict) and cur_policy.get('disbanded'):
                    raise MeshError('space_disbanded', '空间已进入解散终态，拒绝后续名单写入')
                r_pver = int(ros.get('policy_version') or 0)
                r_phash = str(ros.get('policy_hash') or '')
                if cur_pver > 0 and r_pver < cur_pver:
                    raise MeshError('policy_stale', '拒收绑定旧版已失效策略的远端名单分支')
                if cur_pver > 0 and r_pver == cur_pver and r_phash != cur_policy_id:
                    raise MeshError('invalid_proof', '拒收同版本不同 policy_id 的分叉策略名单')
                ref_policy = cand_policies.get(r_phash)
                if not isinstance(ref_policy, dict):
                    continue
                if cur_policy_id and r_phash != cur_policy_id and not _chains_to_current_policy(r_phash):
                    raise MeshError('policy_stale', '远端名单绑定的策略未链接到当前 policy_head')
                rid = self.verify_roster_candidate(
                    ros,
                    local_rosters,
                    ref_policy,
                    r_phash,
                    local_certs,
                    policies_by_id=cand_policies,
                )
                if len(snap['roster_heads']) > 1 and len(ros.get('parents') or []) == 1:
                    parent_obj = local_rosters.get(str((ros.get('parents') or [])[0]))
                    if isinstance(parent_obj, dict) and (
                        ros.get('channels') != parent_obj.get('channels')
                        or ros.get('lan_discovery_enabled')
                        != parent_obj.get('lan_discovery_enabled')
                    ):
                        raise MeshError(
                            'space_conflicted',
                            '空间存在名单分叉冲突，解决冲突前禁止修改频道或局域网发现开关',
                        )
                if rid not in local_rosters:
                    local_rosters[rid] = ros
                    atomic_write_json(self.space_dir(space_id) / 'rosters' / f'{rid}.json', ros)
                    accepted_count += 1
                # Persist policy chain up to `r_phash` only after paired roster verification passes.
                walk = r_phash
                while walk and walk in newly_verified_policies and walk not in accepted_policy_ids:
                    accepted_policy_ids.add(walk)
                    local_policies[walk] = newly_verified_policies[walk]
                    atomic_write_json(
                        self.space_dir(space_id) / 'policies' / f'{walk}.json',
                        newly_verified_policies[walk],
                    )
                    walk = str(newly_verified_policies[walk].get('prev_policy_id') or '')
                if r_pver > cur_pver or not cur_policy_id:
                    cur_pver = r_pver
                    cur_policy_id = r_phash
                    cur_policy = ref_policy

            for cert in pending_certs:
                self.save_cert(space_id, cert)

            if cur_policy_id and local_rosters:
                # Require both policy_version and policy_hash to match cur_policy_id.
                valid_ids = {
                    rid for rid, r in local_rosters.items()
                    if int(r.get('policy_version') or 0) == cur_pver
                    and str(r.get('policy_hash') or '') == cur_policy_id
                }
                if not valid_ids:
                    valid_ids = set(local_rosters.keys())
                referenced_parents: Set[str] = set()
                for rid in valid_ids:
                    for p in local_rosters[rid].get('parents') or []:
                        referenced_parents.add(str(p))
                new_heads = sorted(valid_ids - referenced_parents)
                if not new_heads:
                    new_heads = [max(valid_ids, key=lambda k: int(local_rosters[k].get('version') or 0))]
                atomic_write_json(
                    self.space_dir(space_id) / 'state-heads.json',
                    {'policy_head': cur_policy_id, 'roster_heads': new_heads},
                )
                if not (self.space_dir(space_id) / 'meta.json').is_file():
                    self.save_space_meta(space_id, {'icon': '', 'tun_desired': False})

            return {
                'accepted': accepted_count,
                'policy_head': cur_policy_id,
                'roster_heads': self.load_state_heads(space_id).get('roster_heads', []),
            }

    # ── Device Registration & Online Services (`registry.json`) ────────────

    def load_registrations(self, space_id: str) -> Dict[str, Dict[str, Any]]:
        data = read_json_or(self.space_dir(space_id) / 'registry.json', {})
        return data if isinstance(data, dict) else {}

    def merge_registrations(
        self,
        space_id: str,
        records: Iterable[Dict[str, Any]],
    ) -> int:
        with self.lock_for(space_id):
            current = self.load_registrations(space_id)
            adopted = 0
            for rec in records:
                if not isinstance(rec, dict) or rec.get('space_id') != space_id:
                    continue
                try:
                    self.agent.call_json('crypto.verify_registration', rec)
                except MeshError:
                    continue
                dkey = str(rec.get('device_key') or '')
                seq = int(rec.get('seq') or 0)
                prev = current.get(dkey)
                if prev is None or seq > int(prev.get('seq') or 0):
                    current[dkey] = rec
                    adopted += 1
            if adopted:
                atomic_write_json(self.space_dir(space_id) / 'registry.json', current)
            return adopted

    def publish_own_registration(
        self,
        space_id: str,
        *,
        endpoints: List[Tuple[str, int]],
        wg_port: int = 51820,
        share_epoch: int = 0,
        tun_hub: bool = False,
        services: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        with self.lock_for(space_id):
            ident = self.agent.call_json('crypto.get_public_identity')
            if not ident.get('initialized'):
                raise MeshError('not_initialized', '尚未初始化账号')
            dkey = str(ident['device_key'])
            regs = self.load_registrations(space_id)
            prev = regs.get(dkey) or {}
            next_seq = int(prev.get('seq') or 0) + 1
            svc_list = services if services is not None else list(prev.get('services') or [])
            if len(svc_list) > 16:
                raise MeshError('bad_request', '单台设备最多发布 16 项在线服务')

            draft = {
                'schema': 'cubby.device-registration/1',
                'space_id': space_id,
                'seq': next_seq,
                'ts': now_ts(),
                'endpoints': [[str(h), int(p)] for h, p in endpoints[:8]],
                'wg_port': int(wg_port),
                'share_epoch': int(share_epoch),
                'tun_hub': bool(tun_hub),
                'services': svc_list,
            }
            signed = self.agent.call_json('crypto.sign_registration', draft)['registration']
            regs[dkey] = signed
            atomic_write_json(self.space_dir(space_id) / 'registry.json', regs)
            return signed

    # ── Status Projections (`SpaceSummary`, `ConflictSummary`, `Capabilities`) ──

    def build_conflict_summary(self, snap: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not snap['conflicted']:
            return None
        lca_id = snap['lca_roster_id']
        rosters = snap['rosters']
        lca_roster = rosters.get(lca_id) or {}
        lca_members = _members_by_account(lca_roster)
        lca_ann = str(lca_roster.get('announcement') or '')

        head_items: List[Dict[str, Any]] = []
        for hid in snap['roster_heads']:
            r = rosters[hid]
            rmembers = _members_by_account(r)
            w_acct = str(r.get('writer_account') or '')
            w_name = (rmembers.get(w_acct) or lca_members.get(w_acct) or {}).get('name') or w_acct[:10]
            added = [str(rmembers[k].get('name') or k[:8]) for k in (set(rmembers) - set(lca_members))]
            removed = [str(lca_members[k].get('name') or k[:8]) for k in (set(lca_members) - set(rmembers))]
            head_items.append({
                'roster_id': hid,
                'version': int(r.get('version') or 1),
                'parents': list(r.get('parents') or []),
                'writer_account': w_acct,
                'writer_device': str(r.get('writer_device') or ''),
                'writer_name': str(w_name),
                'created_at': int(r.get('created_at') or 0),
                'announcement_changed': str(r.get('announcement') or '') != lca_ann,
                'added_members': added,
                'removed_members': removed,
            })

        return {
            'space_id': snap['space_id'],
            'base_roster_id': lca_id or '',
            'lca_member_count': len(lca_members),
            'subnet_diverged': bool(snap['subnet_diverged']),
            'heads': head_items,
        }

    def compute_role_and_capabilities(
        self,
        snap: Dict[str, Any],
        ident: Dict[str, Any],
    ) -> Tuple[str, Dict[str, bool]]:
        caps = {
            'can_write_roster': False,
            'can_approve': False,
            'can_reject': False,
            'can_edit_announcement': False,
            'can_remove_member': False,
            'can_issue_auto': False,
            'can_manage_roles': False,
            'can_resolve_conflict': False,
            'can_rotate_subnet': False,
            'can_publish_service': False,
            'can_toggle_tun': False,
            'can_manage_channels': False,
            'can_manage_network': False,
            'can_pair_devices': bool(ident.get('initialized') and ident.get('primary')),
        }
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        if not ident.get('initialized') or not isinstance(policy, dict) or not isinstance(eff, dict):
            return 'pending', caps

        acct = str(ident.get('account_pub') or '')
        dkey = str(ident.get('device_key') or '')
        is_primary = bool(ident.get('primary'))
        disbanded = bool(policy.get('disbanded'))
        conflicted = bool(snap.get('conflicted'))

        dev_in_eff = _all_devices_map(eff).get(dkey, ('', {}))[0] == acct
        is_owner = acct == str(policy.get('owner_account') or '')
        admin_map = _admin_perms_map(policy, eff)
        is_admin = acct in admin_map

        if is_owner and (is_primary or dev_in_eff):
            role = 'owner'
        elif is_admin and dev_in_eff:
            role = 'admin'
        elif dev_in_eff:
            role = 'member'
        else:
            role = 'pending'

        if disbanded:
            return role, caps

        if dev_in_eff:
            caps['can_publish_service'] = True
            caps['can_toggle_tun'] = not snap.get('subnet_diverged')

        if role == 'owner':
            if conflicted:
                caps['can_resolve_conflict'] = True
            else:
                caps['can_write_roster'] = True
                caps['can_approve'] = True
                caps['can_reject'] = True
                caps['can_edit_announcement'] = True
                caps['can_remove_member'] = True
                caps['can_issue_auto'] = True
                caps['can_rotate_subnet'] = True
                caps['can_manage_roles'] = is_primary
                caps['can_manage_channels'] = True
                caps['can_manage_network'] = True
        elif role == 'admin' and not conflicted:
            perms = admin_map.get(acct, set())
            caps['can_approve'] = 'approve_join' in perms
            caps['can_reject'] = 'reject_join' in perms
            caps['can_edit_announcement'] = 'announcement' in perms
            caps['can_remove_member'] = 'remove_member' in perms
            caps['can_issue_auto'] = 'issue_auto_invite' in perms
            caps['can_manage_channels'] = 'manage_channels' in perms
            caps['can_manage_network'] = 'manage_network' in perms
            caps['can_write_roster'] = any([
                caps['can_approve'],
                caps['can_edit_announcement'],
                caps['can_remove_member'],
                caps['can_manage_channels'],
                caps['can_manage_network'],
            ])

        return role, caps

    def build_space_summary(
        self,
        space_id: str,
        ident: Dict[str, Any],
        daemon_spaces: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Any]:
        snap = self.load_space_snapshot(space_id)
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        meta = snap['meta']
        join_req = snap.get('join_request')

        if not isinstance(policy, dict) or not isinstance(eff, dict):
            name = (join_req or {}).get('space_name') or f'空间 {space_id[:6]}'
            return {
                'id': space_id,
                'name': name,
                'icon': meta.get('icon') or '',
                'subnet': '',
                'subnet_epoch': 0,
                'role': 'pending',
                'policy_version': 0,
                'disbanded': False,
                'heads': [],
                'version': None,
                'conflicted': False,
                'owner_account': '',
                'member_count': 0,
                'device_count': 0,
                'pending_count': None,
                'tun_desired': False,
                'tun_effective': False,
                'hub_device_key': None,
                'announcement': '',
                'lan_discovery_enabled': False,
            }

        role, caps = self.compute_role_and_capabilities(snap, ident)
        members = eff.get('members') or []
        dev_count = sum(len(m.get('devices') or []) for m in members if isinstance(m, dict))
        pending_count = (
            len(self.list_pending_requests(space_id))
            if (caps['can_approve'] or caps['can_reject'] or role in ('owner', 'admin'))
            else None
        )

        tun_desired = bool(meta.get('tun_desired')) and not bool(policy.get('disbanded'))
        subnet_str = str(eff.get('subnet') or '')
        tun_effective: Any = False
        if snap['subnet_diverged']:
            tun_effective = 'conflict'
        elif tun_desired:
            try:
                net_obj = validate_virtual_subnet(subnet_str)
                local_conflict = subnet_conflicts_with_environment(
                    net_obj,
                    self.used_subnets(exclude_space_id=space_id),
                )
            except MeshError:
                local_conflict = True
            if local_conflict:
                tun_effective = 'degraded'
            else:
                d_info = daemon_spaces.get(space_id)
                if d_info and d_info.get('enabled') and d_info.get('address_present'):
                    tun_effective = True
                elif d_info:
                    tun_effective = 'degraded'
                else:
                    tun_effective = False

        return {
            'id': space_id,
            'name': str(eff.get('name') or ''),
            'icon': str(meta.get('icon') or ''),
            'subnet': subnet_str,
            'subnet_epoch': int(eff.get('subnet_epoch') or 0),
            'role': role,
            'policy_version': int(policy.get('version') or 1),
            'disbanded': bool(policy.get('disbanded')),
            'heads': list(snap['roster_heads']),
            'version': int(eff.get('version') or 1),
            'conflicted': bool(snap['conflicted']),
            'owner_account': str(policy.get('owner_account') or ''),
            'member_count': len(members),
            'device_count': dev_count,
            'pending_count': pending_count,
            'tun_desired': tun_desired,
            'tun_effective': tun_effective,
            'hub_device_key': eff.get('hub_device_key'),
            'announcement': str(eff.get('announcement') or ''),
            'lan_discovery_enabled': bool(eff.get('lan_discovery_enabled')),
        }
