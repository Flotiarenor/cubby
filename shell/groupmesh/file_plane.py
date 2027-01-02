"""Per-space file sharing, ACL enforcement against effective (LCA) SpaceRoster,
and zero-Base64 256 KiB binary chunk P2P streaming (`file.*` ops).
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .agent_bridge import AgentBridge, MeshError
from .space_dag import (
    SpaceStore,
    _admin_perms_map,
    _all_devices_map,
    atomic_write_json,
    device_id_of,
    read_json_or,
)

log = logging.getLogger(__name__)

FILE_CHUNK_BYTES = 256 * 1024
MAX_LIST_ENTRIES = 2000
VALID_ACL_LEVELS = frozenset({'group', 'admins', 'owner'})
MIRROR_MTIME_TOLERANCE_NS = 2_000_000_000


def normalize_rel_path(rel: Any) -> str:
    if rel is None or rel == '' or rel == '.':
        return ''
    if not isinstance(rel, str) or '\x00' in rel:
        raise MeshError('bad_request', '远端相对路径非法')
    text = rel.replace('\\', '/').strip()
    if not text or text == '.':
        return ''
    if text.startswith('/') or (len(text) >= 2 and text[1] == ':' and text[0].isalpha()):
        raise MeshError('bad_request', f'拒绝绝对路径: {rel!r}')
    parts = [p for p in text.split('/') if p not in ('', '.')]
    if any(p == '..' for p in parts):
        raise MeshError('bad_request', f'拒绝包含 .. 的路径: {rel!r}')
    return '/'.join(parts)


def validate_share_id(share_id: Any) -> str:
    clean_id = str(share_id or '').strip()
    if (
        not clean_id
        or len(clean_id) > 48
        or clean_id in ('.', '..')
        or '/' in clean_id
        or '\\' in clean_id
        or '..' in clean_id
        or ':' in clean_id
        or '\x00' in clean_id
    ):
        raise MeshError('bad_request', '共享标识长度需为 1~48 且不含路径分隔符或保留字符')
    return clean_id


def _is_inside_or_equal(child: Path, parent: Path) -> bool:
    try:
        c_real = os.path.realpath(str(child))
        p_real = os.path.realpath(str(parent))
        return os.path.commonpath([p_real, c_real]) == p_real
    except ValueError:
        return False


def _paths_overlap(a: Path, b: Path) -> bool:
    return _is_inside_or_equal(a, b) or _is_inside_or_equal(b, a)


def resolve_safe_in_root(
    root_dir: Path,
    rel: Any,
    *,
    protected_roots: Optional[List[Path]] = None,
) -> Tuple[Path, str]:
    clean_rel = normalize_rel_path(rel)
    root_real = Path(os.path.realpath(str(root_dir)))
    candidate = Path(os.path.realpath(str(root_real / clean_rel))) if clean_rel else root_real
    if not _is_inside_or_equal(candidate, root_real):
        raise MeshError('policy_permission_denied', '符号链接或相对路径越出共享根')
    if protected_roots:
        for guarded in protected_roots:
            if _is_inside_or_equal(candidate, guarded):
                raise MeshError('policy_permission_denied', '拒绝访问程序受保护数据或密钥目录')
    return candidate, clean_rel


class SpaceFilePlane:
    """Space-isolated file sharing, remote download/upload, materialization, and mirror."""

    def __init__(
        self,
        store: SpaceStore,
        agent: AgentBridge,
        global_data_root: Path,
        *,
        download_dir_getter: Optional[Callable[[], str]] = None,
        max_fetch_mb_getter: Optional[Callable[[], int]] = None,
        on_shares_changed: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.store = store
        self.agent = agent
        self.global_data_root = Path(global_data_root).resolve()
        self._download_dir_getter = download_dir_getter
        self._max_fetch_mb_getter = max_fetch_mb_getter
        self._on_shares_changed = on_shares_changed
        self._upload_lock = threading.Lock()
        self._uploads: Dict[str, Dict[str, Any]] = {}
        self._cancel_flags: Dict[str, threading.Event] = {}
        self._unloading = False

    def restore_upload_tasks(self) -> None:
        self._unloading = False
        with self._upload_lock:
            for sid in self.store.list_space_ids():
                saved = read_json_or(self.store.space_dir(sid) / 'upload-tasks.json', {})
                if not isinstance(saved, dict):
                    continue
                dirty = False
                for tid, task in saved.items():
                    if not isinstance(task, dict):
                        continue
                    if task.get('state') == 'running':
                        task['state'] = 'cancelled'
                        task['error'] = '应用重启前未完成'
                        dirty = True
                    self._uploads[tid] = dict(task)
                if dirty:
                    try:
                        atomic_write_json(self.store.space_dir(sid) / 'upload-tasks.json', saved)
                    except MeshError:
                        pass

    def cancel_all_uploads(self) -> None:
        self._unloading = True
        with self._upload_lock:
            events = list(self._cancel_flags.values())
        for ev in events:
            ev.set()

    def _persist_space_uploads_locked(self, space_id: str) -> None:
        tasks = {
            tid: dict(t)
            for tid, t in self._uploads.items()
            if t.get('space_id') == space_id
        }
        try:
            sdir = self.store.space_dir(space_id)
            if sdir.is_dir():
                atomic_write_json(sdir / 'upload-tasks.json', tasks)
        except MeshError:
            pass

    def downloads_base_dir(self) -> Path:
        custom = self._download_dir_getter() if callable(self._download_dir_getter) else ''
        if custom and str(custom).strip():
            return Path(str(custom).strip()).expanduser().resolve()
        return self.store.root / 'downloads'

    def downloads_root(self, space_id: str) -> Path:
        return self.downloads_base_dir() / space_id

    def remote_cache_root(self, space_id: str) -> Path:
        return self.store.space_dir(space_id) / '.cache' / 'remote'

    def staging_root(self, space_id: str) -> Path:
        return self.store.space_dir(space_id) / '.cache' / 'staging'

    def _protected_roots(self) -> List[Path]:
        roots: List[Path] = []
        seen: Set[str] = set()
        for p in (
            self.global_data_root,
            self.store.root,
            self.store.account_dir,
            self.store.legacy_identity_dir,
        ):
            rp = Path(os.path.realpath(str(p)))
            key = str(rp)
            if key not in seen:
                seen.add(key)
                roots.append(rp)
        return roots

    def _is_protected_path(self, candidate: Path) -> bool:
        return any(_is_inside_or_equal(candidate, g) for g in self._protected_roots())

    # ── Local Share Management (Per Space) ─────────────────────────────────

    def _shares_path(self, space_id: str) -> Path:
        return self.store.space_dir(space_id) / 'shares.json'

    def load_shares(self, space_id: str) -> Dict[str, Dict[str, Any]]:
        doc = read_json_or(self._shares_path(space_id), {'epoch': 0, 'items': {}})
        items = doc.get('items') if isinstance(doc, dict) else {}
        return items if isinstance(items, dict) else {}

    def share_epoch(self, space_id: str) -> int:
        doc = read_json_or(self._shares_path(space_id), {'epoch': 0})
        return int(doc.get('epoch') or 0) if isinstance(doc, dict) else 0

    def all_local_share_paths(self) -> List[Path]:
        paths: List[Path] = []
        seen: Set[str] = set()
        for sid in self.store.list_space_ids():
            for item in self.load_shares(sid).values():
                raw = str(item.get('path') or '').strip()
                if raw and raw not in seen:
                    seen.add(raw)
                    p = Path(raw)
                    if p.is_dir():
                        paths.append(p)
        return paths

    def add_share(
        self,
        space_id: str,
        *,
        share_id: str,
        path: str,
        read: str = 'group',
        write: str = 'owner',
        max_bytes: Optional[int] = None,
    ) -> Dict[str, Any]:
        clean_id = validate_share_id(share_id)
        if read not in VALID_ACL_LEVELS or write not in VALID_ACL_LEVELS:
            raise MeshError('bad_request', 'ACL 级别必须是 group / admins / owner 之一')
        if not path or not str(path).strip():
            raise MeshError('bad_request', '请选择要共享的本地文件夹')

        target = Path(os.path.realpath(str(Path(path).expanduser())))
        if not target.is_dir():
            raise MeshError('not_found', f'共享目录不存在: {target}')

        for guarded in self._protected_roots():
            if _paths_overlap(target, guarded):
                raise MeshError('bad_request', f'禁止共享程序数据或密钥目录及其祖先目录: {guarded}')

        with self.store.lock_for(space_id):
            snap = self.store.load_space_snapshot(space_id)
            policy = snap.get('policy')
            if not isinstance(policy, dict):
                raise MeshError('not_found', '空间不存在')
            if policy.get('disbanded'):
                raise MeshError('space_disbanded', '已解散的空间不能添加共享目录')

            sp = self._shares_path(space_id)
            doc = read_json_or(sp, {'epoch': 0, 'items': {}})
            items = doc.get('items') if isinstance(doc.get('items'), dict) else {}
            entry = {
                'share_id': clean_id,
                'path': str(target),
                'acl': {'read': read, 'write': write},
                'max_bytes': int(max_bytes) if max_bytes and int(max_bytes) > 0 else None,
                'added_at': int(time.time()),
            }
            items[clean_id] = entry
            next_epoch = int(doc.get('epoch') or 0) + 1
            atomic_write_json(sp, {'epoch': next_epoch, 'items': items})
            atomic_write_json(
                self.store.space_dir(space_id) / 'share_roots.json',
                {k: {'path': v.get('path'), 'max_bytes': v.get('max_bytes')} for k, v in items.items()},
            )

        if callable(self._on_shares_changed):
            self._on_shares_changed(space_id)
        return {
            'success': True,
            'space_id': space_id,
            'share_id': clean_id,
            'path': str(target),
            'acl': entry['acl'],
            'max_bytes': entry['max_bytes'],
        }

    def remove_share(self, space_id: str, share_id: str) -> Dict[str, Any]:
        with self.store.lock_for(space_id):
            sp = self._shares_path(space_id)
            doc = read_json_or(sp, {'epoch': 0, 'items': {}})
            items = doc.get('items') if isinstance(doc.get('items'), dict) else {}
            if share_id not in items:
                raise MeshError('not_found', f'未找到共享目录 {share_id!r}')
            del items[share_id]
            next_epoch = int(doc.get('epoch') or 0) + 1
            atomic_write_json(sp, {'epoch': next_epoch, 'items': items})
            atomic_write_json(
                self.store.space_dir(space_id) / 'share_roots.json',
                {k: {'path': v.get('path'), 'max_bytes': v.get('max_bytes')} for k, v in items.items()},
            )
        if callable(self._on_shares_changed):
            self._on_shares_changed(space_id)
        return {'success': True, 'space_id': space_id, 'share_id': share_id}

    def list_local_shares(self, space_id: str, scan_usage: bool = False) -> List[Dict[str, Any]]:
        items = self.load_shares(space_id)
        out: List[Dict[str, Any]] = []
        for sid, entry in sorted(items.items()):
            p = Path(str(entry.get('path') or ''))
            avail = p.is_dir()
            file_count = 0
            used_bytes = 0
            if scan_usage and avail:
                for root_s, _dirs, files in os.walk(p):
                    for fn in files:
                        file_count += 1
                        try:
                            used_bytes += (Path(root_s) / fn).stat().st_size
                        except OSError:
                            pass
            out.append({
                'share_id': sid,
                'path': str(entry.get('path') or ''),
                'acl': entry.get('acl') or {'read': 'group', 'write': 'owner'},
                'available': avail,
                'max_bytes': entry.get('max_bytes'),
                'file_count': file_count if scan_usage else None,
                'used_bytes': used_bytes if scan_usage else None,
            })
        return out

    # ── Effective (LCA) ACL Check for Inbound P2P `file.*` Requests ────────

    def _authorize_peer(
        self,
        space_id: str,
        peer_device_key: str,
        share_entry: Optional[Dict[str, Any]] = None,
        *,
        need_write: bool = False,
    ) -> str:
        snap = self.store.load_space_snapshot(space_id)
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        if not isinstance(policy, dict) or not isinstance(eff, dict):
            raise MeshError('not_found', '空间不存在')
        if policy.get('disbanded'):
            raise MeshError('space_disbanded', '该空间已解散')

        devs = _all_devices_map(eff)
        if peer_device_key not in devs:
            raise MeshError('forbidden_writer_device', '调用方设备不在空间有效名单 (LCA) 内')
        caller_acct = devs[peer_device_key][0]

        if share_entry is not None:
            acl = share_entry.get('acl') or {}
            required_level = str(acl.get('write' if need_write else 'read') or 'group')
            owner_acct = str(policy.get('owner_account') or '')
            admin_accts = set(_admin_perms_map(policy, eff).keys())
            ident = self.agent.call_json('crypto.get_public_identity')
            host_acct = str(ident.get('account_pub') or '')

            if required_level == 'owner':
                if caller_acct not in (owner_acct, host_acct):
                    raise MeshError('policy_permission_denied', '无访问权限：该共享目录仅限拥有者访问')
            elif required_level == 'admins' and caller_acct not in ({owner_acct, host_acct} | admin_accts):
                raise MeshError('policy_permission_denied', '无访问权限：该共享目录仅限管理员访问')
        return caller_acct

    def handle_inbound_file_op(
        self,
        op: str,
        space_id: str,
        peer_device_key: str,
        params: Dict[str, Any],
        payload: bytes,
    ) -> Tuple[Dict[str, Any], bytes]:
        if op == 'file.list_shares':
            self._authorize_peer(space_id, peer_device_key)
            visible: List[Dict[str, Any]] = []
            for sid, entry in sorted(self.load_shares(space_id).items()):
                try:
                    self._authorize_peer(space_id, peer_device_key, entry, need_write=False)
                except MeshError:
                    continue
                can_write = True
                try:
                    self._authorize_peer(space_id, peer_device_key, entry, need_write=True)
                except MeshError:
                    can_write = False
                p = Path(str(entry.get('path') or ''))
                if p.is_dir() and not any(_paths_overlap(p, g) for g in self._protected_roots()):
                    try:
                        clean_sid = validate_share_id(sid)
                    except MeshError:
                        continue
                    visible.append({
                        'share_id': clean_sid,
                        'writable': can_write,
                        'acl': entry.get('acl') or {},
                    })
            return {'success': True, 'shares': visible}, b''

        share_id = validate_share_id(params.get('share_id'))
        shares = self.load_shares(space_id)
        entry = shares.get(share_id)
        if not isinstance(entry, dict):
            raise MeshError('not_found', f'共享目录 {share_id!r} 不存在')
        root_dir = Path(str(entry.get('path') or ''))
        if not root_dir.is_dir():
            raise MeshError('not_found', '共享目录当前不可访问')
        protected = self._protected_roots()
        if any(_paths_overlap(root_dir, g) for g in protected):
            raise MeshError('policy_permission_denied', '共享目录与受保护数据目录重叠，已拒绝访问')

        if op == 'file.list_dir':
            self._authorize_peer(space_id, peer_device_key, entry, need_write=False)
            target, clean_rel = resolve_safe_in_root(root_dir, params.get('path'), protected_roots=protected)
            if not target.is_dir():
                raise MeshError('not_found', '目标不是目录')
            entries: List[Dict[str, Any]] = []
            for child in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
                if len(entries) >= MAX_LIST_ENTRIES:
                    break
                if child.name.endswith('.part'):
                    continue
                if self._is_protected_path(child):
                    continue
                try:
                    st = child.stat()
                except OSError:
                    continue
                is_dir = child.is_dir()
                rel_child = f'{clean_rel}/{child.name}' if clean_rel else child.name
                entries.append({
                    'name': child.name,
                    'path': rel_child,
                    'is_dir': is_dir,
                    'size': 0 if is_dir else int(st.st_size),
                    'mtime_ns': int(st.st_mtime_ns),
                })
            return {'success': True, 'share_id': share_id, 'path': clean_rel, 'entries': entries}, b''

        if op == 'file.walk_stream':
            self._authorize_peer(space_id, peer_device_key, entry, need_write=False)
            start_dir, clean_rel = resolve_safe_in_root(root_dir, params.get('path'), protected_roots=protected)
            max_entries = min(max(1, int(params.get('max_entries') or 5000)), 20000)
            max_depth = min(max(1, int(params.get('max_depth') or 16)), 32)
            out_entries: List[Dict[str, Any]] = []
            truncated = False
            if start_dir.is_dir():
                root_real = Path(os.path.realpath(str(root_dir)))
                base_depth = len(start_dir.parts)
                for cur_root, dirs, files in os.walk(start_dir):
                    cur_path = Path(cur_root)
                    if self._is_protected_path(cur_path):
                        dirs[:] = []
                        continue
                    dirs[:] = [d for d in dirs if not self._is_protected_path(cur_path / d)]
                    depth = len(cur_path.parts) - base_depth
                    if depth >= max_depth:
                        dirs[:] = []
                    for dname in sorted(dirs):
                        if len(out_entries) >= max_entries:
                            truncated = True
                            break
                        dp = cur_path / dname
                        rel_p = dp.relative_to(root_real).as_posix()
                        out_entries.append({'path': rel_p, 'is_dir': True, 'size': 0, 'mtime_ns': 0})
                    for fname in sorted(files):
                        if fname.endswith('.part'):
                            continue
                        if len(out_entries) >= max_entries:
                            truncated = True
                            break
                        fp = cur_path / fname
                        if self._is_protected_path(fp):
                            continue
                        try:
                            st = fp.stat()
                        except OSError:
                            continue
                        rel_p = fp.relative_to(root_real).as_posix()
                        out_entries.append({
                            'path': rel_p,
                            'is_dir': False,
                            'size': int(st.st_size),
                            'mtime_ns': int(st.st_mtime_ns),
                        })
                    if truncated:
                        break
            return {
                'success': True,
                'share_id': share_id,
                'path': clean_rel,
                'entries': out_entries,
                'truncated': truncated,
            }, b''

        if op == 'file.read_stream':
            self._authorize_peer(space_id, peer_device_key, entry, need_write=False)
            target, clean_rel = resolve_safe_in_root(root_dir, params.get('path'), protected_roots=protected)
            if not target.is_file():
                raise MeshError('not_found', '文件不存在')
            offset = max(0, int(params.get('offset') or 0))
            length = min(max(1, int(params.get('length') or FILE_CHUNK_BYTES)), FILE_CHUNK_BYTES * 4)
            st = target.stat()
            total_size = int(st.st_size)
            with open(target, 'rb') as fh:
                fh.seek(offset)
                raw_chunk = fh.read(length)
            eof = (offset + len(raw_chunk)) >= total_size or len(raw_chunk) == 0
            return {
                'success': True,
                'share_id': share_id,
                'path': clean_rel,
                'offset': offset,
                'size': total_size,
                'mtime_ns': int(st.st_mtime_ns),
                'eof': eof,
            }, raw_chunk

        if op == 'file.write_stream':
            self._authorize_peer(space_id, peer_device_key, entry, need_write=True)
            target, clean_rel = resolve_safe_in_root(root_dir, params.get('path'), protected_roots=protected)
            if not clean_rel:
                raise MeshError('bad_request', '写入路径不能为空')
            overwrite = bool(params.get('overwrite', False))
            offset = max(0, int(params.get('offset') or 0))
            commit = bool(params.get('commit', False))
            reset = bool(params.get('reset', offset == 0))
            if target.exists() and not overwrite:
                raise MeshError('bad_request', '远端已存在同名文件')

            target.parent.mkdir(parents=True, exist_ok=True)
            stage_file = target.with_name(target.name + '.part')
            if params.get('probe_staged'):
                staged_size = int(stage_file.stat().st_size) if stage_file.is_file() else 0
                return {'success': True, 'staged_bytes': staged_size}, b''

            if reset or not stage_file.is_file():
                if offset > 0:
                    raise MeshError('not_found', '上传暂存块已失效，请从头重传')
                mode = 'wb'
            else:
                mode = 'r+b'
            with open(stage_file, mode) as fh:
                fh.seek(offset)
                fh.write(payload)
                fh.flush()
            written_end = offset + len(payload)
            if commit:
                os.replace(stage_file, target)
            return {
                'success': True,
                'offset': written_end,
                'committed': commit,
                'path': clean_rel,
            }, b''

        raise MeshError('unsupported', f'未知文件协议操作: {op}')

    # ── Outbound File Client Operations (All Require `space_id`) ───────────

    def _known_endpoints_for_device(
        self,
        space_id: str,
        device_key: str,
        regs: Dict[str, Dict[str, Any]],
        join_req: Optional[Dict[str, Any]],
    ) -> List[Tuple[str, int]]:
        out: List[Tuple[str, int]] = []
        reg = regs.get(device_key) or {}
        for item in reg.get('endpoints') or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                out.append((str(item[0]), int(item[1])))
        manual = read_json_or(self.store.space_dir(space_id) / 'manual_peers.json', [])
        if isinstance(manual, list):
            for entry in manual:
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get('endpoint'), (list, tuple))
                    and len(entry['endpoint']) == 2
                    and (not entry.get('device_key') or entry.get('device_key') == device_key)
                ):
                    ep = (str(entry['endpoint'][0]), int(entry['endpoint'][1]))
                    if ep not in out:
                        out.append(ep)
        if isinstance(join_req, dict):
            for item in join_req.get('endpoints') or []:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    ep = (str(item[0]), int(item[1]))
                    if ep not in out:
                        out.append(ep)
        return out

    def _resolve_peer_target(
        self,
        space_id: str,
        device_ref: str,
    ) -> Tuple[str, str, Optional[Tuple[str, int]]]:
        """Resolve `device_id`, `device_key`, or `''` (first remote peer in space) to `(device_key, device_id, endpoint)`."""
        snap = self.store.load_space_snapshot(space_id)
        eff = snap.get('effective_roster')
        if not isinstance(eff, dict):
            raise MeshError('not_found', '空间尚未就绪')
        ident = self.agent.call_json('crypto.get_public_identity')
        local_dkey = str(ident.get('device_key') or '')
        regs = self.store.load_registrations(space_id)
        join_req = snap.get('join_request')
        clean_ref = (device_ref or '').strip()

        candidates: List[Tuple[str, str, List[Tuple[str, int]]]] = []
        for dkey, (_acct, _dev) in _all_devices_map(eff).items():
            if dkey == local_dkey:
                continue
            did = device_id_of(dkey)
            eps = self._known_endpoints_for_device(space_id, dkey, regs, join_req)
            if clean_ref in (dkey, did):
                return dkey, did, (eps[0] if eps else None)
            candidates.append((dkey, did, eps))

        if not clean_ref and candidates:
            with_ep = [c for c in candidates if c[2]]
            chosen = with_ep[0] if with_ep else candidates[0]
            return chosen[0], chosen[1], (chosen[2][0] if chosen[2] else None)

        raise MeshError('not_found', f'设备 {device_ref!r} 不在该空间有效名单中')

    def _p2p_file_call(
        self,
        space_id: str,
        device_ref: str,
        op: str,
        params: Dict[str, Any],
        payload: bytes = b'',
    ) -> Tuple[Dict[str, Any], bytes]:
        dkey, _did, ep = self._resolve_peer_target(space_id, device_ref)
        req_body: Dict[str, Any] = {
            'peer_device_key': dkey,
            'space_id': space_id,
            'op': op,
            'params': params,
        }
        if ep is not None:
            req_body['endpoint'] = [ep[0], ep[1]]
        outer, raw_bytes = self.agent.call('net.rpc_call', req_body, payload)
        resp = outer.get('response')
        if not isinstance(resp, dict):
            raise MeshError('internal', '对端返回了非法响应')
        if resp.get('success') is False:
            raise MeshError(
                str(resp.get('code') or 'internal'),
                str(resp.get('error') or '远端操作失败'),
            )
        return resp, raw_bytes

    def list_peers(self, space_id: str, refresh: bool = True) -> Dict[str, Any]:
        snap = self.store.load_space_snapshot(space_id)
        eff = snap.get('effective_roster')
        if not isinstance(eff, dict):
            return {'success': True, 'space_id': space_id, 'peers': []}
        ident = self.agent.call_json('crypto.get_public_identity')
        local_dkey = str(ident.get('device_key') or '')
        regs = self.store.load_registrations(space_id)
        join_req = snap.get('join_request')
        cache_path = self.store.space_dir(space_id) / '.cache' / 'peers.json'
        cached_map = read_json_or(cache_path, {})
        if not isinstance(cached_map, dict):
            cached_map = {}

        peers: List[Dict[str, Any]] = []
        cache_dirty = False
        for member in eff.get('members') or []:
            mname = str(member.get('name') or '')
            for dev in member.get('devices') or []:
                dkey = str(dev.get('device_key') or '')
                if not dkey or dkey == local_dkey:
                    continue
                did = device_id_of(dkey)
                eps = self._known_endpoints_for_device(space_id, dkey, regs, join_req)
                reg = regs.get(dkey) or {}
                reg_epoch = int(reg.get('share_epoch') or 0)
                raw_cached = cached_map.get(did)
                cached_entry: Dict[str, Any] = raw_cached if isinstance(raw_cached, dict) else {}

                shares: List[Dict[str, Any]] = list(cached_entry.get('shares') or [])
                online = bool(cached_entry.get('online'))
                need_probe = refresh or (int(cached_entry.get('share_epoch') or -1) != reg_epoch)
                if eps and need_probe:
                    try:
                        s_resp, _ = self._p2p_file_call(space_id, dkey, 'file.list_shares', {})
                        raw_shares = list(s_resp.get('shares') or [])
                        shares = []
                        for item in raw_shares:
                            if not isinstance(item, dict):
                                continue
                            try:
                                clean_sid = validate_share_id(item.get('share_id'))
                            except MeshError:
                                continue
                            cleaned = dict(item)
                            cleaned['share_id'] = clean_sid
                            shares.append(cleaned)
                        online = True
                    except MeshError:
                        online = False
                    cached_map[did] = {
                        'shares': shares,
                        'online': online,
                        'share_epoch': reg_epoch,
                    }
                    cache_dirty = True

                peers.append({
                    'device_id': did,
                    'device_key': dkey,
                    'name': str(dev.get('device_name') or mname or did),
                    'member_name': mname,
                    'vip': str(dev.get('vip') or ''),
                    'endpoints': [[e[0], e[1]] for e in eps],
                    'endpoint': [eps[0][0], eps[0][1]] if eps else [],
                    'online': online,
                    'shares': shares,
                    'share_ids': [str(s.get('share_id') or '') for s in shares if isinstance(s, dict)],
                })
        if cache_dirty:
            try:
                atomic_write_json(cache_path, cached_map)
            except MeshError:
                pass
        return {'success': True, 'space_id': space_id, 'peers': peers}

    def list_remote(
        self,
        space_id: str,
        device_ref: str = '',
        share_id: str = '',
        path: str = '',
    ) -> Dict[str, Any]:
        dkey, did, _ep = self._resolve_peer_target(space_id, device_ref)
        if not share_id:
            resp, _ = self._p2p_file_call(space_id, dkey, 'file.list_shares', {})
            return {
                'success': True,
                'space_id': space_id,
                'device_id': did,
                'peer_device_id': did,
                'shares': resp.get('shares') or [],
            }
        clean_share_id = validate_share_id(share_id)
        resp, _ = self._p2p_file_call(
            space_id,
            dkey,
            'file.list_dir',
            {'share_id': clean_share_id, 'path': normalize_rel_path(path)},
        )
        return {
            'success': True,
            'space_id': space_id,
            'device_id': did,
            'peer_device_id': did,
            'share_id': clean_share_id,
            'path': resp.get('path') or '',
            'entries': resp.get('entries') or [],
        }

    def download_remote(
        self,
        space_id: str,
        device_ref: str,
        share_id: str,
        remote_path: str,
        *,
        overwrite: bool = True,
        dest_override: Optional[Path] = None,
        dest_rel: Optional[str] = None,
    ) -> Dict[str, Any]:
        share_id = validate_share_id(share_id)
        clean_rel = normalize_rel_path(remote_path)
        if not clean_rel:
            raise MeshError('bad_request', '下载文件路径不能为空')
        dest_rel_clean = normalize_rel_path(dest_rel) if dest_rel is not None else clean_rel
        if not dest_rel_clean:
            raise MeshError('bad_request', '下载目标路径不能为空')
        dkey, did, _ep = self._resolve_peer_target(space_id, device_ref)

        if dest_override is not None:
            dl_base = dest_override
        else:
            dl_root = self.downloads_root(space_id).resolve()
            dl_base = (dl_root / share_id).resolve()
            if not dl_base.is_relative_to(dl_root):
                raise MeshError('bad_request', '目标下载目录越界')
        dl_base.mkdir(parents=True, exist_ok=True)
        dl_base_real = dl_base.resolve()
        final_dest = (dl_base_real / dest_rel_clean).resolve()
        if not final_dest.is_relative_to(dl_base_real):
            raise MeshError('bad_request', '目标路径越界')
        if final_dest.exists() and not overwrite:
            return {
                'success': True,
                'space_id': space_id,
                'skipped': True,
                'local_path': str(final_dest),
            }

        # 暂存文件必须与目标文件在同一目录：os.replace 只在同一文件系统/卷内
        # 成立，而用户选的落地目录可能在另一块磁盘（Windows 不同盘符 /
        # Linux 不同挂载点）。放在目标旁边后，下载完成即可原子替换。
        final_dest.parent.mkdir(parents=True, exist_ok=True)
        stage_file = final_dest.parent / f'.cubby-{uuid.uuid4().hex}.part'
        offset = 0
        mtime_ns: Optional[int] = None
        try:
            with open(stage_file, 'wb') as out_fh:
                while True:
                    resp, chunk = self._p2p_file_call(
                        space_id,
                        dkey,
                        'file.read_stream',
                        {'share_id': share_id, 'path': clean_rel, 'offset': offset, 'length': FILE_CHUNK_BYTES},
                    )
                    if chunk:
                        out_fh.write(chunk)
                        offset += len(chunk)
                    if mtime_ns is None and isinstance(resp.get('mtime_ns'), int):
                        mtime_ns = int(resp['mtime_ns'])
                    if resp.get('eof') or not chunk:
                        break
            os.replace(stage_file, final_dest)
            if mtime_ns is not None:
                try:
                    os.utime(final_dest, ns=(mtime_ns, mtime_ns))
                except OSError:
                    pass
        finally:
            if stage_file.exists():
                try:
                    stage_file.unlink()
                except OSError:
                    pass

        return {
            'success': True,
            'space_id': space_id,
            'device_id': did,
            'share_id': share_id,
            'path': clean_rel,
            'local_path': str(final_dest),
            'bytes': offset,
        }

    def _resume_ledger_path(self, space_id: str) -> Path:
        return self.staging_root(space_id) / 'uploads.json'

    def upload_remote(
        self,
        space_id: str,
        device_ref: str,
        share_id: str,
        local_path: str,
        remote_path: str = '',
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        share_id = validate_share_id(share_id)
        raw_src = Path(local_path).expanduser()
        src = raw_src.resolve()
        if not src.is_file():
            raise MeshError('not_found', f'本地文件不存在: {src}')
        clean_remote = normalize_rel_path(remote_path or src.name)
        if not clean_remote:
            raise MeshError('bad_request', '远端路径不能为空')
        dkey, did, _ep = self._resolve_peer_target(space_id, device_ref)

        src_stat = src.stat()
        total_size = int(src_stat.st_size)
        src_mtime_ns = int(src_stat.st_mtime_ns)
        resume_key = f'{did}|{share_id}|{clean_remote}|{src}'
        alt_resume_key = f'{did}|{share_id}|{clean_remote}|{raw_src}'

        task_id = f'up_{uuid.uuid4().hex[:12]}'
        cancel_ev = threading.Event()
        task: Dict[str, Any] = {
            'task_id': task_id,
            'space_id': space_id,
            'device_id': did,
            'share_id': share_id,
            'local_path': str(src),
            'remote_path': clean_remote,
            'overwrite': overwrite,
            'state': 'running',
            'total': total_size,
            'sent': 0,
            'resumed_from': 0,
            'percent': 0 if total_size else 100,
            'error': None,
            'started_at': int(time.time()),
            'finished_at': None,
        }
        with self._upload_lock:
            self._uploads[task_id] = task
            self._cancel_flags[task_id] = cancel_ev
            self._persist_space_uploads_locked(space_id)

        def worker() -> None:
            offset = 0
            reset_remote = True
            try:
                ledger = read_json_or(self._resume_ledger_path(space_id), {})
                rec = (
                    (ledger.get(resume_key) or ledger.get(alt_resume_key))
                    if isinstance(ledger, dict)
                    else None
                )
                if (
                    isinstance(rec, dict)
                    and int(rec.get('size') or -1) == total_size
                    and int(rec.get('mtime_ns') or -1) == src_mtime_ns
                    and 0 < int(rec.get('sent') or 0) < total_size
                ):
                    probe_resp, _ = self._p2p_file_call(
                        space_id,
                        dkey,
                        'file.write_stream',
                        {
                            'share_id': share_id,
                            'path': clean_remote,
                            'overwrite': overwrite,
                            'probe_staged': True,
                        },
                    )
                    remote_staged = int(probe_resp.get('staged_bytes') or 0)
                    if remote_staged >= int(rec['sent']):
                        offset = int(rec['sent'])
                        reset_remote = False
                        with self._upload_lock:
                            task['sent'] = offset
                            task['resumed_from'] = offset

                with open(src, 'rb') as fh:
                    fh.seek(offset)
                    first_chunk = True
                    while True:
                        if cancel_ev.is_set() or self._unloading:
                            raise MeshError('cancelled', '用户已取消上传')
                        chunk = fh.read(FILE_CHUNK_BYTES)
                        eof = (offset + len(chunk)) >= total_size or len(chunk) == 0
                        self._p2p_file_call(
                            space_id,
                            dkey,
                            'file.write_stream',
                            {
                                'share_id': share_id,
                                'path': clean_remote,
                                'upload_id': task_id,
                                'offset': offset,
                                'reset': reset_remote and first_chunk,
                                'commit': eof,
                                'overwrite': overwrite,
                            },
                            chunk,
                        )
                        first_chunk = False
                        offset += len(chunk)
                        with self._upload_lock:
                            task['sent'] = offset
                            task['percent'] = 100 if total_size == 0 else min(100, int(offset * 100 / total_size))
                            cur_ledger = read_json_or(self._resume_ledger_path(space_id), {})
                            if not isinstance(cur_ledger, dict):
                                cur_ledger = {}
                            if eof:
                                cur_ledger.pop(resume_key, None)
                                cur_ledger.pop(alt_resume_key, None)
                            else:
                                cur_ledger[resume_key] = {
                                    'size': total_size,
                                    'mtime_ns': src_mtime_ns,
                                    'sent': offset,
                                    'ts': int(time.time()),
                                }
                            try:
                                atomic_write_json(self._resume_ledger_path(space_id), cur_ledger)
                            except MeshError:
                                pass
                        if eof:
                            break
                with self._upload_lock:
                    task['state'] = 'done'
                    task['percent'] = 100
                    task['finished_at'] = int(time.time())
                    self._persist_space_uploads_locked(space_id)
            except Exception as exc:
                with self._upload_lock:
                    task['state'] = 'cancelled' if isinstance(exc, MeshError) and exc.code == 'cancelled' else 'failed'
                    task['error'] = exc.message if isinstance(exc, MeshError) else str(exc)
                    task['finished_at'] = int(time.time())
                    self._persist_space_uploads_locked(space_id)

        threading.Thread(target=worker, name=f'gm-upload-{task_id}', daemon=True).start()
        return {'success': True, **task}

    def upload_status(self, space_id: str, task_id: str = '') -> Dict[str, Any]:
        with self._upload_lock:
            if task_id:
                t = self._uploads.get(task_id)
                if not t or t.get('space_id') != space_id:
                    raise MeshError('not_found', '上传任务不存在')
                return {'success': True, 'task': dict(t)}
            tasks = [dict(t) for t in self._uploads.values() if t.get('space_id') == space_id]
            return {'success': True, 'tasks': tasks}

    def cancel_upload(self, space_id: str, task_id: str) -> Dict[str, Any]:
        with self._upload_lock:
            t = self._uploads.get(task_id)
            if not t or t.get('space_id') != space_id:
                raise MeshError('not_found', '上传任务不存在')
            if t.get('state') in ('done', 'failed', 'cancelled'):
                raise MeshError('bad_request', f"上传任务已经结束（{t.get('state')}）")
            ev = self._cancel_flags.get(task_id)
            if ev is not None:
                ev.set()
            return {'success': True, 'task': dict(t)}

    def materialize_remote(
        self,
        space_id: str,
        device_ref: str = '',
        share_id: str = '',
        path: str = '',
        max_depth: int = 16,
        max_entries: int = 5000,
    ) -> Dict[str, Any]:
        share_id = validate_share_id(share_id)
        dkey, did, _ep = self._resolve_peer_target(space_id, device_ref)
        clean_sub = normalize_rel_path(path)
        resp, _ = self._p2p_file_call(
            space_id,
            dkey,
            'file.walk_stream',
            {'share_id': share_id, 'path': clean_sub, 'max_depth': max_depth, 'max_entries': max_entries},
        )
        rc_root = self.remote_cache_root(space_id).resolve()
        cache_base = (rc_root / did / share_id).resolve()
        index_path = (rc_root / did / f'{share_id}.index.json').resolve()
        if not cache_base.is_relative_to(rc_root) or not index_path.is_relative_to(rc_root):
            raise MeshError('bad_request', '远端缓存路径越界')
        cache_base.mkdir(parents=True, exist_ok=True)
        old_index_doc = read_json_or(index_path, {})
        old_entries = old_index_doc.get('entries') if isinstance(old_index_doc, dict) else {}
        if not isinstance(old_entries, dict):
            old_entries = {}

        dirs_created = 0
        files_created = 0
        invalidated = 0
        removed = 0
        seen_rels: Set[str] = set()
        index_map: Dict[str, Dict[str, Any]] = {}
        for item in resp.get('entries') or []:
            rel_p = normalize_rel_path(item.get('path'))
            if not rel_p:
                continue
            seen_rels.add(rel_p)
            dest = (cache_base / rel_p).resolve()
            if not dest.is_relative_to(cache_base.resolve()):
                continue
            if item.get('is_dir'):
                dest.mkdir(parents=True, exist_ok=True)
                dirs_created += 1
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                r_size = int(item.get('size') or 0)
                r_mtime = int(item.get('mtime_ns') or 0)
                prev_meta = old_entries.get(rel_p) if isinstance(old_entries.get(rel_p), dict) else None
                was_fetched = bool(prev_meta is not None and not prev_meta.get('placeholder', True))
                changed = (
                    prev_meta is None
                    or int(prev_meta.get('size') or -1) != r_size
                    or (r_mtime > 0 and int(prev_meta.get('mtime_ns') or 0) != r_mtime)
                )
                need_placeholder = (not dest.is_file()) or changed or bool(
                    prev_meta is not None and prev_meta.get('placeholder', False)
                )
                if need_placeholder:
                    if was_fetched and changed and dest.is_file():
                        invalidated += 1
                    dest.write_bytes(b'')
                    if r_mtime > 0:
                        try:
                            os.utime(dest, ns=(r_mtime, r_mtime))
                        except OSError:
                            pass
                    if not dest.is_file() or prev_meta is None or changed:
                        files_created += 1
                index_map[rel_p] = {
                    'size': r_size,
                    'mtime_ns': r_mtime,
                    'placeholder': need_placeholder and r_size > 0,
                }

        if not clean_sub and not resp.get('truncated'):
            for old_rel in list(old_entries.keys()):
                if old_rel not in seen_rels:
                    stale = (cache_base / old_rel).resolve()
                    if stale.is_relative_to(cache_base.resolve()) and stale.exists():
                        try:
                            stale.unlink()
                            removed += 1
                        except OSError:
                            pass
        elif clean_sub:
            for old_rel, old_meta in old_entries.items():
                if old_rel not in index_map and isinstance(old_meta, dict):
                    index_map[old_rel] = old_meta

        atomic_write_json(
            index_path,
            {'device_key': dkey, 'share_id': share_id, 'entries': index_map, 'materialized_at': int(time.time())},
        )
        return {
            'success': True,
            'space_id': space_id,
            'device_id': did,
            'share_id': share_id,
            'root': str(cache_base),
            'dirs': dirs_created,
            'files': files_created,
            'invalidated': invalidated,
            'removed': removed,
            'truncated': bool(resp.get('truncated')),
        }

    def mirror_share(
        self,
        space_id: str,
        device_ref: str,
        share_id: str,
        destination: str,
        max_entries: int = 5000,
        path: str = '',
    ) -> Dict[str, Any]:
        share_id = validate_share_id(share_id)
        clean_sub = normalize_rel_path(path)
        raw_dest = str(destination or '').strip()
        if not raw_dest:
            raise MeshError('bad_request', '镜像目标目录不能为空')
        if os.name == 'nt' and len(raw_dest) >= 2 and raw_dest[1] == ':' and (
            len(raw_dest) == 2 or raw_dest[2] not in ('/', '\\')
        ):
            raise MeshError('bad_request', f'镜像目标必须是带分隔符的绝对路径: {raw_dest!r}')
        expanded = Path(raw_dest).expanduser()
        if not expanded.is_absolute():
            raise MeshError('bad_request', f'镜像目标必须是绝对路径: {raw_dest!r}')
        dest_root = Path(os.path.realpath(str(expanded)))
        for guarded in self._protected_roots():
            if _paths_overlap(dest_root, guarded):
                raise MeshError('bad_request', f'镜像目标不得与程序受保护数据目录重叠: {guarded}')
        if not dest_root.exists() and not dest_root.parent.is_dir():
            raise MeshError('bad_request', f'镜像目标的上级目录不存在: {dest_root.parent}')

        dkey, did, _ep = self._resolve_peer_target(space_id, device_ref)
        if clean_sub:
            # 先确认所选远端文件夹存在，避免把写错的路径当作空文件夹静默成功。
            self._p2p_file_call(
                space_id,
                dkey,
                'file.list_dir',
                {'share_id': share_id, 'path': clean_sub},
            )
        resp, _ = self._p2p_file_call(
            space_id,
            dkey,
            'file.walk_stream',
            {'share_id': share_id, 'path': clean_sub, 'max_depth': 32, 'max_entries': max_entries},
        )
        dest_root.mkdir(parents=False, exist_ok=True)
        fetched = 0
        unchanged = 0
        total_bytes = 0
        # file.walk_stream 的条目路径相对共享根；选中子文件夹后，落地目录对应的
        # 就是该子文件夹本身，因此把所选前缀去掉（选中根目录时前缀为空）。
        prefix = f'{clean_sub}/' if clean_sub else ''
        for item in resp.get('entries') or []:
            remote_rel = normalize_rel_path(item.get('path'))
            if not remote_rel:
                continue
            rel_p = remote_rel
            if prefix:
                if not rel_p.startswith(prefix):
                    continue
                rel_p = rel_p[len(prefix):]
                if not rel_p:
                    continue
            target_path = (dest_root / rel_p).resolve()
            if not target_path.is_relative_to(dest_root):
                continue
            if item.get('is_dir'):
                target_path.mkdir(parents=True, exist_ok=True)
            else:
                r_size = int(item.get('size') or 0)
                r_mtime = int(item.get('mtime_ns') or 0)
                if target_path.is_file():
                    try:
                        st = target_path.stat()
                        if int(st.st_size) == r_size and (
                            r_mtime == 0 or abs(int(st.st_mtime_ns) - r_mtime) < MIRROR_MTIME_TOLERANCE_NS
                        ):
                            unchanged += 1
                            continue
                    except OSError:
                        pass
                dl = self.download_remote(
                    space_id,
                    dkey,
                    share_id,
                    remote_rel,
                    overwrite=True,
                    dest_override=dest_root,
                    dest_rel=rel_p,
                )
                fetched += 1
                total_bytes += int(dl.get('bytes') or 0)
        return {
            'success': True,
            'space_id': space_id,
            'device_id': did,
            'share_id': share_id,
            'path': clean_sub,
            'root': str(dest_root),
            'fetched': fetched,
            'unchanged': unchanged,
            'bytes': total_bytes,
            'error_count': 0,
            'truncated': bool(resp.get('truncated')),
        }

    def remote_cache(self, space_id: str) -> Dict[str, Any]:
        rc_root = self.remote_cache_root(space_id)
        items: List[Dict[str, Any]] = []
        total_bytes = 0
        if rc_root.is_dir():
            for dev_dir in sorted(rc_root.iterdir()):
                if not dev_dir.is_dir():
                    continue
                for sub in sorted(dev_dir.iterdir()):
                    if not sub.is_dir():
                        continue
                    used = 0
                    files = 0
                    for r, _d, fns in os.walk(sub):
                        for fn in fns:
                            files += 1
                            try:
                                used += (Path(r) / fn).stat().st_size
                            except OSError:
                                pass
                    total_bytes += used
                    items.append({
                        'device_id': dev_dir.name,
                        'share_id': sub.name,
                        'files': files,
                        'bytes': used,
                        'root': str(sub),
                    })
        return {
            'success': True,
            'space_id': space_id,
            'root': str(rc_root),
            'items': items,
            'total_bytes': total_bytes,
        }

    def clear_remote_cache(self, space_id: str, device_id: str = '', share_id: str = '') -> Dict[str, Any]:
        rc_root = self.remote_cache_root(space_id).resolve()
        target = rc_root
        if device_id:
            clean_dev = validate_share_id(device_id)
            target = target / clean_dev
            if share_id:
                clean_sid = validate_share_id(share_id)
                target = target / clean_sid
        removed = False
        if target.exists() and target.resolve().is_relative_to(rc_root):
            shutil.rmtree(target, ignore_errors=True)
            removed = True
        return {'success': True, 'space_id': space_id, 'removed': removed}

    # ── Shell Content Placeholder Hooks (`is_content_placeholder`, `ensure_file`) ──

    def _parse_materialized_path(self, path: Any) -> Optional[Tuple[str, str, str, str, Path]]:
        try:
            p = Path(path).resolve()
            spaces_base = self.store.spaces_dir.resolve()
            if not p.is_relative_to(spaces_base):
                return None
            rel = p.relative_to(spaces_base)
            parts = rel.parts
            if len(parts) < 6 or parts[1] != '.cache' or parts[2] != 'remote':
                return None
            space_id, device_id, share_id = parts[0], parts[3], validate_share_id(parts[4])
            remote_rel = '/'.join(parts[5:])
            rc_root = self.remote_cache_root(space_id).resolve()
            index_path = (rc_root / device_id / f'{share_id}.index.json').resolve()
            if not index_path.is_relative_to(rc_root):
                return None
            return space_id, device_id, share_id, remote_rel, index_path
        except (OSError, MeshError):
            return None

    def is_content_placeholder(self, path: Any) -> bool:
        parsed = self._parse_materialized_path(path)
        if parsed is None:
            return False
        _space_id, _device_id, _share_id, remote_rel, index_path = parsed
        doc = read_json_or(index_path, {})
        entries = doc.get('entries') if isinstance(doc, dict) else {}
        if not isinstance(entries, dict):
            return False
        meta = entries.get(remote_rel)
        if not isinstance(meta, dict):
            return False
        return bool(meta.get('placeholder', False))

    def ensure_file(self, path: Any) -> None:
        parsed = self._parse_materialized_path(path)
        if parsed is None:
            return
        space_id, device_id, share_id, remote_rel, index_path = parsed
        doc = read_json_or(index_path, {})
        entries = doc.get('entries') if isinstance(doc, dict) else {}
        if not isinstance(entries, dict) or remote_rel not in entries:
            return
        meta = entries.get(remote_rel)
        if not isinstance(meta, dict) or not meta.get('placeholder', False):
            return
        expected_size = int(meta.get('size') or 0)
        max_mb = self._max_fetch_mb_getter() if callable(self._max_fetch_mb_getter) else 1024
        if max_mb > 0 and expected_size > max_mb * 1024 * 1024:
            raise MeshError('bad_request', f'文件超过按需取回上限 ({max_mb} MiB)')
        share_id = validate_share_id(share_id)
        rc_root = self.remote_cache_root(space_id).resolve()
        cache_share_root = (rc_root / device_id / share_id).resolve()
        if not cache_share_root.is_relative_to(rc_root):
            raise MeshError('bad_request', '物化缓存目录越界')
        self.download_remote(
            space_id,
            device_id,
            share_id,
            remote_rel,
            overwrite=True,
            dest_override=cache_share_root,
        )
        meta['placeholder'] = False
        try:
            atomic_write_json(index_path, doc)
        except MeshError:
            pass
