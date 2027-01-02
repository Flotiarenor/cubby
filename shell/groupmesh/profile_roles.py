"""Mutable account profiles, sha256-cached small avatars, space custom roles/tags, and message reactions."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, TypeGuard

from .agent_bridge import MeshError
from .space_dag import atomic_write_json, now_ts, read_json_or

MAX_AVATAR_BYTES = 64 * 1024
BANNER_MIMES = frozenset({'image/png', 'image/jpeg', 'image/webp'})
MAX_BANNER_BYTES = 512 * 1024
AVATAR_MIMES = frozenset({'image/png', 'image/jpeg', 'image/webp'})
MAX_DISPLAY_NAME_LEN = 40
MAX_BIO_LEN = 200
MAX_ROLE_NAME_LEN = 32
MAX_ROLE_ICON_LEN = 8
MAX_REACTION_EMOJI_LEN = 16
MAX_REACTIONS_PER_MESSAGE = 24
MAX_ACCOUNT_REACTION_MESSAGES = 1000

_SPACE_ID_RE = re.compile(r'^[0-9a-f]{32}$')
_CHANNEL_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_ROLE_ID_RE = re.compile(r'^role_[0-9a-f]{8}$')
_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')

_SYSTEM_ROLE_DEFAULTS: Dict[str, Dict[str, Any]] = {
    'owner': {'name': '群主', 'position': 0},
    'admin': {'name': '管理员', 'position': 1},
    'member': {'name': '成员', 'position': 99},
}
SYSTEM_ROLE_IDS = frozenset(_SYSTEM_ROLE_DEFAULTS)

_LOCKS_GUARD = threading.Lock()
_LOCKS: Dict[str, threading.RLock] = {}


def _is_strict_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def _validate_space_id(space_id: Any) -> str:
    if not isinstance(space_id, str) or not _SPACE_ID_RE.fullmatch(space_id):
        raise MeshError('bad_request', f'非法的 space_id: {space_id!r}')
    return space_id


def _validate_channel_id(channel_id: Any) -> str:
    if not isinstance(channel_id, str) or not _CHANNEL_ID_RE.fullmatch(channel_id):
        raise MeshError('bad_request', f'非法频道标识: {channel_id!r}')
    return channel_id


def _validate_account_pub(account_pub: Any) -> str:
    if not isinstance(account_pub, str) or not account_pub.strip():
        raise MeshError('bad_request', '缺少 account_pub')
    return account_pub.strip()


def _detect_image_mime(data: bytes) -> str:
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return ''


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp: Optional[Path] = None
    with _lock_for(path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f'.{path.name}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp')
            with open(tmp, 'wb') as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            last_error: Optional[OSError] = None
            for attempt in range(9):
                try:
                    os.replace(tmp, path)
                    last_error = None
                    break
                except OSError as exc:
                    if os.name != 'nt' or not (
                        isinstance(exc, PermissionError)
                        or getattr(exc, 'winerror', None) in (5, 32)
                    ):
                        raise
                    last_error = exc
                    if attempt < 8:
                        time.sleep(0.005 * (attempt + 1))
            if last_error is not None:
                raise last_error
        except OSError as exc:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            raise MeshError('storage_error', f'写入存储失败 ({path.name}): {exc}') from exc


def _normalize_role(role_id: str, raw: Any) -> Dict[str, Any]:
    default = _SYSTEM_ROLE_DEFAULTS.get(role_id, {'name': role_id, 'position': 50})
    src: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    raw_name = src.get('name')
    name = raw_name.strip() if isinstance(raw_name, str) else ''
    if not name:
        name = str(default['name'])
    name = name[:MAX_ROLE_NAME_LEN]
    raw_color = src.get('color')
    color = raw_color if isinstance(raw_color, str) else ''
    if color and not _COLOR_RE.fullmatch(color):
        color = ''
    raw_icon = src.get('icon')
    icon = raw_icon if isinstance(raw_icon, str) else ''
    if len(icon) > MAX_ROLE_ICON_LEN:
        icon = icon[:MAX_ROLE_ICON_LEN]
    raw_pos = src.get('position')
    if _is_strict_int(raw_pos) and int(raw_pos) >= 0:
        position = int(raw_pos)
    else:
        position = int(default['position'])
    return {
        'role_id': role_id,
        'name': name,
        'color': color,
        'icon': icon,
        'position': position,
    }


class ProfileRoleStore:
    """Persistent account profiles + cached avatars, space roles/tags, and emoji reactions."""

    def __init__(self, source: Any = None, *, root: Any = None, store: Any = None) -> None:
        if store is not None:
            source = store
        if root is not None:
            source = root
        self.space_store: Any = None
        resolved: Optional[Path] = None
        if isinstance(source, (str, Path)):
            resolved = Path(source)
        elif source is not None:
            inner = getattr(source, 'store', None)
            if inner is not None and hasattr(inner, 'root'):
                self.space_store = inner
                resolved = Path(inner.root)
            elif hasattr(source, 'root'):
                if hasattr(source, 'space_dir') and hasattr(source, 'load_space_snapshot'):
                    self.space_store = source
                resolved = Path(source.root)
        if resolved is None:
            raise MeshError('bad_request', '无法确定 group-mesh 数据根目录')
        self.root = resolved.resolve()

    def require_space_member(self, account_pub: str, space_id: str) -> Dict[str, Any]:
        if not account_pub:
            raise MeshError('account_not_initialized', '请先初始化账号')
        if self.space_store is None:
            raise MeshError('space_not_found', f'空间存储不可用: {space_id}')
        snap = self.space_store.load_space_snapshot(space_id)
        eff = snap.get('effective_roster')
        if not isinstance(eff, dict):
            raise MeshError('space_not_found', f'空间不存在或尚未同步: {space_id}')
        members = eff.get('members') or []
        if not any(
            isinstance(m, dict) and str(m.get('account_pub') or '') == account_pub
            for m in members
        ):
            raise MeshError('policy_permission_denied', '仅空间成员可执行此操作')
        return eff

    def require_space_admin(self, account_pub: str, space_id: str) -> None:
        eff = self.require_space_member(account_pub, space_id)
        if self.space_store is None:
            raise MeshError('space_not_found', f'空间存储不可用: {space_id}')
        snap = self.space_store.load_space_snapshot(space_id)
        policy = snap.get('policy') if isinstance(snap, dict) else None
        policy_map = policy if isinstance(policy, dict) else {}
        owner = str(policy_map.get('owner_account') or eff.get('owner_account') or '')
        if account_pub == owner:
            return
        admins = policy_map.get('admins') or []
        if not any(
            isinstance(a, dict) and str(a.get('account_pub') or '') == account_pub
            for a in admins
        ):
            raise MeshError('policy_permission_denied', '仅群主或管理员可管理空间身份组与标签')

    # ── profiles & small avatars ───────────────────────────────────────────

    @property
    def profiles_path(self) -> Path:
        return self.root / 'profiles.json'

    @property
    def avatars_dir(self) -> Path:
        return self.root / 'avatars'

    @property
    def banners_dir(self) -> Path:
        return self.root / 'banners'

    def _load_profiles(self) -> Dict[str, Dict[str, Any]]:
        raw = read_json_or(self.profiles_path, {})
        src: Any = raw
        if isinstance(raw, dict) and isinstance(raw.get('profiles'), dict):
            src = raw['profiles']
        profiles: Dict[str, Dict[str, Any]] = {}
        if not isinstance(src, dict):
            return profiles
        for acct, item in src.items():
            if not isinstance(acct, str) or not acct or not isinstance(item, dict):
                continue
            display_name = item.get('display_name') if isinstance(item.get('display_name'), str) else ''
            bio = item.get('bio') if isinstance(item.get('bio'), str) else ''
            avatar_sha = item.get('avatar_sha256') if isinstance(item.get('avatar_sha256'), str) else ''
            banner_sha = item.get('banner_sha256') if isinstance(item.get('banner_sha256'), str) else ''
            raw_updated = item.get('updated_at')
            updated_at = int(raw_updated) if _is_strict_int(raw_updated) else 0
            profiles[acct] = {
                'display_name': display_name,
                'bio': bio,
                'avatar_sha256': avatar_sha,
                'banner_sha256': banner_sha,
                'updated_at': updated_at,
            }
        return profiles

    def update_profile(
        self,
        account_pub: str,
        display_name: Any = None,
        bio: Any = None,
        avatar_b64: Any = None,
        avatar_mime: Any = None,
        banner_b64: Any = None,
        banner_mime: Any = None,
    ) -> Dict[str, Any]:
        acct = _validate_account_pub(account_pub)
        path = self.profiles_path
        with _lock_for(path):
            profiles = self._load_profiles()
            current = profiles.get(acct, {
                'display_name': '',
                'bio': '',
                'avatar_sha256': '',
                'banner_sha256': '',
                'updated_at': 0,
            })
            if display_name is not None:
                if not isinstance(display_name, str):
                    raise MeshError('bad_request', 'display_name 必须是字符串')
                clean_name = display_name.strip()
                if not (1 <= len(clean_name) <= MAX_DISPLAY_NAME_LEN):
                    raise MeshError('bad_request', 'display_name 长度需为 1~40 个字符')
            else:
                clean_name = str(current.get('display_name') or '')
            if bio is not None:
                if not isinstance(bio, str):
                    raise MeshError('bad_request', 'bio 必须是字符串')
                if len(bio) > MAX_BIO_LEN:
                    raise MeshError('bad_request', 'bio 不能超过 200 个字符')
                clean_bio = bio
            else:
                clean_bio = str(current.get('bio') or '')
            avatar_sha = str(current.get('avatar_sha256') or '')
            if avatar_b64 is not None:
                if not isinstance(avatar_b64, str):
                    raise MeshError('bad_request', 'avatar_b64 必须是字符串')
                if avatar_b64 == '':
                    avatar_sha = ''
                else:
                    try:
                        raw = base64.b64decode(avatar_b64, validate=True)
                    except Exception as exc:
                        raise MeshError('bad_request', f'avatar_b64 非法: {exc}') from exc
                    if not raw:
                        raise MeshError('bad_request', '头像内容为空')
                    if len(raw) > MAX_AVATAR_BYTES:
                        raise MeshError('size_exceeded', '头像大小不能超过 64 KiB')
                    if not isinstance(avatar_mime, str) or avatar_mime not in AVATAR_MIMES:
                        raise MeshError('bad_request', '头像 MIME 仅支持 image/png / image/jpeg / image/webp')
                    detected = _detect_image_mime(raw)
                    if not detected or detected != avatar_mime:
                        raise MeshError('bad_request', '头像文件魔数与 MIME 不匹配')
                    sha = hashlib.sha256(raw).hexdigest()
                    avatar_path = self.avatars_dir / sha
                    if not avatar_path.is_file():
                        _atomic_write_bytes(avatar_path, raw)
                    meta_path = self.avatars_dir / f'{sha}.json'
                    meta = read_json_or(meta_path, {})
                    if not isinstance(meta, dict) or meta.get('mime') != avatar_mime:
                        atomic_write_json(
                            meta_path,
                            {'sha256': sha, 'mime': avatar_mime, 'size': len(raw)},
                        )
                    avatar_sha = sha
            banner_sha = str(current.get('banner_sha256') or '')
            if banner_b64 is not None:
                if not isinstance(banner_b64, str):
                    raise MeshError('bad_request', 'banner_b64 必须是字符串')
                if banner_b64 == '':
                    banner_sha = ''
                else:
                    try:
                        raw_banner = base64.b64decode(banner_b64, validate=True)
                    except Exception as exc:
                        raise MeshError('bad_request', f'banner_b64 非法: {exc}') from exc
                    if not raw_banner:
                        raise MeshError('bad_request', '横幅图片内容为空')
                    if len(raw_banner) > MAX_BANNER_BYTES:
                        raise MeshError('size_exceeded', '横幅图片大小不能超过 512 KiB')
                    if not isinstance(banner_mime, str) or banner_mime not in BANNER_MIMES:
                        raise MeshError('bad_request', '横幅 MIME 仅支持 image/png / image/jpeg / image/webp')
                    detected_banner = _detect_image_mime(raw_banner)
                    if not detected_banner or detected_banner != banner_mime:
                        raise MeshError('bad_request', '横幅文件魔数与 MIME 不匹配')
                    sha = hashlib.sha256(raw_banner).hexdigest()
                    banner_path = self.banners_dir / sha
                    if not banner_path.is_file():
                        _atomic_write_bytes(banner_path, raw_banner)
                    meta_path = self.banners_dir / f'{sha}.json'
                    meta = read_json_or(meta_path, {})
                    if not isinstance(meta, dict) or meta.get('mime') != banner_mime:
                        atomic_write_json(
                            meta_path,
                            {'sha256': sha, 'mime': banner_mime, 'size': len(raw_banner)},
                        )
                    banner_sha = sha
            profile = {
                'display_name': clean_name,
                'bio': clean_bio,
                'avatar_sha256': avatar_sha,
                'banner_sha256': banner_sha,
                'updated_at': now_ts(),
            }
            profiles[acct] = profile
            atomic_write_json(path, profiles)
        return {'account_pub': acct, **profile}

    def get_avatar(self, avatar_sha256: Any) -> Dict[str, Any]:
        if not isinstance(avatar_sha256, str) or not _HEX64_RE.fullmatch(avatar_sha256):
            raise MeshError('bad_request', 'avatar_sha256 必须是 64 位小写十六进制')
        path = self.avatars_dir / avatar_sha256
        if not path.is_file():
            raise MeshError('not_found', '头像不存在')
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise MeshError('not_found', '头像读取失败') from exc
        meta = read_json_or(self.avatars_dir / f'{avatar_sha256}.json', {})
        mime = str(meta.get('mime') or '') if isinstance(meta, dict) else ''
        if mime not in AVATAR_MIMES:
            mime = _detect_image_mime(data) or 'application/octet-stream'
        return {
            'success': True,
            'avatar_sha256': avatar_sha256,
            'mime': mime,
            'data_b64': base64.b64encode(data).decode('ascii'),
        }

    def get_banner(self, banner_sha256: Any) -> Dict[str, Any]:
        if not isinstance(banner_sha256, str) or not _HEX64_RE.fullmatch(banner_sha256):
            raise MeshError('bad_request', 'banner_sha256 必须是 64 位小写十六进制')
        path = self.banners_dir / banner_sha256
        if not path.is_file():
            raise MeshError('not_found', '横幅图片不存在')
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise MeshError('not_found', '横幅图片读取失败') from exc
        meta = read_json_or(self.banners_dir / f'{banner_sha256}.json', {})
        mime = str(meta.get('mime') or '') if isinstance(meta, dict) else ''
        if mime not in BANNER_MIMES:
            mime = _detect_image_mime(data) or 'application/octet-stream'
        return {
            'success': True,
            'banner_sha256': banner_sha256,
            'mime': mime,
            'data_b64': base64.b64encode(data).decode('ascii'),
        }

    def get_profile_media(
        self, kind: str, sha256: Any = None, fallback_account_pub: str = ''
    ) -> Dict[str, Any]:
        field = f'{kind}_sha256'
        if not sha256:
            profiles = self.get_all_profiles()
            profile = profiles.get(fallback_account_pub, {})
            sha256 = profile.get(field) or ''
        if kind == 'avatar':
            return self.get_avatar(sha256)
        if kind == 'banner':
            return self.get_banner(sha256)
        raise MeshError('bad_request', '不支持的资料媒体类型')

    def get_all_profiles(self) -> Dict[str, Dict[str, Any]]:
        with _lock_for(self.profiles_path):
            profiles = self._load_profiles()
        return {acct: dict(item) for acct, item in profiles.items()}

    def export_self_profile(self, account_pub: str) -> Optional[Dict[str, Any]]:
        acct = _validate_account_pub(account_pub)
        profiles = self.get_all_profiles()
        current = profiles.get(acct)
        if not isinstance(current, dict):
            return None
        payload: Dict[str, Any] = {
            'account_pub': acct,
            'display_name': str(current.get('display_name') or ''),
            'bio': str(current.get('bio') or ''),
            'avatar_sha256': str(current.get('avatar_sha256') or ''),
            'banner_sha256': str(current.get('banner_sha256') or ''),
            'updated_at': int(current.get('updated_at') or 0),
        }
        avatar_sha = payload['avatar_sha256']
        if avatar_sha:
            try:
                avatar = self.get_avatar(avatar_sha)
                payload['avatar'] = {
                    'mime': avatar['mime'],
                    'b64': avatar['data_b64'],
                }
            except MeshError:
                pass
        banner_sha = payload['banner_sha256']
        if banner_sha:
            try:
                banner = self.get_banner(banner_sha)
                payload['banner'] = {
                    'mime': banner['mime'],
                    'b64': banner['data_b64'],
                }
            except MeshError:
                pass
        return payload

    def _store_remote_profile_media(
        self,
        kind: str,
        expected_sha: str,
        media: Any,
        allowed_mimes: frozenset[str],
        max_bytes: int,
    ) -> None:
        if not expected_sha or not isinstance(media, dict):
            return
        b64 = media.get('b64')
        mime = media.get('mime')
        if not isinstance(b64, str) or not b64:
            return
        if not isinstance(mime, str) or mime not in allowed_mimes:
            raise MeshError('bad_request', f'{kind} MIME 非法')
        try:
            raw = base64.b64decode(b64, validate=True)
        except Exception as exc:
            raise MeshError('bad_request', f'{kind} Base64 非法: {exc}') from exc
        if not raw or len(raw) > max_bytes:
            raise MeshError('size_exceeded', f'{kind} 大小超出限制')
        if _detect_image_mime(raw) != mime:
            raise MeshError('bad_request', f'{kind} 文件魔数与 MIME 不匹配')
        if hashlib.sha256(raw).hexdigest() != expected_sha:
            raise MeshError('bad_request', f'{kind} 摘要与声明不一致')
        base_dir = self.avatars_dir if kind == 'avatar' else self.banners_dir
        blob_path = base_dir / expected_sha
        if not blob_path.is_file():
            _atomic_write_bytes(blob_path, raw)
        meta_path = base_dir / f'{expected_sha}.json'
        meta = read_json_or(meta_path, {})
        if not isinstance(meta, dict) or meta.get('mime') != mime:
            atomic_write_json(
                meta_path,
                {'sha256': expected_sha, 'mime': mime, 'size': len(raw)},
            )

    def merge_remote_profile(self, account_pub: str, record: Any) -> bool:
        acct = _validate_account_pub(account_pub)
        if not isinstance(record, dict):
            raise MeshError('bad_request', '资料记录必须是对象')
        claimed = str(record.get('account_pub') or '')
        if claimed and claimed != acct:
            raise MeshError('forbidden', '资料账号与已认证对端不一致')
        raw_name = record.get('display_name', '')
        raw_bio = record.get('bio', '')
        if not isinstance(raw_name, str) or not isinstance(raw_bio, str):
            raise MeshError('bad_request', '资料字段必须是字符串')
        display_name = raw_name.strip()
        if len(display_name) > MAX_DISPLAY_NAME_LEN or len(raw_bio) > MAX_BIO_LEN:
            raise MeshError('bad_request', '资料字段超出长度限制')
        avatar_sha = str(record.get('avatar_sha256') or '')
        banner_sha = str(record.get('banner_sha256') or '')
        if avatar_sha and not _HEX64_RE.fullmatch(avatar_sha):
            raise MeshError('bad_request', 'avatar_sha256 非法')
        if banner_sha and not _HEX64_RE.fullmatch(banner_sha):
            raise MeshError('bad_request', 'banner_sha256 非法')
        self._store_remote_profile_media(
            'avatar', avatar_sha, record.get('avatar'), AVATAR_MIMES, MAX_AVATAR_BYTES
        )
        self._store_remote_profile_media(
            'banner', banner_sha, record.get('banner'), BANNER_MIMES, MAX_BANNER_BYTES
        )
        raw_updated = record.get('updated_at')
        incoming_updated = int(raw_updated) if _is_strict_int(raw_updated) else 0
        path = self.profiles_path
        changed = False
        with _lock_for(path):
            profiles = self._load_profiles()
            existing = profiles.get(acct) or {}
            existing_updated = int(existing.get('updated_at') or 0)
            if incoming_updated < existing_updated:
                return False
            next_profile = {
                'display_name': display_name,
                'bio': raw_bio,
                'avatar_sha256': avatar_sha,
                'banner_sha256': banner_sha,
                'updated_at': incoming_updated,
            }
            if existing != next_profile:
                profiles[acct] = next_profile
                atomic_write_json(path, profiles)
                changed = True
        return changed

    # ── space custom roles / tags ──────────────────────────────────────────

    def _roles_path(self, space_id: Any) -> Path:
        sid = _validate_space_id(space_id)
        return self.root / 'spaces' / sid / 'roles.json'

    def _load_roles_doc(self, space_id: str) -> Dict[str, Any]:
        raw = read_json_or(self._roles_path(space_id), {})
        src = raw if isinstance(raw, dict) else {}
        stored = src.get('roles')
        roles: Dict[str, Dict[str, Any]] = {}
        for rid in _SYSTEM_ROLE_DEFAULTS:
            raw_role = stored.get(rid) if isinstance(stored, dict) else None
            roles[rid] = _normalize_role(rid, raw_role)
        if isinstance(stored, dict):
            for rid, raw_role in stored.items():
                if not isinstance(rid, str) or rid in roles or not _ROLE_ID_RE.fullmatch(rid):
                    continue
                roles[rid] = _normalize_role(rid, raw_role)
        member_roles: Dict[str, List[str]] = {}
        assignments = src.get('member_roles')
        if isinstance(assignments, dict):
            for acct, raw_ids in assignments.items():
                if not isinstance(acct, str) or not acct or not isinstance(raw_ids, list):
                    continue
                cleaned: List[str] = []
                for rid in raw_ids:
                    if (
                        isinstance(rid, str)
                        and rid in roles
                        and rid not in SYSTEM_ROLE_IDS
                        and rid not in cleaned
                    ):
                        cleaned.append(rid)
                if cleaned:
                    member_roles[acct] = cleaned
        return {'version': 1, 'roles': roles, 'member_roles': member_roles}

    def _system_members(self, space_id: str) -> Dict[str, List[str]]:
        empty = {'owner': [], 'admin': [], 'member': []}
        store = self.space_store
        if store is None:
            return empty
        try:
            snap = store.load_space_snapshot(space_id)
        except Exception:
            return empty
        policy = snap.get('policy') if isinstance(snap, dict) else None
        eff = snap.get('effective_roster') if isinstance(snap, dict) else None
        owner = ''
        admins: List[str] = []
        members: List[str] = []
        if isinstance(policy, dict):
            owner = str(policy.get('owner_account') or '')
            raw_admins = policy.get('admins')
            if isinstance(raw_admins, list):
                for item in raw_admins:
                    if isinstance(item, dict) and isinstance(item.get('account_pub'), str):
                        admins.append(item['account_pub'])
        if isinstance(eff, dict) and isinstance(eff.get('members'), list):
            for item in eff['members']:
                if isinstance(item, dict) and isinstance(item.get('account_pub'), str):
                    members.append(item['account_pub'])
        admin_set = sorted({acct for acct in admins if acct and acct != owner})
        member_set = sorted({
            acct for acct in members
            if acct and acct != owner and acct not in admin_set
        })
        return {
            'owner': [owner] if owner else [],
            'admin': admin_set,
            'member': member_set,
        }

    def list_space_roles(self, space_id: str) -> List[Dict[str, Any]]:
        path = self._roles_path(space_id)
        with _lock_for(path):
            doc = self._load_roles_doc(space_id)
        roles: Dict[str, Dict[str, Any]] = doc['roles']
        member_roles: Dict[str, List[str]] = doc['member_roles']
        system_members = self._system_members(space_id)
        custom_members: Dict[str, List[str]] = {
            rid: [] for rid in roles if rid not in SYSTEM_ROLE_IDS
        }
        for acct, rids in member_roles.items():
            for rid in rids:
                if rid in custom_members:
                    custom_members[rid].append(acct)
        out: List[Dict[str, Any]] = []
        for rid, role in roles.items():
            is_system = rid in SYSTEM_ROLE_IDS
            accounts = (
                system_members.get(rid, [])
                if is_system
                else sorted(custom_members.get(rid, []))
            )
            out.append({
                'role_id': rid,
                'name': str(role.get('name') or ''),
                'color': str(role.get('color') or ''),
                'icon': str(role.get('icon') or ''),
                'position': int(role.get('position') or 0),
                'is_system': is_system,
                'member_accounts': accounts,
            })
        out.sort(key=lambda item: (int(item['position']), str(item['role_id'])))
        return out

    def upsert_space_role(
        self,
        space_id: str,
        role_id: Any = None,
        name: Any = None,
        color: Any = None,
        icon: Any = None,
        position: Any = None,
    ) -> Dict[str, Any]:
        path = self._roles_path(space_id)
        if role_id is not None and not isinstance(role_id, str):
            raise MeshError('bad_request', 'role_id 必须是字符串')
        requested_id = role_id.strip() if isinstance(role_id, str) else ''
        if requested_id and requested_id not in SYSTEM_ROLE_IDS and not _ROLE_ID_RE.fullmatch(requested_id):
            raise MeshError('bad_request', '自定义角色 ID 必须为 role_<8位小写十六进制>')
        with _lock_for(path):
            doc = self._load_roles_doc(space_id)
            roles: Dict[str, Dict[str, Any]] = doc['roles']
            rid = requested_id
            existing = roles.get(rid) if rid else None
            if name is None:
                if existing is None:
                    raise MeshError('bad_request', '角色名称不能为空')
                new_name = str(existing.get('name') or '')
            else:
                if not isinstance(name, str):
                    raise MeshError('bad_request', '角色名称必须是字符串')
                clean_name = name.strip()
                if not (1 <= len(clean_name) <= MAX_ROLE_NAME_LEN):
                    raise MeshError('bad_request', '角色名称长度需为 1~32 个字符')
                new_name = clean_name
            if color is None:
                new_color = str(existing.get('color') or '') if existing else ''
            else:
                if not isinstance(color, str):
                    raise MeshError('bad_request', '角色颜色必须是字符串')
                if color != '' and not _COLOR_RE.fullmatch(color):
                    raise MeshError('bad_request', '角色颜色必须为空串或 #rrggbb')
                new_color = color
            if icon is None:
                new_icon = str(existing.get('icon') or '') if existing else ''
            else:
                if not isinstance(icon, str):
                    raise MeshError('bad_request', '角色图标必须是字符串')
                if len(icon) > MAX_ROLE_ICON_LEN:
                    raise MeshError('bad_request', '角色图标最多 8 个字符')
                new_icon = icon
            if position is None:
                new_position = int(existing.get('position') or 0) if existing else 50
            else:
                if not _is_strict_int(position) or int(position) < 0:
                    raise MeshError('bad_request', '角色排序位置必须是非负整数')
                new_position = int(position)
            if not rid:
                rid = f'role_{uuid.uuid4().hex[:8]}'
                while rid in roles:
                    rid = f'role_{uuid.uuid4().hex[:8]}'
            roles[rid] = {
                'role_id': rid,
                'name': new_name,
                'color': new_color,
                'icon': new_icon,
                'position': new_position,
            }
            atomic_write_json(path, doc)
        for item in self.list_space_roles(space_id):
            if item['role_id'] == rid:
                return item
        return {
            'role_id': rid,
            'name': new_name,
            'color': new_color,
            'icon': new_icon,
            'position': new_position,
            'is_system': rid in SYSTEM_ROLE_IDS,
            'member_accounts': [],
        }

    def delete_space_role(self, space_id: str, role_id: Any) -> Dict[str, Any]:
        path = self._roles_path(space_id)
        if not isinstance(role_id, str) or not role_id.strip():
            raise MeshError('bad_request', '缺少 role_id')
        rid = role_id.strip()
        if rid in SYSTEM_ROLE_IDS:
            raise MeshError('bad_request', '系统内置角色不可删除')
        if not _ROLE_ID_RE.fullmatch(rid):
            raise MeshError('bad_request', '非法角色标识')
        with _lock_for(path):
            doc = self._load_roles_doc(space_id)
            roles: Dict[str, Dict[str, Any]] = doc['roles']
            if rid not in roles:
                raise MeshError('not_found', f'角色不存在: {rid}')
            roles.pop(rid, None)
            member_roles: Dict[str, List[str]] = doc['member_roles']
            for acct, rids in list(member_roles.items()):
                kept = [item for item in rids if item != rid]
                if kept:
                    member_roles[acct] = kept
                else:
                    member_roles.pop(acct, None)
            atomic_write_json(path, doc)
        return {
            'success': True,
            'space_id': space_id,
            'role_id': rid,
            'deleted': True,
        }

    def set_member_roles(self, space_id: str, account_pub: Any, role_ids: Any) -> Dict[str, Any]:
        path = self._roles_path(space_id)
        acct = _validate_account_pub(account_pub)
        if not isinstance(role_ids, list):
            raise MeshError('bad_request', 'role_ids 必须是数组')
        cleaned: List[str] = []
        for item in role_ids:
            if not isinstance(item, str) or not item.strip():
                raise MeshError('bad_request', '角色 ID 必须是字符串')
            rid = item.strip()
            if rid not in cleaned:
                cleaned.append(rid)
        with _lock_for(path):
            doc = self._load_roles_doc(space_id)
            roles: Dict[str, Dict[str, Any]] = doc['roles']
            for rid in cleaned:
                if rid in SYSTEM_ROLE_IDS:
                    raise MeshError('bad_request', f'不能分配系统内置角色: {rid}')
                if rid not in roles:
                    raise MeshError('bad_request', f'角色不存在: {rid}')
            member_roles: Dict[str, List[str]] = doc['member_roles']
            if cleaned:
                member_roles[acct] = cleaned
            else:
                member_roles.pop(acct, None)
            atomic_write_json(path, doc)
        return {
            'success': True,
            'space_id': space_id,
            'account_pub': acct,
            'role_ids': list(cleaned),
        }

    # ── message emoji reactions ────────────────────────────────────────────

    def _reactions_path(self, space_id: Any, channel_id: Any) -> Path:
        sid = _validate_space_id(space_id)
        cid = _validate_channel_id(channel_id)
        return self.root / 'spaces' / sid / 'chat' / f'{cid}.reactions.json'

    def _load_reactions(self, path: Path) -> Dict[str, Dict[str, List[str]]]:
        raw = read_json_or(path, {})
        src: Any = raw
        if isinstance(raw, dict) and isinstance(raw.get('messages'), dict):
            src = raw['messages']
        messages: Dict[str, Dict[str, List[str]]] = {}
        if not isinstance(src, dict):
            return messages
        for msg_id, emoji_map in src.items():
            if not isinstance(msg_id, str) or not _HEX64_RE.fullmatch(msg_id):
                continue
            if not isinstance(emoji_map, dict):
                continue
            clean_emojis: Dict[str, List[str]] = {}
            for emoji, reactors in emoji_map.items():
                if not isinstance(emoji, str) or not emoji or len(emoji) > MAX_REACTION_EMOJI_LEN:
                    continue
                if not isinstance(reactors, list):
                    continue
                accounts: List[str] = []
                for acct in reactors:
                    if isinstance(acct, str) and acct and acct not in accounts:
                        accounts.append(acct)
                if accounts:
                    clean_emojis[emoji] = accounts
            if clean_emojis:
                messages[msg_id] = clean_emojis
        return messages

    @staticmethod
    def _save_reactions(path: Path, messages: Dict[str, Dict[str, List[str]]]) -> None:
        atomic_write_json(path, {'version': 1, 'messages': messages})

    @staticmethod
    def _aggregate(msg_map: Dict[str, List[str]], my_account_pub: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for emoji in sorted(msg_map.keys()):
            reactors = list(msg_map.get(emoji) or [])
            if not reactors:
                continue
            out.append({
                'emoji': emoji,
                'count': len(reactors),
                'reacted_by_me': bool(my_account_pub) and my_account_pub in reactors,
                'reactors': reactors,
            })
        return out

    def toggle_reaction(
        self,
        space_id: str,
        channel_id: str,
        msg_id: str,
        account_pub: str,
        emoji: Any,
    ) -> List[Dict[str, Any]]:
        path = self._reactions_path(space_id, channel_id)
        if not isinstance(msg_id, str) or not _HEX64_RE.fullmatch(msg_id):
            raise MeshError('bad_request', 'msg_id 必须是 64 位小写十六进制')
        acct = _validate_account_pub(account_pub)
        if not isinstance(emoji, str):
            raise MeshError('bad_request', 'emoji 必须是字符串')
        clean_emoji = emoji.strip()
        if not (1 <= len(clean_emoji) <= MAX_REACTION_EMOJI_LEN):
            raise MeshError('bad_request', 'emoji 长度需为 1~16 个字符')
        with _lock_for(path):
            messages = self._load_reactions(path)
            msg_map = messages.get(msg_id)
            if not isinstance(msg_map, dict):
                msg_map = {}
            reactors = list(msg_map.get(clean_emoji) or [])
            if acct in reactors:
                reactors = [item for item in reactors if item != acct]
                if reactors:
                    msg_map[clean_emoji] = reactors
                else:
                    msg_map.pop(clean_emoji, None)
            else:
                if clean_emoji not in msg_map and len(msg_map) >= MAX_REACTIONS_PER_MESSAGE:
                    raise MeshError('bad_request', '单条消息最多允许 24 种不同表情回应')
                reactors.append(acct)
                msg_map[clean_emoji] = reactors
            if msg_map:
                messages[msg_id] = msg_map
            else:
                messages.pop(msg_id, None)
            if messages or path.is_file():
                self._save_reactions(path, messages)
            return self._aggregate(msg_map, acct)

    def get_channel_reactions(
        self,
        space_id: str,
        channel_id: str,
        my_account_pub: str = '',
    ) -> Dict[str, List[Dict[str, Any]]]:
        path = self._reactions_path(space_id, channel_id)
        me = my_account_pub if isinstance(my_account_pub, str) else ''
        if not path.is_file():
            return {}
        with _lock_for(path):
            messages = self._load_reactions(path)
        return {
            msg_id: self._aggregate(emoji_map, me)
            for msg_id, emoji_map in messages.items()
            if emoji_map
        }

    def get_account_reactions(
        self,
        space_id: str,
        channel_id: str,
        account_pub: str,
    ) -> Dict[str, List[str]]:
        path = self._reactions_path(space_id, channel_id)
        acct = _validate_account_pub(account_pub)
        if not path.is_file():
            return {}
        with _lock_for(path):
            messages = self._load_reactions(path)
        out: Dict[str, List[str]] = {}
        for msg_id, emoji_map in messages.items():
            emojis = [
                emoji
                for emoji, reactors in emoji_map.items()
                if acct in reactors
            ]
            if emojis:
                out[msg_id] = sorted(emojis)
        return out

    def replace_account_reactions(
        self,
        space_id: str,
        channel_id: str,
        account_pub: str,
        mine: Any,
    ) -> bool:
        path = self._reactions_path(space_id, channel_id)
        acct = _validate_account_pub(account_pub)
        if not isinstance(mine, dict):
            raise MeshError('bad_request', 'mine 必须是对象')
        if len(mine) > MAX_ACCOUNT_REACTION_MESSAGES:
            raise MeshError('bad_request', '表情回应数量超出限制')
        clean: Dict[str, List[str]] = {}
        total = 0
        for msg_id, raw_emojis in mine.items():
            if not isinstance(msg_id, str) or not _HEX64_RE.fullmatch(msg_id):
                raise MeshError('bad_request', 'msg_id 必须是 64 位小写十六进制')
            if not isinstance(raw_emojis, list):
                raise MeshError('bad_request', '表情回应必须是数组')
            emojis: List[str] = []
            for raw_emoji in raw_emojis:
                if not isinstance(raw_emoji, str):
                    raise MeshError('bad_request', 'emoji 必须是字符串')
                clean_emoji = raw_emoji.strip()
                if not (1 <= len(clean_emoji) <= MAX_REACTION_EMOJI_LEN):
                    raise MeshError('bad_request', 'emoji 长度需为 1~16 个字符')
                if clean_emoji not in emojis:
                    emojis.append(clean_emoji)
            if len(emojis) > MAX_REACTIONS_PER_MESSAGE:
                raise MeshError('bad_request', '单条消息最多允许 24 种不同表情回应')
            total += len(emojis)
            if total > MAX_ACCOUNT_REACTION_MESSAGES * MAX_REACTIONS_PER_MESSAGE:
                raise MeshError('bad_request', '表情回应数量超出限制')
            if emojis:
                clean[msg_id] = emojis
        with _lock_for(path):
            messages = self._load_reactions(path)
            before = json.dumps(messages, sort_keys=True, ensure_ascii=False)
            for msg_id, emoji_map in list(messages.items()):
                for emoji, reactors in list(emoji_map.items()):
                    remaining = [item for item in reactors if item != acct]
                    if remaining:
                        emoji_map[emoji] = remaining
                    else:
                        emoji_map.pop(emoji, None)
                if not emoji_map:
                    messages.pop(msg_id, None)
            for msg_id, emojis in clean.items():
                emoji_map = messages.setdefault(msg_id, {})
                for emoji in emojis:
                    reactors = list(emoji_map.get(emoji) or [])
                    if acct not in reactors:
                        reactors.append(acct)
                    emoji_map[emoji] = reactors
            after = json.dumps(messages, sort_keys=True, ensure_ascii=False)
            if before == after:
                return False
            if messages or path.is_file():
                self._save_reactions(path, messages)
        return True


def get_profile_role_store(coord: Any) -> ProfileRoleStore:
    existing = getattr(coord, '_groupmesh_profile_role_store', None)
    if isinstance(existing, ProfileRoleStore):
        return existing
    store = ProfileRoleStore(coord)
    try:
        vars(coord)['_groupmesh_profile_role_store'] = store
    except Exception:
        pass
    return store
