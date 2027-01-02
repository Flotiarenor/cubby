"""Sticker packs storage, folder import, chat favorites, and sticker sending for group-mesh."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .agent_bridge import MeshError
from .chat_blobs import ChatBlobStore
from .chat_store import get_chat_store, validate_sha256
from .space_dag import _all_devices_map, atomic_write_json, read_json_or

FAVORITES_PACK_ID = 'favorites'
FAVORITES_PACK_NAME = '收藏'
MAX_STICKER_BYTES = 2 * 1024 * 1024
MAX_PACK_ITEMS = 120
MAX_PACKS = 64
MAX_PACK_NAME_LENGTH = 40
STICKER_URL_PREFIX = '/api/group-mesh/sticker-blob/'
STICKER_MIME_WHITELIST = frozenset({
    'image/png',
    'image/jpeg',
    'image/webp',
    'image/gif',
})
_MIME_EXT: Dict[str, str] = {
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'image/webp': '.webp',
    'image/gif': '.gif',
}
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_DIGITS_RE = re.compile(r'(\d+)')
_DEFAULT_CHUNK_SIZE = 256 * 1024


def _natural_sort_key(name: str) -> List[Tuple[int, Any]]:
    parts = _DIGITS_RE.split(name)
    key: List[Tuple[int, Any]] = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part.casefold()))
    return key


def _detect_image_mime(data: bytes) -> str:
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    if len(data) >= 6 and data[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    return ''


def _is_valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX64_RE.fullmatch(value))


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp')
    try:
        with open(tmp, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class StickerStore:
    """Sticker pack persistence and chat integration under `<group-mesh>/stickers/`."""

    def __init__(
        self,
        coord_or_store: Any = None,
        agent: Any = None,
        *,
        notifier: Any = None,
        chat_store: Any = None,
        chat_blobs: Any = None,
        store: Any = None,
        root: Optional[Path] = None,
    ) -> None:
        if coord_or_store is None and store is not None:
            coord_or_store = store
        if (
            coord_or_store is not None
            and agent is None
            and hasattr(coord_or_store, 'store')
            and hasattr(coord_or_store, 'agent')
        ):
            self._coord: Any = coord_or_store
            self.store: Any = coord_or_store.store
            self.agent: Any = coord_or_store.agent
            self.notifier = notifier if notifier is not None else getattr(coord_or_store, 'notifier', None)
        else:
            self._coord = None
            self.store = coord_or_store
            self.agent = agent
            self.notifier = notifier
        if root is not None:
            base = Path(root)
        elif (
            self.store is not None
            and hasattr(self.store, 'space_dir')
            and getattr(self.store, 'root', None) is not None
        ):
            base = Path(self.store.root) / 'stickers'
        elif isinstance(coord_or_store, (str, Path)):
            base = Path(str(coord_or_store))
        else:
            base = Path(str(coord_or_store)).resolve() / 'stickers'
        self.root = base
        self.chat_store = chat_store
        self.chat_blobs = chat_blobs
        self._lock = threading.RLock()

    # ── paths, persistence and metadata ───────────────────────────────────

    @property
    def blobs_dir(self) -> Path:
        return self.root / 'blobs'

    @property
    def packs_path(self) -> Path:
        return self.root / 'packs.json'

    def _blob_path(self, sha256: str) -> Path:
        return self.blobs_dir / sha256

    def _blob_meta_path(self, sha256: str) -> Path:
        return self.blobs_dir / f'{sha256}.json'

    def _default_pack(self) -> Dict[str, Any]:
        return {
            'pack_id': FAVORITES_PACK_ID,
            'name': FAVORITES_PACK_NAME,
            'is_default': True,
            'cover_sha256': '',
            'items': [],
        }

    def _normalize_pack(self, raw: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return None
        raw_id = raw.get('pack_id')
        if not isinstance(raw_id, str) or not raw_id.strip():
            return None
        pack_id = raw_id.strip()
        raw_name = raw.get('name')
        name = raw_name.strip() if isinstance(raw_name, str) else ''
        if pack_id == FAVORITES_PACK_ID:
            name = FAVORITES_PACK_NAME
        if not name:
            name = FAVORITES_PACK_NAME if pack_id == FAVORITES_PACK_ID else '表情包'
        items_raw = raw.get('items')
        raw_items: List[Any] = items_raw if isinstance(items_raw, list) else []
        items: List[Dict[str, str]] = []
        seen: set[str] = set()
        for item in raw_items:
            if isinstance(item, dict):
                raw_sha = item.get('sha256')
                raw_item_name = item.get('name')
            elif isinstance(item, str):
                raw_sha = item
                raw_item_name = ''
            else:
                continue
            if not _is_valid_sha256(raw_sha):
                continue
            sha = str(raw_sha)
            if sha in seen:
                continue
            seen.add(sha)
            items.append({
                'sha256': sha,
                'name': raw_item_name if isinstance(raw_item_name, str) else '',
            })
            if len(items) >= MAX_PACK_ITEMS:
                break
        raw_cover = raw.get('cover_sha256')
        cover = raw_cover if isinstance(raw_cover, str) else ''
        if cover not in seen:
            cover = items[0]['sha256'] if items else ''
        return {
            'pack_id': pack_id,
            'name': name,
            'is_default': pack_id == FAVORITES_PACK_ID,
            'cover_sha256': cover,
            'items': items,
        }

    def _load_packs_locked(self) -> List[Dict[str, Any]]:
        doc = read_json_or(self.packs_path, {})
        changed = False
        raw_packs: List[Any]
        if isinstance(doc, dict) and isinstance(doc.get('packs'), list):
            raw_packs = doc['packs']
        elif isinstance(doc, list):
            raw_packs = doc
        else:
            raw_packs = []
            changed = True
        packs: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw in raw_packs:
            pack = self._normalize_pack(raw)
            if pack is None or pack['pack_id'] in seen_ids:
                changed = True
                continue
            seen_ids.add(pack['pack_id'])
            packs.append(pack)
        if FAVORITES_PACK_ID not in seen_ids:
            packs.insert(0, self._default_pack())
            changed = True
        else:
            fav_index = next(
                index for index, pack in enumerate(packs)
                if pack['pack_id'] == FAVORITES_PACK_ID
            )
            if fav_index != 0:
                packs.insert(0, packs.pop(fav_index))
                changed = True
        if changed or not self.packs_path.is_file():
            self._save_packs_locked(packs)
        return packs

    def _save_packs_locked(self, packs: List[Dict[str, Any]]) -> None:
        try:
            atomic_write_json(self.packs_path, {'packs': packs})
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('storage_error', f'保存表情包索引失败: {exc}') from exc

    def _load_blob_meta(self, sha256: str) -> Optional[Dict[str, Any]]:
        raw = read_json_or(self._blob_meta_path(sha256), None)
        if not isinstance(raw, dict):
            return None
        raw_mime = raw.get('mime')
        mime = raw_mime.strip().lower() if isinstance(raw_mime, str) else ''
        if mime not in STICKER_MIME_WHITELIST:
            return None
        raw_size = raw.get('size')
        size = raw_size if isinstance(raw_size, int) and not isinstance(raw_size, bool) else 0
        raw_name = raw.get('name')
        name = raw_name if isinstance(raw_name, str) else ''
        raw_sha = raw.get('sha256')
        meta_sha = raw_sha if _is_valid_sha256(raw_sha) else sha256
        return {
            'sha256': str(meta_sha),
            'mime': mime,
            'size': max(0, int(size)),
            'name': name,
        }

    def _write_blob_meta(self, sha256: str, mime: str, size: int, name: str) -> None:
        payload = {
            'sha256': sha256,
            'mime': mime,
            'size': max(0, int(size)),
            'name': str(name or ''),
        }
        try:
            atomic_write_json(self._blob_meta_path(sha256), payload)
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('storage_error', f'保存表情元数据失败: {exc}') from exc

    def _save_blob_if_needed(self, sha256: str, data: bytes, mime: str, name: str) -> None:
        target = self._blob_path(sha256)
        if not target.is_file():
            try:
                _atomic_write_bytes(target, data)
            except OSError as exc:
                raise MeshError('storage_error', f'保存表情文件失败: {exc}') from exc
        if self._load_blob_meta(sha256) is None:
            try:
                size = int(target.stat().st_size)
            except OSError:
                size = len(data)
            self._write_blob_meta(sha256, mime, size, name)

    def _detect_blob_meta(self, sha256: str) -> Optional[Dict[str, Any]]:
        path = self._blob_path(sha256)
        if not path.is_file():
            return None
        try:
            size = int(path.stat().st_size)
            with open(path, 'rb') as handle:
                head = handle.read(64)
        except OSError:
            return None
        mime = _detect_image_mime(head)
        if mime not in STICKER_MIME_WHITELIST:
            return None
        return {
            'sha256': sha256,
            'mime': mime,
            'size': size,
            'name': '',
        }

    def _build_sticker_item(self, sha256: str, name_override: str = '') -> Optional[Dict[str, Any]]:
        if not self._blob_path(sha256).is_file():
            return None
        meta = self._load_blob_meta(sha256) or self._detect_blob_meta(sha256)
        if meta is None:
            return None
        mime = str(meta.get('mime') or '')
        name = name_override or str(meta.get('name') or '')
        if not name:
            name = f'{sha256[:8]}{_MIME_EXT.get(mime, "")}'
        raw_size = meta.get('size')
        size = int(raw_size) if isinstance(raw_size, int) and not isinstance(raw_size, bool) else 0
        return {
            'sha256': sha256,
            'name': name,
            'mime': mime,
            'size': size,
            'url': f'{STICKER_URL_PREFIX}{sha256}',
        }

    def _pack_view(self, pack: Dict[str, Any]) -> Dict[str, Any]:
        raw_items = pack.get('items')
        item_list: List[Any] = raw_items if isinstance(raw_items, list) else []
        items: List[Dict[str, Any]] = []
        for raw_item in item_list:
            if not isinstance(raw_item, dict):
                continue
            sha = raw_item.get('sha256')
            if not _is_valid_sha256(sha):
                continue
            raw_name = raw_item.get('name')
            built = self._build_sticker_item(
                str(sha),
                raw_name if isinstance(raw_name, str) else '',
            )
            if built is not None:
                items.append(built)
        raw_cover = pack.get('cover_sha256')
        cover = raw_cover if isinstance(raw_cover, str) else ''
        cover_url = ''
        if _is_valid_sha256(cover) and self._blob_path(cover).is_file():
            cover_url = f'{STICKER_URL_PREFIX}{cover}'
        return {
            'pack_id': str(pack.get('pack_id') or ''),
            'name': str(pack.get('name') or ''),
            'is_default': bool(pack.get('is_default')),
            'cover_sha256': cover,
            'cover_url': cover_url,
            'count': len(items),
            'items': items,
        }

    def _new_pack_id(self, packs: List[Dict[str, Any]]) -> str:
        existing = {str(pack.get('pack_id') or '') for pack in packs}
        for _ in range(32):
            candidate = f'pack_{uuid.uuid4().hex[:8]}'
            if candidate not in existing:
                return candidate
        raise MeshError('internal', '无法生成唯一的表情包标识')

    # ── chat integration helpers ──────────────────────────────────────────

    def _identity(self) -> Dict[str, Any]:
        if self.agent is None:
            return {}
        try:
            ident = self.agent.call_json('crypto.get_public_identity')
        except Exception:
            return {}
        return ident if isinstance(ident, dict) else {}

    def _require_member(self, space_id: str) -> str:
        self.store.space_dir(space_id)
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
        return space_id

    def _resolve_chat_store(self) -> Any:
        if self.chat_store is not None:
            return self.chat_store
        if self._coord is not None:
            try:
                self.chat_store = get_chat_store(self._coord)
            except Exception:
                self.chat_store = None
        return self.chat_store

    def _resolve_chat_blobs(self) -> Any:
        if self.chat_blobs is not None:
            return self.chat_blobs
        if self._coord is None:
            return None
        try:
            chat_store = self._resolve_chat_store()
            notifier = getattr(self._coord, 'notifier', None)
            files = getattr(self._coord, 'files', None)
            downloads_base = getattr(files, 'downloads_base_dir', None)
            self.chat_blobs = ChatBlobStore(
                self._coord,
                notifier=notifier,
                download_dir_getter=(
                    (lambda: str(downloads_base())) if callable(downloads_base) else None
                ),
                chat_store=chat_store,
            )
            if chat_store is not None and hasattr(chat_store, 'set_blobs'):
                chat_store.set_blobs(self.chat_blobs)
        except Exception:
            self.chat_blobs = None
        return self.chat_blobs

    def _scan_message_ref(self, space_id: str, sha256: str) -> Tuple[bool, Optional[Dict[str, Any]]]:
        cdir = self.store.space_dir(space_id) / 'chat'
        if not cdir.is_dir():
            return False, None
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
                if not isinstance(record, dict):
                    continue
                message = record.get('message')
                if not isinstance(message, dict):
                    continue
                attachments = message.get('attachments')
                if not isinstance(attachments, list):
                    continue
                for att in attachments:
                    if not isinstance(att, dict) or att.get('sha256') != sha256:
                        continue
                    raw_size = att.get('size')
                    size = raw_size if isinstance(raw_size, int) and not isinstance(raw_size, bool) else 0
                    return True, {
                        'name': str(att.get('name') or ''),
                        'mime': str(att.get('mime') or ''),
                        'size': int(size),
                        'sha256': sha256,
                        'kind': str(att.get('kind') or 'file'),
                    }
        return False, None

    def _is_referenced(self, space_id: str, sha256: str) -> bool:
        chat_store = self._resolve_chat_store()
        checker = getattr(chat_store, 'message_references_sha', None) if chat_store is not None else None
        if callable(checker):
            try:
                return bool(checker(space_id, sha256))
            except Exception:
                pass
        return self._scan_message_ref(space_id, sha256)[0]

    def _attachment_meta_for_sha(self, space_id: str, sha256: str) -> Optional[Dict[str, Any]]:
        chat_store = self._resolve_chat_store()
        getter = getattr(chat_store, 'attachment_meta_for_sha', None) if chat_store is not None else None
        if callable(getter):
            try:
                meta = getter(space_id, sha256)
                if isinstance(meta, dict):
                    return meta
            except Exception:
                pass
        return self._scan_message_ref(space_id, sha256)[1]

    def _local_chat_blob_path(self, space_id: str, sha256: str) -> Optional[Path]:
        blobs = self._resolve_chat_blobs()
        if blobs is not None:
            getter = getattr(blobs, 'blob_path', None)
            if callable(getter):
                try:
                    found = getter(space_id, sha256)
                    if isinstance(found, Path):
                        return found
                    if found is not None:
                        return Path(str(found))
                except Exception:
                    pass
        base = self.store.space_dir(space_id) / 'chat-blobs'
        for subdir in ('pinned', 'cache'):
            candidate = base / subdir / sha256
            if candidate.is_file():
                return candidate
        return None

    # ── peer sticker P2P ──────────────────────────────────────────────────

    def _local_device_key(self) -> str:
        acct = self._identity()
        return str(acct.get('device_key') or '')

    def _require_peer_in_roster(self, space_id: str, peer_device_key: str) -> str:
        key = str(peer_device_key or '')
        if not key:
            raise MeshError('bad_request', '必须提供 peer_device_key')
        if self.store is None:
            raise MeshError('unsupported', '表情包存储未连接到空间')
        try:
            snap = self.store.load_space_snapshot(space_id)
        except Exception as exc:
            raise MeshError('space_not_found', f'空间不存在: {space_id}') from exc
        eff = snap.get('effective_roster') if isinstance(snap, dict) else None
        if not isinstance(eff, dict):
            raise MeshError('not_found', '空间不存在或尚未就绪')
        if key not in _all_devices_map(eff):
            raise MeshError('forbidden', '对端设备不在空间当前有效名单内')
        return key

    def _peer_endpoints(self, space_id: str, device_key: str) -> List[Tuple[str, int]]:
        if self.store is None:
            return []
        regs = self.store.load_registrations(space_id)
        reg = regs.get(device_key) or {}
        out: List[Tuple[str, int]] = []
        for item in reg.get('endpoints') or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    out.append((str(item[0]), int(item[1])))
                except (TypeError, ValueError):
                    continue
        join_req = read_json_or(
            self.store.space_dir(space_id) / 'join-request.json',
            None,
        )
        if isinstance(join_req, dict) and str(join_req.get('device_key') or '') == device_key:
            for item in join_req.get('endpoints') or []:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    try:
                        ep = (str(item[0]), int(item[1]))
                    except (TypeError, ValueError):
                        continue
                    if ep not in out:
                        out.append(ep)
        return out

    def _peer_rpc(
        self,
        space_id: str,
        peer_device_key: str,
        op: str,
        params: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], bytes]:
        self._require_peer_in_roster(space_id, peer_device_key)
        if self.agent is None:
            raise MeshError('unsupported', '表情包网络代理不可用')
        endpoints = self._peer_endpoints(space_id, peer_device_key)
        if not endpoints:
            raise MeshError('not_found', '对端当前没有可用连接地址')
        last: Optional[MeshError] = None
        for host, port in endpoints:
            try:
                outer, raw = self.agent.call(
                    'net.rpc_call',
                    {
                        'peer_device_key': peer_device_key,
                        'endpoint': [host, int(port)],
                        'space_id': space_id,
                        'op': op,
                        'params': params,
                    },
                    b'',
                )
                resp = outer.get('response') if isinstance(outer, dict) else None
                if not isinstance(resp, dict):
                    raise MeshError('internal', '对端返回了非法响应')
                if resp.get('success') is False:
                    raise MeshError(
                        str(resp.get('code') or 'internal'),
                        str(resp.get('error') or '对端拒绝表情包请求'),
                    )
                chunk = raw if isinstance(raw, (bytes, bytearray)) else b''
                return resp, bytes(chunk)
            except MeshError as exc:
                last = exc
                continue
            except Exception as exc:
                last = MeshError('unreachable', str(exc))
                continue
        raise last or MeshError('unreachable', '对端当前不可达')

    def _fetch_peer_blob(self, space_id: str, peer_device_key: str, sha256: str) -> bytes:
        if not _is_valid_sha256(sha256):
            raise MeshError('bad_request', 'sha256 必须是 64 位小写十六进制')
        chunks: List[bytes] = []
        offset = 0
        declared_size = 0
        while True:
            resp, chunk = self._peer_rpc(
                space_id,
                peer_device_key,
                'sticker.fetch_blob',
                {'sha256': sha256, 'offset': offset, 'length': _DEFAULT_CHUNK_SIZE},
            )
            if not chunk:
                raise MeshError('not_found', '对端返回了空表情文件')
            if len(chunk) > _DEFAULT_CHUNK_SIZE:
                raise MeshError('size_exceeded', '对端返回的表情分块超过上限')
            size_raw = resp.get('size', 0)
            try:
                declared_size = int(size_raw)
            except (TypeError, ValueError) as exc:
                raise MeshError('bad_request', '对端声明的表情大小非法') from exc
            if declared_size <= 0 or declared_size > MAX_STICKER_BYTES:
                raise MeshError('size_exceeded', '对端表情文件大小超出限制')
            if offset + len(chunk) > declared_size:
                raise MeshError('size_exceeded', '表情分块总长度超过声明大小')
            chunks.append(chunk)
            offset += len(chunk)
            if resp.get('eof') is True or offset >= declared_size:
                break
            if len(chunks) > 1024:
                raise MeshError('size_exceeded', '表情文件分块数量超过上限')
        data = b''.join(chunks)
        if len(data) != declared_size:
            raise MeshError('bad_request', '表情文件长度不完整')
        if hashlib.sha256(data).hexdigest() != sha256:
            raise MeshError('bad_request', '对端表情文件摘要与声明不一致')
        return data

    def _cleanup_orphan_blobs(self, candidate_shas: set[str]) -> None:
        valid = {sha for sha in candidate_shas if _is_valid_sha256(sha)}
        if not valid:
            return
        with self._lock:
            packs = self._load_packs_locked()
            referenced: set[str] = set()
            for pack in packs:
                for item in pack.get('items') or []:
                    if isinstance(item, dict) and _is_valid_sha256(item.get('sha256')):
                        referenced.add(str(item['sha256']))
            for sha in valid - referenced:
                for path in (self._blob_path(sha), self._blob_meta_path(sha)):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass

    def list_peer_sticker_packs(self, space_id: str) -> Dict[str, Any]:
        if self.store is None:
            raise MeshError('unsupported', '表情包存储未连接到空间')
        snap = self.store.load_space_snapshot(space_id)
        eff = snap.get('effective_roster') if isinstance(snap, dict) else None
        devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
        local_device = self._local_device_key()
        peers: List[Dict[str, Any]] = []
        for dkey, (peer_account, _dev) in sorted(devs.items()):
            if dkey == local_device:
                continue
            if not self._peer_endpoints(space_id, dkey):
                continue
            try:
                resp, _raw = self._peer_rpc(
                    space_id, dkey, 'sticker.list_packs', {}
                )
            except MeshError:
                continue
            raw_packs = resp.get('packs')
            packs: List[Dict[str, Any]] = []
            if isinstance(raw_packs, list):
                for item in raw_packs:
                    if not isinstance(item, dict):
                        continue
                    pack_id = str(item.get('pack_id') or '')
                    name = str(item.get('name') or '')
                    items = item.get('items')
                    if not pack_id or not name or not isinstance(items, list):
                        continue
                    packs.append(item)
            if packs:
                peers.append({
                    'device_key': dkey,
                    'account_pub': str(peer_account or ''),
                    'packs': packs,
                })
        return {'success': True, 'peers': peers}

    def get_peer_sticker_pack(
        self,
        space_id: str,
        peer_device_key: str,
        pack_id: str,
        sha256: str,
    ) -> Dict[str, Any]:
        if not peer_device_key:
            raise MeshError('bad_request', '必须提供 peer_device_key')
        if peer_device_key == self._local_device_key():
            raw_views: Any = self._remote_pack_views()
        else:
            resp, _raw = self._peer_rpc(
                space_id, peer_device_key, 'sticker.list_packs', {}
            )
            raw_views = resp.get('packs')
        views = raw_views if isinstance(raw_views, list) else []
        pack: Optional[Dict[str, Any]] = None
        if pack_id:
            pack = next(
                (
                    item for item in views
                    if isinstance(item, dict)
                    and str(item.get('pack_id') or '') == pack_id
                ),
                None,
            )
        if pack is None and sha256:
            pack = next(
                (
                    item for item in views
                    if isinstance(item, dict)
                    and any(
                        isinstance(entry, dict)
                        and entry.get('sha256') == sha256
                        for entry in (item.get('items') or [])
                    )
                ),
                None,
            )
        if not isinstance(pack, dict):
            raise MeshError('not_found', '该表情没有可复制的整套表情包')
        already_exists = self.find_equivalent_pack(
            str(pack.get('name') or ''),
            pack.get('items') if isinstance(pack.get('items'), list) else [],
        ) is not None
        return {'success': True, 'pack': pack, 'already_exists': already_exists}

    def get_peer_sticker_blob(
        self,
        space_id: str,
        peer_device_key: str,
        sha256: str,
    ) -> Dict[str, Any]:
        if not peer_device_key:
            raise MeshError('bad_request', '必须提供 peer_device_key')
        if not _is_valid_sha256(sha256):
            raise MeshError('bad_request', 'sha256 必须是 64 位小写十六进制')
        if peer_device_key == self._local_device_key():
            result = self.read_local_blob(sha256)
            raw = base64.b64decode(str(result.get('data_b64') or ''))
            if hashlib.sha256(raw).hexdigest() != sha256:
                raise MeshError('bad_request', '表情文件摘要与声明不一致')
            return result
        data = self._fetch_peer_blob(space_id, peer_device_key, sha256)
        mime = _detect_image_mime(data)
        if mime not in STICKER_MIME_WHITELIST:
            raise MeshError('bad_request', '对端返回了不支持的图片格式')
        return {
            'success': True,
            'sha256': sha256,
            'mime': mime,
            'size': len(data),
            'data_b64': base64.b64encode(data).decode('ascii'),
        }

    def add_peer_sticker_pack(
        self,
        space_id: str,
        peer_device_key: str,
        pack_id: str,
    ) -> Dict[str, Any]:
        if not peer_device_key or not pack_id:
            raise MeshError('bad_request', '必须提供 peer_device_key 与 pack_id')
        if peer_device_key == self._local_device_key():
            local_pack = next(
                (
                    item for item in self._remote_pack_views()
                    if item.get('pack_id') == pack_id
                ),
                None,
            )
            if not isinstance(local_pack, dict):
                raise MeshError('not_found', '表情包不存在或已删除')
            return self.create_imported_pack(
                str(local_pack.get('name') or ''),
                local_pack.get('items'),
            )
        resp, _raw = self._peer_rpc(
            space_id, peer_device_key, 'sticker.list_packs', {}
        )
        raw_packs = resp.get('packs')
        packs: List[Any] = raw_packs if isinstance(raw_packs, list) else []
        pack = next(
            (
                item for item in packs
                if isinstance(item, dict) and item.get('pack_id') == pack_id
            ),
            None,
        )
        if not isinstance(pack, dict):
            raise MeshError('not_found', '对端表情包不存在或已删除')
        name = str(pack.get('name') or '').strip()
        items = pack.get('items')
        if not isinstance(items, list) or not items:
            raise MeshError('bad_request', '对端表情包为空')
        raw_entries: List[Tuple[Dict[str, Any], str]] = []
        for raw_item in items[:MAX_PACK_ITEMS]:
            if not isinstance(raw_item, dict):
                continue
            sha = str(raw_item.get('sha256') or '')
            if not _is_valid_sha256(sha):
                continue
            raw_entries.append((raw_item, sha))
        pre_existing = {
            sha for _raw_item, sha in raw_entries
            if self._blob_path(sha).is_file()
        }
        try:
            total = 0
            imported_items: List[Dict[str, Any]] = []
            for raw_item, sha in raw_entries:
                data = self._fetch_peer_blob(space_id, peer_device_key, sha)
                total += len(data)
                if total > 64 * 1024 * 1024:
                    raise MeshError('size_exceeded', '表情包总大小超过 64 MiB')
                imported = self.import_remote_blob(
                    sha,
                    raw_item.get('mime'),
                    data,
                    str(raw_item.get('name') or ''),
                )
                imported_items.append(imported)
            return self.create_imported_pack(name, imported_items)
        except Exception:
            self._cleanup_orphan_blobs(
                {sha for _raw_item, sha in raw_entries} - pre_existing
            )
            raise

    # ── public API ────────────────────────────────────────────────────────

    def resolve_blob_for_http(self, sha256: str) -> Tuple[Optional[Path], str]:
        if not _is_valid_sha256(sha256):
            return None, ''
        path = self._blob_path(sha256)
        if not path.is_file():
            return None, ''
        meta = self._load_blob_meta(sha256)
        mime = str(meta.get('mime') or '') if meta is not None else ''
        if mime not in STICKER_MIME_WHITELIST:
            try:
                with open(path, 'rb') as handle:
                    head = handle.read(64)
            except OSError:
                return None, ''
            mime = _detect_image_mime(head)
        if mime not in STICKER_MIME_WHITELIST:
            return None, ''
        return path, mime

    def list_packs(self) -> Dict[str, Any]:
        try:
            with self._lock:
                packs = self._load_packs_locked()
                return {
                    'success': True,
                    'packs': [self._pack_view(pack) for pack in packs],
                }
        except MeshError as exc:
            return exc.to_dict()
        except Exception as exc:
            return {'success': False, 'code': 'internal', 'error': str(exc)}

    def _remote_pack_views(self) -> List[Dict[str, Any]]:
        with self._lock:
            packs = self._load_packs_locked()
        out: List[Dict[str, Any]] = []
        for pack in packs:
            if bool(pack.get('is_default')):
                continue
            view = self._pack_view(pack)
            if not view['items']:
                continue
            out.append({
                'pack_id': view['pack_id'],
                'name': view['name'],
                'count': view['count'],
                'cover_sha256': view['cover_sha256'],
                'items': [
                    {
                        'sha256': item['sha256'],
                        'name': item['name'],
                        'mime': item['mime'],
                        'size': item['size'],
                    }
                    for item in view['items']
                ],
            })
        return out

    def _referenced_export_blob(self, sha256: str) -> bool:
        with self._lock:
            packs = self._load_packs_locked()
        for pack in packs:
            if bool(pack.get('is_default')):
                continue
            items = pack.get('items') or []
            if any(isinstance(item, dict) and item.get('sha256') == sha256 for item in items):
                return self._blob_path(sha256).is_file()
        return False

    def handle_inbound_rpc(
        self,
        op: str,
        space_id: str,
        peer_device_key: str,
        params: Dict[str, Any],
        payload: bytes = b'',
    ) -> Tuple[Dict[str, Any], bytes]:
        del payload
        if self.store is None:
            raise MeshError('unsupported', '表情包存储未连接到空间')
        try:
            snap = self.store.load_space_snapshot(space_id)
        except Exception as exc:
            raise MeshError('space_not_found', f'空间不存在: {space_id}') from exc
        eff = snap.get('effective_roster')
        devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
        if peer_device_key not in devs:
            raise MeshError('forbidden', '对端设备不在空间当前有效名单内')
        if op == 'sticker.list_packs':
            return {'success': True, 'packs': self._remote_pack_views()}, b''
        if op == 'sticker.fetch_blob':
            sha = params.get('sha256')
            if not _is_valid_sha256(sha):
                raise MeshError('bad_request', 'sha256 必须是 64 位小写十六进制')
            offset = params.get('offset', 0)
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                raise MeshError('bad_request', 'offset 必须是非负整数')
            length = params.get('length', 256 * 1024)
            if (
                not isinstance(length, int)
                or isinstance(length, bool)
                or length < 1
                or length > 256 * 1024
            ):
                raise MeshError('size_exceeded', '单次分块不能超过 256 KiB')
            if not self._referenced_export_blob(str(sha)):
                raise MeshError('not_found', '表情文件不存在')
            path = self._blob_path(str(sha))
            try:
                size = int(path.stat().st_size)
                if offset > size:
                    raise MeshError('not_found', '表情文件偏移越界')
                with open(path, 'rb') as handle:
                    handle.seek(offset)
                    chunk = handle.read(length)
            except MeshError:
                raise
            except OSError as exc:
                raise MeshError('not_found', '表情文件读取失败') from exc
            meta = self._load_blob_meta(str(sha)) or self._detect_blob_meta(str(sha)) or {}
            return {
                'success': True,
                'sha256': str(sha),
                'offset': offset,
                'size': size,
                'mime': str(meta.get('mime') or ''),
                'eof': offset + len(chunk) >= size,
            }, chunk
        raise MeshError('unsupported', f'未知的表情包 P2P 操作: {op}')

    def import_remote_blob(
        self,
        sha256: str,
        mime: Any,
        data: bytes,
        name: str = '',
    ) -> Dict[str, Any]:
        if not _is_valid_sha256(sha256):
            raise MeshError('bad_request', 'sha256 必须是 64 位小写十六进制')
        if not isinstance(data, (bytes, bytearray)):
            raise MeshError('bad_request', '表情文件内容非法')
        raw = bytes(data)
        if not raw or len(raw) > MAX_STICKER_BYTES:
            raise MeshError('size_exceeded', '表情文件大小超出限制')
        detected = _detect_image_mime(raw)
        if detected not in STICKER_MIME_WHITELIST:
            raise MeshError('bad_request', '不支持的图片格式')
        if isinstance(mime, str) and mime and mime != detected:
            raise MeshError('bad_request', '表情文件 MIME 与内容不匹配')
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise MeshError('bad_request', '表情文件摘要与声明不一致')
        clean_name = str(name or '').strip()[:255] or f'{sha256[:8]}{_MIME_EXT.get(detected, "")}'
        with self._lock:
            self._save_blob_if_needed(sha256, raw, detected, clean_name)
        return {
            'success': True,
            'sha256': sha256,
            'mime': detected,
            'size': len(raw),
            'name': clean_name,
        }

    def read_local_blob(self, sha256: Any) -> Dict[str, Any]:
        if not _is_valid_sha256(sha256):
            raise MeshError('bad_request', 'sha256 必须是 64 位小写十六进制')
        sha = str(sha256)
        path = self._blob_path(sha)
        if not path.is_file():
            raise MeshError('not_found', '表情文件不存在')
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise MeshError('not_found', '表情文件读取失败') from exc
        if not data or len(data) > MAX_STICKER_BYTES:
            raise MeshError('size_exceeded', '表情文件大小超出限制')
        meta = self._load_blob_meta(sha) or {}
        mime = str(meta.get('mime') or '') or _detect_image_mime(data)
        if mime not in STICKER_MIME_WHITELIST:
            raise MeshError('bad_request', '表情文件格式不受支持')
        return {
            'success': True,
            'sha256': sha,
            'mime': mime,
            'size': len(data),
            'data_b64': base64.b64encode(data).decode('ascii'),
        }

    def create_imported_pack(
        self,
        name: Any,
        items: Any,
    ) -> Dict[str, Any]:
        if not isinstance(name, str):
            raise MeshError('bad_request', '表情包名称必须是字符串')
        pack_name = name.strip()
        if not (1 <= len(pack_name) <= MAX_PACK_NAME_LENGTH):
            raise MeshError('bad_request', '表情包名称长度需为 1~40 个字符')
        if not isinstance(items, list) or not items:
            raise MeshError('bad_request', '表情包没有可添加的表情')
        cleaned: List[Dict[str, str]] = []
        seen: set[str] = set()
        for raw_item in items[:MAX_PACK_ITEMS]:
            if not isinstance(raw_item, dict):
                continue
            sha = raw_item.get('sha256')
            if not _is_valid_sha256(sha) or str(sha) in seen:
                continue
            if not self._blob_path(str(sha)).is_file():
                continue
            raw_name = raw_item.get('name')
            item_name = (
                raw_name.strip()[:255]
                if isinstance(raw_name, str) and raw_name.strip()
                else str(sha)[:8]
            )
            seen.add(str(sha))
            cleaned.append({'sha256': str(sha), 'name': item_name})
        if not cleaned:
            raise MeshError('bad_request', '表情包没有可添加的表情')
        signature = ([item['sha256'] for item in cleaned], pack_name)
        with self._lock:
            packs = self._load_packs_locked()
            for pack in packs:
                if bool(pack.get('is_default')):
                    continue
                pack_shas = [
                    str(item.get('sha256') or '')
                    for item in (pack.get('items') or [])
                    if isinstance(item, dict)
                ]
                if (pack_shas, str(pack.get('name') or '')) == signature:
                    return {
                        'success': True,
                        'already_exists': True,
                        'pack': self._pack_view(pack),
                    }
            if len(packs) >= MAX_PACKS:
                raise MeshError('bad_request', f'表情包组数量已达上限 {MAX_PACKS} 个')
            pack_id = self._new_pack_id(packs)
            pack = {
                'pack_id': pack_id,
                'name': pack_name,
                'is_default': False,
                'cover_sha256': cleaned[0]['sha256'],
                'items': cleaned,
            }
            packs.append(pack)
            self._save_packs_locked(packs)
            return {
                'success': True,
                'already_exists': False,
                'pack': self._pack_view(pack),
            }

    def find_equivalent_pack(self, name: Any, items: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(name, str) or not isinstance(items, list):
            return None
        pack_name = name.strip()
        if not pack_name:
            return None
        clean_shas: List[str] = []
        seen: set[str] = set()
        for raw_item in items[:MAX_PACK_ITEMS]:
            if not isinstance(raw_item, dict):
                continue
            sha = raw_item.get('sha256')
            if not _is_valid_sha256(sha) or str(sha) in seen:
                continue
            seen.add(str(sha))
            clean_shas.append(str(sha))
        if not clean_shas:
            return None
        with self._lock:
            packs = self._load_packs_locked()
            for pack in packs:
                if bool(pack.get('is_default')):
                    continue
                if str(pack.get('name') or '') != pack_name:
                    continue
                pack_shas = [
                    str(item.get('sha256') or '')
                    for item in (pack.get('items') or [])
                    if isinstance(item, dict)
                ]
                if pack_shas == clean_shas:
                    return self._pack_view(pack)
        return None

    def import_folder(
        self,
        folder_path: Any,
        name: Any = '',
        is_protected: Optional[Callable[[Path], bool]] = None,
    ) -> Dict[str, Any]:
        try:
            if not isinstance(folder_path, (str, Path)) or not str(folder_path).strip():
                raise MeshError('bad_request', '请选择要导入的表情图片文件夹')
            candidate = Path(str(folder_path)).expanduser()
            try:
                resolved = candidate.resolve()
            except OSError as exc:
                raise MeshError('bad_request', f'非法文件夹路径: {exc}') from exc
            if not resolved.exists():
                raise MeshError('not_found', f'文件夹不存在: {resolved}')
            if not resolved.is_dir():
                raise MeshError('bad_request', f'路径不是文件夹: {resolved}')
            if callable(is_protected):
                try:
                    protected = bool(is_protected(resolved))
                except Exception:
                    protected = True
                if protected:
                    raise MeshError('forbidden', '禁止从受保护路径导入表情包')
            raw_name = name if isinstance(name, str) else ''
            pack_name = raw_name.strip() or resolved.name.strip()
            if not pack_name:
                raise MeshError('bad_request', '表情包名称不能为空')
            if len(pack_name) > MAX_PACK_NAME_LENGTH:
                raise MeshError('bad_request', '表情包名称不能超过 40 个字符')
            try:
                entries = sorted(
                    (entry for entry in resolved.iterdir() if entry.is_file()),
                    key=lambda entry: _natural_sort_key(entry.name),
                )
            except OSError as exc:
                raise MeshError('bad_request', f'读取文件夹失败: {exc}') from exc
            with self._lock:
                packs = self._load_packs_locked()
                if len(packs) >= MAX_PACKS:
                    raise MeshError('bad_request', f'表情包组数量已达上限 {MAX_PACKS} 个')
                pack_id = self._new_pack_id(packs)
                items: List[Dict[str, str]] = []
                seen: set[str] = set()
                imported = 0
                skipped = 0
                for entry in entries:
                    if callable(is_protected):
                        try:
                            entry_protected = bool(is_protected(entry))
                        except Exception:
                            entry_protected = True
                        if entry_protected:
                            raise MeshError('forbidden', '禁止从受保护路径导入表情包')
                    try:
                        size = int(entry.stat().st_size)
                    except OSError:
                        skipped += 1
                        continue
                    if size <= 0 or size > MAX_STICKER_BYTES:
                        skipped += 1
                        continue
                    try:
                        data = entry.read_bytes()
                    except OSError:
                        skipped += 1
                        continue
                    if not data or len(data) > MAX_STICKER_BYTES:
                        skipped += 1
                        continue
                    mime = _detect_image_mime(data)
                    if mime not in STICKER_MIME_WHITELIST:
                        skipped += 1
                        continue
                    sha = hashlib.sha256(data).hexdigest()
                    if sha in seen or len(items) >= MAX_PACK_ITEMS:
                        skipped += 1
                        continue
                    self._save_blob_if_needed(sha, data, mime, entry.name)
                    seen.add(sha)
                    items.append({'sha256': sha, 'name': entry.name})
                    imported += 1
                if not items:
                    raise MeshError('bad_request', '文件夹内没有合法的表情图片')
                pack = {
                    'pack_id': pack_id,
                    'name': pack_name,
                    'is_default': False,
                    'cover_sha256': items[0]['sha256'],
                    'items': items,
                }
                packs.append(pack)
                self._save_packs_locked(packs)
                return {
                    'success': True,
                    'pack': self._pack_view(pack),
                    'imported_count': imported,
                    'skipped_count': skipped,
                }
        except MeshError as exc:
            return exc.to_dict()
        except Exception as exc:
            return {'success': False, 'code': 'internal', 'error': str(exc)}

    def add_from_chat(
        self,
        space_id: Any,
        sha256: Any,
        pack_id: Any = FAVORITES_PACK_ID,
    ) -> Dict[str, Any]:
        try:
            sid = self._require_member(str(space_id or ''))
            sha = validate_sha256(sha256)
            pid = str(pack_id or FAVORITES_PACK_ID).strip() or FAVORITES_PACK_ID
            if not self._is_referenced(sid, sha):
                raise MeshError('not_found', '附件未被本空间消息引用')
            blob = self._local_chat_blob_path(sid, sha)
            if blob is None or not blob.is_file():
                raise MeshError('not_found', '附件本地文件不存在')
            try:
                size = int(blob.stat().st_size)
            except OSError as exc:
                raise MeshError('not_found', '附件不可读') from exc
            if size > MAX_STICKER_BYTES:
                raise MeshError('size_exceeded', '表情图片大小不能超过 2 MiB')
            if size <= 0:
                raise MeshError('bad_request', '表情图片内容为空')
            try:
                data = blob.read_bytes()
            except OSError as exc:
                raise MeshError('not_found', '附件不可读') from exc
            if len(data) > MAX_STICKER_BYTES:
                raise MeshError('size_exceeded', '表情图片大小不能超过 2 MiB')
            mime = _detect_image_mime(data)
            if mime not in STICKER_MIME_WHITELIST:
                raise MeshError('bad_request', '仅支持 PNG / JPEG / WebP / GIF 图片')
            meta = self._attachment_meta_for_sha(sid, sha)
            raw_name = meta.get('name') if isinstance(meta, dict) else ''
            name = raw_name.strip() if isinstance(raw_name, str) else ''
            if not name:
                name = f'{sha[:8]}{_MIME_EXT.get(mime, "")}'
            with self._lock:
                packs = self._load_packs_locked()
                pack = next(
                    (item for item in packs if item.get('pack_id') == pid),
                    None,
                )
                if pack is None:
                    raise MeshError('not_found', f'表情包不存在: {pid}')
                self._save_blob_if_needed(sha, data, mime, name)
                raw_items = pack.get('items')
                pack_items: List[Any] = raw_items if isinstance(raw_items, list) else []
                existing = next(
                    (
                        item for item in pack_items
                        if isinstance(item, dict) and item.get('sha256') == sha
                    ),
                    None,
                )
                if existing is not None:
                    existing_name = existing.get('name')
                    sticker = self._build_sticker_item(
                        sha,
                        existing_name if isinstance(existing_name, str) else '',
                    )
                    if sticker is None:
                        sticker = {
                            'sha256': sha,
                            'name': name,
                            'mime': mime,
                            'size': len(data),
                            'url': f'{STICKER_URL_PREFIX}{sha}',
                        }
                    return {'success': True, 'pack_id': pid, 'sticker': sticker}
                if len(pack_items) >= MAX_PACK_ITEMS:
                    raise MeshError('bad_request', f'单个表情包最多 {MAX_PACK_ITEMS} 张表情')
                normalized_items: List[Dict[str, str]] = []
                for item in pack_items:
                    if not isinstance(item, dict) or not _is_valid_sha256(item.get('sha256')):
                        continue
                    item_name = item.get('name')
                    normalized_items.append({
                        'sha256': str(item['sha256']),
                        'name': item_name if isinstance(item_name, str) else '',
                    })
                normalized_items.append({'sha256': sha, 'name': name})
                pack['items'] = normalized_items
                if not pack.get('cover_sha256'):
                    pack['cover_sha256'] = sha
                self._save_packs_locked(packs)
                sticker = self._build_sticker_item(sha, name)
                if sticker is None:
                    sticker = {
                        'sha256': sha,
                        'name': name,
                        'mime': mime,
                        'size': len(data),
                        'url': f'{STICKER_URL_PREFIX}{sha}',
                    }
                return {'success': True, 'pack_id': pid, 'sticker': sticker}
        except MeshError as exc:
            return exc.to_dict()
        except Exception as exc:
            return {'success': False, 'code': 'internal', 'error': str(exc)}

    def remove_sticker(self, pack_id: Any, sha256: Any) -> Dict[str, Any]:
        try:
            pid = str(pack_id or '').strip()
            if not pid:
                raise MeshError('bad_request', '必须提供 pack_id')
            if not _is_valid_sha256(sha256):
                raise MeshError('bad_request', 'sha256 必须是 64 位小写十六进制')
            sha = str(sha256)
            with self._lock:
                packs = self._load_packs_locked()
                pack = next(
                    (item for item in packs if item.get('pack_id') == pid),
                    None,
                )
                if pack is None:
                    return {'success': True}
                raw_items = pack.get('items')
                old_items: List[Any] = raw_items if isinstance(raw_items, list) else []
                new_items = [
                    item for item in old_items
                    if not (isinstance(item, dict) and item.get('sha256') == sha)
                ]
                if len(new_items) != len(old_items):
                    pack['items'] = new_items
                    if pack.get('cover_sha256') == sha:
                        first_sha = ''
                        for item in new_items:
                            if isinstance(item, dict) and _is_valid_sha256(item.get('sha256')):
                                first_sha = str(item['sha256'])
                                break
                        pack['cover_sha256'] = first_sha
                    self._save_packs_locked(packs)
                return {'success': True}
        except MeshError as exc:
            return exc.to_dict()
        except Exception as exc:
            return {'success': False, 'code': 'internal', 'error': str(exc)}

    def delete_pack(self, pack_id: Any) -> Dict[str, Any]:
        try:
            pid = str(pack_id or '').strip()
            if not pid:
                raise MeshError('bad_request', '必须提供 pack_id')
            with self._lock:
                packs = self._load_packs_locked()
                target = next(
                    (item for item in packs if item.get('pack_id') == pid),
                    None,
                )
                if pid == FAVORITES_PACK_ID or (
                    target is not None and bool(target.get('is_default'))
                ):
                    raise MeshError('bad_request', '默认收藏表情包不可删除')
                remaining = [
                    item for item in packs
                    if item.get('pack_id') != pid
                ]
                if len(remaining) != len(packs):
                    self._save_packs_locked(remaining)
                return {'success': True}
        except MeshError as exc:
            return exc.to_dict()
        except Exception as exc:
            return {'success': False, 'code': 'internal', 'error': str(exc)}

    def send_sticker(
        self,
        space_id: Any,
        channel_id: Any,
        sha256: Any,
        client_nonce: Any,
        reply_to: Any = '',
        pack_id: Any = '',
    ) -> Dict[str, Any]:
        try:
            sid = str(space_id or '')
            sha = validate_sha256(sha256)
            path = self._blob_path(sha)
            if not path.is_file():
                raise MeshError('not_found', '表情不存在')
            try:
                size = int(path.stat().st_size)
            except OSError as exc:
                raise MeshError('not_found', '表情不可读') from exc
            if size <= 0 or size > MAX_STICKER_BYTES:
                raise MeshError('bad_request', '表情文件大小非法')
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise MeshError('not_found', '表情不可读') from exc
            if not data or len(data) > MAX_STICKER_BYTES:
                raise MeshError('bad_request', '表情文件大小非法')
            meta = self._load_blob_meta(sha)
            mime = str(meta.get('mime') or '') if meta is not None else ''
            if mime not in STICKER_MIME_WHITELIST:
                mime = _detect_image_mime(data)
            if mime not in STICKER_MIME_WHITELIST:
                raise MeshError('bad_request', '表情文件格式不受支持')
            ext = _MIME_EXT.get(mime, '.bin')
            name = f'__sticker__{sha[:8]}{ext}'
            requested_pack = str(pack_id or '').strip()
            with self._lock:
                packs = self._load_packs_locked()
                target_pack: Optional[Dict[str, Any]] = None
                if requested_pack:
                    candidate = next(
                        (
                            item for item in packs
                            if str(item.get('pack_id') or '') == requested_pack
                        ),
                        None,
                    )
                    if candidate is not None and any(
                        isinstance(entry, dict) and entry.get('sha256') == sha
                        for entry in (candidate.get('items') or [])
                    ):
                        target_pack = candidate
                if target_pack is None:
                    for item in packs:
                        if bool(item.get('is_default')):
                            continue
                        if any(
                            isinstance(entry, dict) and entry.get('sha256') == sha
                            for entry in (item.get('items') or [])
                        ):
                            target_pack = item
                            break
            if target_pack is not None and not bool(target_pack.get('is_default')):
                safe_pack_id = re.sub(
                    r'[^A-Za-z0-9_-]', '', str(target_pack.get('pack_id') or '')
                )[:40]
                if safe_pack_id:
                    name = f'__sticker__{safe_pack_id}__{sha[:8]}{ext}'
            blobs = self._resolve_chat_blobs()
            if blobs is None:
                raise MeshError('internal', '聊天附件组件不可用')
            chat_store = self._resolve_chat_store()
            if chat_store is None:
                raise MeshError('internal', '聊天存储组件不可用')
            began = blobs.begin_upload(
                sid,
                name=name,
                mime=mime,
                total_size=len(data),
                expected_sha256=sha,
            )
            if not isinstance(began, dict):
                raise MeshError('internal', '表情上传初始化失败')
            if not began.get('success'):
                return began
            upload_id = str(began.get('upload_id') or '')
            completed = False
            try:
                raw_chunk_size = began.get('chunk_size')
                chunk_size = (
                    int(raw_chunk_size)
                    if isinstance(raw_chunk_size, int) and not isinstance(raw_chunk_size, bool)
                    else _DEFAULT_CHUNK_SIZE
                )
                if chunk_size <= 0:
                    chunk_size = _DEFAULT_CHUNK_SIZE
                offset = 0
                while offset < len(data):
                    chunk = data[offset:offset + chunk_size]
                    appended = blobs.append_chunk(
                        sid,
                        upload_id=upload_id,
                        offset=offset,
                        data_b64=base64.b64encode(chunk).decode('ascii'),
                    )
                    if not isinstance(appended, dict):
                        raise MeshError('internal', '表情上传分块失败')
                    if not appended.get('success'):
                        return appended
                    offset += len(chunk)
                finished = blobs.finish_upload(sid, upload_id)
                if not isinstance(finished, dict):
                    raise MeshError('internal', '表情上传完成失败')
                if not finished.get('success'):
                    return finished
                ref = finished.get('attachment_ref')
                if not isinstance(ref, dict):
                    raise MeshError('internal', '表情附件引用缺失')
                result = chat_store.send_message(
                    sid,
                    channel_id=channel_id,
                    body='',
                    reply_to=reply_to,
                    attachments=[ref],
                    client_nonce=client_nonce,
                )
                if isinstance(result, dict):
                    if result.get('success') is not False:
                        completed = True
                    return result
                raise MeshError('internal', '表情消息发送失败')
            finally:
                if upload_id and not completed:
                    try:
                        blobs.abort_upload(sid, upload_id)
                    except Exception:
                        pass
        except MeshError as exc:
            return exc.to_dict()
        except Exception as exc:
            return {'success': False, 'code': 'internal', 'error': str(exc)}
