from __future__ import annotations

import base64
import ipaddress
import json
import logging
import socket
from typing import Any, Dict, List

from shell.backend.ports import SettingsPort
from shell.groupmesh import crypto_prims as cp
from shell.groupmesh import registry as registry_mod
from shell.groupmesh.identity import Identity
from shell.groupmesh.records import RecordError
from shell.groupmesh.roster import Roster, RosterEntry, founding_roster, next_roster
from shell.groupmesh.tun_config import DEFAULT_SUBNET_CIDR, assign_next_vip

log = logging.getLogger(__name__)
_VIRTUAL_NET = ipaddress.ip_network(DEFAULT_SUBNET_CIDR)
_ULA_NET = ipaddress.ip_network('fc00::/7')
def _b64_32(value: Any) -> bytes:
    raw = base64.b64decode(str(value or '').strip(), validate=True)
    if len(raw) != 32:
        raise ValueError('必须是 32 字节公钥的 base64')
    return raw
def _filter_bootstrap_endpoints(raw: Any, keep_loopback: bool = False) -> List[List[Any]]:
    result: List[List[Any]] = []
    seen: set = set()
    for item in raw if isinstance(raw, (list, tuple)) else ():
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        host, port = item[0], item[1]
        if not isinstance(host, str) or isinstance(port, bool):
            continue
        try:
            parsed = ipaddress.ip_address(host.strip())
            port_i = int(port)
        except (TypeError, ValueError):
            continue
        if (not 1 <= port_i <= 65535 or parsed.is_link_local
                or parsed.is_multicast or parsed.is_unspecified
                or (parsed.is_loopback and not keep_loopback)):
            continue
        if ((isinstance(parsed, ipaddress.IPv4Address) and parsed in _VIRTUAL_NET)
                or (isinstance(parsed, ipaddress.IPv6Address) and parsed in _ULA_NET)):
            continue
        key = (str(parsed), port_i)
        if key not in seen:
            seen.add(key)
            result.append([str(parsed), port_i])
    return result
def _wake_pulse(pulse: Any) -> None:
    if pulse is None:
        return
    try:
        pulse.request(roster=True, registry=True)
    except TypeError:
        pulse.request(roster_dirty=True, registry_dirty=True)
def encode_device_card(identity: Identity) -> str:
    payload = {'v': 1, 'name': identity.principal.name,
               'principal': cp.b64(identity.principal.public_key),
               'device': cp.b64(identity.device.public_key),
               'wg_public': cp.b64(identity.device.wg_public)}
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return 'gmcard1:' + base64.urlsafe_b64encode(raw).decode('ascii')
def decode_device_card(text: str) -> Dict[str, str]:
    raw_text = str(text or '').strip()
    if not raw_text.startswith('gmcard1:'):
        raise RecordError('设备名片必须以 gmcard1: 开头')
    try:
        token = raw_text[len('gmcard1:'):].strip()
        raw = base64.b64decode(token.encode('ascii'), altchars=b'-_', validate=True)
        payload = json.loads(raw.decode('utf-8'))
    except Exception as e:
        raise RecordError(f'设备名片解析失败: {e}') from e
    if not isinstance(payload, dict):
        raise RecordError('设备名片内容必须是 JSON 对象')
    version = payload.get('v')
    if isinstance(version, bool) or version != 1:
        raise RecordError('不支持的设备名片版本')
    def field(name: str, required: bool = False) -> str:
        value = payload.get(name)
        if value is None or value == '':
            if required:
                raise RecordError(f'设备名片缺少字段 {name}')
            return ''
        if not isinstance(value, str):
            raise RecordError(f'设备名片字段 {name} 必须是 base64 字符串')
        try:
            return cp.b64(_b64_32(value))
        except Exception as e:
            raise RecordError(f'设备名片字段 {name} 非法: {e}') from e
    name = payload.get('name', '')
    if not isinstance(name, str):
        raise RecordError('设备名片字段 name 必须是字符串')
    return {'name': name, 'principal': field('principal', required=True),
            'device': field('device', required=True), 'wg_public': field('wg_public')}
class Group:
    def __init__(self, storage: Any, settings: SettingsPort, rules: Any,
                 on_leave: Any = None, on_topology_changed: Any = None,
                 endpoints_provider: Any = None,
                 on_join_pending: Any = None) -> None:
        self._storage = storage
        self._settings = settings
        self._rules = rules
        self._on_leave = on_leave
        self._on_topology_changed = on_topology_changed
        self._endpoints_provider = endpoints_provider
        self._on_join_pending = on_join_pending
    def _collect_endpoints(self, roster: Roster) -> List[List[Any]]:
        raw: List[Any] = []
        provider = self._endpoints_provider
        if callable(provider):
            try:
                provided = provider(roster)
                if isinstance(provided, (list, tuple)):
                    raw.extend(provided)
            except Exception:
                pass
        listening = getattr(getattr(self._settings, 'node', None), 'listening', None)
        if listening:
            host, port = str(listening[0]), int(listening[1])
        else:
            host = str(self._settings.setting('bind', '::') or '::')
            raw_port = self._settings.setting('port', None)
            port = 19443 if raw_port is None or raw_port == '' else int(raw_port)
        if port > 0:
            if host in ('::', '0.0.0.0', ''):
                try:
                    raw.extend([[addr, port] for addr in registry_mod.local_addresses()])
                except Exception:
                    pass
            else:
                raw.append([host, port])
        identity = self._storage.load_identity()
        registry = None
        try:
            reg_store = getattr(self._settings, 'registry_store', None)
            if reg_store is not None:
                reg_store.ensure()
                registry = reg_store.registry
            if registry is None:
                registry = registry_mod.load_registry(self._storage.identity_dir)
        except Exception:
            registry = None
        local = identity.device.public_key if identity is not None else None
        if registry is not None:
            devs = [local] if local is not None else []
            devs.extend(d for m in roster.members for d in m.device_keys
                        if d != local)
            for dev in devs:
                rec = registry.get(dev)
                if rec is not None and (dev == local or getattr(rec, 'tun_hub', False)):
                    raw.extend([list(e) for e in rec.endpoints])
        return _filter_bootstrap_endpoints(raw)
    def _remember_bootstrap(self, endpoints: List[List[Any]]) -> None:
        try:
            peers = list(self._storage.load_manual_peers() or [])
            seen = set()
            for entry in peers:
                try:
                    seen.add((str(entry['host']), int(entry['port'])))
                except Exception:
                    continue
            for host, port in endpoints:
                key = (str(host), int(port))
                if key not in seen:
                    seen.add(key)
                    peers.append({'host': str(host), 'port': int(port), 'name': '', 'device_id': ''})
            self._storage.save_manual_peers(peers)
        except Exception as e:
            log.warning(f'[group-mesh] 写入引导端点失败: {e}')
        _wake_pulse(getattr(self._settings, 'pulse', None) or getattr(self._storage, '_pulse', None))
    def _ensure_identity(self) -> Any:
        identity = self._storage.load_identity()
        if identity is not None:
            return identity
        created = self.init_identity()
        return self._storage.load_identity() if created.get('success') else None
    def _notify(self, name: str) -> None:
        callback = getattr(self, name, None)
        if callable(callback):
            try:
                callback()
            except Exception as e:
                log.warning(f'[group-mesh] 回调 {name} 失败: {e}')
    def init_identity(self, opts: Any = None, name: str = '') -> Dict[str, Any]:
        options = self._rules.opts(opts)
        principal_name = (options.get('name') or name or self._settings.setting('principal_name')
                          or socket.gethostname() or 'cubby')
        try:
            identity = Identity.init(self._storage.identity_dir, principal_name,
                                     socket.gethostname())
        except RecordError as e:
            return {'success': False, 'error': str(e)}
        return {'success': True, 'identity': {
            'name': identity.principal.name, 'id': identity.principal.id, 'device_id': identity.device.id}}
    def create_group(self, opts: Any = None, group: str = '') -> Dict[str, Any]:
        options = self._rules.opts(opts)
        identity = self._ensure_identity()
        if identity is None:
            return {'success': False, 'error': '无法自动初始化身份'}
        if self._storage.load_roster() is not None:
            return {'success': False, 'error': '本机已有团体名单。删除 roster.json 才能重建（会丢掉当前名单链）'}
        group_name = options.get('group') or group or self._settings.setting('group_name') or 'cubby-group'
        try:
            roster = founding_roster(
                group_name, identity.principal, [identity.device.public_key],
                ttl_seconds=int(self._settings.setting('ttl_days', 180)) * 86400)
            dev_b64 = cp.b64(identity.device.public_key)
            entry = roster.members[0]
            entry.device_vips[dev_b64] = assign_next_vip(roster)
            entry.device_wg_keys[dev_b64] = cp.b64(identity.device.wg_public)
            roster.sign(identity.principal.private_key)
        except (RecordError, ValueError) as e:
            return {'success': False, 'error': str(e)}
        self._storage.save_roster(roster)
        invite = self.invite_string(roster, self._collect_endpoints(roster))
        return {'success': True, 'group': roster.group, 'version': roster.version, 'invite': invite}
    def join_group(self, opts: Any = None, invite: str = '',
                   replace: bool = False) -> Dict[str, Any]:
        options = self._rules.opts(opts)
        identity = self._ensure_identity()
        if identity is None:
            return {'success': False, 'error': '无法自动初始化身份'}
        text = str(options.get('invite') or invite or '').strip()
        bootstrap: List[List[Any]] = []
        try:
            if text.startswith('gm1:'):
                raw = base64.urlsafe_b64decode(text[4:].encode('ascii'))
                roster = Roster.from_dict(json.loads(raw.decode('utf-8')))
            elif text.startswith('gm2:'):
                raw = base64.urlsafe_b64decode(text[4:].encode('ascii'))
                payload = json.loads(raw.decode('utf-8'))
                if (not isinstance(payload, dict)
                        or isinstance(payload.get('v'), bool)
                        or payload.get('v') != 2):
                    raise ValueError('不支持的邀请码版本')
                roster_data = payload.get('roster')
                if not isinstance(roster_data, dict):
                    raise ValueError('邀请码缺少名单')
                roster = Roster.from_dict(roster_data)
                boot = payload.get('bootstrap')
                if isinstance(boot, dict):
                    bootstrap = _filter_bootstrap_endpoints(boot.get('endpoints') or [], True)
            else:
                return {'success': False, 'error': '邀请串必须以 gm1: 或 gm2: 开头'}
        except Exception as e:
            return {'success': False, 'error': f'邀请串解析失败: {e}'}
        current = self._storage.load_roster()
        raw_replace = options.get('replace', replace)
        replace_flag = (raw_replace.strip().lower() in ('1', 'true', 'yes', 'on')
                        if isinstance(raw_replace, str) else bool(raw_replace))
        if (current is not None and (roster.group != current.group
                                     or roster.owner_key != current.owner_key)):
            if not replace_flag:
                return {'success': False, 'code': 'already_in_group',
                        'current_group': current.group, 'target_group': roster.group,
                        'error': (f'本机当前已在团体「{current.group}」中，'
                                  '请先退出当前团体，或勾选“退出原团体并加入新团体”')}
            self.leave_group()
            current = None
        try:
            roster.accepts(current)
        except RecordError as e:
            hint = ''
            if current is not None and roster.version <= current.version:
                hint = f'（本机已是 v{current.version}，拿到的邀请串是 v{roster.version}）'
            return {'success': False, 'error': f'名单未被接受: {e}{hint}'}
        previous_version = current.version if current is not None else None
        self._storage.save_roster(roster)
        if bootstrap:
            self._remember_bootstrap(bootstrap)
        identity = self._storage.load_identity() or identity
        entry = roster.entry_of(identity.principal.public_key)
        self._notify('_on_topology_changed')
        if entry is None and bootstrap and callable(self._on_join_pending):
            try:
                self._on_join_pending(bootstrap, identity)
            except Exception as e:
                log.warning(f'[group-mesh] 启动入团申请失败: {e}')
        warning = (None if entry is not None else
                   '本主体还不在名单里，已向群主发送入团申请；群主同意后会自动同步。')
        return {'success': True, 'updated': previous_version is not None,
                'previous_version': previous_version, 'group': roster.group,
                'version': roster.version, 'role': roster.role_of(identity.principal.public_key),
                'in_roster': entry is not None, 'warning': warning}
    @staticmethod
    def invite_string(roster: Roster, endpoints: Any = None) -> str:
        bootstrap = _filter_bootstrap_endpoints(endpoints or [])[:8]
        if bootstrap:
            payload = {'v': 2, 'roster': roster.to_dict(),
                       'bootstrap': {'endpoints': bootstrap}}
            raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            return 'gm2:' + base64.urlsafe_b64encode(raw).decode('ascii')
        raw = json.dumps(roster.to_dict(), separators=(',', ':'), sort_keys=True).encode('utf-8')
        return 'gm1:' + base64.urlsafe_b64encode(raw).decode('ascii')
    def get_invite(self) -> Dict[str, Any]:
        roster = self._storage.load_roster()
        if roster is None:
            return {'success': False, 'error': '本机没有团体名单'}
        return {'success': True, 'group': roster.group, 'version': roster.version,
                'invite': self.invite_string(roster, self._collect_endpoints(roster))}
    def leave_group(self) -> Dict[str, Any]:
        if callable(self._on_leave):
            try:
                self._on_leave()
            except Exception as e:
                log.warning(f'[group-mesh] 退出团体回调失败（继续清理）: {e}')
        identity_dir = self._storage.identity_dir
        for name in ('roster.json', 'roster-history.json', 'registry.json',
                     'state.json', 'shares.json', 'share_roots.json'):
            try:
                (identity_dir / name).unlink()
            except OSError:
                pass
        if hasattr(self._storage, '_roster_history_store'):
            self._storage._roster_history_store = None
        return {'success': True, 'left': True}
    def get_device_keys(self) -> Dict[str, Any]:
        identity = self._storage.load_identity()
        if identity is None:
            return {'success': False, 'error': '尚未创建身份'}
        return {'success': True,
                'principal': base64.b64encode(identity.principal.public_key).decode('ascii'),
                'device': base64.b64encode(identity.device.public_key).decode('ascii'),
                'wg_public': cp.b64(identity.device.wg_public),
                'card': encode_device_card(identity), 'name': identity.principal.name}
    def add_member(self, opts: Any = None, principal: str = '', device: str = '',
                   name: str = '', wg_public: str = '', card: str = '') -> Dict[str, Any]:
        options = self._rules.opts(opts)
        principal = str(options.get('principal') or principal or '')
        device = str(options.get('device') or device or '')
        name = str(options.get('name') or name or '')
        wg_public = str(options.get('wg_public') or wg_public or '').strip()
        card_text = str(options.get('card') or card or '').strip()
        identity = self._storage.load_identity()
        roster = self._storage.load_roster()
        if identity is None or roster is None:
            return {'success': False, 'error': '需要先创建身份与团体'}
        if card_text:
            try:
                card_data = decode_device_card(card_text)
            except RecordError as e:
                return {'success': False, 'error': f'设备名片解析失败: {e}'}
            principal = principal or card_data['principal']
            device = device or card_data['device']
            wg_public = wg_public or card_data['wg_public']
            name = name or card_data['name']
        try:
            principal_key = _b64_32(principal)
            device_keys = [_b64_32(device)] if device.strip() else []
        except Exception as e:
            return {'success': False, 'error': f'公钥解析失败: {e}'}
        try:
            wg_key_b64 = cp.b64(_b64_32(wg_public)) if wg_public else ''
        except Exception:
            wg_key_b64 = ''
        members = [RosterEntry(m.name, m.principal_key, list(m.device_keys),
                               dict(m.device_vips), dict(m.device_wg_keys))
                   for m in roster.members]
        def snapshot() -> Roster:
            return Roster(group=roster.group, version=roster.version, prev=roster.prev,
                          expires=roster.expires, owner_key=roster.owner_key,
                          admin_keys=list(roster.admin_keys), members=members)
        existing = next((m for m in members if m.principal_key == principal_key), None)
        if existing is not None:
            added = [k for k in device_keys if k not in existing.device_keys]
            if not added:
                return {'success': False, 'error': '该主体与其设备都已在名单里'}
            existing.device_keys.extend(added)
            target, new_devices, action = existing, added, f'补登记 {len(added)} 台设备'
        else:
            target = RosterEntry(name or principal_key[:8].hex(), principal_key, device_keys)
            members.append(target)
            new_devices, action = device_keys, '新增成员'
        assigned_vip = None
        for dev_key in new_devices:
            dev_b64 = cp.b64(dev_key)
            if dev_b64 not in target.device_vips:
                target.device_vips[dev_b64] = assign_next_vip(snapshot())
            if wg_key_b64:
                target.device_wg_keys[dev_b64] = wg_key_b64
            assigned_vip = target.device_vips.get(dev_b64)
        candidate = next_roster(
            roster, group=roster.group, owner_key=roster.owner_key,
            members=members, admin_keys=list(roster.admin_keys),
            ttl_seconds=int(self._settings.setting('ttl_days', 180)) * 86400)
        candidate.sign(identity.principal.private_key)
        try:
            candidate.accepts(roster)
        except RecordError as e:
            return {'success': False, 'error': f'你的角色无权做这次改动: {e}'}
        self._storage.save_roster(candidate)
        self._notify('_on_topology_changed')
        invite = self.invite_string(candidate, self._collect_endpoints(candidate))
        return {'success': True, 'action': action, 'version': candidate.version,
                'invite': invite, 'virtual_ip': assigned_vip}
