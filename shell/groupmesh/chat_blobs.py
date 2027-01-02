"""Chat attachment uploads, background fetch, pinned/cache retention, inline
preview MIME policy, and safe attachment export for group-mesh.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

from .agent_bridge import MeshError
from .chat_store import (
    _is_strict_int,
    validate_attachment_name,
    validate_mime,
    validate_sha256,
)
from .space_dag import (
    _all_devices_map,
    atomic_write_json,
    device_id_of,
    now_ts,
    read_json_or,
)

log = logging.getLogger(__name__)

CHUNK_SIZE = 256 * 1024
MAX_ATTACHMENT_BYTES = 256 * 1024 * 1024
_DEFAULT_STAGING_TOTAL_BYTES = 512 * 1024 * 1024
MAX_STAGING_TOTAL_BYTES = _DEFAULT_STAGING_TOTAL_BYTES
MAX_STAGING_BYTES = MAX_STAGING_TOTAL_BYTES
MAX_CONCURRENT_UPLOADS = 8
ORPHAN_TTL_SECONDS = 10 * 60
MAX_CACHE_BYTES = 1024 * 1024 * 1024
MAX_CONCURRENT_FETCH_TASKS = 8
MAX_THUMB_BYTES = 32 * 1024
MAX_DURATION_MS = 86_400_000
INLINE_IMAGE_MIME_WHITELIST = frozenset({
    'image/png',
    'image/jpeg',
    'image/webp',
    'image/gif',
})
INLINE_VIDEO_MIME_WHITELIST = frozenset({
    'video/mp4',
    'video/webm',
})
INLINE_PREVIEW_MIME_WHITELIST = INLINE_IMAGE_MIME_WHITELIST | INLINE_VIDEO_MIME_WHITELIST
THUMB_MIME_WHITELIST = frozenset({
    'image/png',
    'image/jpeg',
    'image/webp',
})
INLINE_IMAGE_MIMES = INLINE_IMAGE_MIME_WHITELIST
ALLOWED_INLINE_IMAGE_MIMES = INLINE_IMAGE_MIME_WHITELIST


def is_inline_image_mime(mime: Any) -> bool:
    return isinstance(mime, str) and mime.strip().lower() in INLINE_IMAGE_MIME_WHITELIST


def is_inline_video_mime(mime: Any) -> bool:
    return isinstance(mime, str) and mime.strip().lower() in INLINE_VIDEO_MIME_WHITELIST


def is_inline_preview_mime(mime: Any) -> bool:
    return is_inline_image_mime(mime) or is_inline_video_mime(mime)


def _safe_header_filename(name: str) -> str:
    text = ''.join(ch for ch in str(name or '') if 0x20 <= ord(ch) < 0x7F and ch not in '"\\')
    return text or 'attachment'


def response_headers_for_attachment(name: str, mime: str) -> Dict[str, str]:
    inline = is_inline_preview_mime(mime)
    filename = _safe_header_filename(name)
    return {
        'X-Content-Type-Options': 'nosniff',
        'Content-Type': str(mime) if inline else 'application/octet-stream',
        'Content-Disposition': (
            f'inline; filename="{filename}"' if inline else f'attachment; filename="{filename}"'
        ),
    }


def attachment_kind_for_mime(mime: str) -> str:
    return 'image' if is_inline_image_mime(mime) else 'file'


def _inside_or_equal(child: Path, parent: Path) -> bool:
    try:
        c_real = os.path.realpath(str(child))
        p_real = os.path.realpath(str(parent))
        return os.path.commonpath([p_real, c_real]) == p_real
    except ValueError:
        return False


def _paths_overlap(a: Path, b: Path) -> bool:
    return _inside_or_equal(a, b) or _inside_or_equal(b, a)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _detect_thumb_image_mime(data: bytes) -> str:
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return ''


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp: Optional[Path] = None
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
        raise MeshError('chat_storage_full', f'写入附件缩略图失败: {exc}') from exc


def _staging_limit_bytes() -> int:
    if MAX_STAGING_TOTAL_BYTES != _DEFAULT_STAGING_TOTAL_BYTES:
        return MAX_STAGING_TOTAL_BYTES
    return MAX_STAGING_BYTES


def _upload_activity_ts(
    meta: Any,
    part: Path,
    ready: Path,
    meta_file: Optional[Path] = None,
) -> int:
    """Return the latest meaningful activity timestamp for one staging upload."""
    state = str(meta.get('state') or '') if isinstance(meta, dict) else ''
    stamps: List[int] = []

    if state == 'uploading':
        fields: Tuple[str, ...] = ('updated_at',)
        primary: Optional[Path] = part
    elif state == 'ready':
        fields = ('finished_at', 'updated_at')
        primary = ready
    else:
        fields = ('finished_at', 'updated_at')
        primary = None

    if isinstance(meta, dict):
        for field in fields:
            value = meta.get(field)
            if _is_strict_int(value) and int(value) > 0:
                stamps.append(int(value))
    if primary is not None:
        if primary.is_file():
            try:
                stamps.append(int(primary.stat().st_mtime))
            except OSError:
                pass
    else:
        for path in (part, ready):
            if path.is_file():
                try:
                    stamps.append(int(path.stat().st_mtime))
                except OSError:
                    pass

    if not stamps and isinstance(meta, dict):
        created = meta.get('created_at')
        if _is_strict_int(created) and int(created) > 0:
            stamps.append(int(created))
    if not stamps:
        for path in (part, ready):
            if path.is_file():
                try:
                    stamps.append(int(path.stat().st_mtime))
                except OSError:
                    pass
    if not stamps and meta_file is not None and meta_file.is_file():
        try:
            stamps.append(int(meta_file.stat().st_mtime))
        except OSError:
            pass
    return max(stamps) if stamps else 0


class ChatBlobStore:
    """Space-isolated chat blob staging, pinned retention, LRU cache, and fetch tasks."""

    def __init__(
        self,
        coord_or_store: Any = None,
        agent: Any = None,
        *,
        notifier: Any = None,
        download_dir_getter: Any = None,
        chat_store: Any = None,
        store: Any = None,
    ) -> None:
        if coord_or_store is None and store is not None:
            coord_or_store = store
        if coord_or_store is not None and agent is None and hasattr(coord_or_store, 'store') and hasattr(coord_or_store, 'agent'):
            self._coord: Any = coord_or_store
            self.store: Any = coord_or_store.store
            self.agent: Any = coord_or_store.agent
            self.notifier: Any = notifier if notifier is not None else getattr(coord_or_store, 'notifier', None)
        else:
            self._coord = None
            self.store = coord_or_store
            self.agent = agent
            self.notifier = notifier
        self.chat_store = chat_store
        self.download_dir_getter = download_dir_getter
        self._lock = threading.RLock()
        self._staging_lock = threading.RLock()
        self._upload_locks_guard = threading.Lock()
        self._upload_locks: Dict[str, threading.RLock] = {}
        self._send_refs: Dict[Tuple[str, str], int] = {}
        self._fetch_lock = threading.Lock()
        self._fetch_tasks: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._fetch_threads: Dict[Tuple[str, str], threading.Thread] = {}
        try:
            self.cleanup_orphans()
        except Exception as exc:
            log.debug('[group-mesh] chat staging orphan cleanup skipped: %s', exc)

    # ── paths and small helpers ───────────────────────────────────────────

    def blobs_root(self, space_id: str) -> Path:
        return self.store.space_dir(space_id) / 'chat-blobs'

    def staging_root(self, space_id: str) -> Path:
        return self.blobs_root(space_id) / 'staging'

    def ready_root(self, space_id: str) -> Path:
        return self.staging_root(space_id) / 'ready'

    def pinned_root(self, space_id: str) -> Path:
        return self.blobs_root(space_id) / 'pinned'

    def cache_root(self, space_id: str) -> Path:
        return self.blobs_root(space_id) / 'cache'

    def thumbs_root(self, space_id: str) -> Path:
        return self.blobs_root(space_id) / 'thumbs'

    def thumb_path(self, space_id: str, sha256: str) -> Path:
        return self.thumbs_root(space_id) / sha256

    def thumb_meta_path(self, space_id: str, sha256: str) -> Path:
        return self.thumbs_root(space_id) / f'{sha256}.json'

    def attachment_index_path(self, space_id: str) -> Path:
        return self.blobs_root(space_id) / 'attachment-index.json'

    def meta_path(self, space_id: str, upload_id: str) -> Path:
        return self.staging_root(space_id) / f'{upload_id}.meta.json'

    def part_path(self, space_id: str, upload_id: str) -> Path:
        return self.staging_root(space_id) / f'{upload_id}.part'

    def ready_path(self, space_id: str, upload_id: str) -> Path:
        return self.ready_root(space_id) / upload_id

    def downloads_root(self, space_id: str) -> Path:
        base: Path
        if callable(self.download_dir_getter):
            try:
                raw = str(self.download_dir_getter() or '').strip()
            except Exception:
                raw = ''
            if raw:
                base = Path(raw).expanduser().resolve()
            else:
                base = self.store.root / 'downloads'
        elif self._coord is not None and hasattr(self._coord, 'files'):
            try:
                base = self._coord.files.downloads_base_dir()
            except Exception:
                base = self.store.root / 'downloads'
        else:
            base = self.store.root / 'downloads'
        return base / space_id / 'chat'

    def _upload_lock(self, space_id: str, upload_id: str) -> threading.RLock:
        key = f'{space_id}:{upload_id}'
        with self._upload_locks_guard:
            lock = self._upload_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._upload_locks[key] = lock
            return lock

    def _bump(self) -> None:
        notifier = self.notifier
        if notifier is not None and hasattr(notifier, 'bump'):
            try:
                notifier.bump()
            except Exception:
                pass

    def _load_attachment_index(self, space_id: str) -> Dict[str, Any]:
        doc = read_json_or(self.attachment_index_path(space_id), {})
        if not isinstance(doc, dict):
            return {}
        items = doc.get('items')
        return items if isinstance(items, dict) else {}

    def remember_attachment_meta(self, space_id: str, meta: Dict[str, Any]) -> None:
        sha = str(meta.get('sha256') or '')
        if len(sha) != 64 or not all(ch in '0123456789abcdef' for ch in sha):
            return
        with self._lock:
            items = self._load_attachment_index(space_id)
            items[sha] = {
                'name': str(meta.get('name') or ''),
                'mime': str(meta.get('mime') or ''),
                'size': int(meta.get('size') or 0),
                'sha256': sha,
                'kind': str(meta.get('kind') or attachment_kind_for_mime(str(meta.get('mime') or ''))),
            }
            path = self.attachment_index_path(space_id)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_json(path, {'items': items})
            except Exception:
                pass

    def knows_attachment(self, space_id: str, sha256: str) -> bool:
        with self._lock:
            return sha256 in self._load_attachment_index(space_id)

    def _identity(self) -> Dict[str, Any]:
        try:
            ident = self.agent.call_json('crypto.get_public_identity')
        except Exception:
            return {}
        return ident if isinstance(ident, dict) else {}

    def _require_space_roster(self, space_id: str) -> Tuple[Dict[str, Any], Dict[str, Any], str]:
        snap = self.store.load_space_snapshot(space_id)
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        if not isinstance(policy, dict) or not isinstance(eff, dict):
            raise MeshError('not_found', '空间不存在或尚未就绪')
        ident = self._identity()
        local = str(ident.get('device_key') or '')
        devs = _all_devices_map(eff)
        if not local or local not in devs:
            raise MeshError('forbidden', '本机设备不在该空间当前有效名单内')
        if policy.get('disbanded'):
            raise MeshError('forbidden', '空间已解散')
        return snap, eff, local

    def _load_upload_meta(self, space_id: str, upload_id: str) -> Optional[Dict[str, Any]]:
        if len(upload_id) != 32 or not all(ch in '0123456789abcdef' for ch in upload_id):
            return None
        path = self.meta_path(space_id, upload_id)
        if not path.is_file():
            return None
        try:
            parsed = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        if not isinstance(parsed, dict):
            return None
        if parsed.get('upload_id') != upload_id or parsed.get('space_id') != space_id:
            return None
        return parsed

    def _save_upload_meta(self, space_id: str, upload_id: str, meta: Dict[str, Any]) -> None:
        meta['updated_at'] = now_ts()
        try:
            atomic_write_json(self.meta_path(space_id, upload_id), meta)
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('chat_storage_full', f'写入上传状态失败: {exc}') from exc

    def _validate_thumb_input(
        self,
        thumb_b64: Any,
        thumb_mime: Any,
    ) -> Optional[Tuple[str, bytes]]:
        if thumb_b64 is None or thumb_b64 == '':
            return None
        if not isinstance(thumb_b64, str):
            raise MeshError('bad_request', 'thumb_b64 必须是字符串')
        try:
            raw = base64.b64decode(thumb_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise MeshError('bad_request', 'thumb_b64 不是合法 Base64') from exc
        if not raw:
            raise MeshError('bad_request', '缩略图内容不能为空')
        if len(raw) > MAX_THUMB_BYTES:
            raise MeshError('size_exceeded', '缩略图大小不能超过 32 KiB')
        if not isinstance(thumb_mime, str):
            raise MeshError('bad_request', 'thumb_mime 必须是字符串')
        mime = thumb_mime.strip().lower()
        if mime not in THUMB_MIME_WHITELIST:
            raise MeshError('bad_request', '缩略图 MIME 仅支持 image/png / image/jpeg / image/webp')
        detected = _detect_thumb_image_mime(raw)
        if not detected or detected != mime:
            raise MeshError('bad_request', '缩略图文件魔数与 MIME 不匹配')
        return mime, raw

    @staticmethod
    def _validate_duration_ms(duration_ms: Any) -> Optional[int]:
        if duration_ms is None:
            return None
        if not _is_strict_int(duration_ms):
            raise MeshError('bad_request', 'duration_ms 必须是非负整数')
        value = int(duration_ms)
        if value < 0 or value > MAX_DURATION_MS:
            raise MeshError('bad_request', 'duration_ms 超出允许范围')
        return value

    def _write_thumb_artifacts_from_meta(
        self,
        space_id: str,
        sha256: str,
        meta: Dict[str, Any],
    ) -> None:
        thumb: Optional[Tuple[str, bytes]] = None
        thumb_b64 = meta.get('thumb_b64')
        if isinstance(thumb_b64, str) and thumb_b64:
            thumb = self._validate_thumb_input(thumb_b64, meta.get('thumb_mime'))
        duration_raw = meta.get('duration_ms')
        duration: Optional[int] = None
        if _is_strict_int(duration_raw) and 0 <= int(duration_raw) <= MAX_DURATION_MS:
            duration = int(duration_raw)
        if thumb is None and duration is None:
            return
        if thumb is not None:
            _atomic_write_bytes(self.thumb_path(space_id, sha256), thumb[1])
        payload = {
            'mime': thumb[0] if thumb is not None else '',
            'duration_ms': duration,
        }
        try:
            atomic_write_json(self.thumb_meta_path(space_id, sha256), payload)
        except MeshError as exc:
            raise MeshError('chat_storage_full', f'保存附件缩略图元数据失败: {exc.message}') from exc
        except Exception as exc:
            raise MeshError('chat_storage_full', f'保存附件缩略图元数据失败: {exc}') from exc

    def attachment_thumb_meta(self, space_id: str, sha256: str) -> Optional[Dict[str, Any]]:
        if len(sha256) != 64 or not all(ch in '0123456789abcdef' for ch in sha256):
            return None
        has_thumb = self.thumb_path(space_id, sha256).is_file()
        raw_meta = read_json_or(self.thumb_meta_path(space_id, sha256), {})
        meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        duration_raw = meta.get('duration_ms')
        duration = (
            int(duration_raw)
            if _is_strict_int(duration_raw) and 0 <= int(duration_raw) <= MAX_DURATION_MS
            else None
        )
        if not has_thumb and duration is None:
            return None
        raw_mime = meta.get('mime')
        mime = raw_mime.strip().lower() if isinstance(raw_mime, str) else ''
        if mime not in THUMB_MIME_WHITELIST:
            mime = ''
        return {
            'has_thumb': has_thumb,
            'mime': mime,
            'duration_ms': duration,
        }

    def _remove_upload_files(self, space_id: str, upload_id: str, *, remove_meta: bool = True) -> None:
        paths = [
            self.part_path(space_id, upload_id),
            self.ready_path(space_id, upload_id),
            self.meta_path(space_id, upload_id),
        ]
        for path in paths:
            if path == paths[2] and not remove_meta:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _staging_usage(self, space_id: str) -> Tuple[int, int]:
        root = self.staging_root(space_id)
        if not root.is_dir():
            return 0, 0
        used = 0
        active_uploads = 0
        known_ids: set[str] = set()
        for meta_file in root.glob('*.meta.json'):
            try:
                meta = json.loads(meta_file.read_text(encoding='utf-8'))
            except (OSError, UnicodeDecodeError, ValueError):
                meta = None
            if not isinstance(meta, dict):
                continue
            uid = str(meta.get('upload_id') or '')
            if uid:
                known_ids.add(uid)
            if meta.get('state') in ('uploading', 'ready'):
                used += int(meta.get('total_size') or 0)
            if meta.get('state') == 'uploading':
                active_uploads += 1
        for path in root.rglob('*'):
            if not path.is_file():
                continue
            if path.name.endswith('.meta.json'):
                continue
            if path.name.endswith('.part') and path.name[: -len('.part')] in known_ids:
                continue
            if path.parent == self.ready_root(space_id) and path.name in known_ids:
                continue
            try:
                used += int(path.stat().st_size)
            except OSError:
                continue
        return used, active_uploads

    def peek_upload_ref(self, space_id: str, upload_id: Any) -> Optional[Dict[str, Any]]:
        try:
            self.store.space_dir(space_id)
        except MeshError:
            return None
        uid = str(upload_id or '')
        if len(uid) != 32 or not all(ch in '0123456789abcdef' for ch in uid):
            return None
        meta = self._load_upload_meta(space_id, uid)
        if not isinstance(meta, dict) or meta.get('state') != 'ready':
            return None
        ref = meta.get('attachment_ref')
        return dict(ref) if isinstance(ref, dict) else None

    def _pending_upload_ids(self, space_id: str) -> set[str]:
        ids: set[str] = set()
        cdir = self.store.space_dir(space_id) / 'chat'
        if not cdir.is_dir():
            return ids
        for path in cdir.glob('*.stream-state.json'):
            try:
                parsed = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            if not isinstance(parsed, dict):
                continue
            pending = parsed.get('pending')
            if not isinstance(pending, dict):
                continue
            refs = pending.get('attachment_refs')
            if not isinstance(refs, list):
                continue
            for ref in refs:
                if isinstance(ref, dict) and isinstance(ref.get('upload_id'), str):
                    ids.add(ref['upload_id'])
        return ids

    # ── four-step chunked upload state machine ────────────────────────────

    def begin_upload(
        self,
        space_id: str,
        *,
        name: Any,
        mime: Any,
        total_size: Any,
        expected_sha256: Any,
        thumb_b64: Any = None,
        thumb_mime: Any = None,
        duration_ms: Any = None,
    ) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        self._require_space_roster(space_id)
        clean_name = validate_attachment_name(name)
        clean_mime = validate_mime(mime)
        if not _is_strict_int(total_size) or int(total_size) < 1:
            raise MeshError('bad_request', 'total_size 必须是正整数')
        if int(total_size) > MAX_ATTACHMENT_BYTES:
            raise MeshError('size_exceeded', '单个附件不能超过 256 MiB')
        expected = validate_sha256(expected_sha256, field='expected_sha256')
        thumb = self._validate_thumb_input(thumb_b64, thumb_mime)
        clean_duration = self._validate_duration_ms(duration_ms)
        with self._staging_lock:
            self.cleanup_orphans(space_id)
            used_bytes, active_uploads = self._staging_usage(space_id)
            if active_uploads >= MAX_CONCURRENT_UPLOADS:
                raise MeshError('rate_limited', '并发附件上传数量超过上限')
            if used_bytes + int(total_size) > _staging_limit_bytes():
                raise MeshError('chat_storage_full', '附件暂存空间已满')
            upload_id = uuid.uuid4().hex
            thumb_mime_clean = thumb[0] if thumb is not None else None
            thumb_b64_clean = (
                base64.b64encode(thumb[1]).decode('ascii') if thumb is not None else None
            )
            meta = {
                'upload_id': upload_id,
                'space_id': space_id,
                'name': clean_name,
                'mime': clean_mime,
                'total_size': int(total_size),
                'expected_sha256': expected,
                'received_bytes': 0,
                'state': 'uploading',
                'chunks': [],
                'created_at': now_ts(),
                'updated_at': now_ts(),
                'finished_at': None,
                'attachment_ref': None,
                'thumb_mime': thumb_mime_clean,
                'thumb_b64': thumb_b64_clean,
                'duration_ms': clean_duration,
            }
            with self._upload_lock(space_id, upload_id):
                self._save_upload_meta(space_id, upload_id, meta)
        self._bump()
        return {
            'success': True,
            'space_id': space_id,
            'upload_id': upload_id,
            'chunk_size': CHUNK_SIZE,
            'state': 'uploading',
        }

    def append_chunk(
        self,
        space_id: str,
        *,
        upload_id: Any,
        offset: Any,
        data_b64: Any,
    ) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        self._require_space_roster(space_id)
        uid = str(upload_id or '')
        with self._upload_lock(space_id, uid):
            meta = self._load_upload_meta(space_id, uid)
            if not isinstance(meta, dict) or meta.get('state') != 'uploading':
                raise MeshError('upload_not_found', '上传任务不存在或已结束')
            if not _is_strict_int(offset) or int(offset) < 0:
                raise MeshError('bad_request', 'offset 必须是非负整数')
            if not isinstance(data_b64, str):
                raise MeshError('bad_request', 'data_b64 必须是字符串')
            try:
                raw = base64.b64decode(data_b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise MeshError('bad_request', 'data_b64 不是合法 Base64') from exc
            if len(raw) == 0:
                raise MeshError('bad_request', '附件分块不能为空')
            if len(raw) > CHUNK_SIZE:
                raise MeshError('size_exceeded', '单个分块不能超过 256 KiB')
            chunk_sha = hashlib.sha256(raw).hexdigest()
            off = int(offset)
            received = int(meta.get('received_bytes') or 0)
            total_size = int(meta.get('total_size') or 0)
            chunks = meta.get('chunks')
            chunk_list: List[Dict[str, Any]] = chunks if isinstance(chunks, list) else []
            if off < received:
                for item in chunk_list:
                    if (
                        isinstance(item, dict)
                        and item.get('offset') is not None
                        and int(item['offset']) == off
                        and item.get('length') is not None
                        and int(item['length']) == len(raw)
                        and item.get('sha256') == chunk_sha
                    ):
                        self._bump()
                        return {
                            'success': True,
                            'space_id': space_id,
                            'upload_id': uid,
                            'received_bytes': received,
                            'state': 'uploading',
                        }
                raise MeshError('invalid_offset', '分块偏移不连续')
            if off > received:
                raise MeshError('invalid_offset', '分块偏移不连续')
            if off + len(raw) > total_size:
                self._remove_upload_files(space_id, uid)
                raise MeshError('size_exceeded', '附件分块总长度超过声明大小')
            part = self.part_path(space_id, uid)
            if off > 0 and not part.is_file():
                raise MeshError('upload_not_found', '附件暂存文件不存在')
            try:
                part.parent.mkdir(parents=True, exist_ok=True)
                if off == 0:
                    mode = 'wb'
                else:
                    mode = 'r+b' if part.is_file() else 'wb'
                with open(part, mode) as handle:
                    handle.seek(off)
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError as exc:
                raise MeshError('chat_storage_full', f'写入附件暂存失败: {exc}') from exc
            chunk_list.append({'offset': off, 'length': len(raw), 'sha256': chunk_sha})
            meta['chunks'] = chunk_list
            meta['received_bytes'] = off + len(raw)
            self._save_upload_meta(space_id, uid, meta)
            self._bump()
            return {
                'success': True,
                'space_id': space_id,
                'upload_id': uid,
                'received_bytes': int(meta['received_bytes']),
                'state': 'uploading',
            }

    def finish_upload(self, space_id: str, upload_id: Any) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        self._require_space_roster(space_id)
        uid = str(upload_id or '')
        with self._upload_lock(space_id, uid):
            meta = self._load_upload_meta(space_id, uid)
            if not isinstance(meta, dict):
                raise MeshError('upload_not_found', '上传任务不存在')
            if meta.get('state') != 'uploading':
                raise MeshError('bad_request', '上传任务已完成或已结束')
            total_size = int(meta.get('total_size') or 0)
            received = int(meta.get('received_bytes') or 0)
            part = self.part_path(space_id, uid)
            ready = self.ready_path(space_id, uid)
            expected_sha = str(meta.get('expected_sha256') or '')
            if not part.is_file() and ready.is_file():
                try:
                    ready_size = int(ready.stat().st_size)
                    ready_sha = _file_sha256(ready)
                except OSError as exc:
                    raise MeshError('blob_mismatch', '附件就绪文件不可读') from exc
                if (
                    received == total_size
                    and ready_size == total_size
                    and ready_sha == expected_sha
                ):
                    self._write_thumb_artifacts_from_meta(space_id, expected_sha, meta)
                    ref = {
                        'upload_id': uid,
                        'kind': attachment_kind_for_mime(str(meta.get('mime') or '')),
                        'name': str(meta.get('name') or ''),
                        'mime': str(meta.get('mime') or ''),
                        'size': total_size,
                        'sha256': expected_sha,
                    }
                    meta['state'] = 'ready'
                    meta['finished_at'] = now_ts()
                    meta['attachment_ref'] = ref
                    self._save_upload_meta(space_id, uid, meta)
                    self._bump()
                    return {
                        'success': True,
                        'space_id': space_id,
                        'upload_id': uid,
                        'state': 'ready',
                        'attachment_ref': ref,
                    }
                raise MeshError('blob_mismatch', '附件内容与声明不一致')
            if received != total_size or not part.is_file():
                raise MeshError('blob_mismatch', '附件总长度与声明不一致')
            try:
                actual_size = int(part.stat().st_size)
            except OSError as exc:
                raise MeshError('blob_mismatch', '附件暂存文件不可读') from exc
            if actual_size != total_size:
                raise MeshError('blob_mismatch', '附件总长度与声明不一致')
            try:
                digest = _file_sha256(part)
            except OSError as exc:
                raise MeshError('blob_mismatch', '附件校验失败') from exc
            if digest != str(meta.get('expected_sha256') or ''):
                raise MeshError('blob_mismatch', '附件 SHA-256 与声明不一致')
            try:
                ready.parent.mkdir(parents=True, exist_ok=True)
                os.replace(part, ready)
                os.utime(ready, None)
            except OSError as exc:
                raise MeshError('chat_storage_full', f'保存附件就绪文件失败: {exc}') from exc
            self._write_thumb_artifacts_from_meta(space_id, digest, meta)
            ref = {
                'upload_id': uid,
                'kind': attachment_kind_for_mime(str(meta.get('mime') or '')),
                'name': str(meta.get('name') or ''),
                'mime': str(meta.get('mime') or ''),
                'size': total_size,
                'sha256': str(meta.get('expected_sha256') or ''),
            }
            meta['state'] = 'ready'
            meta['finished_at'] = now_ts()
            meta['attachment_ref'] = ref
            self._save_upload_meta(space_id, uid, meta)
            self._bump()
            return {
                'success': True,
                'space_id': space_id,
                'upload_id': uid,
                'state': 'ready',
                'attachment_ref': ref,
            }

    def abort_upload(self, space_id: str, upload_id: Any) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        self._require_space_roster(space_id)
        uid = str(upload_id or '')
        if len(uid) == 32 and all(ch in '0123456789abcdef' for ch in uid):
            with self._upload_lock(space_id, uid):
                with self._lock:
                    if int(self._send_refs.get((space_id, uid)) or 0) > 0:
                        raise MeshError('bad_request', '附件正在发送中，暂不能取消')
                self._remove_upload_files(space_id, uid)
                with self._lock:
                    self._send_refs.pop((space_id, uid), None)
            self._bump()
        return {'success': True, 'space_id': space_id, 'upload_id': uid, 'state': 'aborted'}

    def cleanup_orphans(self, space_id: Optional[str] = None) -> int:
        with self._staging_lock:
            return self._cleanup_orphans_locked(space_id)

    def _cleanup_orphans_locked(self, space_id: Optional[str] = None) -> int:
        removed = 0
        if space_id is not None:
            space_ids = [space_id]
        elif self.store.spaces_dir.is_dir():
            space_ids = [
                entry.name
                for entry in self.store.spaces_dir.iterdir()
                if entry.is_dir() and len(entry.name) == 32
                and all(ch in '0123456789abcdef' for ch in entry.name)
            ]
        else:
            space_ids = []
        now = now_ts()
        for sid in space_ids:
            root = self.staging_root(sid)
            if not root.is_dir():
                continue
            protected_ids = self._pending_upload_ids(sid)
            for meta_file in sorted(root.glob('*.meta.json')):
                upload_id = meta_file.name[: -len('.meta.json')]
                if len(upload_id) != 32:
                    continue
                if upload_id in protected_ids:
                    continue
                with self._lock:
                    if int(self._send_refs.get((sid, upload_id)) or 0) > 0:
                        continue
                meta = self._load_upload_meta(sid, upload_id)
                part = self.part_path(sid, upload_id)
                ready = self.ready_path(sid, upload_id)
                activity = _upload_activity_ts(meta, part, ready, meta_file)
                if activity <= 0 or now - activity < ORPHAN_TTL_SECONDS:
                    continue
                self._remove_upload_files(sid, upload_id)
                removed += 1
            for path in list(root.glob('*.part')):
                upload_id = path.name[: -len('.part')]
                if upload_id in protected_ids:
                    continue
                if self.meta_path(sid, upload_id).is_file():
                    continue
                try:
                    if now - int(path.stat().st_mtime) >= ORPHAN_TTL_SECONDS:
                        path.unlink(missing_ok=True)
                        removed += 1
                except OSError:
                    pass
            ready_dir = self.ready_root(sid)
            if ready_dir.is_dir():
                for path in list(ready_dir.iterdir()):
                    if not path.is_file():
                        continue
                    upload_id = path.name
                    if upload_id in protected_ids:
                        continue
                    with self._lock:
                        if int(self._send_refs.get((sid, upload_id)) or 0) > 0:
                            continue
                    if self.meta_path(sid, upload_id).is_file():
                        continue
                    try:
                        if now - int(path.stat().st_mtime) >= ORPHAN_TTL_SECONDS:
                            path.unlink(missing_ok=True)
                            removed += 1
                    except OSError:
                        pass
        return removed

    # ── send references & pinned promotion ────────────────────────────────

    def acquire_send_ref(
        self,
        space_id: str,
        upload_id: Any,
        sha256: Any = None,
    ) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        uid = str(upload_id or '')
        if len(uid) != 32 or not all(ch in '0123456789abcdef' for ch in uid):
            raise MeshError('upload_not_found', '上传任务不存在')
        with self._upload_lock(space_id, uid):
            meta = self._load_upload_meta(space_id, uid)
            if not isinstance(meta, dict) or meta.get('state') != 'ready':
                raise MeshError('upload_not_found', '附件上传尚未完成')
            ref = meta.get('attachment_ref')
            if not isinstance(ref, dict):
                raise MeshError('upload_not_found', '附件引用不存在')
            expected_sha = str(ref.get('sha256') or '')
            if sha256 is not None and str(sha256) != expected_sha:
                raise MeshError('blob_mismatch', '附件引用 SHA-256 不匹配')
            ready = self.ready_path(space_id, uid)
            if not ready.is_file():
                raise MeshError('upload_not_found', '附件暂存已过期或已清理')
            stamp = int(meta.get('finished_at') or meta.get('updated_at') or 0)
            try:
                stamp = min(stamp, int(ready.stat().st_mtime)) if stamp > 0 else int(ready.stat().st_mtime)
            except OSError:
                pass
            if stamp > 0 and now_ts() - stamp >= ORPHAN_TTL_SECONDS:
                self._remove_upload_files(space_id, uid)
                raise MeshError('upload_not_found', '附件暂存已过期')
            with self._lock:
                key = (space_id, uid)
                self._send_refs[key] = int(self._send_refs.get(key) or 0) + 1
            return {
                'upload_id': uid,
                'kind': str(ref.get('kind') or 'file'),
                'name': str(ref.get('name') or ''),
                'mime': str(ref.get('mime') or ''),
                'size': int(ref.get('size') or 0),
                'sha256': expected_sha,
            }

    def release_send_ref(self, space_id: str, upload_id: Any) -> None:
        uid = str(upload_id or '')
        with self._lock:
            key = (space_id, uid)
            current = int(self._send_refs.get(key) or 0) - 1
            if current <= 0:
                self._send_refs.pop(key, None)
            else:
                self._send_refs[key] = current

    def pin_upload(self, space_id: str, upload_id: Any, sha256: Any = None) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        uid = str(upload_id or '')
        expected = str(sha256 or '')
        if expected and (len(expected) != 64 or not all(ch in '0123456789abcdef' for ch in expected)):
            raise MeshError('blob_mismatch', '附件 SHA-256 非法')
        try:
            with self._upload_lock(space_id, uid):
                meta = self._load_upload_meta(space_id, uid)
                ready = self.ready_path(space_id, uid)
                if not isinstance(meta, dict):
                    if expected and (self.pinned_root(space_id) / expected).is_file():
                        self.release_send_ref(space_id, uid)
                        return {'success': True, 'sha256': expected, 'state': 'pinned'}
                    raise MeshError('upload_not_found', '附件上传不存在')
                ref = meta.get('attachment_ref')
                if not isinstance(ref, dict):
                    raise MeshError('upload_not_found', '附件引用不存在')
                target_sha = str(ref.get('sha256') or '')
                if expected and expected != target_sha:
                    raise MeshError('blob_mismatch', '附件引用 SHA-256 不匹配')
                if not ready.is_file():
                    if (self.pinned_root(space_id) / target_sha).is_file():
                        self._remove_upload_files(space_id, uid)
                        self.release_send_ref(space_id, uid)
                        return {'success': True, 'sha256': target_sha, 'state': 'pinned'}
                    raise MeshError('upload_not_found', '附件暂存文件不存在')
                try:
                    if _file_sha256(ready) != target_sha:
                        raise MeshError('blob_mismatch', '附件内容校验失败')
                except OSError as exc:
                    raise MeshError('blob_mismatch', '附件内容校验失败') from exc
                pinned_dir = self.pinned_root(space_id)
                try:
                    pinned_dir.mkdir(parents=True, exist_ok=True)
                    target = pinned_dir / target_sha
                    os.replace(ready, target)
                    os.utime(target, None)
                except OSError as exc:
                    raise MeshError('chat_storage_full', f'附件转为 pinned 失败: {exc}') from exc
                self._remove_upload_files(space_id, uid)
                self.release_send_ref(space_id, uid)
                self.remember_attachment_meta(space_id, {
                    'name': ref.get('name'),
                    'mime': ref.get('mime'),
                    'size': ref.get('size'),
                    'sha256': target_sha,
                    'kind': ref.get('kind'),
                })
                return {'success': True, 'sha256': target_sha, 'state': 'pinned'}
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('chat_storage_full', f'附件固定保存失败: {exc}') from exc

    # ── pinned/cache state, retention degradation & LRU ───────────────────

    def blob_path(self, space_id: str, sha256: str) -> Optional[Path]:
        pinned = self.pinned_root(space_id) / sha256
        if pinned.is_file():
            return pinned
        cached = self.cache_root(space_id) / sha256
        if cached.is_file():
            return cached
        return None

    def attachment_state(self, space_id: str, sha256: str) -> str:
        pinned = self.pinned_root(space_id) / sha256
        if pinned.is_file():
            return 'pinned'
        cached = self.cache_root(space_id) / sha256
        if cached.is_file():
            try:
                os.utime(cached, None)
            except OSError:
                pass
            return 'cached'
        with self._fetch_lock:
            task = self._fetch_tasks.get((space_id, sha256))
            if isinstance(task, dict) and task.get('state') == 'fetching':
                return 'fetching'
        return 'missing'

    def read_blob_range(
        self,
        space_id: str,
        sha256: str,
        offset: int,
        length: int,
    ) -> Tuple[bytes, int]:
        if (
            not isinstance(sha256, str)
            or len(sha256) != 64
            or not all(ch in '0123456789abcdef' for ch in sha256)
        ):
            raise MeshError('not_found', '附件不存在')
        path = self.blob_path(space_id, sha256)
        if path is None:
            raise MeshError('not_found', '附件不存在')
        try:
            total_size = int(path.stat().st_size)
        except OSError as exc:
            raise MeshError('not_found', '附件不可读') from exc
        if offset < 0 or offset > total_size:
            raise MeshError('not_found', '附件偏移越界')
        try:
            with open(path, 'rb') as handle:
                handle.seek(offset)
                data = handle.read(length)
        except OSError as exc:
            raise MeshError('not_found', '附件读取失败') from exc
        if path.parent == self.cache_root(space_id):
            try:
                os.utime(path, None)
            except OSError:
                pass
        return data, total_size

    def sync_pinned_references(self, space_id: str, referenced_shas: Any) -> int:
        referenced = {str(sha) for sha in referenced_shas}
        pinned_dir = self.pinned_root(space_id)
        if not pinned_dir.is_dir():
            return 0
        moved = 0
        cache_dir = self.cache_root(space_id)
        for path in list(pinned_dir.iterdir()):
            if not path.is_file():
                continue
            if path.name in referenced:
                continue
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                dest = cache_dir / path.name
                os.replace(path, dest)
                os.utime(dest, None)
                moved += 1
            except OSError:
                continue
        self.enforce_cache_lru(space_id)
        return moved

    def enforce_cache_lru(self, space_id: str) -> int:
        cache_dir = self.cache_root(space_id)
        if not cache_dir.is_dir():
            return 0
        files: List[Tuple[int, int, Path]] = []
        total = 0
        for path in cache_dir.iterdir():
            if not path.is_file() or path.name.endswith('.part'):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            files.append((int(st.st_mtime_ns), int(st.st_size), path))
            total += int(st.st_size)
        if total <= MAX_CACHE_BYTES:
            return 0
        removed = 0
        files.sort(key=lambda item: item[0])
        for _mtime, size, path in files:
            if total <= MAX_CACHE_BYTES:
                break
            try:
                path.unlink(missing_ok=True)
                total -= size
                removed += 1
            except OSError:
                continue
        return removed

    # ── background fetch state machine ────────────────────────────────────

    def _scan_message_meta(self, space_id: str, sha256: str) -> Optional[Dict[str, Any]]:
        method = getattr(self.chat_store, 'attachment_meta_for_sha', None)
        if callable(method):
            try:
                meta = method(space_id, sha256)
            except Exception:
                meta = None
            else:
                if isinstance(meta, dict):
                    self.remember_attachment_meta(space_id, meta)
                    return meta
                known = self._load_attachment_index(space_id).get(sha256)
                return known if isinstance(known, dict) else None
        valid_devices: Dict[str, str] = {}
        try:
            snap = self.store.load_space_snapshot(space_id)
            eff = snap.get('effective_roster')
            if isinstance(eff, dict):
                valid_devices = {
                    dkey: acct for dkey, (acct, _dev) in _all_devices_map(eff).items()
                }
        except Exception:
            return None
        if not valid_devices:
            return None
        local_device = str(self._identity().get('device_key') or '')
        local_blob = self.blob_path(space_id, sha256)
        actual_size: Optional[int] = None
        if local_blob is not None:
            try:
                actual_size = int(local_blob.stat().st_size)
            except OSError:
                actual_size = None
        cdir = self.store.space_dir(space_id) / 'chat'
        if not cdir.is_dir():
            return None
        candidates: List[Tuple[int, int, Dict[str, Any]]] = []
        order = 0
        for path in sorted(cdir.glob('*.messages.jsonl')):
            try:
                lines = path.read_bytes().splitlines()
            except OSError:
                continue
            for raw_line in lines:
                if not raw_line.strip():
                    continue
                try:
                    record = json.loads(raw_line.decode('utf-8'))
                except (UnicodeDecodeError, ValueError):
                    continue
                message = record.get('message') if isinstance(record, dict) else None
                if not isinstance(message, dict):
                    continue
                author = str(message.get('author_device') or '')
                expected_account = valid_devices.get(author)
                if expected_account is None or str(message.get('author_account') or '') != expected_account:
                    continue
                for att in message.get('attachments') or []:
                    if isinstance(att, dict) and att.get('sha256') == sha256:
                        verify = getattr(self.agent, 'call_json', None)
                        if callable(verify):
                            try:
                                verify('crypto.verify_chat_message', message)
                            except Exception:
                                continue
                        meta = {
                            'name': str(att.get('name') or ''),
                            'mime': str(att.get('mime') or ''),
                            'size': int(att.get('size') or 0),
                            'sha256': sha256,
                            'kind': str(att.get('kind') or 'file'),
                        }
                        size_matches = actual_size is not None and int(meta['size']) == actual_size
                        own = bool(local_device) and author == local_device
                        priority = 0 if (size_matches or (actual_size is None and own)) else 1
                        candidates.append((priority, order, meta))
                        order += 1
                        break
        if not candidates:
            known = self._load_attachment_index(space_id).get(sha256)
            return known if isinstance(known, dict) else None
        meta = min(candidates, key=lambda item: (item[0], item[1]))[2]
        self.remember_attachment_meta(space_id, meta)
        return meta

    def _is_attachment_referenced(self, space_id: str, sha256: str) -> bool:
        checker = getattr(self.chat_store, 'message_references_sha', None)
        if callable(checker):
            try:
                return bool(checker(space_id, sha256))
            except Exception:
                return False
        cdir = self.store.space_dir(space_id) / 'chat'
        if not cdir.is_dir():
            return False
        for path in sorted(cdir.glob('*.messages.jsonl')):
            try:
                lines = path.read_bytes().splitlines()
            except OSError:
                continue
            for raw_line in lines:
                if not raw_line.strip():
                    continue
                try:
                    record = json.loads(raw_line.decode('utf-8'))
                except (UnicodeDecodeError, ValueError):
                    continue
                message = record.get('message') if isinstance(record, dict) else None
                if not isinstance(message, dict):
                    continue
                for att in message.get('attachments') or []:
                    if isinstance(att, dict) and att.get('sha256') == sha256:
                        return True
        return False

    def get_attachment_thumb(self, space_id: str, sha256: Any) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        self._require_space_roster(space_id)
        if not isinstance(sha256, str) or len(sha256) != 64 or not all(
            ch in '0123456789abcdef' for ch in sha256
        ):
            return {'success': False, 'code': 'bad_request', 'error': 'sha256 必须是 64 位小写十六进制'}
        sha = sha256
        if not self._is_attachment_referenced(space_id, sha):
            return {'success': False, 'code': 'not_found', 'error': '附件未被本空间消息引用'}
        thumb = self.thumb_path(space_id, sha)
        if not thumb.is_file():
            return {'success': False, 'code': 'not_found', 'error': '缩略图不存在'}
        try:
            if int(thumb.stat().st_size) > MAX_THUMB_BYTES:
                return {'success': False, 'code': 'not_found', 'error': '缩略图不存在'}
            raw = thumb.read_bytes()
        except OSError:
            return {'success': False, 'code': 'not_found', 'error': '缩略图不可读'}
        raw_meta = read_json_or(self.thumb_meta_path(space_id, sha), {})
        meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        raw_mime = meta.get('mime')
        mime = raw_mime.strip().lower() if isinstance(raw_mime, str) else ''
        if mime not in THUMB_MIME_WHITELIST:
            mime = _detect_thumb_image_mime(raw)
        if mime not in THUMB_MIME_WHITELIST:
            return {'success': False, 'code': 'not_found', 'error': '缩略图不存在'}
        result: Dict[str, Any] = {
            'success': True,
            'sha256': sha,
            'mime': mime,
            'data_b64': base64.b64encode(raw).decode('ascii'),
        }
        duration_raw = meta.get('duration_ms')
        if _is_strict_int(duration_raw) and 0 <= int(duration_raw) <= MAX_DURATION_MS:
            result['duration_ms'] = int(duration_raw)
        return result

    def get_attachment_preview_info(self, space_id: str, sha256: Any) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        self._require_space_roster(space_id)
        if not isinstance(sha256, str) or len(sha256) != 64 or not all(
            ch in '0123456789abcdef' for ch in sha256
        ):
            return {'success': False, 'code': 'bad_request', 'error': 'sha256 必须是 64 位小写十六进制'}
        sha = sha256
        meta = self._scan_message_meta(space_id, sha)
        if meta is None or not self._is_attachment_referenced(space_id, sha):
            return {'success': False, 'code': 'not_found', 'error': '附件未被本空间消息引用'}
        name = str(meta.get('name') or '')
        mime = str(meta.get('mime') or '')
        inline_image = is_inline_image_mime(mime)
        inline_video = is_inline_video_mime(mime)
        inline = inline_image or inline_video
        thumb_info = self.attachment_thumb_meta(space_id, sha) or {}
        return {
            'success': True,
            'space_id': space_id,
            'sha256': sha,
            'name': name,
            'kind': str(meta.get('kind') or attachment_kind_for_mime(mime)),
            'mime': mime,
            'size': int(meta.get('size') or 0),
            'state': self.attachment_state(space_id, sha),
            'inline': inline,
            'inline_preview': inline,
            'inline_image': inline_image,
            'inline_video': inline_video,
            'preview_type': 'image' if inline_image else ('video' if inline_video else ''),
            'has_thumb': bool(thumb_info.get('has_thumb')),
            'duration_ms': thumb_info.get('duration_ms'),
            'headers': response_headers_for_attachment(name, mime),
        }

    def _peer_candidates(
        self,
        space_id: str,
        peer_device_key: str,
    ) -> List[Tuple[str, Optional[Tuple[str, int]]]]:
        snap = self.store.load_space_snapshot(space_id)
        eff = snap.get('effective_roster')
        if not isinstance(eff, dict):
            raise MeshError('not_found', '空间尚未就绪')
        devs = _all_devices_map(eff)
        ident = self._identity()
        local = str(ident.get('device_key') or '')
        regs = self.store.load_registrations(space_id)
        join_req = read_json_or(self.store.space_dir(space_id) / 'join-request.json', None)

        def endpoints_for(dkey: str) -> List[Tuple[str, int]]:
            out: List[Tuple[str, int]] = []
            reg = regs.get(dkey) or {}
            for item in reg.get('endpoints') or []:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    try:
                        out.append((str(item[0]), int(item[1])))
                    except (TypeError, ValueError):
                        continue
            if isinstance(join_req, dict):
                for item in join_req.get('endpoints') or []:
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        try:
                            ep = (str(item[0]), int(item[1]))
                        except (TypeError, ValueError):
                            continue
                        if ep not in out:
                            out.append(ep)
            return out

        clean_ref = str(peer_device_key or '').strip()
        if clean_ref:
            for dkey in devs:
                if clean_ref in (dkey, device_id_of(dkey)):
                    if dkey == local:
                        raise MeshError('forbidden', '不能从本机拉取附件')
                    eps = endpoints_for(dkey)
                    return [(dkey, eps[0] if eps else None)]
            if clean_ref in devs:
                eps = endpoints_for(clean_ref)
                return [(clean_ref, eps[0] if eps else None)]
            raise MeshError('forbidden', '指定对端设备不在该空间当前有效名单内')
        out: List[Tuple[str, Optional[Tuple[str, int]]]] = []
        for dkey in sorted(devs.keys()):
            if dkey == local:
                continue
            eps = endpoints_for(dkey)
            out.append((dkey, eps[0] if eps else None))
        return out

    def preview_url_for(self, space_id: str, sha256: str) -> str:
        return f'/api/group-mesh/chat-blob/{space_id}/{sha256}'

    def _task_snapshot(self, task: Dict[str, Any]) -> Dict[str, Any]:
        sid = str(task.get('space_id') or '')
        sha = str(task.get('sha256') or '')
        state = str(task.get('state') or 'failed')
        snap: Dict[str, Any] = {
            'success': True,
            'space_id': sid,
            'sha256': sha,
            'state': state,
            'bytes_done': int(task.get('bytes_done') or 0),
            'total_bytes': int(task.get('total_bytes') or 0),
            'error': task.get('error'),
        }
        if state in ('cached', 'pinned') and sid and sha:
            snap['url'] = self.preview_url_for(sid, sha)
        return snap

    def fetch_attachment(
        self,
        space_id: str,
        sha256: Any,
        peer_device_key: Any = '',
    ) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        sha = validate_sha256(sha256)
        _snap, _eff, local = self._require_space_roster(space_id)
        del local
        meta = self._scan_message_meta(space_id, sha)
        if meta is None:
            raise MeshError('not_found', '附件未被本空间消息引用')
        existing_path = self.blob_path(space_id, sha)
        if existing_path is not None:
            if existing_path.parent == self.cache_root(space_id):
                try:
                    os.utime(existing_path, None)
                except OSError:
                    pass
            try:
                size = int(existing_path.stat().st_size)
            except OSError:
                size = int(meta.get('size') or 0)
            return {
                'success': True,
                'space_id': space_id,
                'sha256': sha,
                'state': 'cached',
                'bytes_done': size,
                'total_bytes': size,
                'url': self.preview_url_for(space_id, sha),
                'error': None,
            }
        peer_ref = str(peer_device_key or '').strip()
        if peer_ref:
            self._peer_candidates(space_id, peer_ref)
        key = (space_id, sha)
        with self._fetch_lock:
            task = self._fetch_tasks.get(key)
            if isinstance(task, dict) and task.get('state') == 'fetching':
                return self._task_snapshot(task)
            active_for_peer = sum(
                1
                for item in self._fetch_tasks.values()
                if isinstance(item, dict)
                and item.get('state') == 'fetching'
                and str(item.get('space_id') or '') == space_id
                and (
                    not peer_ref
                    or str(item.get('peer_device_key') or '') in ('', peer_ref)
                )
            )
            if active_for_peer >= 2:
                raise MeshError('rate_limited', '单对端并发附件拉取任务超过上限')
            active = sum(
                1 for item in self._fetch_tasks.values()
                if isinstance(item, dict) and item.get('state') == 'fetching'
            )
            if active >= MAX_CONCURRENT_FETCH_TASKS:
                raise MeshError('rate_limited', '并发附件拉取任务过多')
            total_bytes = int(meta.get('size') or 0)
            if total_bytes <= 0 or total_bytes > MAX_ATTACHMENT_BYTES:
                raise MeshError('size_exceeded', '附件声明大小非法')
            new_task: Dict[str, Any] = {
                'space_id': space_id,
                'sha256': sha,
                'state': 'fetching',
                'bytes_done': 0,
                'total_bytes': total_bytes,
                'error': None,
                'peer_device_key': peer_ref,
                'started_at': now_ts(),
                'finished_at': None,
            }
            self._fetch_tasks[key] = new_task
            thread = threading.Thread(
                target=self._fetch_worker,
                args=(space_id, sha, total_bytes, peer_ref),
                name=f'gm-chat-fetch-{sha[:8]}',
                daemon=True,
            )
            self._fetch_threads[key] = thread
            thread.start()
            self._bump()
            return self._task_snapshot(new_task)

    def _fetch_worker(self, space_id: str, sha: str, total_bytes: int, peer_ref: str) -> None:
        key = (space_id, sha)
        cache_dir = self.cache_root(space_id)
        part = cache_dir / f'{sha}.part'
        try:
            candidates = self._peer_candidates(space_id, peer_ref)
            if not candidates:
                raise MeshError('not_found', '没有可用的成员端点')
            last_error: Optional[MeshError] = None
            for dkey, ep in candidates:
                try:
                    self._download_from_peer(space_id, dkey, ep, sha, total_bytes, part, key)
                    self._finalize_cached_blob(space_id, sha, part, total_bytes)
                    with self._fetch_lock:
                        task = self._fetch_tasks.get(key)
                        if isinstance(task, dict):
                            task['state'] = 'cached'
                            task['bytes_done'] = total_bytes
                            task['total_bytes'] = total_bytes
                            task['error'] = None
                            task['finished_at'] = now_ts()
                            self._fetch_threads.pop(key, None)
                    self._bump()
                    return
                except MeshError as exc:
                    last_error = exc
                except Exception as exc:
                    last_error = MeshError('internal', str(exc))
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
            error = last_error or MeshError('not_found', '附件拉取失败')
            with self._fetch_lock:
                task = self._fetch_tasks.get(key)
                if isinstance(task, dict):
                    task['state'] = 'failed'
                    task['error'] = error.code
                    task['finished_at'] = now_ts()
                    self._fetch_threads.pop(key, None)
            self._bump()
        except Exception as exc:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            code = exc.code if isinstance(exc, MeshError) else 'internal'
            with self._fetch_lock:
                task = self._fetch_tasks.get(key)
                if isinstance(task, dict):
                    task['state'] = 'failed'
                    task['error'] = code
                    task['finished_at'] = now_ts()
                    self._fetch_threads.pop(key, None)
            self._bump()

    def _download_from_peer(
        self,
        space_id: str,
        peer_device_key: str,
        endpoint: Optional[Tuple[str, int]],
        sha: str,
        total_bytes: int,
        part: Path,
        task_key: Tuple[str, str],
    ) -> None:
        max_allowed = min(total_bytes, MAX_ATTACHMENT_BYTES)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.unlink(missing_ok=True)
        offset = 0
        call: Any = getattr(self.agent, 'call', None)
        if not callable(call):
            raise MeshError('internal', '伴生进程不可用')
        with open(part, 'wb') as handle:
            while offset < total_bytes:
                length = min(CHUNK_SIZE, total_bytes - offset)
                request: Dict[str, Any] = {
                    'peer_device_key': peer_device_key,
                    'space_id': space_id,
                    'op': 'chat.fetch_blob',
                    'params': {
                        'space_id': space_id,
                        'sha256': sha,
                        'offset': offset,
                        'length': length,
                    },
                }
                if endpoint is not None:
                    request['endpoint'] = [endpoint[0], int(endpoint[1])]
                outer, raw = cast(Tuple[Any, Any], call('net.rpc_call', request, b''))
                resp = outer.get('response') if isinstance(outer, dict) else None
                if not isinstance(resp, dict):
                    raise MeshError('internal', '对端返回了非法响应')
                if resp.get('success') is False:
                    raise MeshError(
                        str(resp.get('code') or 'internal'),
                        str(resp.get('error') or '对端拒绝附件拉取'),
                    )
                chunk = raw if isinstance(raw, (bytes, bytearray)) else b''
                if not chunk:
                    raise MeshError('not_found', '对端返回了空分块')
                if len(chunk) > CHUNK_SIZE:
                    raise MeshError('size_exceeded', '对端返回分块超过上限')
                if offset + len(chunk) > max_allowed:
                    raise MeshError('size_exceeded', '附件超过声明大小')
                handle.write(chunk)
                offset += len(chunk)
                with self._fetch_lock:
                    task = self._fetch_tasks.get(task_key)
                    if isinstance(task, dict):
                        task['bytes_done'] = offset
                self._bump()
            handle.flush()
            os.fsync(handle.fileno())
        if offset != total_bytes:
            raise MeshError('blob_mismatch', '附件长度与声明不一致')
        if _file_sha256(part) != sha:
            raise MeshError('blob_mismatch', '附件 SHA-256 校验失败')

    def _finalize_cached_blob(
        self,
        space_id: str,
        sha: str,
        part: Path,
        total_bytes: int,
    ) -> None:
        pinned = self.pinned_root(space_id) / sha
        if pinned.is_file():
            part.unlink(missing_ok=True)
            return
        cache_path = self.cache_root(space_id) / sha
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part, cache_path)
            os.utime(cache_path, None)
        except OSError as exc:
            raise MeshError('chat_storage_full', f'附件缓存落盘失败: {exc}') from exc
        self.enforce_cache_lru(space_id)
        if not cache_path.is_file():
            raise MeshError('chat_storage_full', '附件缓存空间不足，未能保留缓存')
        try:
            cached_size = int(cache_path.stat().st_size)
        except OSError as exc:
            raise MeshError('chat_storage_full', '附件缓存文件不可读') from exc
        if cached_size != total_bytes:
            raise MeshError('blob_mismatch', '附件缓存长度与声明不一致')

    def attachment_status(self, space_id: str, sha256: Any) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        self._require_space_roster(space_id)
        sha = validate_sha256(sha256)
        path = self.blob_path(space_id, sha)
        meta = self._scan_message_meta(space_id, sha)
        if path is not None:
            if path.parent == self.cache_root(space_id):
                try:
                    os.utime(path, None)
                except OSError:
                    pass
            try:
                size = int(path.stat().st_size)
            except OSError:
                size = int((meta or {}).get('size') or 0)
            return {
                'success': True,
                'space_id': space_id,
                'sha256': sha,
                'state': 'cached',
                'bytes_done': size,
                'total_bytes': size,
                'url': self.preview_url_for(space_id, sha),
                'error': None,
            }
        with self._fetch_lock:
            task = self._fetch_tasks.get((space_id, sha))
            if isinstance(task, dict):
                if task.get('state') == 'fetching' or task.get('state') == 'failed':
                    return self._task_snapshot(task)
                if task.get('state') == 'cached':
                    return {
                        'success': True,
                        'space_id': space_id,
                        'sha256': sha,
                        'state': 'failed',
                        'bytes_done': 0,
                        'total_bytes': int(task.get('total_bytes') or 0),
                        'error': 'not_found',
                    }
                return self._task_snapshot(task)
        if meta is None:
            raise MeshError('not_found', '附件未被本空间消息引用')
        return {
            'success': True,
            'space_id': space_id,
            'sha256': sha,
            'state': 'failed',
            'bytes_done': 0,
            'total_bytes': int(meta.get('size') or 0),
            'error': 'not_found',
        }

    get_chat_attachment_status = attachment_status
    fetch_chat_attachment = fetch_attachment
    get_chat_attachment_thumb = get_attachment_thumb
    get_chat_attachment_preview_info = get_attachment_preview_info

    # ── safe attachment export ────────────────────────────────────────────

    def _protected_targets(self) -> List[Path]:
        root = self.store.root
        return [
            root / 'account',
            root / 'identity',
            self.store.spaces_dir,
        ]

    def _ensure_not_protected(self, target: Path) -> None:
        real = Path(os.path.realpath(str(target)))
        for guarded in self._protected_targets():
            if _paths_overlap(real, guarded):
                raise MeshError('policy_permission_denied', '目标路径属于受保护的程序数据目录')
        checker = getattr(self._coord, 'is_protected_path', None)
        if callable(checker):
            try:
                if bool(checker(real)) or bool(checker(target)):
                    raise MeshError('policy_permission_denied', '目标路径属于受保护的程序数据目录')
            except MeshError:
                raise
            except Exception as exc:
                raise MeshError('policy_permission_denied', '目标路径属于受保护的程序数据目录') from exc
        try:
            from shell.backend.protected_paths import is_protected
        except Exception:
            return
        try:
            protected = bool(is_protected(target))
        except Exception:
            protected = True
        if protected:
            raise MeshError('policy_permission_denied', '目标路径属于受保护的程序数据目录')

    def _validate_destination(self, space_id: str, raw_destination: Any) -> Path:
        if raw_destination in (None, ''):
            root = self.downloads_root(space_id)
            pre_resolved = Path(os.path.realpath(str(root)))
            self._ensure_not_protected(pre_resolved)
            try:
                root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise MeshError('bad_request', f'无法创建下载目录: {exc}') from exc
            resolved = Path(os.path.realpath(str(root)))
            if not resolved.is_dir():
                raise MeshError('bad_request', '下载目录不可用')
            self._ensure_not_protected(resolved)
            return resolved
        if not isinstance(raw_destination, str):
            raise MeshError('bad_request', 'destination 必须是字符串')
        text = raw_destination.strip()
        if not text or '\x00' in text:
            raise MeshError('bad_request', 'destination 非法')
        if os.name == 'nt' and len(text) >= 2 and text[1] == ':' and (
            len(text) == 2 or text[2] not in ('/', '\\')
        ):
            raise MeshError('bad_request', 'destination 不能是盘符相对路径')
        expanded = Path(text).expanduser()
        if not expanded.is_absolute():
            raise MeshError('bad_request', 'destination 必须是绝对路径')
        probe = expanded
        while True:
            if os.path.islink(str(probe)):
                raise MeshError('bad_request', 'destination 不能包含符号链接')
            parent = probe.parent
            if parent == probe:
                break
            probe = parent
        resolved = Path(os.path.realpath(str(expanded)))
        self._ensure_not_protected(resolved)
        if not resolved.is_dir():
            raise MeshError('bad_request', 'destination 必须是已存在的目录')
        return resolved

    def save_attachment(
        self,
        space_id: str,
        sha256: Any,
        destination: Any = None,
        overwrite: Any = False,
    ) -> Dict[str, Any]:
        self.store.space_dir(space_id)
        self._require_space_roster(space_id)
        sha = validate_sha256(sha256)
        if not isinstance(overwrite, bool):
            raise MeshError('bad_request', 'overwrite 必须是布尔值')
        meta = self._scan_message_meta(space_id, sha)
        if meta is None:
            raise MeshError('not_found', '附件未被本空间已接受消息引用')
        blob = self.blob_path(space_id, sha)
        if blob is None:
            raise MeshError('not_found', '附件尚未缓存到本地')
        dest_root = self._validate_destination(space_id, destination)
        raw_name = str(meta.get('name') or '')
        try:
            clean_name = validate_attachment_name(raw_name)
        except MeshError:
            clean_name = sha[:16]
        target = dest_root / clean_name
        if not _inside_or_equal(target.resolve(), dest_root):
            raise MeshError('bad_request', '附件目标路径越界')
        self._ensure_not_protected(target)
        if os.path.islink(str(target)):
            raise MeshError('bad_request', '拒绝覆盖符号链接')
        if target.exists() and target.is_dir():
            raise MeshError('bad_request', '目标路径是目录')
        if not overwrite and target.exists():
            stem = target.stem
            suffix = target.suffix
            counter = 1
            while True:
                candidate = dest_root / f'{stem} ({counter}){suffix}'
                if not candidate.exists() and not os.path.islink(str(candidate)):
                    target = candidate
                    break
                counter += 1
                if counter > 10000:
                    raise MeshError('bad_request', '同名文件过多，无法生成安全文件名')
        self._ensure_not_protected(target)
        copied = 0
        if overwrite:
            tmp = dest_root / f'.{target.name}.{uuid.uuid4().hex[:8]}.tmp'
            try:
                with open(blob, 'rb') as src, open(tmp, 'wb') as dst:
                    while True:
                        chunk = src.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        dst.write(chunk)
                        copied += len(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
                os.replace(tmp, target)
            except OSError as exc:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise MeshError('chat_storage_full', f'保存附件失败: {exc}') from exc
            self._bump()
            return {
                'success': True,
                'space_id': space_id,
                'sha256': sha,
                'local_path': str(target),
                'bytes': copied,
            }
        try:
            with open(blob, 'rb') as src, open(target, 'xb') as dst:
                while True:
                    chunk = src.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    dst.write(chunk)
                    copied += len(chunk)
                dst.flush()
                os.fsync(dst.fileno())
        except FileExistsError as exc:
            raise MeshError('file_exists', '目标文件已存在') from exc
        except OSError as exc:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise MeshError('chat_storage_full', f'保存附件失败: {exc}') from exc
        self._bump()
        return {
            'success': True,
            'space_id': space_id,
            'sha256': sha,
            'local_path': str(target),
            'bytes': copied,
        }

    save_chat_attachment = save_attachment

    @staticmethod
    def is_inline_preview_mime(mime: Any) -> bool:
        return is_inline_preview_mime(mime)

    @staticmethod
    def is_inline_image_mime(mime: Any) -> bool:
        return is_inline_image_mime(mime)

    @staticmethod
    def is_inline_video_mime(mime: Any) -> bool:
        return is_inline_video_mime(mime)

    @staticmethod
    def preview_headers(name: str, mime: str) -> Dict[str, str]:
        return response_headers_for_attachment(name, mime)


ChatBlobs = ChatBlobStore
ChatBlobsStore = ChatBlobStore
