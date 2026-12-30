"""身份与团体名单：创建身份、创建 / 加入团体、邀请串、成员增减。

状态自持：无。所有落盘都走 `Storage`（它同时负责把名单并入历史并唤醒后台同步），
路径与设置从构造参数来。
"""

from __future__ import annotations

import base64
import json
import logging
import socket
from typing import Any, Dict

from shell.backend.ports import SettingsPort
from shell.groupmesh import crypto_prims as cp
from shell.groupmesh.identity import Identity
from shell.groupmesh.records import RecordError
from shell.groupmesh.roster import Roster, RosterEntry, founding_roster, next_roster
from shell.groupmesh.tun_config import assign_next_vip

log = logging.getLogger(__name__)


def encode_device_card(identity: Identity) -> str:
    payload = {
        'v': 1,
        'name': identity.principal.name,
        'principal': cp.b64(identity.principal.public_key),
        'device': cp.b64(identity.device.public_key),
        'wg_public': cp.b64(identity.device.wg_public),
    }
    raw = json.dumps(payload, ensure_ascii=False,
                     separators=(',', ':')).encode('utf-8')
    return 'gmcard1:' + base64.urlsafe_b64encode(raw).decode('ascii')


def decode_device_card(text: str) -> Dict[str, str]:
    raw_text = str(text or '').strip()
    if not raw_text.startswith('gmcard1:'):
        raise RecordError('设备名片必须以 gmcard1: 开头')
    try:
        token = raw_text[len('gmcard1:'):].strip()
        raw = base64.b64decode(token.encode('ascii'), altchars=b'-_',
                               validate=True)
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
            decoded = cp.b64d(value)
        except cp.CryptoError as e:
            raise RecordError(f'设备名片字段 {name} 的 base64 非法: {e}') from e
        if len(decoded) != 32:
            raise RecordError(f'设备名片字段 {name} 长度应为 32，实际 {len(decoded)}')
        return cp.b64(decoded)

    name = payload.get('name', '')
    if not isinstance(name, str):
        raise RecordError('设备名片字段 name 必须是字符串')
    return {
        'name': name,
        'principal': field('principal', required=True),
        'device': field('device', required=True),
        'wg_public': field('wg_public'),
    }


class Group:
    def __init__(self, storage: Any, settings: SettingsPort, rules: Any,
                 on_leave: Any = None, on_topology_changed: Any = None,
                 on_group_ready: Any = None) -> None:
        self._storage = storage
        self._settings = settings
        self._rules = rules
        self._on_leave = on_leave
        self._on_topology_changed = on_topology_changed
        self._on_group_ready = on_group_ready

    def _notify_group_ready(self) -> None:
        callback = self._on_group_ready
        if callable(callback):
            try:
                callback()
            except Exception as e:
                log.warning(f'[group-mesh] 入团后回调失败: {e}')

    def _notify_topology_changed(self) -> None:
        callback = self._on_topology_changed
        if callable(callback):
            try:
                callback()
            except Exception as e:
                log.warning(f'[group-mesh] 拓扑变更回调失败: {e}')

    # ── 身份与团体 ────────────────────────────────────────────────────────
    #
    # 下面这些公开 API 统一接受 `(opts: dict)` 或逐个位置参数两种调用形态，
    # 见 `MeshRules.opts()` 的说明。

    def init_identity(self, opts: Any = None, name: str = '') -> Dict[str, Any]:
        """创建本机身份（主体 + 首台设备）。身份已存在时拒绝覆盖。"""
        options = self._rules.opts(opts)
        principal_name = (options.get('name') or name or self._settings.setting('principal_name') or
                          socket.gethostname() or 'cubby')
        try:
            identity = Identity.init(self._storage.identity_dir, principal_name,
                                     socket.gethostname())
        except RecordError as e:
            return {'success': False, 'error': str(e)}
        return {'success': True, 'identity': {'name': identity.principal.name,
                                              'id': identity.principal.id,
                                              'device_id': identity.device.id}}

    def create_group(self, opts: Any = None, group: str = '') -> Dict[str, Any]:
        """创建团体：调用方成为群主，创始名单里只有自己的一台设备。"""
        options = self._rules.opts(opts)
        identity = self._storage.load_identity()
        if identity is None:
            return {'success': False, 'error': '尚未创建身份，请先初始化身份'}
        if self._storage.load_roster() is not None:
            return {'success': False,
                    'error': '本机已有团体名单。删除 roster.json 才能重建（会丢掉当前名单链）'}
        group_name = (options.get('group') or group or self._settings.setting('group_name')
                      or 'cubby-group')
        try:
            roster = founding_roster(group_name, identity.principal,
                                     [identity.device.public_key],
                                     ttl_seconds=int(self._settings.setting('ttl_days', 180)) * 86400)
            dev_b64 = cp.b64(identity.device.public_key)
            entry = roster.members[0]
            entry.device_vips[dev_b64] = assign_next_vip(roster)
            entry.device_wg_keys[dev_b64] = cp.b64(identity.device.wg_public)
            roster.sign(identity.principal.private_key)
        except (RecordError, ValueError) as e:
            return {'success': False, 'error': str(e)}

        # 走 `Storage.save_roster` 而不是直接写文件：它同时把名单并入历史 ——
        # 少了那一步，本机就"不认得"自己签发过的旧版本，落后多版的设备会被准入
        # 判定挡住（见 roster_history.py）。
        self._storage.save_roster(roster)
        self._notify_group_ready()
        return {'success': True, 'group': roster.group, 'version': roster.version,
                'invite': self.invite_string(roster)}

    def join_group(self, opts: Any = None, invite: str = '',
                   replace: bool = False) -> Dict[str, Any]:
        """用带外收到的邀请串加入团体，**或把本机名单更新到更高版本**。

        两种情形走同一条路径，因为验证规则是同一套：

        * 本机没有名单 → 规则 6：直接信任带外分发的创始名单；
        * 本机已有名单 → 规则 1/2 要求 `version` 前进且 `prev` 指向当前名单哈希，
          因此**只有直接后继会被接受**（乱序或伪造的名单会被拒）。

        为什么必须有"更新"这条路：群主加人后签发的是新名单，而名单靠**带外分发**
        （邀请串）。如果成员端只有一个"加入"入口、加入后再无入口，成员就会永远停在
        旧名单上 —— 表现是"我已被加进名单却连不上任何人"，且各方看到的成员表不一致。
        """
        options = self._rules.opts(opts)
        if self._storage.load_identity() is None:
            return {'success': False, 'error': '尚未创建身份，请先初始化身份'}
        text = str(options.get('invite') or invite or '').strip()
        if not text.startswith('gm1:'):
            return {'success': False, 'error': '邀请串必须以 gm1: 开头'}
        try:
            payload = base64.urlsafe_b64decode(text[4:].encode('ascii'))
            roster = Roster.from_dict(json.loads(payload.decode('utf-8')))
        except Exception as e:
            return {'success': False, 'error': f'邀请串解析失败: {e}'}

        current = self._storage.load_roster()
        raw_replace = options.get('replace', replace)
        if isinstance(raw_replace, str):
            replace_flag = raw_replace.strip().lower() in ('1', 'true', 'yes', 'on')
        else:
            replace_flag = bool(raw_replace)
        if (current is not None
                and (roster.group != current.group
                     or roster.owner_key != current.owner_key)):
            if not replace_flag:
                return {
                    'success': False,
                    'code': 'already_in_group',
                    'current_group': current.group,
                    'target_group': roster.group,
                    'error': (f'本机当前已在团体「{current.group}」中，'
                              '请先退出当前团体，或勾选“退出原团体并加入新团体”'),
                }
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
        # 走 `Storage.save_roster`：同时并入名单历史（每收到新版本都留下，
        # 否则本机不认得自己曾经持有的旧版本）
        self._storage.save_roster(roster)
        identity = self._storage.load_identity()
        entry = roster.entry_of(identity.principal.public_key)
        self._notify_topology_changed()
        self._notify_group_ready()
        return {'success': True,
                'updated': previous_version is not None,
                'previous_version': previous_version,
                'group': roster.group,
                'version': roster.version,
                'role': roster.role_of(identity.principal.public_key),
                'in_roster': entry is not None,
                'warning': None if entry is not None else
                           '本主体还不在名单里，其他成员不会接受你的连接。'
                           '请把设备公钥交给群主执行 roster add。'}

    @staticmethod
    def invite_string(roster: Roster) -> str:
        raw = json.dumps(roster.to_dict(), separators=(',', ':'), sort_keys=True).encode('utf-8')
        return 'gm1:' + base64.urlsafe_b64encode(raw).decode('ascii')

    def get_invite(self) -> Dict[str, Any]:
        """导出当前名单的邀请串（群主分发给成员用）。"""
        roster = self._storage.load_roster()
        if roster is None:
            return {'success': False, 'error': '本机没有团体名单'}
        return {'success': True, 'invite': self.invite_string(roster),
                'group': roster.group, 'version': roster.version}

    def leave_group(self) -> Dict[str, Any]:
        """退出当前团体：保留本机身份，清理名单/历史/注册表与共享声明。"""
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
            except FileNotFoundError:
                pass
            except OSError as e:
                log.warning(f'[group-mesh] 删除 {name} 失败: {e}')
        if hasattr(self._storage, '_roster_history_store'):
            try:
                self._storage._roster_history_store = None
            except Exception:
                pass
        return {'success': True, 'left': True}

    def get_device_keys(self) -> Dict[str, Any]:
        """给群主登记用的本机公钥（主体 + 设备）。"""
        identity = self._storage.load_identity()
        if identity is None:
            return {'success': False, 'error': '尚未创建身份'}
        return {'success': True,
                'principal': base64.b64encode(identity.principal.public_key).decode('ascii'),
                'device': base64.b64encode(identity.device.public_key).decode('ascii'),
                'wg_public': cp.b64(identity.device.wg_public),
                'card': encode_device_card(identity),
                'name': identity.principal.name}

    def add_member(self, opts: Any = None, principal: str = '', device: str = '',
                   name: str = '', wg_public: str = '', card: str = '') -> Dict[str, Any]:
        """群主/管理员把一名主体（及其设备）加入名单。

        权限由内核的 `Roster.accepts()` 在签名后复核：管理员改群主或改管理员
        集合都会被拒绝，因此这里不需要（也不应该）在插件层重写一套角色判断。
        """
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
            if not name:
                name = card_data['name']

        def decode(value: str, field: str) -> bytes:
            raw = base64.b64decode((value or '').strip(), validate=True)
            if len(raw) != 32:
                raise ValueError(f'{field} 必须是 32 字节公钥的 base64')
            return raw

        try:
            principal_key = decode(principal, '主体公钥')
            device_keys = [decode(device, '设备公钥')] if device.strip() else []
        except Exception as e:
            return {'success': False, 'error': f'公钥解析失败: {e}'}

        wg_key_b64 = ''
        if wg_public:
            try:
                raw_wg = base64.b64decode(wg_public, validate=True)
                if len(raw_wg) == 32:
                    wg_key_b64 = cp.b64(raw_wg)
            except Exception:
                wg_key_b64 = ''

        members = [RosterEntry(m.name, m.principal_key, list(m.device_keys),
                               dict(m.device_vips), dict(m.device_wg_keys))
                   for m in roster.members]

        def create_snapshot() -> Roster:
            return Roster(group=roster.group, version=roster.version,
                          prev=roster.prev, expires=roster.expires,
                          owner_key=roster.owner_key,
                          admin_keys=list(roster.admin_keys),
                          members=members)

        existing = next((m for m in members if m.principal_key == principal_key), None)
        if existing is not None:
            added = [k for k in device_keys if k not in existing.device_keys]
            if not added:
                return {'success': False, 'error': '该主体与其设备都已在名单里'}
            existing.device_keys.extend(added)
            target = existing
            new_devices = added
            action = f'补登记 {len(added)} 台设备'
        else:
            target = RosterEntry(name or principal_key[:8].hex(), principal_key, device_keys)
            members.append(target)
            new_devices = device_keys
            action = '新增成员'

        assigned_vip = None
        for dev_key in new_devices:
            dev_b64 = cp.b64(dev_key)
            if dev_b64 not in target.device_vips:
                target.device_vips[dev_b64] = assign_next_vip(create_snapshot())
            if wg_key_b64:
                target.device_wg_keys[dev_b64] = wg_key_b64
            assigned_vip = target.device_vips.get(dev_b64)

        candidate = next_roster(roster, group=roster.group, owner_key=roster.owner_key,
                                members=members, admin_keys=list(roster.admin_keys),
                                ttl_seconds=int(self._settings.setting('ttl_days', 180)) * 86400)
        candidate.sign(identity.principal.private_key)
        try:
            candidate.accepts(roster)
        except RecordError as e:
            return {'success': False, 'error': f'你的角色无权做这次改动: {e}'}

        # 走 `Storage.save_roster` 而不是直接写文件：它同时把新名单并入历史，
        # 本机才"认得"自己签发过的每一版（落后多版的设备靠它通过准入判定）
        self._storage.save_roster(candidate)
        self._notify_topology_changed()
        return {'success': True, 'action': action, 'version': candidate.version,
                'invite': self.invite_string(candidate),
                'virtual_ip': assigned_vip}
