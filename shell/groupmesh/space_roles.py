"""Signed space governance role definitions and member role assignments.

Permission-bearing roles are defined only by the channel owner in SpacePolicy.
Member assignments live in SpaceRoster, so removing a member clears assignments in
the same signed roster commit. Display roles always carry an empty permission set.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Set

from .agent_bridge import MeshError

VALID_ADMIN_PERMS = frozenset({
    'announcement',
    'approve_join',
    'reject_join',
    'remove_member',
    'issue_auto_invite',
    'manage_channels',
    'manage_network',
})
PERMISSION_LABELS: Dict[str, str] = {
    'announcement': '修改公告',
    'approve_join': '批准入团',
    'reject_join': '拒绝入团',
    'issue_auto_invite': '签发免审邀请',
    'remove_member': '移出成员',
    'manage_channels': '管理频道',
    'manage_network': '管理空间局域网发现',
}

OWNER_ROLE_ID = 'owner'
MEMBER_ROLE_ID = 'member'
SYSTEM_BASELINE_ROLE_IDS = frozenset({OWNER_ROLE_ID, MEMBER_ROLE_ID})
SYSTEM_BASELINE_DEFAULTS: Dict[str, Dict[str, Any]] = {
    OWNER_ROLE_ID: {
        'role_id': OWNER_ROLE_ID,
        'name': '频道主',
        'kind': 'display',
        'permissions': [],
        'color': '#22d3ee',
        'icon': '👑',
        'position': 0,
    },
    MEMBER_ROLE_ID: {
        'role_id': MEMBER_ROLE_ID,
        'name': '普通成员',
        'kind': 'display',
        'permissions': [],
        'color': '#94a3b8',
        'icon': '',
        'position': 9999,
    },
}

ADMIN_ROLE_ID = 'admin'
SENIOR_ADMIN_ROLE_ID = 'senior_admin'
ROLE_ID_RE = re.compile(r'^(?:owner|member|admin|senior_admin|role_[0-9a-f]{8})$')
ASSIGNABLE_ROLE_ID_RE = re.compile(r'^(?:admin|senior_admin|role_[0-9a-f]{8})$')
COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
MAX_ROLES = 64
MAX_ROLE_NAME_LEN = 32
MAX_ROLE_ICON_LEN = 8
MAX_ROLE_ASSIGNMENTS = 1024
MAX_ROLES_PER_MEMBER = 32
MAX_ROLE_IDS_PER_MEMBER = 32

# Both presets are ordinary owner-editable definitions. The owner is implicit and
# never needs a permission role; the member baseline is implicit and not assignable.
DEFAULT_ROLE_DEFINITIONS: List[Dict[str, Any]] = [
    {
        'role_id': ADMIN_ROLE_ID,
        'name': '管理员',
        'kind': 'permission',
        'permissions': ['announcement', 'approve_join', 'issue_auto_invite', 'reject_join'],
        'color': '#f59e0b',
        'icon': '🛡️',
        'position': 10,
    },
    {
        'role_id': SENIOR_ADMIN_ROLE_ID,
        'name': '高级管理员',
        'kind': 'permission',
        'permissions': [
            'announcement',
            'approve_join',
            'issue_auto_invite',
            'manage_channels',
            'manage_network',
            'reject_join',
            'remove_member',
        ],
        'color': '#fb7185',
        'icon': '⭐',
        'position': 20,
    },
]


def default_space_roles() -> List[Dict[str, Any]]:
    return [
        {**role, 'permissions': list(role['permissions'])}
        for role in DEFAULT_ROLE_DEFINITIONS
    ]


def _strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_role_id(role_id: Any) -> str:
    if not isinstance(role_id, str) or not ROLE_ID_RE.fullmatch(role_id):
        raise MeshError('bad_request', '身份标识必须是 owner / member / admin / senior_admin / role_<8位小写十六进制>')
    return role_id


def normalize_role_definition(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise MeshError('bad_request', '身份定义必须是对象')
    role_id = _validate_role_id(raw.get('role_id'))
    name = raw.get('name')
    if not isinstance(name, str):
        raise MeshError('bad_request', '身份名称必须是字符串')
    clean_name = name.strip()
    if not (1 <= len(clean_name) <= MAX_ROLE_NAME_LEN):
        raise MeshError('bad_request', '身份名称长度需为 1~32 个字符')
    kind = raw.get('kind')
    if kind not in ('permission', 'display'):
        raise MeshError('bad_request', '身份类型必须是 permission 或 display')
    raw_perms = raw.get('permissions')
    if not isinstance(raw_perms, list):
        raise MeshError('bad_request', '身份权限必须是数组')
    perms: List[str] = []
    for perm in raw_perms:
        if not isinstance(perm, str) or perm not in VALID_ADMIN_PERMS:
            raise MeshError('bad_request', f'未知身份权限: {perm!r}')
        if perm in perms:
            raise MeshError('bad_request', f'身份权限重复: {perm}')
        perms.append(perm)
    perms.sort()
    if role_id in SYSTEM_BASELINE_ROLE_IDS:
        if kind != 'display':
            raise MeshError('bad_request', '系统基线身份仅允许修改显示外观')
        if perms:
            raise MeshError('bad_request', '系统基线身份不能携带自定义权限列表')
    if kind == 'display' and perms:
        raise MeshError('bad_request', '展示标签不能携带权限')
    if kind == 'permission' and not perms:
        raise MeshError('bad_request', '权限身份至少需要一项权限')
    color = raw.get('color')
    if not isinstance(color, str) or (color and not COLOR_RE.fullmatch(color)):
        raise MeshError('bad_request', '身份颜色必须为空串或 #rrggbb')
    icon = raw.get('icon')
    if not isinstance(icon, str) or len(icon) > MAX_ROLE_ICON_LEN:
        raise MeshError('bad_request', '身份图标最多 8 个字符')
    position = raw.get('position')
    if role_id == OWNER_ROLE_ID:
        clean_position = 0
    elif role_id == MEMBER_ROLE_ID:
        clean_position = 9999
    else:
        clean_position = int(position) if isinstance(position, int) and not isinstance(position, bool) else -1
        if clean_position < 0:
            raise MeshError('bad_request', '身份排序位置必须是非负整数')
    return {
        'role_id': role_id,
        'name': clean_name,
        'kind': kind,
        'permissions': perms,
        'color': color,
        'icon': icon,
        'position': clean_position,
    }


def normalize_role_definitions(roles: Any) -> List[Dict[str, Any]]:
    if not isinstance(roles, list):
        raise MeshError('bad_request', '身份定义必须是数组')
    if len(roles) > MAX_ROLES:
        raise MeshError('bad_request', f'身份定义最多 {MAX_ROLES} 项')
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for raw in roles:
        role = normalize_role_definition(raw)
        if role['role_id'] in seen:
            raise MeshError('bad_request', f'身份标识重复: {role["role_id"]}')
        seen.add(role['role_id'])
        out.append(role)
    return out


def role_definitions_by_id(policy: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    roles = policy.get('roles')
    if not isinstance(roles, list):
        raise MeshError('bad_request', '策略缺少身份定义')
    return {str(role['role_id']): role for role in roles if isinstance(role, dict)}


def normalize_role_assignments(
    assignments: Any,
    *,
    roles: Dict[str, Dict[str, Any]],
    member_accounts: Set[str],
    owner_account: str,
) -> List[Dict[str, Any]]:
    if not isinstance(assignments, list):
        raise MeshError('bad_request', '成员身份分配必须是数组')
    if len(assignments) > MAX_ROLE_ASSIGNMENTS:
        raise MeshError('bad_request', f'成员身份分配最多 {MAX_ROLE_ASSIGNMENTS} 项')
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for entry in assignments:
        if not isinstance(entry, dict) or set(entry.keys()) != {'account_pub', 'role_ids'}:
            raise MeshError('bad_request', '成员身份分配条目格式非法')
        acct = entry.get('account_pub')
        if not isinstance(acct, str) or not acct or acct in seen:
            raise MeshError('bad_request', '成员身份分配存在空账号或重复账号')
        if acct not in member_accounts:
            raise MeshError('bad_request', '身份分配只能指向当前空间成员')
        seen.add(acct)
        raw_ids = entry.get('role_ids')
        if not isinstance(raw_ids, list) or not raw_ids:
            raise MeshError('bad_request', '成员身份分配必须包含至少一个身份')
        if len(raw_ids) > MAX_ROLE_IDS_PER_MEMBER:
            raise MeshError('bad_request', f'单成员最多分配 {MAX_ROLE_IDS_PER_MEMBER} 个身份')
        ids: List[str] = []
        for rid in raw_ids:
            if not isinstance(rid, str) or rid not in roles:
                raise MeshError('bad_request', f'身份不存在: {rid!r}')
            if rid in SYSTEM_BASELINE_ROLE_IDS:
                raise MeshError('bad_request', '系统基线身份不可手动分配')
            if rid in ids:
                raise MeshError('bad_request', f'成员身份重复: {rid}')
            if rid not in ids:
                ids.append(rid)
        ids.sort()
        if acct == owner_account:
            for rid in ids:
                if roles[rid]['kind'] != 'display':
                    raise MeshError('bad_request', '频道主只能佩戴展示标签，不能分配权限身份')
        out.append({'account_pub': acct, 'role_ids': ids})
    out.sort(key=lambda item: item['account_pub'])
    return out


def assignments_to_map(assignments: Iterable[Dict[str, Any]]) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for entry in assignments:
        if isinstance(entry, dict):
            acct = str(entry.get('account_pub') or '')
            ids = entry.get('role_ids')
            if acct and isinstance(ids, list):
                out[acct] = [str(rid) for rid in ids if isinstance(rid, str)]
    return out


def admin_perms_from_roles(
    policy: Dict[str, Any],
    assignments: Iterable[Dict[str, Any]],
) -> Dict[str, Set[str]]:
    roles = role_definitions_by_id(policy)
    out: Dict[str, Set[str]] = {}
    for entry in assignments:
        if not isinstance(entry, dict):
            continue
        acct = str(entry.get('account_pub') or '')
        raw_ids = entry.get('role_ids')
        if not acct or not isinstance(raw_ids, list):
            continue
        perms: Set[str] = set()
        for rid in raw_ids:
            role = roles.get(str(rid))
            if isinstance(role, dict) and role.get('kind') == 'permission':
                perms.update(
                    str(perm) for perm in (role.get('permissions') or [])
                    if str(perm) in VALID_ADMIN_PERMS
                )
        if perms:
            out[acct] = perms
    return out


def permissions_for_account(
    policy: Dict[str, Any],
    roster: Dict[str, Any],
    account_pub: str,
) -> Set[str]:
    if account_pub and account_pub == str(policy.get('owner_account') or ''):
        return set(VALID_ADMIN_PERMS)
    admin_map = admin_perms_from_roles(policy, roster.get('role_assignments') or [])
    return set(admin_map.get(account_pub, set()))
