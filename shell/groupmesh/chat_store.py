"""Persistent signed chat streams, crash-safe author intents, multi-stream sync
vectors, equivocation evidence, unread state, and channel mutations for group-mesh.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, TypeGuard, cast

from .agent_bridge import MeshError
from .profile_roles import get_profile_role_store
from .space_dag import (
    _all_devices_map,
    atomic_write_json,
    now_ts,
    read_json_or,
)

log = logging.getLogger(__name__)

CHAT_SCHEMA = 'cubby.chat-message/1'
MAX_RETAINED_MESSAGES = 5000
MAX_RETAINED_BYTES = 16 * 1024 * 1024
MAX_ACTIVE_STREAMS_PER_DEVICE = 16
MAX_NONCE_INDEX = 256
MAX_EQUIVOCATIONS_PER_CHANNEL = 200
MAX_SYNC_MESSAGES = 50
MAX_SYNC_BYTES = 512 * 1024
MAX_AVAILABLE_STREAMS = 256
MAX_SYNC_REQUEST_STREAMS = 256
MAX_SYNC_STREAM_KEY_LEN = 4096
SYNC_RATE_LIMIT_PER_MINUTE = 300
CLOCK_SKEW_SECONDS = 300
MAX_CHAT_FETCH_BYTES = 256 * 1024
MAX_ATTACHMENT_BYTES = 256 * 1024 * 1024
MAX_CHANNEL_COUNT = 16
SEND_RATE_LIMIT_PER_MINUTE = 10000
PUSH_RATE_LIMIT_PER_MINUTE = 1000

_HEX32_RE = re.compile(r'^[0-9a-f]{32}$')
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_CHANNEL_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')
_MIME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+\-.^_`|~]+/[A-Za-z0-9!#$%&'*+\-.^_`|~]+$")

_CHANNEL_LOCKS_GUARD = threading.Lock()
_CHANNEL_LOCKS: Dict[str, threading.RLock] = {}
_SPACE_AUX_LOCKS_GUARD = threading.Lock()
_SPACE_AUX_LOCKS: Dict[str, threading.RLock] = {}


def _is_strict_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_channel_id(value: Any) -> str:
    if not isinstance(value, str) or not _CHANNEL_ID_RE.fullmatch(value):
        raise MeshError('bad_request', f'非法频道标识: {value!r}')
    return value


def validate_attachment_name(value: Any) -> str:
    if not isinstance(value, str):
        raise MeshError('bad_request', '附件名称必须是字符串')
    raw = value.encode('utf-8')
    if len(raw) < 1 or len(raw) > 128:
        raise MeshError('bad_request', '附件名称长度需为 1~128 字节')
    if '..' in value or any(
        ord(ch) <= 0x1F or ord(ch) == 0x7F or ch in ('/', '\\') for ch in value
    ):
        raise MeshError('bad_request', '附件名称包含非法字符')
    return value


def validate_mime(value: Any) -> str:
    if not isinstance(value, str):
        raise MeshError('bad_request', '附件 MIME 必须是字符串')
    if len(value) < 1 or len(value) > 64 or not value.isascii():
        raise MeshError('bad_request', '附件 MIME 长度需为 1~64 ASCII 字符')
    if not _MIME_RE.fullmatch(value):
        raise MeshError('bad_request', f'非法附件 MIME: {value!r}')
    return value


def validate_sha256(value: Any, *, field: str = 'sha256', code: str = 'bad_request') -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise MeshError(code, f'{field} 必须是 64 位小写十六进制')
    return value


def validate_hex32(value: Any, *, field: str, code: str = 'bad_request') -> str:
    if not isinstance(value, str) or not _HEX32_RE.fullmatch(value):
        raise MeshError(code, f'{field} 必须是 32 位小写十六进制')
    return value


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def compute_payload_hash(
    channel_id: str,
    body: str,
    reply_to: str,
    attachments: List[Dict[str, Any]],
) -> str:
    payload = {
        'attachments': attachments,
        'body': body,
        'channel_id': channel_id,
        'reply_to': reply_to,
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _stream_key(author_device: str, stream_id: str) -> str:
    return f'{author_device}:{stream_id}'


def _parse_stream_key(key: Any) -> Tuple[str, str]:
    text = str(key or '')
    if ':' not in text:
        raise MeshError('bad_request', f'非法流标识: {key!r}')
    author, stream_id = text.split(':', 1)
    if not author or not _HEX32_RE.fullmatch(stream_id):
        raise MeshError('bad_request', f'非法流标识: {key!r}')
    return author, stream_id


def _channel_lock_for(space_id: str, channel_id: str) -> threading.RLock:
    key = f'{space_id}:{channel_id}'
    with _CHANNEL_LOCKS_GUARD:
        lock = _CHANNEL_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _CHANNEL_LOCKS[key] = lock
        return lock


def _space_aux_lock(space_id: str) -> threading.RLock:
    with _SPACE_AUX_LOCKS_GUARD:
        lock = _SPACE_AUX_LOCKS.get(space_id)
        if lock is None:
            lock = threading.RLock()
            _SPACE_AUX_LOCKS[space_id] = lock
        return lock


def _message_created_at(message: Dict[str, Any]) -> int:
    value = message.get('created_at')
    return int(value) if _is_strict_int(value) else 0


class ChatStore:
    """Per-space signed chat storage with author stream intents and P2P sync."""

    def __init__(
        self,
        coord_or_store: Any = None,
        agent: Any = None,
        *,
        notifier: Any = None,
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
        self._blobs: Any = None
        self._peer_fetch_lock = threading.Lock()
        self._peer_fetch_active: Dict[str, int] = {}
        self._rate_lock = threading.Lock()
        self._send_times: Dict[str, List[float]] = {}
        self._new_stream_times: Dict[str, List[float]] = {}
        self._push_times: Dict[str, List[float]] = {}
        self._sync_times: Dict[str, List[float]] = {}
        self._records_cache: Dict[str, Tuple[int, int, List[Dict[str, Any]]]] = {}
        self._profile_roles = get_profile_role_store(
            self._coord if self._coord is not None else self.store
        )
        try:
            self.recover_all_stream_states()
        except Exception as exc:
            log.debug('[group-mesh] chat stream recovery skipped: %s', exc)

    # ── shared helpers & notifications ─────────────────────────────────────

    def set_blobs(self, blobs: Any) -> None:
        self._blobs = blobs
        try:
            self.recover_all_stream_states()
        except Exception:
            pass

    def _identity(self) -> Dict[str, Any]:
        try:
            ident = self.agent.call_json('crypto.get_public_identity')
        except Exception:
            return {}
        return ident if isinstance(ident, dict) else {}

    def _bump(self) -> None:
        notifier = self.notifier
        if notifier is not None and hasattr(notifier, 'bump'):
            try:
                notifier.bump()
            except Exception:
                pass

    def _after_write(self) -> None:
        coord = self._coord
        wake = getattr(coord, '_wake_sync_and_bump', None) if coord is not None else None
        if callable(wake):
            try:
                wake(reconcile_tun=False)
                return
            except Exception:
                pass
        self._bump()

    def chat_dir(self, space_id: str) -> Path:
        return self.store.space_dir(space_id) / 'chat'

    def stream_state_path(self, space_id: str, channel_id: str) -> Path:
        cid = validate_channel_id(channel_id)
        return self.chat_dir(space_id) / f'{cid}.stream-state.json'

    def messages_path(self, space_id: str, channel_id: str) -> Path:
        cid = validate_channel_id(channel_id)
        return self.chat_dir(space_id) / f'{cid}.messages.jsonl'

    def streams_meta_path(self, space_id: str, channel_id: str) -> Path:
        cid = validate_channel_id(channel_id)
        return self.chat_dir(space_id) / f'{cid}.streams.json'

    def read_state_path(self, space_id: str) -> Path:
        return self.chat_dir(space_id) / 'read-state.json'

    def equivocations_path(self, space_id: str) -> Path:
        return self.chat_dir(space_id) / 'equivocations.jsonl'

    def equivocation_counts_path(self, space_id: str) -> Path:
        return self.chat_dir(space_id) / 'equivocation-counts.json'

    def _channel_lock(self, space_id: str, channel_id: str) -> threading.RLock:
        return _channel_lock_for(space_id, channel_id)

    def _space_snapshot(self, space_id: str) -> Dict[str, Any]:
        snap = self.store.load_space_snapshot(space_id)
        if not isinstance(snap.get('policy'), dict) or not isinstance(snap.get('effective_roster'), dict):
            raise MeshError('not_found', '空间不存在或尚未就绪')
        return snap

    def _channels_map(self, snap: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        eff = snap.get('effective_roster')
        out: Dict[str, Dict[str, Any]] = {}
        if isinstance(eff, dict):
            for item in eff.get('channels') or []:
                if isinstance(item, dict) and isinstance(item.get('channel_id'), str):
                    out[item['channel_id']] = item
        return out

    def _require_channel(
        self,
        snap: Dict[str, Any],
        channel_id: Any,
        *,
        allow_archived: bool = True,
    ) -> Tuple[str, Dict[str, Any]]:
        cid = validate_channel_id(channel_id)
        channels = self._channels_map(snap)
        channel = channels.get(cid)
        if not isinstance(channel, dict):
            raise MeshError('not_found', f'频道不存在: {cid}')
        if not allow_archived and bool(channel.get('archived')):
            raise MeshError('channel_archived', '频道已归档')
        return cid, channel

    # ── stream metadata & message log ─────────────────────────────────────

    def _load_streams_meta_locked(self, space_id: str, channel_id: str) -> Dict[str, Any]:
        path = self.streams_meta_path(space_id, channel_id)
        doc = read_json_or(path, {'streams': {}})
        if not isinstance(doc, dict):
            doc = {'streams': {}}
        streams = doc.get('streams')
        if not isinstance(streams, dict):
            streams = {}
        doc['streams'] = streams
        return doc

    def _save_streams_meta_locked(self, space_id: str, channel_id: str, doc: Dict[str, Any]) -> None:
        try:
            atomic_write_json(self.streams_meta_path(space_id, channel_id), doc)
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('chat_storage_full', f'写入流状态失败: {exc}') from exc

    def _load_channel_records(self, space_id: str, channel_id: str) -> List[Dict[str, Any]]:
        path = self.messages_path(space_id, channel_id)
        if not path.is_file():
            return []
        try:
            stat_result = path.stat()
            signature = (int(stat_result.st_mtime_ns), int(stat_result.st_size))
        except OSError:
            return []
        cache_key = f'{space_id}:{channel_id}'
        cached = self._records_cache.get(cache_key)
        if cached is not None and cached[0] == signature[0] and cached[1] == signature[1]:
            return list(cached[2])
        try:
            raw_lines = path.read_bytes().splitlines()
        except OSError:
            return []
        records: List[Dict[str, Any]] = []
        for raw_line in raw_lines:
            if not raw_line.strip():
                continue
            try:
                parsed = json.loads(raw_line.decode('utf-8'))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(parsed, dict):
                continue
            message = parsed.get('message')
            arrival = parsed.get('arrival_seq')
            if not isinstance(message, dict) or not _is_strict_int(arrival):
                continue
            if not isinstance(parsed.get('received_at'), int):
                parsed['received_at'] = int(parsed.get('received_at') or 0)
            records.append(parsed)
        records.sort(key=lambda item: int(item.get('arrival_seq') or 0))
        self._records_cache[cache_key] = (signature[0], signature[1], records)
        return records

    def _next_arrival_seq(self, records: List[Dict[str, Any]]) -> int:
        if not records:
            return 1
        return max(int(rec.get('arrival_seq') or 0) for rec in records) + 1

    def _append_message_record(
        self,
        space_id: str,
        channel_id: str,
        message: Dict[str, Any],
        *,
        source: str = 'local',
    ) -> Dict[str, Any]:
        records = self._load_channel_records(space_id, channel_id)
        arrival = self._next_arrival_seq(records)
        record = {
            'arrival_seq': arrival,
            'received_at': now_ts(),
            'source': source,
            'message': message,
        }
        path = self.messages_path(space_id, channel_id)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(record, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
            with open(path, 'ab') as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise MeshError('chat_storage_full', f'写入聊天记录失败: {exc}') from exc
        try:
            stat_result = path.stat()
            cache_key = f'{space_id}:{channel_id}'
            updated = [*records, record]
            self._records_cache[cache_key] = (
                int(stat_result.st_mtime_ns),
                int(stat_result.st_size),
                updated,
            )
        except OSError:
            pass
        return record

    def _rewrite_records_locked(
        self,
        space_id: str,
        channel_id: str,
        records: List[Dict[str, Any]],
    ) -> None:
        path = self.messages_path(space_id, channel_id)
        tmp = path.with_name(f'.{path.name}.{uuid.uuid4().hex[:8]}.tmp')
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, 'wb') as handle:
                for record in records:
                    line = json.dumps(record, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                    handle.write(line + b'\n')
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            try:
                stat_result = path.stat()
                cache_key = f'{space_id}:{channel_id}'
                self._records_cache[cache_key] = (
                    int(stat_result.st_mtime_ns),
                    int(stat_result.st_size),
                    list(records),
                )
            except OSError:
                pass
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise MeshError('chat_storage_full', f'重写聊天记录失败: {exc}') from exc

    # ── author persistent stream state & crash recovery ───────────────────

    def _new_stream_state(self, space_id: str, channel_id: str, author_device: str = '') -> Dict[str, Any]:
        return {
            'version': 1,
            'space_id': space_id,
            'channel_id': channel_id,
            'author_device': author_device,
            'stream_id': uuid.uuid4().hex,
            'next_seq': 1,
            'last_signed_msg_id': '',
            'nonce_index': {},
            'pending': None,
            'retired_streams': [],
            'updated_at': now_ts(),
        }

    def _load_stream_state(self, space_id: str, channel_id: str) -> Optional[Dict[str, Any]]:
        path = self.stream_state_path(space_id, channel_id)
        if not path.is_file():
            return None
        try:
            parsed = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        if not isinstance(parsed, dict):
            return None
        stream_id = parsed.get('stream_id')
        next_seq = parsed.get('next_seq')
        nonce_index = parsed.get('nonce_index')
        if not isinstance(stream_id, str) or not _HEX32_RE.fullmatch(stream_id):
            return None
        if not _is_strict_int(next_seq) or int(next_seq) < 1:
            return None
        if not isinstance(nonce_index, dict):
            return None
        last_id = parsed.get('last_signed_msg_id')
        if not isinstance(last_id, str):
            return None
        if last_id and not _HEX64_RE.fullmatch(last_id):
            return None
        pending = parsed.get('pending')
        if pending is not None:
            if not isinstance(pending, dict):
                return None
            pending_seq = pending.get('seq')
            if not _is_strict_int(pending_seq) or int(pending_seq) < 1:
                return None
            if not isinstance(pending.get('stream_id'), str) or not _HEX32_RE.fullmatch(
                str(pending.get('stream_id') or '')
            ):
                return None
            if not isinstance(pending.get('msg_id'), str) or not _HEX64_RE.fullmatch(
                str(pending.get('msg_id') or '')
            ):
                return None
            if not isinstance(pending.get('client_nonce'), str) or not _HEX32_RE.fullmatch(
                str(pending.get('client_nonce') or '')
            ):
                return None
            if str(pending.get('state') or '') not in ('reserved', 'committed'):
                return None
        retired = parsed.get('retired_streams')
        if not isinstance(retired, list):
            parsed['retired_streams'] = []
        parsed.setdefault('version', 1)
        parsed.setdefault('space_id', space_id)
        parsed.setdefault('channel_id', channel_id)
        return parsed

    def _write_stream_state_locked(self, space_id: str, channel_id: str, state: Dict[str, Any]) -> None:
        state['updated_at'] = now_ts()
        try:
            atomic_write_json(self.stream_state_path(space_id, channel_id), state)
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('chat_storage_full', f'写入流状态失败: {exc}') from exc

    def _verify_message(self, message: Dict[str, Any]) -> str:
        try:
            result = self.agent.call_json('crypto.verify_chat_message', message)
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('bad_request', f'消息验签失败: {exc}') from exc
        if not isinstance(result, dict):
            raise MeshError('bad_request', '消息验签结果非法')
        if 'valid' in result and result.get('valid') is not True:
            raise MeshError('bad_request', '消息签名无效')
        verified_id = str(result.get('msg_id') or '')
        claimed = str(message.get('msg_id') or '')
        if verified_id and verified_id != claimed:
            raise MeshError('bad_request', '消息 ID 与内容不一致')
        if not verified_id and not claimed:
            raise MeshError('bad_request', '消息缺少 msg_id')
        return claimed or verified_id

    def _map_crypto_error(self, exc: Any) -> MeshError:
        if isinstance(exc, MeshError):
            if exc.code in ('unsupported_schema', 'clock_skew', 'message_too_large', 'nonce_conflict'):
                return exc
            lower = (exc.message or '').lower()
            if (
                '48 kib' in lower
                or '64 kib' in lower
                or 'exceeds' in lower
                or exc.code == 'size_exceeded'
            ):
                return MeshError('message_too_large', exc.message)
            return MeshError('bad_request', exc.message)
        return MeshError('storage_error', str(exc))

    def _pending_attachment_refs(self, pending: Dict[str, Any]) -> List[Dict[str, str]]:
        raw = pending.get('attachment_refs')
        refs: List[Dict[str, str]] = []
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict) and isinstance(item.get('upload_id'), str) and isinstance(
                    item.get('sha256'), str
                ):
                    refs.append({'upload_id': item['upload_id'], 'sha256': item['sha256']})
        return refs

    def _pin_pending_attachments(self, space_id: str, pending: Dict[str, Any]) -> None:
        blobs = self._blobs
        if blobs is None or not hasattr(blobs, 'pin_upload'):
            return
        for ref in self._pending_attachment_refs(pending):
            blobs.pin_upload(space_id, ref['upload_id'], ref['sha256'])

    def _remember_message_attachments(self, space_id: str, message: Dict[str, Any]) -> None:
        blobs = self._blobs
        remember = getattr(blobs, 'remember_attachment_meta', None) if blobs is not None else None
        if not callable(remember):
            return
        for att in message.get('attachments') or []:
            if isinstance(att, dict):
                try:
                    remember(space_id, att)
                except Exception:
                    pass

    def _ensure_stream_meta_for_message_locked(
        self,
        space_id: str,
        channel_id: str,
        message: Dict[str, Any],
    ) -> None:
        author = str(message.get('author_device') or '')
        stream = str(message.get('stream_id') or '')
        seq = message.get('seq')
        if not author or not _HEX32_RE.fullmatch(stream) or not _is_strict_int(seq):
            return
        meta_doc = self._load_streams_meta_locked(space_id, channel_id)
        streams = meta_doc['streams']
        key = _stream_key(author, stream)
        meta = streams.get(key)
        if not isinstance(meta, dict):
            streams[key] = {
                'author_device': author,
                'stream_id': stream,
                'floor_seq': 1,
                'created_at': now_ts(),
                'last_seen_at': now_ts(),
                'max_seq': int(seq),
            }
        else:
            meta['last_seen_at'] = now_ts()
            meta['max_seq'] = max(int(meta.get('max_seq') or 0), int(seq))
        self._save_streams_meta_locked(space_id, channel_id, meta_doc)

    def _release_pending_attachments(self, space_id: str, pending: Optional[Dict[str, Any]]) -> None:
        blobs = self._blobs
        if blobs is None or not isinstance(pending, dict) or not hasattr(blobs, 'release_send_ref'):
            return
        for ref in self._pending_attachment_refs(pending):
            try:
                blobs.release_send_ref(space_id, ref['upload_id'])
            except Exception:
                pass

    def _complete_pending_commit_locked(
        self,
        space_id: str,
        channel_id: str,
        state: Dict[str, Any],
        pending: Dict[str, Any],
        *,
        pin_errors: bool = False,
    ) -> None:
        seq = int(pending.get('seq') or 0)
        msg_id = str(pending.get('msg_id') or '')
        nonce = str(pending.get('client_nonce') or '')
        payload_hash = str(pending.get('payload_hash') or '')
        state['next_seq'] = max(int(state.get('next_seq') or 1), seq + 1)
        state['last_signed_msg_id'] = msg_id
        idx_raw = state.get('nonce_index')
        idx: Dict[str, Any] = idx_raw if isinstance(idx_raw, dict) else {}
        if nonce:
            idx[nonce] = {'msg_id': msg_id, 'payload_hash': payload_hash}
        while len(idx) > MAX_NONCE_INDEX:
            idx.pop(next(iter(idx)), None)
        state['nonce_index'] = idx
        committed = dict(pending)
        committed['state'] = 'committed'
        committed['committed_at'] = now_ts()
        state['pending'] = committed
        self._write_stream_state_locked(space_id, channel_id, state)
        try:
            self._pin_pending_attachments(space_id, committed)
        except Exception as exc:
            if pin_errors:
                raise
            log.debug('[group-mesh] pin attachments after commit deferred: %s', exc)

    def _retire_stream_locked(
        self,
        space_id: str,
        channel_id: str,
        state: Dict[str, Any],
        *,
        reason: str = '',
    ) -> None:
        old_stream = str(state.get('stream_id') or '')
        retired = state.get('retired_streams')
        retired_list: List[Any] = retired if isinstance(retired, list) else []
        retired_list.append({
            'stream_id': old_stream,
            'retired_at': now_ts(),
            'next_seq': int(state.get('next_seq') or 1),
            'reason': reason,
        })
        state['retired_streams'] = retired_list[-64:]
        old_pending = state.get('pending')
        if isinstance(old_pending, dict):
            self._release_pending_attachments(space_id, old_pending)
        new_id = uuid.uuid4().hex
        while new_id == old_stream:
            new_id = uuid.uuid4().hex
        state['stream_id'] = new_id
        state['next_seq'] = 1
        state['last_signed_msg_id'] = ''
        state['nonce_index'] = {}
        state['pending'] = None
        self._write_stream_state_locked(space_id, channel_id, state)

    def _find_message_record(
        self,
        records: List[Dict[str, Any]],
        *,
        msg_id: str = '',
        author_device: str = '',
        stream_id: str = '',
        seq: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        for record in records:
            message = record.get('message')
            if not isinstance(message, dict):
                continue
            if msg_id and message.get('msg_id') != msg_id:
                continue
            if author_device and message.get('author_device') != author_device:
                continue
            if stream_id and message.get('stream_id') != stream_id:
                continue
            if seq is not None and message.get('seq') != seq:
                continue
            return record
        return None

    @staticmethod
    def _should_preserve_pending_on_error(exc: Any) -> bool:
        if not isinstance(exc, MeshError):
            return True
        return exc.code in (
            'timeout',
            'internal',
            'not_initialized',
            'not_found',
            'unavailable',
            'storage_error',
            'chat_storage_full',
            'upload_not_found',
        )

    def _recover_stream_state_locked(
        self,
        space_id: str,
        channel_id: str,
        *,
        create_if_missing: bool,
    ) -> Dict[str, Any]:
        ident = self._identity()
        local_device = str(ident.get('device_key') or '')
        state = self._load_stream_state(space_id, channel_id)
        if state is None:
            state = self._new_stream_state(space_id, channel_id, local_device)
            if create_if_missing:
                self._write_stream_state_locked(space_id, channel_id, state)
            return state
        stored_author = str(state.get('author_device') or '')
        if local_device and stored_author and stored_author != local_device:
            old_stream = str(state.get('stream_id') or '')
            self._release_pending_attachments(space_id, state.get('pending'))
            fresh = self._new_stream_state(space_id, channel_id, local_device)
            if old_stream:
                fresh['retired_streams'] = [{
                    'stream_id': old_stream,
                    'retired_at': now_ts(),
                    'next_seq': int(state.get('next_seq') or 1),
                    'reason': 'author_device_changed',
                }]
            if create_if_missing:
                self._write_stream_state_locked(space_id, channel_id, fresh)
            return fresh
        if local_device and not state.get('author_device'):
            state['author_device'] = local_device
        pending = state.get('pending')
        if not isinstance(pending, dict):
            return state
        pending_state = str(pending.get('state') or '')
        if pending_state == 'committed':
            try:
                self._pin_pending_attachments(space_id, pending)
            except Exception as exc:
                log.debug('[group-mesh] retry pinned migration failed: %s', exc)
            return state
        records = self._load_channel_records(space_id, channel_id)
        pending_msg_id = str(pending.get('msg_id') or '')
        pending_stream = str(pending.get('stream_id') or '')
        pending_seq = int(pending.get('seq') or 0)
        existing = self._find_message_record(
            records,
            msg_id=pending_msg_id,
            stream_id=pending_stream,
            seq=pending_seq,
        )
        if existing is not None:
            message = existing.get('message')
            if isinstance(message, dict):
                try:
                    self._verify_message(message)
                    self._remember_message_attachments(space_id, message)
                    self._ensure_stream_meta_for_message_locked(space_id, channel_id, message)
                    self._complete_pending_commit_locked(space_id, channel_id, state, pending)
                    return state
                except Exception as exc:
                    if self._should_preserve_pending_on_error(exc):
                        return state
            self._retire_stream_locked(
                space_id,
                channel_id,
                state,
                reason='reserved_message_invalid',
            )
            return state
        draft = pending.get('draft')
        if isinstance(draft, dict):
            try:
                signed = self.agent.call_json('crypto.sign_chat_message', draft)
                message = signed.get('message') if isinstance(signed, dict) else None
                if (
                    isinstance(message, dict)
                    and message.get('msg_id') == pending_msg_id
                    and message.get('stream_id') == pending_stream
                    and message.get('seq') == pending_seq
                ):
                    self._verify_message(message)
                    self._append_message_record(space_id, channel_id, message, source='recovered')
                    self._remember_message_attachments(space_id, message)
                    self._ensure_stream_meta_for_message_locked(space_id, channel_id, message)
                    self._complete_pending_commit_locked(space_id, channel_id, state, pending)
                    return state
            except Exception as exc:
                log.debug('[group-mesh] reserved chat intent cannot be re-signed: %s', exc)
                if self._should_preserve_pending_on_error(exc):
                    return state
        self._retire_stream_locked(space_id, channel_id, state, reason='reserved_unrecoverable')
        return state

    def recover_stream_state(self, space_id: str, channel_id: str) -> Dict[str, Any]:
        with self._channel_lock(space_id, channel_id):
            return self._recover_stream_state_locked(space_id, channel_id, create_if_missing=True)

    def recover_all_stream_states(self) -> None:
        if not self.store.spaces_dir.is_dir():
            return
        for sid in self.store.list_space_ids():
            cdir = self.store.space_dir(sid) / 'chat'
            if not cdir.is_dir():
                continue
            channel_ids: Set[str] = set()
            for suffix in ('.stream-state.json', '.messages.jsonl', '.streams.json'):
                for path in cdir.glob(f'*{suffix}'):
                    channel_id = path.name[: -len(suffix)]
                    if _CHANNEL_ID_RE.fullmatch(channel_id):
                        channel_ids.add(channel_id)
            for channel_id in sorted(channel_ids):
                try:
                    with self._channel_lock(sid, channel_id):
                        self._recover_stream_state_locked(sid, channel_id, create_if_missing=True)
                except Exception as exc:
                    log.debug('[group-mesh] recover stream %s/%s failed: %s', sid, channel_id, exc)

    # ── rate limiting ─────────────────────────────────────────────────────

    def _allow_rate(self, bucket: Dict[str, List[float]], key: str, limit: int, window: float = 60.0) -> bool:
        now = time.monotonic()
        with self._rate_lock:
            items = [t for t in bucket.get(key, []) if now - t < window]
            if len(items) >= limit:
                bucket[key] = items
                return False
            items.append(now)
            bucket[key] = items
            return True

    # ── local send with nonce idempotency and crash-safe intent ───────────

    def _validate_send_inputs(
        self,
        space_id: str,
        channel_id: Any,
        body: Any,
        reply_to: Any,
        attachments: Any,
        client_nonce: Any,
    ) -> Tuple[str, str, str, List[Dict[str, Any]], str]:
        cid = validate_channel_id(channel_id)
        if not isinstance(body, str):
            raise MeshError('bad_request', '消息正文必须是字符串')
        if len(body) > 4000 or len(body.encode('utf-8')) > 16 * 1024:
            raise MeshError('message_too_large', '消息正文超过 4000 字符或 16 KiB 限制')
        reply = '' if reply_to in (None, '') else str(reply_to)
        if reply and not _HEX64_RE.fullmatch(reply):
            raise MeshError('bad_request', 'reply_to 必须是 64 位小写十六进制或空')
        nonce = validate_hex32(client_nonce, field='client_nonce')
        if attachments is None:
            att_list: List[Any] = []
        elif isinstance(attachments, list):
            att_list = attachments
        else:
            raise MeshError('bad_request', 'attachments 必须是数组')
        if len(att_list) > 4:
            raise MeshError('message_too_large', '单条消息最多 4 个附件')
        refs: List[Dict[str, str]] = []
        for item in att_list:
            if not isinstance(item, dict):
                raise MeshError('bad_request', '附件引用必须是对象')
            upload_id = validate_hex32(item.get('upload_id'), field='upload_id')
            sha = validate_sha256(item.get('sha256'), field='sha256')
            refs.append({'upload_id': upload_id, 'sha256': sha})
        if not refs and not body.strip():
            raise MeshError('bad_request', '无附件时消息正文不能为空')
        return space_id, cid, body, refs, nonce

    def send_message(
        self,
        space_id: str,
        *,
        channel_id: Any,
        body: Any,
        reply_to: Any = '',
        attachments: Any = None,
        client_nonce: Any,
    ) -> Dict[str, Any]:
        sid = self.store.space_dir(space_id).name
        sid, cid, clean_body, refs_in, nonce = self._validate_send_inputs(
            sid, channel_id, body, reply_to, attachments, client_nonce
        )
        if not self._allow_rate(
            self._send_times,
            f'{sid}:{cid}',
            SEND_RATE_LIMIT_PER_MINUTE,
            60.0,
        ):
            raise MeshError('rate_limited', '发送消息过于频繁')
        with self._channel_lock(sid, cid):
            snap = self._space_snapshot(sid)
            if (snap.get('policy') or {}).get('disbanded'):
                raise MeshError('space_disbanded', '空间已解散')
            _cid, channel = self._require_channel(snap, cid, allow_archived=False)
            del channel
            ident = self._identity()
            if not ident.get('initialized'):
                raise MeshError('not_initialized', '尚未初始化账号')
            account = str(ident.get('account_pub') or '')
            device = str(ident.get('device_key') or '')
            eff = snap.get('effective_roster')
            devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
            if device not in devs or devs[device][0] != account:
                raise MeshError('forbidden', '本机设备不在该空间当前有效名单内')

            state = self._recover_stream_state_locked(sid, cid, create_if_missing=True)
            raw_nonce_idx = state.get('nonce_index')
            nonce_idx: Dict[str, Any] = raw_nonce_idx if isinstance(raw_nonce_idx, dict) else {}
            cached = nonce_idx.get(nonce)
            if isinstance(cached, dict):
                cached_msg_id = str(cached.get('msg_id') or '')
                records = self._load_channel_records(sid, cid)
                existing = (
                    self._find_message_record(records, msg_id=cached_msg_id)
                    if _HEX64_RE.fullmatch(cached_msg_id)
                    else None
                )
                if existing is not None and isinstance(existing.get('message'), dict):
                    existing_msg = existing['message']
                    existing_atts = [
                        att for att in (existing_msg.get('attachments') or [])
                        if isinstance(att, dict)
                    ]
                    existing_shas = [str(att.get('sha256') or '') for att in existing_atts]
                    request_shas = [ref['sha256'] for ref in refs_in]
                    same_payload = (
                        existing_msg.get('channel_id') == cid
                        and existing_msg.get('body') == clean_body
                        and str(existing_msg.get('reply_to') or '') == str(reply_to or '')
                        and existing_shas == request_shas
                    )
                    if same_payload and not refs_in:
                        new_hash = compute_payload_hash(cid, clean_body, str(reply_to or ''), [])
                        if str(cached.get('payload_hash') or '') not in ('', new_hash):
                            same_payload = False
                    if same_payload and refs_in and self._blobs is not None:
                        peeker = getattr(self._blobs, 'peek_upload_ref', None)
                        if callable(peeker):
                            for ref_item, existing_att in zip(refs_in, existing_atts, strict=False):
                                peek = peeker(sid, ref_item['upload_id'])
                                if not isinstance(peek, dict):
                                    continue
                                if (
                                    str(peek.get('kind') or '') != str(existing_att.get('kind') or '')
                                    or str(peek.get('name') or '') != str(existing_att.get('name') or '')
                                    or str(peek.get('mime') or '') != str(existing_att.get('mime') or '')
                                    or int(peek.get('size') or 0) != int(existing_att.get('size') or 0)
                                    or str(peek.get('sha256') or '')
                                    != str(existing_att.get('sha256') or '')
                                ):
                                    same_payload = False
                                    break
                    if not same_payload:
                        raise MeshError('nonce_conflict', '相同 client_nonce 对应了不同的消息内容')
                    pending_committed = state.get('pending')
                    if isinstance(pending_committed, dict) and pending_committed.get('state') == 'committed':
                        try:
                            self._pin_pending_attachments(sid, pending_committed)
                        except Exception:
                            pass
                    return {
                        'success': True,
                        'message': copy.deepcopy(existing_msg),
                        'delivered_peers': [],
                        'failed_peers': [],
                        'idempotent': True,
                    }
                if isinstance(nonce_idx, dict):
                    nonce_idx.pop(nonce, None)
                    state['nonce_index'] = nonce_idx

            blobs = self._blobs
            acquired: List[Dict[str, str]] = []
            attachment_meta: List[Dict[str, Any]] = []
            try:
                for ref in refs_in:
                    if blobs is None or not hasattr(blobs, 'acquire_send_ref'):
                        raise MeshError('upload_not_found', '附件上传状态不可用')
                    meta = blobs.acquire_send_ref(sid, ref['upload_id'], ref['sha256'])
                    acquired.append({'upload_id': ref['upload_id'], 'sha256': ref['sha256']})
                    attachment_meta.append({
                        'kind': str(meta.get('kind') or 'file'),
                        'name': str(meta.get('name') or ''),
                        'mime': str(meta.get('mime') or ''),
                        'size': int(meta.get('size') or 0),
                        'sha256': str(meta.get('sha256') or ''),
                    })
            except Exception:
                if blobs is not None and hasattr(blobs, 'release_send_ref'):
                    for ref in acquired:
                        try:
                            blobs.release_send_ref(sid, ref['upload_id'])
                        except Exception:
                            pass
                raise
            payload_hash = compute_payload_hash(cid, clean_body, str(reply_to or ''), attachment_meta)

            seq = int(state.get('next_seq') or 1)
            created_at = now_ts()
            draft = {
                'schema': CHAT_SCHEMA,
                'space_id': sid,
                'channel_id': cid,
                'kind': 'text',
                'author_account': account,
                'author_device': device,
                'stream_id': str(state.get('stream_id') or ''),
                'seq': seq,
                'prev_msg_id': str(state.get('last_signed_msg_id') or ''),
                'client_nonce': nonce,
                'created_at': created_at,
                'reply_to': str(reply_to or ''),
                'body': clean_body,
                'attachments': attachment_meta,
            }
            try:
                computed = self.agent.call_json('crypto.compute_chat_message_id', draft)
                msg_id = str(computed.get('msg_id') or '')
                if not _HEX64_RE.fullmatch(msg_id):
                    raise MeshError('bad_request', '计算消息 ID 失败')
            except Exception as exc:
                self._release_accepted_refs(sid, acquired)
                raise self._map_crypto_error(exc) from exc
            pending = {
                'stream_id': str(state.get('stream_id') or ''),
                'seq': seq,
                'msg_id': msg_id,
                'payload_hash': payload_hash,
                'client_nonce': nonce,
                'created_at': created_at,
                'state': 'reserved',
                'draft': copy.deepcopy(draft),
                'attachment_refs': copy.deepcopy(acquired),
            }
            state['pending'] = pending
            try:
                self._write_stream_state_locked(sid, cid, state)
            except Exception:
                self._release_accepted_refs(sid, acquired)
                raise
            signed_message: Dict[str, Any] = {}
            try:
                sign_res = self.agent.call_json('crypto.sign_chat_message', draft)
                raw_message = sign_res.get('message') if isinstance(sign_res, dict) else None
                if (
                    not isinstance(raw_message, dict)
                    or raw_message.get('msg_id') != msg_id
                    or raw_message.get('stream_id') != pending['stream_id']
                    or raw_message.get('seq') != seq
                ):
                    raise MeshError('bad_request', '签名结果与预留消息不一致')
                signed_message = raw_message
                self._verify_message(signed_message)
            except Exception as exc:
                self._release_accepted_refs(sid, acquired)
                raise self._map_crypto_error(exc) from exc
            try:
                self._append_message_record(sid, cid, signed_message, source='local')
            except Exception:
                self._release_accepted_refs(sid, acquired)
                raise
            self._remember_message_attachments(sid, signed_message)
            self._ensure_stream_meta_for_message_locked(sid, cid, signed_message)
            try:
                self._complete_pending_commit_locked(
                    sid,
                    cid,
                    state,
                    pending,
                )
            except Exception:
                self._release_accepted_refs(sid, acquired)
                raise
            try:
                self._enforce_retention_locked(sid, cid)
            except Exception as exc:
                log.debug('[group-mesh] retention trim after send failed: %s', exc)
        self._bump()
        delivered, failed = self._deliver_message(sid, cid, signed_message)
        return {
            'success': True,
            'message': signed_message,
            'delivered_peers': delivered,
            'failed_peers': failed,
        }

    def _release_accepted_refs(self, space_id: str, refs: List[Dict[str, str]]) -> None:
        blobs = self._blobs
        if blobs is None or not hasattr(blobs, 'release_send_ref'):
            return
        for ref in refs:
            try:
                blobs.release_send_ref(space_id, ref['upload_id'])
            except Exception:
                pass

    def _known_endpoints(self, space_id: str, device_key: str) -> List[Tuple[str, int]]:
        regs = self.store.load_registrations(space_id)
        reg = regs.get(device_key) or {}
        out: List[Tuple[str, int]] = []
        for item in reg.get('endpoints') or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    out.append((str(item[0]), int(item[1])))
                except (TypeError, ValueError):
                    continue
        join_req = read_json_or(self.store.space_dir(space_id) / 'join-request.json', None)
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

    def _deliver_message(
        self,
        space_id: str,
        channel_id: str,
        message: Dict[str, Any],
    ) -> Tuple[List[str], List[str]]:
        delivered: List[str] = []
        failed: List[str] = []
        try:
            snap = self.store.load_space_snapshot(space_id)
        except Exception:
            return delivered, failed
        eff = snap.get('effective_roster')
        if not isinstance(eff, dict):
            return delivered, failed
        ident = self._identity()
        local = str(ident.get('device_key') or '')
        call: Any = getattr(self.agent, 'call', None)
        for dkey in sorted(_all_devices_map(eff).keys()):
            if dkey == local:
                continue
            eps = self._known_endpoints(space_id, dkey)
            ok = False
            if callable(call):
                for host, port in eps[:3]:
                    try:
                        outer, _ = cast(
                            Tuple[Any, Any],
                            call(
                                'net.rpc_call',
                                {
                                    'peer_device_key': dkey,
                                    'endpoint': [host, port],
                                    'space_id': space_id,
                                    'op': 'chat.push',
                                    'params': {
                                        'space_id': space_id,
                                        'channel_id': channel_id,
                                        'message': message,
                                    },
                                },
                            ),
                        )
                        resp = outer.get('response') if isinstance(outer, dict) else None
                        if isinstance(resp, dict) and resp.get('success') is not False and (
                            resp.get('accepted') is True or resp.get('success') is True
                        ):
                            ok = True
                            break
                    except Exception:
                        continue
            if ok:
                delivered.append(dkey)
            else:
                failed.append(dkey)
        return delivered, failed

    # ── retention, pinned degradation ─────────────────────────────────────

    def _referenced_shas_in_records(self, records: List[Dict[str, Any]]) -> Set[str]:
        out: Set[str] = set()
        for record in records:
            message = record.get('message')
            if not isinstance(message, dict):
                continue
            for att in message.get('attachments') or []:
                if isinstance(att, dict) and isinstance(att.get('sha256'), str):
                    out.add(att['sha256'])
        return out

    def referenced_attachment_shas(self, space_id: str) -> Set[str]:
        shas: Set[str] = set()
        cdir = self.store.space_dir(space_id) / 'chat'
        if not cdir.is_dir():
            return shas
        for path in cdir.glob('*.messages.jsonl'):
            channel_id = path.name[: -len('.messages.jsonl')]
            if not _CHANNEL_ID_RE.fullmatch(channel_id):
                continue
            records = self._load_channel_records(space_id, channel_id)
            shas |= self._referenced_shas_in_records(records)
        return shas

    def _attachment_candidates(
        self,
        space_id: str,
        sha256: str,
    ) -> List[Tuple[int, Dict[str, Any], Dict[str, Any]]]:
        """Return verified attachments for a SHA from current, valid space members."""
        try:
            snap = self._space_snapshot(space_id)
        except MeshError:
            return []
        eff = snap.get('effective_roster')
        devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
        if not devs:
            return []
        cdir = self.store.space_dir(space_id) / 'chat'
        if not cdir.is_dir():
            return []
        candidates: List[Tuple[int, Dict[str, Any], Dict[str, Any]]] = []
        order = 0
        for path in sorted(cdir.glob('*.messages.jsonl')):
            channel_id = path.name[: -len('.messages.jsonl')]
            if not _CHANNEL_ID_RE.fullmatch(channel_id):
                continue
            for record in self._load_channel_records(space_id, channel_id):
                message = record.get('message')
                if not isinstance(message, dict):
                    continue
                author_device = str(message.get('author_device') or '')
                binding = devs.get(author_device)
                if binding is None or str(message.get('author_account') or '') != str(binding[0]):
                    continue
                matched: Optional[Dict[str, Any]] = None
                for att in message.get('attachments') or []:
                    if isinstance(att, dict) and att.get('sha256') == sha256:
                        matched = att
                        break
                if matched is None:
                    continue
                try:
                    self._verify_message(message)
                except Exception:
                    continue
                candidates.append((order, message, matched))
                order += 1
        return candidates

    def _local_blob_path(self, space_id: str, sha256: str) -> Optional[Path]:
        blobs = self._blobs
        getter = getattr(blobs, 'blob_path', None) if blobs is not None else None
        if callable(getter):
            try:
                found = getter(space_id, sha256)
                if isinstance(found, Path) and found.is_file():
                    return found
            except Exception:
                pass
        base = self.store.space_dir(space_id) / 'chat-blobs'
        for sub in ('pinned', 'cache'):
            candidate = base / sub / sha256
            if candidate.is_file():
                return candidate
        return None

    def message_references_sha(self, space_id: str, sha256: str) -> bool:
        return bool(self._attachment_candidates(space_id, sha256))

    def attachment_meta_for_sha(self, space_id: str, sha256: str) -> Optional[Dict[str, Any]]:
        candidates = self._attachment_candidates(space_id, sha256)
        if not candidates:
            return None
        local_device = str(self._identity().get('device_key') or '')
        blob = self._local_blob_path(space_id, sha256)
        actual_size: Optional[int] = None
        if blob is not None:
            try:
                actual_size = int(blob.stat().st_size)
            except OSError:
                actual_size = None

        def rank(item: Tuple[int, Dict[str, Any], Dict[str, Any]]) -> Tuple[int, int, int]:
            order, message, att = item
            size_matches = actual_size is not None and int(att.get('size') or 0) == actual_size
            own = bool(local_device) and str(message.get('author_device') or '') == local_device
            if actual_size is not None:
                return (0 if size_matches else 1, 0 if own else 1, order)
            return (0 if own else 1, 0, order)

        chosen = min(candidates, key=rank)[2]
        return {
            'name': str(chosen.get('name') or ''),
            'mime': str(chosen.get('mime') or ''),
            'size': int(chosen.get('size') or 0),
            'sha256': sha256,
            'kind': str(chosen.get('kind') or 'file'),
        }

    def _demote_unreferenced_blobs(self, space_id: str) -> None:
        referenced = self.referenced_attachment_shas(space_id)
        blobs = self._blobs
        if blobs is not None and hasattr(blobs, 'sync_pinned_references'):
            try:
                blobs.sync_pinned_references(space_id, referenced)
            except Exception as exc:
                log.debug('[group-mesh] sync pinned references failed: %s', exc)
            return
        pinned_dir = self.store.space_dir(space_id) / 'chat-blobs' / 'pinned'
        cache_dir = self.store.space_dir(space_id) / 'chat-blobs' / 'cache'
        if not pinned_dir.is_dir():
            return
        for path in list(pinned_dir.iterdir()):
            if not path.is_file() or path.name in referenced:
                continue
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                os.replace(path, cache_dir / path.name)
            except OSError:
                continue

    def _enforce_retention_locked(self, space_id: str, channel_id: str) -> Dict[str, Any]:
        records = self._load_channel_records(space_id, channel_id)
        if not records:
            return {'dropped': 0, 'remaining': 0}
        try:
            log_size = int(self.messages_path(space_id, channel_id).stat().st_size)
        except OSError:
            log_size = MAX_RETAINED_BYTES + 1
        if len(records) <= MAX_RETAINED_MESSAGES and log_size <= MAX_RETAINED_BYTES:
            return {'dropped': 0, 'remaining': len(records)}
        line_sizes = [
            len(json.dumps(rec, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
            for rec in records
        ]
        total_bytes = sum(line_sizes)
        drop_count = 0
        while records and (
            len(records) > MAX_RETAINED_MESSAGES or total_bytes > MAX_RETAINED_BYTES
        ):
            records.pop(0)
            total_bytes -= line_sizes.pop(0)
            drop_count += 1
        if drop_count <= 0:
            return {'dropped': 0, 'dropped_records': [], 'remaining': len(records)}
        self._rewrite_records_locked(space_id, channel_id, records)
        meta_doc = self._load_streams_meta_locked(space_id, channel_id)
        streams = meta_doc['streams']
        remaining_by_stream: Dict[str, List[int]] = {}
        for record in records:
            message = record.get('message')
            if not isinstance(message, dict):
                continue
            key = _stream_key(str(message.get('author_device') or ''), str(message.get('stream_id') or ''))
            if _is_strict_int(message.get('seq')):
                remaining_by_stream.setdefault(key, []).append(int(message['seq']))
        for key, meta in streams.items():
            if not isinstance(meta, dict):
                continue
            old_floor = int(meta.get('floor_seq') or 1)
            seqs = remaining_by_stream.get(key)
            if seqs:
                new_floor = max(old_floor, min(seqs))
            elif int(meta.get('max_seq') or 0) >= old_floor:
                new_floor = max(old_floor, int(meta.get('max_seq') or 0) + 1)
            else:
                new_floor = old_floor
            if new_floor != old_floor:
                meta['floor_seq'] = new_floor
        self._save_streams_meta_locked(space_id, channel_id, meta_doc)
        self._demote_unreferenced_blobs(space_id)
        return {'dropped': drop_count, 'remaining': len(records)}

    # ── equivocation evidence ─────────────────────────────────────────────

    def _record_equivocation_locked(
        self,
        space_id: str,
        channel_id: str,
        existing_message: Dict[str, Any],
        new_message: Dict[str, Any],
    ) -> None:
        with _space_aux_lock(space_id):
            self._record_equivocation_impl(
                space_id,
                channel_id,
                existing_message,
                new_message,
            )

    def _record_equivocation_impl(
        self,
        space_id: str,
        channel_id: str,
        existing_message: Dict[str, Any],
        new_message: Dict[str, Any],
    ) -> None:
        path = self.equivocations_path(space_id)
        counts_path = self.equivocation_counts_path(space_id)
        counts_doc = read_json_or(counts_path, {})
        if not isinstance(counts_doc, dict):
            counts_doc = {}
        channels = counts_doc.get('channels')
        if not isinstance(channels, dict):
            channels = {}
            counts_doc['channels'] = channels
        counter = channels.get(channel_id)
        if not isinstance(counter, dict):
            counter = {'written': 0, 'overflow': 0, 'total': 0}
            channels[channel_id] = counter
        existing_id = str(existing_message.get('msg_id') or '')
        new_id = str(new_message.get('msg_id') or '')
        entry = {
            'ts': now_ts(),
            'channel_id': channel_id,
            'author_device': str(new_message.get('author_device') or ''),
            'stream_id': str(new_message.get('stream_id') or ''),
            'seq': int(new_message.get('seq') or 0),
            'existing_msg_id': existing_id,
            'new_msg_id': new_id,
            'existing_message': existing_message,
            'new_message': new_message,
        }
        duplicate = False
        if path.is_file():
            try:
                for raw_line in path.read_bytes().splitlines():
                    if not raw_line.strip():
                        continue
                    try:
                        parsed = json.loads(raw_line.decode('utf-8'))
                    except (UnicodeDecodeError, ValueError):
                        continue
                    if (
                        isinstance(parsed, dict)
                        and parsed.get('channel_id') == channel_id
                        and parsed.get('existing_msg_id') == existing_id
                        and parsed.get('new_msg_id') == new_id
                    ):
                        duplicate = True
                        break
            except OSError:
                duplicate = False
        written = int(counter.get('written') or 0)
        total = int(counter.get('total') or 0)
        if not duplicate:
            total += 1
            if written < MAX_EQUIVOCATIONS_PER_CHANNEL:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    line = json.dumps(entry, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
                    with open(path, 'ab') as handle:
                        handle.write(line)
                        handle.flush()
                        os.fsync(handle.fileno())
                    written += 1
                except OSError as exc:
                    log.warning('[group-mesh] write equivocation evidence failed: %s', exc)
            else:
                counter['overflow'] = int(counter.get('overflow') or 0) + 1
        counter['written'] = written
        counter['total'] = total
        try:
            atomic_write_json(counts_path, counts_doc)
        except MeshError:
            pass

    # ── inbound message validation, stream limits & ingest ────────────────

    def _validate_incoming_shape(
        self,
        space_id: str,
        channel_id: str,
        message: Any,
    ) -> Dict[str, Any]:
        if not isinstance(message, dict):
            raise MeshError('bad_request', '消息必须是对象')
        schema = message.get('schema')
        if schema != CHAT_SCHEMA:
            if isinstance(schema, str) and schema:
                raise MeshError('unsupported_schema', f'不支持的消息 schema: {schema}')
            raise MeshError('bad_request', '缺少消息 schema')
        if message.get('space_id') != space_id:
            raise MeshError('bad_request', '消息 space_id 与目标空间不一致')
        if message.get('channel_id') != channel_id:
            raise MeshError('bad_request', '消息 channel_id 与目标频道不一致')
        if message.get('kind') != 'text':
            raise MeshError('bad_request', '消息 kind 必须为 text')
        if not isinstance(message.get('author_account'), str) or not message.get('author_account'):
            raise MeshError('bad_request', '缺少 author_account')
        author_device = message.get('author_device')
        if not isinstance(author_device, str) or not author_device:
            raise MeshError('bad_request', '缺少 author_device')
        validate_hex32(message.get('stream_id'), field='stream_id')
        seq = message.get('seq')
        if not _is_strict_int(seq) or int(seq) < 1:
            raise MeshError('bad_request', '消息 seq 必须是 >=1 的整数')
        msg_id = message.get('msg_id')
        if not isinstance(msg_id, str) or not _HEX64_RE.fullmatch(msg_id):
            raise MeshError('bad_request', '消息 msg_id 非法')
        validate_hex32(message.get('client_nonce'), field='client_nonce')
        created_at = message.get('created_at')
        if not isinstance(created_at, int) or isinstance(created_at, bool) or created_at < 0:
            raise MeshError('bad_request', '消息 created_at 非法')
        prev_id = message.get('prev_msg_id')
        if not isinstance(prev_id, str) or (
            prev_id != '' and not _HEX64_RE.fullmatch(prev_id)
        ):
            raise MeshError('bad_request', '消息 prev_msg_id 非法')
        reply_to = message.get('reply_to')
        if not isinstance(reply_to, str) or (
            reply_to != '' and not _HEX64_RE.fullmatch(reply_to)
        ):
            raise MeshError('bad_request', '消息 reply_to 非法')
        if not isinstance(message.get('body'), str):
            raise MeshError('bad_request', '消息正文非法')
        body_text = str(message.get('body') or '')
        if len(body_text) > 4000 or len(body_text.encode('utf-8')) > 16 * 1024:
            raise MeshError('bad_request', '消息正文超过长度限制')
        attachments = message.get('attachments')
        if not isinstance(attachments, list):
            raise MeshError('bad_request', '消息 attachments 非法')
        if len(attachments) > 4:
            raise MeshError('bad_request', '消息附件数量超过上限')
        if not attachments and not body_text.strip():
            raise MeshError('bad_request', '无附件时消息正文不能为空')
        for att in attachments:
            if not isinstance(att, dict):
                raise MeshError('bad_request', '消息附件项必须是对象')
            if att.get('kind') not in ('image', 'file'):
                raise MeshError('bad_request', '消息附件 kind 非法')
            try:
                validate_attachment_name(att.get('name'))
                validate_mime(att.get('mime'))
                validate_sha256(att.get('sha256'))
            except MeshError as exc:
                raise MeshError('bad_request', exc.message) from exc
            att_size = att.get('size')
            if not _is_strict_int(att_size) or not (1 <= int(att_size) <= MAX_ATTACHMENT_BYTES):
                raise MeshError('bad_request', '消息附件 size 非法')
        if created_at > now_ts() + CLOCK_SKEW_SECONDS:
            raise MeshError('clock_skew', '对端消息时间超前本机超过 300 秒，请校准本机时钟')
        return message

    def _stream_meta_for_author(
        self,
        streams: Dict[str, Any],
        records: List[Dict[str, Any]],
        author_device: str,
    ) -> List[str]:
        keys = {
            key
            for key, meta in streams.items()
            if isinstance(meta, dict) and meta.get('author_device') == author_device
        }
        for record in records:
            message = record.get('message')
            if isinstance(message, dict) and message.get('author_device') == author_device:
                stream_id = str(message.get('stream_id') or '')
                if _HEX32_RE.fullmatch(stream_id):
                    keys.add(_stream_key(author_device, stream_id))
        return sorted(keys)

    def _prune_streams_for_new_locked(
        self,
        space_id: str,
        channel_id: str,
        author_device: str,
        new_stream_id: str,
        streams: Dict[str, Any],
        records: List[Dict[str, Any]],
    ) -> None:
        existing_keys = self._stream_meta_for_author(streams, records, author_device)
        new_key = _stream_key(author_device, new_stream_id)
        if new_key in existing_keys:
            return
        if not self._allow_rate(self._new_stream_times, author_device, 64, 60.0):
            raise MeshError('rate_limited', '单设备创建新流过于频繁')
        if len(existing_keys) < MAX_ACTIVE_STREAMS_PER_DEVICE:
            return
        referenced = set(self._referenced_streams_in_records(records))
        ident = self._identity()
        local_device = str(ident.get('device_key') or '')
        pinned = set(referenced)
        if author_device == local_device:
            local_state = self._load_stream_state(space_id, channel_id)
            if isinstance(local_state, dict) and local_state.get('stream_id'):
                pinned.add(_stream_key(author_device, str(local_state['stream_id'])))
        # The most recently seen stream for the author is the current active stream.
        candidates: List[Tuple[int, str]] = []
        for key in existing_keys:
            raw_meta = streams.get(key)
            meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
            last_seen = int(meta.get('last_seen_at') or meta.get('created_at') or 0)
            candidates.append((last_seen, key))
        if candidates:
            current_key = max(candidates)[1]
            pinned.add(current_key)
        evictable = [
            (last_seen, key)
            for last_seen, key in candidates
            if key not in pinned
        ]
        evictable.sort()
        while len(existing_keys) >= MAX_ACTIVE_STREAMS_PER_DEVICE and evictable:
            _ts, key = evictable.pop(0)
            streams.pop(key, None)
            existing_keys.remove(key)
        if len(existing_keys) >= MAX_ACTIVE_STREAMS_PER_DEVICE:
            raise MeshError('rate_limited', '该设备活跃流数量已达上限且均被留存消息引用')

    def _referenced_streams_in_records(self, records: List[Dict[str, Any]]) -> Set[str]:
        out: Set[str] = set()
        for record in records:
            message = record.get('message')
            if not isinstance(message, dict):
                continue
            author = str(message.get('author_device') or '')
            stream = str(message.get('stream_id') or '')
            if author and stream:
                out.add(_stream_key(author, stream))
        return out

    def _ingest_message(
        self,
        space_id: str,
        channel_id: str,
        message: Any,
        *,
        source_peer: Optional[str] = None,
        strict_peer: bool = False,
        from_sync: bool = False,
    ) -> Dict[str, Any]:
        cid = validate_channel_id(channel_id)
        msg = self._validate_incoming_shape(space_id, cid, message)
        snap = self._space_snapshot(space_id)
        if (snap.get('policy') or {}).get('disbanded'):
            raise MeshError('space_disbanded', '空间已解散')
        channels = self._channels_map(snap)
        channel = channels.get(cid)
        if not isinstance(channel, dict):
            raise MeshError('not_found', f'频道不存在: {cid}')
        if bool(channel.get('archived')) and not from_sync:
            raise MeshError('channel_archived', '频道已归档')
        eff = snap.get('effective_roster')
        devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
        author_device = str(msg.get('author_device') or '')
        author_account = str(msg.get('author_account') or '')
        if author_device not in devs:
            raise MeshError('forbidden', '消息作者不在空间当前有效名单内')
        if devs[author_device][0] != author_account:
            raise MeshError('forbidden', '消息作者账号与设备不匹配')
        if strict_peer and source_peer is not None and author_device != source_peer:
            raise MeshError('forbidden', '推送消息作者必须等于已认证对端设备')
        try:
            self._verify_message(msg)
        except MeshError as exc:
            if exc.code == 'unsupported_schema':
                raise
            raise MeshError('bad_request', exc.message) from exc
        with self._channel_lock(space_id, cid):
            records = self._load_channel_records(space_id, cid)
            existing_by_id = self._find_message_record(records, msg_id=str(msg.get('msg_id') or ''))
            if existing_by_id is not None:
                return {
                    'success': True,
                    'accepted': True,
                    'duplicate': True,
                    'message_id': str(msg.get('msg_id') or ''),
                }
            same_slot = self._find_message_record(
                records,
                author_device=author_device,
                stream_id=str(msg.get('stream_id') or ''),
                seq=int(msg.get('seq') or 0),
            )
            if same_slot is not None and isinstance(same_slot.get('message'), dict):
                existing_msg = same_slot['message']
                self._record_equivocation_locked(space_id, cid, existing_msg, msg)
                self._bump()
                return {
                    'success': True,
                    'accepted': True,
                    'equivocation': True,
                    'message_id': str(msg.get('msg_id') or ''),
                }
            meta_doc = self._load_streams_meta_locked(space_id, cid)
            streams = meta_doc['streams']
            key = _stream_key(author_device, str(msg.get('stream_id') or ''))
            meta = streams.get(key)
            floor_seq = int(meta.get('floor_seq') or 1) if isinstance(meta, dict) else 1
            seq = int(msg.get('seq') or 0)
            if seq < floor_seq:
                return {
                    'success': True,
                    'accepted': True,
                    'dropped': True,
                    'reason': 'below_floor',
                    'message_id': str(msg.get('msg_id') or ''),
                }
            if not isinstance(meta, dict):
                self._prune_streams_for_new_locked(
                    space_id,
                    cid,
                    author_device,
                    str(msg.get('stream_id') or ''),
                    streams,
                    records,
                )
                meta = {
                    'author_device': author_device,
                    'stream_id': str(msg.get('stream_id') or ''),
                    'floor_seq': 1,
                    'created_at': now_ts(),
                    'last_seen_at': now_ts(),
                    'max_seq': seq,
                }
                streams[key] = meta
            else:
                meta['last_seen_at'] = now_ts()
                meta['max_seq'] = max(int(meta.get('max_seq') or 0), seq)
            record = self._append_message_record(
                space_id,
                cid,
                msg,
                source='sync' if from_sync else 'push',
            )
            self._remember_message_attachments(space_id, msg)
            self._save_streams_meta_locked(space_id, cid, meta_doc)
            try:
                self._enforce_retention_locked(space_id, cid)
            except Exception as exc:
                log.debug('[group-mesh] retention trim after ingest failed: %s', exc)
        self._bump()
        return {
            'success': True,
            'accepted': True,
            'message_id': str(msg.get('msg_id') or ''),
            'arrival_seq': int(record.get('arrival_seq') or 0),
        }

    # ── stream state computation & sync ───────────────────────────────────

    def _compute_stream_state_from(
        self,
        records: List[Dict[str, Any]],
        meta_streams: Dict[str, Any],
        author_device: str,
        stream_id: str,
        *,
        removed: bool,
    ) -> Dict[str, Any]:
        key = _stream_key(author_device, stream_id)
        raw_meta = meta_streams.get(key)
        meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        floor_seq = max(1, int(meta.get('floor_seq') or 1))
        seqs: Set[int] = set()
        for record in records:
            message = record.get('message')
            if not isinstance(message, dict):
                continue
            if (
                message.get('author_device') == author_device
                and message.get('stream_id') == stream_id
                and _is_strict_int(message.get('seq'))
            ):
                seq_val = int(message['seq'])
                if seq_val >= floor_seq:
                    seqs.add(seq_val)
        contiguous_to = floor_seq - 1
        while (contiguous_to + 1) in seqs:
            contiguous_to += 1
        max_seq = max(seqs) if seqs else int(meta.get('max_seq') or 0)
        gap_at: Optional[int] = None
        gap_status = 'none'
        if max_seq > contiguous_to + 1:
            gap_at = contiguous_to + 1
            gap_status = 'missing'
            stored_gap_at = meta.get('gap_at')
            stored_gap_status = meta.get('gap_status')
            if stored_gap_status == 'unrecoverable' and stored_gap_at == gap_at:
                gap_status = 'unrecoverable'
            if gap_at < floor_seq:
                gap_status = 'unrecoverable'
        if removed:
            if gap_at is not None:
                gap_status = 'unrecoverable'
            elif seqs and (contiguous_to + 1) not in seqs:
                gap_at = contiguous_to + 1
                gap_status = 'unrecoverable'
        return {
            'floor_seq': floor_seq,
            'contiguous_to': contiguous_to,
            'gap_at': gap_at,
            'gap_status': gap_status,
            'removed': bool(removed),
        }

    def compute_stream_state(
        self,
        space_id: str,
        channel_id: str,
        author_device: str,
        stream_id: str,
    ) -> Dict[str, Any]:
        cid = validate_channel_id(channel_id)
        validate_hex32(stream_id, field='stream_id')
        snap = self._space_snapshot(space_id)
        eff = snap.get('effective_roster')
        devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
        removed = author_device not in devs
        with self._channel_lock(space_id, cid):
            records = self._load_channel_records(space_id, cid)
            meta_doc = self._load_streams_meta_locked(space_id, cid)
            return self._compute_stream_state_from(
                records,
                meta_doc['streams'],
                author_device,
                stream_id,
                removed=removed,
            )

    def enumerate_streams(self, space_id: str, channel_id: str) -> List[Dict[str, Any]]:
        cid = validate_channel_id(channel_id)
        snap = self._space_snapshot(space_id)
        eff = snap.get('effective_roster')
        valid_authors = set(_all_devices_map(eff).keys()) if isinstance(eff, dict) else set()
        with self._channel_lock(space_id, cid):
            records = self._load_channel_records(space_id, cid)
            meta_doc = self._load_streams_meta_locked(space_id, cid)
            streams = meta_doc['streams']
            keys = set()
            for key, meta in streams.items():
                if isinstance(meta, dict):
                    keys.add(key)
            for record in records:
                message = record.get('message')
                if isinstance(message, dict):
                    author = str(message.get('author_device') or '')
                    stream_id = str(message.get('stream_id') or '')
                    if author and _HEX32_RE.fullmatch(stream_id):
                        keys.add(_stream_key(author, stream_id))
            out: List[Dict[str, Any]] = []
            for key in sorted(keys):
                try:
                    author, stream_id = _parse_stream_key(key)
                except MeshError:
                    continue
                if author not in valid_authors:
                    continue
                state = self._compute_stream_state_from(
                    records,
                    streams,
                    author,
                    stream_id,
                    removed=False,
                )
                out.append({
                    'author_device': author,
                    'stream_id': stream_id,
                    'floor_seq': state['floor_seq'],
                    'contiguous_to': state['contiguous_to'],
                    'removed': False,
                })
            return out

    def discover_streams(self, space_id: str, channel_id: str) -> List[Dict[str, Any]]:
        return self.enumerate_streams(space_id, channel_id)

    def _build_sync_response(
        self,
        space_id: str,
        channel_id: str,
        streams_req: Any,
        discover_streams: bool,
        max_messages: int,
    ) -> Dict[str, Any]:
        cid = validate_channel_id(channel_id)
        snap = self._space_snapshot(space_id)
        eff = snap.get('effective_roster')
        valid_authors = set(_all_devices_map(eff).keys()) if isinstance(eff, dict) else set()
        if streams_req is None:
            streams_req = {}
        if not isinstance(streams_req, dict):
            raise MeshError('bad_request', 'streams 必须是对象')
        if len(streams_req) > MAX_SYNC_REQUEST_STREAMS:
            raise MeshError(
                'bad_request',
                f'streams 条目数不能超过 {MAX_SYNC_REQUEST_STREAMS}',
            )
        normalized_vectors: List[Tuple[str, str, str, int]] = []
        for raw_key, vec in streams_req.items():
            if not isinstance(raw_key, str) or len(raw_key) > MAX_SYNC_STREAM_KEY_LEN:
                raise MeshError('bad_request', 'stream 键必须是长度受限的字符串')
            author, stream_id = _parse_stream_key(raw_key)
            if vec is None:
                vec = {}
            if not isinstance(vec, dict):
                raise MeshError('bad_request', 'streams 向量项必须是对象')
            req_cont = vec.get('contiguous_to', 0)
            if not _is_strict_int(req_cont) or int(req_cont) < 0:
                raise MeshError('bad_request', 'contiguous_to 必须是非负整数')
            normalized_vectors.append((raw_key, author, stream_id, int(req_cont)))
        with self._channel_lock(space_id, cid):
            records = self._load_channel_records(space_id, cid)
            meta_doc = self._load_streams_meta_locked(space_id, cid)
            meta_streams = meta_doc['streams']
            stream_states: Dict[str, Any] = {}
            candidates: Dict[str, List[Dict[str, Any]]] = {}
            for raw_key, author, stream_id, req_cont in normalized_vectors:
                removed = author not in valid_authors
                state = self._compute_stream_state_from(
                    records,
                    meta_streams,
                    author,
                    stream_id,
                    removed=removed,
                )
                key = str(raw_key)
                stream_states[key] = {
                    'floor_seq': state['floor_seq'],
                    'contiguous_to': state['contiguous_to'],
                    'gap_at': state['gap_at'],
                    'gap_status': state['gap_status'],
                    'removed': state['removed'],
                }
                if removed or state['gap_status'] == 'unrecoverable':
                    continue
                floor_seq = int(state['floor_seq'])
                selected: List[Dict[str, Any]] = []
                for record in records:
                    message = record.get('message')
                    if not isinstance(message, dict):
                        continue
                    if (
                        message.get('author_device') == author
                        and message.get('stream_id') == stream_id
                        and _is_strict_int(message.get('seq'))
                    ):
                        seq_val = int(message['seq'])
                        if seq_val >= floor_seq and seq_val > req_cont:
                            selected.append({'seq': seq_val, 'message': message})
                selected.sort(key=lambda item: item['seq'])
                if selected:
                    candidates[key] = selected
            available: List[Dict[str, Any]] = []
            truncated = False
            if discover_streams:
                entries = self.enumerate_streams(space_id, cid)
                entries.sort(key=lambda item: (item['author_device'], item['stream_id']))
                if len(entries) > MAX_AVAILABLE_STREAMS:
                    truncated = True
                    entries = entries[:MAX_AVAILABLE_STREAMS]
                available = entries
        response: Dict[str, Any] = {
            'success': True,
            'space_id': space_id,
            'channel_id': cid,
            'messages': [],
            'stream_states': {},
            'available_streams': [],
            'has_more': False,
        }
        if truncated:
            response['truncated'] = True
        metadata_budget = max(0, MAX_SYNC_BYTES // 2)

        def encoded_size(value: Dict[str, Any]) -> int:
            return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

        fitted_states: Dict[str, Any] = {}
        for key, state in stream_states.items():
            trial = dict(fitted_states)
            trial[key] = state
            if encoded_size({**response, 'stream_states': trial}) + 32 > metadata_budget:
                truncated = True
                continue
            fitted_states = trial
        response['stream_states'] = fitted_states
        fitted_available: List[Dict[str, Any]] = []
        for entry in available:
            trial_available = [*fitted_available, entry]
            trial: Dict[str, Any] = {
                **response,
                'available_streams': trial_available,
            }
            if truncated:
                trial['truncated'] = True
            if encoded_size(trial) + 32 > metadata_budget:
                truncated = True
                continue
            fitted_available = trial_available
        response['available_streams'] = fitted_available
        if truncated:
            response['truncated'] = True
        base_bytes = len(json.dumps(response, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        used_bytes = base_bytes
        order = sorted(candidates.keys())
        pos = {key: 0 for key in order}
        messages: List[Dict[str, Any]] = []
        budget_exhausted = False
        skipped_keys: Set[str] = set()
        while len(messages) < max_messages and not budget_exhausted:
            progressed = False
            for key in order:
                if len(messages) >= max_messages:
                    break
                if key in skipped_keys:
                    continue
                items = candidates[key]
                idx = pos[key]
                if idx >= len(items):
                    continue
                msg = items[idx]['message']
                add_len = len(json.dumps(msg, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
                if used_bytes + add_len > MAX_SYNC_BYTES:
                    if not messages:
                        skipped_keys.add(key)
                        continue
                    budget_exhausted = True
                    break
                messages.append(copy.deepcopy(msg))
                pos[key] = idx + 1
                used_bytes += add_len
                progressed = True
            if not progressed:
                break
        has_more = any(pos[key] < len(candidates[key]) for key in order) or truncated
        response['messages'] = messages
        response['has_more'] = has_more
        return response

    def apply_sync_response(
        self,
        space_id: str,
        channel_id: str,
        response: Any,
        *,
        peer_device_key: str = '',
        online_peer_keys: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        cid = validate_channel_id(channel_id)
        if not isinstance(response, dict):
            raise MeshError('bad_request', '同步响应必须是对象')
        snap = self._space_snapshot(space_id)
        eff = snap.get('effective_roster')
        devs = set(_all_devices_map(eff).keys()) if isinstance(eff, dict) else set()
        ident = self._identity()
        local_device = str(ident.get('device_key') or '')
        ingested = 0
        rejected = 0
        raw_messages = response.get('messages')
        if isinstance(raw_messages, list):
            for msg in raw_messages:
                try:
                    result = self._ingest_message(
                        space_id,
                        cid,
                        msg,
                        source_peer=None,
                        strict_peer=False,
                        from_sync=True,
                    )
                    if (
                        result.get('accepted')
                        and not result.get('duplicate')
                        and not result.get('dropped')
                    ):
                        ingested += 1
                except MeshError:
                    rejected += 1
        if online_peer_keys is None:
            computed_online: Set[str] = {key for key in devs if key != local_device}
            for key in list(computed_online):
                if not self._known_endpoints(space_id, key):
                    computed_online.discard(key)
        else:
            computed_online = {str(k) for k in online_peer_keys}
        if peer_device_key and peer_device_key in devs and peer_device_key != local_device:
            computed_online.add(peer_device_key)
        states = response.get('stream_states')
        if not isinstance(states, dict):
            states = {}
        with self._channel_lock(space_id, cid):
            meta_doc = self._load_streams_meta_locked(space_id, cid)
            meta_streams = meta_doc['streams']
            records = self._load_channel_records(space_id, cid)
            peer_floors: Dict[str, int] = {}
            for raw_key, state_raw in states.items():
                if not isinstance(state_raw, dict):
                    continue
                try:
                    author, stream_id = _parse_stream_key(raw_key)
                except MeshError:
                    continue
                key = _stream_key(author, stream_id)
                meta = meta_streams.get(key)
                if not isinstance(meta, dict):
                    meta = {
                        'author_device': author,
                        'stream_id': stream_id,
                        'floor_seq': 1,
                        'created_at': now_ts(),
                        'last_seen_at': now_ts(),
                        'max_seq': 0,
                    }
                    meta_streams[key] = meta
                gap_at = state_raw.get('gap_at')
                peer_floor = state_raw.get('floor_seq')
                if _is_strict_int(peer_floor):
                    peer_floors[key] = int(peer_floor)
                if state_raw.get('removed') is True or author not in devs:
                    meta['removed'] = True
                    meta['gap_status'] = 'unrecoverable'
                    if gap_at is not None and _is_strict_int(gap_at):
                        meta['gap_at'] = int(gap_at)
                    continue
                if gap_at is not None and _is_strict_int(gap_at):
                    gap_seq = int(gap_at)
                    meta['gap_at'] = gap_seq
                    if state_raw.get('gap_status') == 'unrecoverable':
                        meta['gap_status'] = 'unrecoverable'
                    else:
                        meta.setdefault('gap_status', 'missing')
                    if _is_strict_int(peer_floor) and gap_seq < int(peer_floor):
                        meta['gap_status'] = 'unrecoverable'
                        meta['floor_gap'] = True
                    if peer_device_key:
                        asked = meta.get('gap_asked_peers')
                        if not isinstance(asked, dict):
                            asked = {}
                            meta['gap_asked_peers'] = asked
                        peers = asked.get(str(gap_seq))
                        if not isinstance(peers, list):
                            peers = []
                            asked[str(gap_seq)] = peers
                        if peer_device_key not in peers:
                            peers.append(peer_device_key)
                        if computed_online and computed_online.issubset(set(peers)):
                            meta['gap_status'] = 'unrecoverable'
                    if _is_strict_int(peer_floor):
                        anchor = int(peer_floor) - 1
                        if anchor > int(meta.get('anchor_seq') or 0):
                            meta['anchor_seq'] = anchor
                            meta['floor_gap'] = True
            for raw_key in states:
                try:
                    author, stream_id = _parse_stream_key(raw_key)
                except MeshError:
                    continue
                key = _stream_key(author, stream_id)
                meta = meta_streams.get(key)
                if not isinstance(meta, dict) or meta.get('removed'):
                    continue
                local_state = self._compute_stream_state_from(
                    records,
                    meta_streams,
                    author,
                    stream_id,
                    removed=author not in devs,
                )
                if local_state['gap_at'] is None:
                    meta.pop('gap_at', None)
                    meta['gap_status'] = 'none'
                else:
                    local_gap = int(local_state['gap_at'])
                    meta['gap_at'] = local_gap
                    peer_floor_val = peer_floors.get(key)
                    if peer_floor_val is not None:
                        anchor = int(peer_floor_val) - 1
                        if anchor > int(meta.get('anchor_seq') or 0):
                            meta['anchor_seq'] = anchor
                            meta['floor_gap'] = True
                        if local_gap < peer_floor_val and peer_device_key:
                            meta['floor_gap'] = True
                            asked = meta.get('gap_asked_peers')
                            if not isinstance(asked, dict):
                                asked = {}
                                meta['gap_asked_peers'] = asked
                            peers = asked.get(str(local_gap))
                            if not isinstance(peers, list):
                                peers = []
                                asked[str(local_gap)] = peers
                            if peer_device_key not in peers:
                                peers.append(peer_device_key)
                            if computed_online and computed_online.issubset(set(peers)):
                                meta['gap_status'] = 'unrecoverable'
                    if meta.get('gap_status') != 'unrecoverable':
                        meta['gap_status'] = local_state['gap_status']
            self._save_streams_meta_locked(space_id, cid, meta_doc)
        if ingested or states:
            self._bump()
        return {
            'success': True,
            'ingested': ingested,
            'rejected': rejected,
        }

    # ── P2P inbound operations ────────────────────────────────────────────

    def _check_peer_member(
        self,
        space_id: str,
        peer_device_key: str,
        *,
        error_code: str = 'forbidden',
    ) -> None:
        if not peer_device_key:
            raise MeshError(error_code, '缺少已认证对端设备标识')
        snap = self._space_snapshot(space_id)
        eff = snap.get('effective_roster')
        devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
        if peer_device_key not in devs:
            raise MeshError(error_code, '对端设备不在空间当前有效名单内')

    def _inbound_push(
        self,
        space_id: str,
        peer_device_key: str,
        params: Dict[str, Any],
    ) -> Dict[str, Any]:
        self._check_peer_member(space_id, peer_device_key)
        if not self._allow_rate(
            self._push_times,
            peer_device_key,
            PUSH_RATE_LIMIT_PER_MINUTE,
            60.0,
        ):
            raise MeshError('rate_limited', '推送消息过于频繁')
        message = params.get('message')
        if not isinstance(message, dict):
            raise MeshError('bad_request', '缺少 message')
        channel_id = message.get('channel_id')
        if (
            'channel_id' in params
            and params.get('channel_id') not in (None, '')
            and params.get('channel_id') != channel_id
        ):
            raise MeshError('bad_request', 'params.channel_id 与消息频道不一致')
        if message.get('author_device') != peer_device_key:
            raise MeshError('forbidden', '推送消息作者必须等于已认证对端设备')
        return self._ingest_message(
            space_id,
            validate_channel_id(channel_id),
            message,
            source_peer=peer_device_key,
            strict_peer=True,
            from_sync=False,
        )

    def _inbound_sync(
        self,
        space_id: str,
        peer_device_key: str,
        params: Dict[str, Any],
    ) -> Dict[str, Any]:
        self._check_peer_member(space_id, peer_device_key)
        if not self._allow_rate(
            self._sync_times,
            peer_device_key,
            SYNC_RATE_LIMIT_PER_MINUTE,
            60.0,
        ):
            raise MeshError('rate_limited', '聊天同步请求过于频繁')
        channel_id = validate_channel_id(params.get('channel_id'))
        snap = self._space_snapshot(space_id)
        channels = self._channels_map(snap)
        if channel_id not in channels:
            raise MeshError('not_found', f'频道不存在: {channel_id}')
        discover_raw = params.get('discover_streams', False)
        if not isinstance(discover_raw, bool):
            raise MeshError('bad_request', 'discover_streams 必须是布尔值')
        max_raw = params.get('max_messages', 50)
        if not _is_strict_int(max_raw) or int(max_raw) < 1:
            raise MeshError('bad_request', 'max_messages 必须是正整数')
        max_messages = min(int(max_raw), MAX_SYNC_MESSAGES)
        return self._build_sync_response(
            space_id,
            channel_id,
            params.get('streams'),
            discover_raw,
            max_messages,
        )

    def _inbound_fetch_blob(
        self,
        space_id: str,
        peer_device_key: str,
        params: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], bytes]:
        self._check_peer_member(space_id, peer_device_key)
        sha = params.get('sha256')
        if not isinstance(sha, str) or not _HEX64_RE.fullmatch(sha):
            raise MeshError('not_found', '附件不存在')
        offset = params.get('offset', 0)
        if not _is_strict_int(offset) or int(offset) < 0:
            raise MeshError('bad_request', 'offset 必须是非负整数')
        length = params.get('length', MAX_CHAT_FETCH_BYTES)
        if not _is_strict_int(length) or int(length) < 1:
            raise MeshError('bad_request', 'length 必须是正整数')
        if int(length) > MAX_CHAT_FETCH_BYTES:
            raise MeshError('size_exceeded', '单次分块不能超过 256 KiB')
        if not self.message_references_sha(space_id, sha):
            raise MeshError('not_found', '附件未被本空间消息引用')
        with self._peer_fetch_lock:
            active = int(self._peer_fetch_active.get(peer_device_key) or 0)
            if active >= 2:
                raise MeshError('rate_limited', '单对端并发附件拉取超过上限')
            self._peer_fetch_active[peer_device_key] = active + 1
        try:
            chunk, total_size = self._read_local_blob(space_id, sha, int(offset), int(length))
        finally:
            with self._peer_fetch_lock:
                current = int(self._peer_fetch_active.get(peer_device_key) or 1) - 1
                if current <= 0:
                    self._peer_fetch_active.pop(peer_device_key, None)
                else:
                    self._peer_fetch_active[peer_device_key] = current
        return {
            'success': True,
            'sha256': sha,
            'offset': int(offset),
            'size': total_size,
            'eof': int(offset) + len(chunk) >= total_size,
        }, chunk

    def _read_local_blob(
        self,
        space_id: str,
        sha256: str,
        offset: int,
        length: int,
    ) -> Tuple[bytes, int]:
        blobs = self._blobs
        if blobs is not None and hasattr(blobs, 'read_blob_range'):
            return blobs.read_blob_range(space_id, sha256, offset, length)
        base = self.store.space_dir(space_id) / 'chat-blobs'
        for sub in ('pinned', 'cache'):
            path = base / sub / sha256
            if path.is_file():
                try:
                    total_size = int(path.stat().st_size)
                except OSError as exc:
                    raise MeshError('not_found', '附件读取失败') from exc
                if offset > total_size:
                    raise MeshError('not_found', '附件偏移越界')
                with open(path, 'rb') as handle:
                    handle.seek(offset)
                    return handle.read(length), total_size
        raise MeshError('not_found', '附件不存在')

    def handle_inbound_rpc(
        self,
        op: str,
        space_id: str,
        peer_device_key: str,
        params: Dict[str, Any],
        payload: bytes = b'',
    ) -> Tuple[Dict[str, Any], bytes]:
        del payload
        body = params if isinstance(params, dict) else {}
        if op == 'chat.push':
            return self._inbound_push(space_id, peer_device_key, body), b''
        if op == 'chat.sync':
            return self._inbound_sync(space_id, peer_device_key, body), b''
        if op == 'reaction.exchange':
            self._check_peer_member(space_id, peer_device_key)
            if not self._allow_rate(
                self._sync_times,
                peer_device_key,
                SYNC_RATE_LIMIT_PER_MINUTE,
                60.0,
            ):
                raise MeshError('rate_limited', '表情回应同步过于频繁')
            channel_id = validate_channel_id(body.get('channel_id'))
            snap = self._space_snapshot(space_id)
            channels = self._channels_map(snap)
            if channel_id not in channels:
                raise MeshError('not_found', f'频道不存在: {channel_id}')
            eff = snap.get('effective_roster')
            devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
            peer_info = devs.get(peer_device_key)
            if not peer_info:
                raise MeshError('forbidden', '对端设备不在空间当前有效名单内')
            peer_account = str(peer_info[0] or '')
            if not peer_account:
                raise MeshError('forbidden', '无法确定对端账号')
            changed = self._profile_roles.replace_account_reactions(
                space_id, channel_id, peer_account, body.get('mine')
            )
            if changed:
                self._bump()
            local_account = str(self._identity().get('account_pub') or '')
            mine = (
                self._profile_roles.get_account_reactions(
                    space_id, channel_id, local_account
                )
                if local_account
                else {}
            )
            return {'success': True, 'mine': mine}, b''
        if op == 'chat.fetch_blob':
            return self._inbound_fetch_blob(space_id, peer_device_key, body)
        raise MeshError('unsupported', f'未知的聊天协议操作: {op}')

    def _channel_sync_vectors(
        self,
        space_id: str,
        channel_id: str,
        local_device: str,
        extra_streams: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Dict[str, int]]:
        valid_authors: Set[str] = set()
        try:
            snap = self._space_snapshot(space_id)
            eff = snap.get('effective_roster')
            if isinstance(eff, dict):
                valid_authors = set(_all_devices_map(eff).keys())
        except MeshError:
            return {}
        with self._channel_lock(space_id, channel_id):
            records = self._load_channel_records(space_id, channel_id)
            meta_doc = self._load_streams_meta_locked(space_id, channel_id)
            meta_streams = meta_doc['streams']
            keys: Set[str] = set()
            for key, meta in meta_streams.items():
                if isinstance(meta, dict):
                    keys.add(key)
            for record in records:
                message = record.get('message')
                if not isinstance(message, dict):
                    continue
                author = str(message.get('author_device') or '')
                stream_id = str(message.get('stream_id') or '')
                if author and _HEX32_RE.fullmatch(stream_id):
                    keys.add(_stream_key(author, stream_id))
            if extra_streams:
                for item in extra_streams:
                    if not isinstance(item, dict):
                        continue
                    author = str(item.get('author_device') or '')
                    stream_id = str(item.get('stream_id') or '')
                    if author and _HEX32_RE.fullmatch(stream_id):
                        keys.add(_stream_key(author, stream_id))
            vectors: Dict[str, Dict[str, int]] = {}
            for key in sorted(keys):
                try:
                    author, stream_id = _parse_stream_key(key)
                except MeshError:
                    continue
                if author == local_device or author not in valid_authors:
                    continue
                state = self._compute_stream_state_from(
                    records,
                    meta_streams,
                    author,
                    stream_id,
                    removed=False,
                )
                vectors[key] = {'contiguous_to': int(state['contiguous_to'])}
            return vectors

    def sync_once(self) -> Dict[str, Any]:
        """Best-effort pull of missing multi-stream vectors from reachable valid peers."""
        try:
            self.recover_all_stream_states()
        except Exception:
            pass
        call: Any = getattr(self.agent, 'call', None)
        if not callable(call):
            return {'success': True, 'ingested': 0}
        ident = self._identity()
        local_device = str(ident.get('device_key') or '')
        if not local_device:
            return {'success': True, 'ingested': 0}
        total_ingested = 0
        for sid in self.store.list_space_ids():
            try:
                snap = self.store.load_space_snapshot(sid)
            except Exception:
                continue
            policy = snap.get('policy')
            eff = snap.get('effective_roster')
            if not isinstance(policy, dict) or not isinstance(eff, dict):
                continue
            if policy.get('disbanded'):
                continue
            devs = _all_devices_map(eff)
            if local_device not in devs:
                continue
            peers: List[Tuple[str, Tuple[str, int]]] = []
            for dkey in sorted(devs.keys()):
                if dkey == local_device:
                    continue
                eps = self._known_endpoints(sid, dkey)
                if eps:
                    peers.append((dkey, eps[0]))
            if not peers:
                continue
            online_peers = [dkey for dkey, _ep in peers]
            channels = self._channels_map(snap)
            for cid in sorted(channels.keys()):
                for dkey, ep in peers:
                    try:
                        total_ingested += self._sync_channel_from_peer(
                            sid,
                            cid,
                            local_device,
                            dkey,
                            ep,
                            online_peers,
                        )
                    except Exception as exc:
                        log.debug('[group-mesh] chat sync with %s failed: %s', dkey[:12], exc)
        return {'success': True, 'ingested': total_ingested}

    def _sync_channel_from_peer(
        self,
        space_id: str,
        channel_id: str,
        local_device: str,
        peer_device_key: str,
        endpoint: Tuple[str, int],
        online_peers: List[str],
    ) -> int:
        call: Any = getattr(self.agent, 'call', None)
        if not callable(call):
            return 0
        total_ingested = 0
        vectors = self._channel_sync_vectors(space_id, channel_id, local_device)
        loops = 0
        while loops < 4:
            loops += 1
            params = {
                'space_id': space_id,
                'channel_id': channel_id,
                'streams': vectors,
                'discover_streams': True,
                'max_messages': MAX_SYNC_MESSAGES,
            }
            outer, _ = cast(
                Tuple[Any, Any],
                call(
                    'net.rpc_call',
                    {
                        'peer_device_key': peer_device_key,
                        'endpoint': [endpoint[0], int(endpoint[1])],
                        'space_id': space_id,
                        'op': 'chat.sync',
                        'params': params,
                    },
                    b'',
                ),
            )
            resp = outer.get('response') if isinstance(outer, dict) else None
            if not isinstance(resp, dict) or resp.get('success') is False:
                break
            discovered = resp.get('available_streams')
            applied = self.apply_sync_response(
                space_id,
                channel_id,
                resp,
                peer_device_key=peer_device_key,
                online_peer_keys=online_peers,
            )
            ingested = int(applied.get('ingested') or 0)
            total_ingested += ingested
            before_keys = set(vectors.keys())
            next_vectors = self._channel_sync_vectors(
                space_id,
                channel_id,
                local_device,
                discovered if isinstance(discovered, list) else None,
            )
            has_new = set(next_vectors.keys()) != before_keys
            has_more = bool(resp.get('has_more') or resp.get('truncated'))
            if not has_new and not ingested and not has_more:
                break
            vectors = next_vectors
            if not vectors and not has_more:
                break
        self._exchange_account_reactions(
            space_id, channel_id, peer_device_key, endpoint
        )
        return total_ingested

    def _exchange_account_reactions(
        self,
        space_id: str,
        channel_id: str,
        peer_device_key: str,
        endpoint: Tuple[str, int],
    ) -> None:
        call: Any = getattr(self.agent, 'call', None)
        if not callable(call):
            return
        ident = self._identity()
        local_account = str(ident.get('account_pub') or '')
        if not local_account:
            return
        snap = self._space_snapshot(space_id)
        eff = snap.get('effective_roster')
        devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
        peer_info = devs.get(peer_device_key)
        peer_account = str(peer_info[0] or '') if peer_info else ''
        if not peer_account:
            return
        try:
            mine = self._profile_roles.get_account_reactions(
                space_id, channel_id, local_account
            )
            outer, _ = cast(
                Tuple[Any, Any],
                call(
                    'net.rpc_call',
                    {
                        'peer_device_key': peer_device_key,
                        'endpoint': [endpoint[0], int(endpoint[1])],
                        'space_id': space_id,
                        'op': 'reaction.exchange',
                        'params': {'channel_id': channel_id, 'mine': mine},
                    },
                    b'',
                ),
            )
            resp = outer.get('response') if isinstance(outer, dict) else None
            if not isinstance(resp, dict) or resp.get('success') is False:
                return
            incoming = resp.get('mine')
            if isinstance(incoming, dict) and self._profile_roles.replace_account_reactions(
                space_id, channel_id, peer_account, incoming
            ):
                self._bump()
        except Exception as exc:
            log.debug('[group-mesh] reaction sync with %s skipped: %s', peer_device_key[:12], exc)

    # ── listing, unread state, pagination ─────────────────────────────────

    def _attachment_state(self, space_id: str, sha256: str) -> str:
        blobs = self._blobs
        if blobs is not None and hasattr(blobs, 'attachment_state'):
            return str(blobs.attachment_state(space_id, sha256))
        base = self.store.space_dir(space_id) / 'chat-blobs'
        if (base / 'pinned' / sha256).is_file():
            return 'pinned'
        if (base / 'cache' / sha256).is_file():
            return 'cached'
        return 'missing'

    def _attachment_thumb_info(self, space_id: str, sha256: str) -> Tuple[bool, Optional[int]]:
        blobs = self._blobs
        introspector = getattr(blobs, 'attachment_thumb_meta', None) if blobs is not None else None
        if callable(introspector):
            try:
                info = introspector(space_id, sha256)
            except Exception:
                info = None
            if isinstance(info, dict):
                duration_raw = info.get('duration_ms')
                duration = (
                    int(duration_raw)
                    if _is_strict_int(duration_raw) and int(duration_raw) >= 0
                    else None
                )
                return bool(info.get('has_thumb')), duration
        base = self.store.space_dir(space_id) / 'chat-blobs' / 'thumbs'
        has_thumb = (base / sha256).is_file()
        raw_meta = read_json_or(base / f'{sha256}.json', {})
        meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        duration_raw = meta.get('duration_ms')
        duration = (
            int(duration_raw)
            if _is_strict_int(duration_raw) and int(duration_raw) >= 0
            else None
        )
        return has_thumb, duration

    def _parse_cursor(self, before_cursor: Any) -> Tuple[int, str]:
        if not isinstance(before_cursor, str):
            raise MeshError('bad_request', 'before_cursor 必须是字符串')
        parts = before_cursor.split(':')
        if len(parts) != 2:
            raise MeshError('bad_request', 'before_cursor 格式非法')
        created_raw, msg_id = parts
        if not created_raw.isdigit() or not _HEX64_RE.fullmatch(msg_id):
            raise MeshError('bad_request', 'before_cursor 格式非法')
        return int(created_raw), msg_id

    def _floor_notice(self, space_id: str, channel_id: str) -> Optional[Dict[str, Any]]:
        with self._channel_lock(space_id, channel_id):
            records = self._load_channel_records(space_id, channel_id)
            meta_doc = self._load_streams_meta_locked(space_id, channel_id)
            streams = meta_doc['streams']
            issues: List[Dict[str, Any]] = []
            missing = False
            floor_gap = False
            keys = set(streams.keys())
            for record in records:
                message = record.get('message')
                if isinstance(message, dict):
                    author = str(message.get('author_device') or '')
                    stream_id = str(message.get('stream_id') or '')
                    if author and _HEX32_RE.fullmatch(stream_id):
                        keys.add(_stream_key(author, stream_id))
            for key in sorted(keys):
                meta = streams.get(key) if isinstance(streams.get(key), dict) else {}
                try:
                    author, stream_id = _parse_stream_key(key)
                except MeshError:
                    continue
                floor_seq = int(meta.get('floor_seq') or 1)
                if floor_seq > 1:
                    missing = True
                    issues.append({'stream': key, 'reason': 'floor_seq', 'floor_seq': floor_seq})
                if meta.get('floor_gap'):
                    missing = True
                    floor_gap = True
                    issues.append({'stream': key, 'reason': 'floor_gap'})
                if meta.get('gap_status') == 'unrecoverable':
                    missing = True
                    issues.append({'stream': key, 'reason': 'gap_unrecoverable', 'gap_at': meta.get('gap_at')})
                    continue
                local_state = self._compute_stream_state_from(
                    records,
                    streams,
                    author,
                    stream_id,
                    removed=False,
                )
                if local_state['gap_at'] is not None:
                    missing = True
                    issues.append({
                        'stream': key,
                        'reason': 'gap_' + str(local_state['gap_status']),
                        'gap_at': local_state['gap_at'],
                    })
            if not missing:
                return None
            return {
                'missing_history': True,
                'floor_gap': floor_gap,
                'streams': issues,
                'message': '部分历史消息已滚出本地留存窗口或暂时无法补齐',
            }

    def list_messages(
        self,
        space_id: str,
        channel_id: str,
        *,
        before_cursor: Any = None,
        limit: Any = None,
    ) -> Dict[str, Any]:
        cid = validate_channel_id(channel_id)
        if limit is None:
            limit_val = 50
        elif _is_strict_int(limit) and 1 <= int(limit) <= 100:
            limit_val = int(limit)
        else:
            raise MeshError('bad_request', 'limit 必须是 1~100 的整数')
        snap = self._space_snapshot(space_id)
        self._require_channel(snap, cid, allow_archived=True)
        with self._channel_lock(space_id, cid):
            records = self._load_channel_records(space_id, cid)
        my_account = str(self._identity().get('account_pub') or '')
        try:
            reactions_map = self._profile_roles.get_channel_reactions(
                space_id, cid, my_account
            )
        except Exception:
            reactions_map = {}
        items: List[Dict[str, Any]] = []
        thumb_info_cache: Dict[str, Tuple[bool, Optional[int]]] = {}
        for record in records:
            message = record.get('message')
            if not isinstance(message, dict):
                continue
            wire = copy.deepcopy(message)
            msg_id = str(wire.get('msg_id') or '')
            wire['reactions'] = copy.deepcopy(reactions_map.get(msg_id, []))
            attachment_states: Dict[str, str] = {}
            attachment_states_detailed: Dict[str, Dict[str, Any]] = {}
            for att in wire.get('attachments') or []:
                if isinstance(att, dict) and isinstance(att.get('sha256'), str):
                    sha = att['sha256']
                    state = self._attachment_state(space_id, sha)
                    attachment_states[sha] = state
                    if sha not in thumb_info_cache:
                        thumb_info_cache[sha] = self._attachment_thumb_info(space_id, sha)
                    has_thumb, duration_ms = thumb_info_cache[sha]
                    att['has_thumb'] = has_thumb
                    att['duration_ms'] = duration_ms
                    detail: Dict[str, Any] = {
                        'state': state,
                        'has_thumb': has_thumb,
                        'duration_ms': duration_ms,
                    }
                    if state in ('cached', 'pinned'):
                        detail['url'] = f'/api/group-mesh/chat-blob/{space_id}/{sha}'
                    attachment_states_detailed[sha] = detail
            wire['local'] = {
                'arrival_seq': int(record.get('arrival_seq') or 0),
                'attachment_state': attachment_states,
                'attachment_states': attachment_states_detailed,
            }
            items.append(wire)
        items.sort(key=lambda msg: (_message_created_at(msg), str(msg.get('msg_id') or '')))
        if before_cursor is not None:
            cursor_key = self._parse_cursor(before_cursor)
            items = [
                msg
                for msg in items
                if (_message_created_at(msg), str(msg.get('msg_id') or '')) < cursor_key
            ]
        has_more = len(items) > limit_val
        page = items[-limit_val:] if len(items) > limit_val else items
        result: Dict[str, Any] = {
            'success': True,
            'space_id': space_id,
            'channel_id': cid,
            'messages': copy.deepcopy(page),
            'has_more': has_more,
        }
        if has_more and page:
            first = page[0]
            result['next_cursor'] = f"{_message_created_at(first)}:{first.get('msg_id')}"
        notice = self._floor_notice(space_id, cid)
        if notice is not None:
            result['floor_notice'] = notice
        return result

    def _load_read_state(self, space_id: str) -> Dict[str, int]:
        path = self.read_state_path(space_id)
        doc = read_json_or(path, {})
        out: Dict[str, int] = {}
        if not isinstance(doc, dict):
            return out
        channels = doc.get('channels')
        source = channels if isinstance(channels, dict) else doc
        for key, value in source.items():
            if not isinstance(key, str) or not _CHANNEL_ID_RE.fullmatch(key):
                continue
            if _is_strict_int(value):
                out[key] = max(0, int(value))
            elif isinstance(value, dict):
                for field in ('read_arrival_seq', 'through_arrival_seq', 'arrival_seq', 'last_read_arrival_seq'):
                    if _is_strict_int(value.get(field)):
                        out[key] = max(0, int(value[field]))
                        break
        return out

    def _save_read_state(self, space_id: str, read_map: Dict[str, int]) -> None:
        payload = {
            'version': 1,
            'channels': {
                cid: {'read_arrival_seq': int(seq), 'updated_at': now_ts()}
                for cid, seq in sorted(read_map.items())
            },
        }
        try:
            atomic_write_json(self.read_state_path(space_id), payload)
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError('chat_storage_full', f'写入已读状态失败: {exc}') from exc

    def _advance_own_read_locked(self, space_id: str, channel_id: str, arrival_seq: int) -> None:
        try:
            read_map = self._load_read_state(space_id)
            current = int(read_map.get(channel_id) or 0)
            if arrival_seq > current:
                read_map[channel_id] = arrival_seq
                self._save_read_state(space_id, read_map)
        except Exception as exc:
            log.debug('[group-mesh] advance own read state failed: %s', exc)

    def channel_unread_count(self, space_id: str, channel_id: str) -> int:
        try:
            cid = validate_channel_id(channel_id)
        except MeshError:
            return 0
        read_map = self._load_read_state(space_id)
        watermark = int(read_map.get(cid) or 0)
        records = self._load_channel_records(space_id, cid)
        local_device = str(self._identity().get('device_key') or '')
        count = 0
        for record in records:
            if int(record.get('arrival_seq') or 0) <= watermark:
                continue
            message = record.get('message')
            if (
                local_device
                and isinstance(message, dict)
                and message.get('author_device') == local_device
            ):
                continue
            count += 1
        return count

    def space_unread_count(self, space_id: str) -> int:
        try:
            snap = self.store.load_space_snapshot(space_id)
        except Exception:
            return 0
        eff = snap.get('effective_roster')
        channel_ids: Set[str] = set()
        if isinstance(eff, dict):
            for item in eff.get('channels') or []:
                if isinstance(item, dict) and isinstance(item.get('channel_id'), str):
                    channel_ids.add(item['channel_id'])
        cdir = self.chat_dir(space_id)
        if cdir.is_dir():
            for path in cdir.glob('*.messages.jsonl'):
                stem = path.name[: -len('.messages.jsonl')]
                if _CHANNEL_ID_RE.fullmatch(stem):
                    channel_ids.add(stem)
        return sum(self.channel_unread_count(space_id, cid) for cid in sorted(channel_ids))

    def unread_totals(self, space_ids: Optional[List[str]] = None) -> Tuple[int, Dict[str, int]]:
        ids = list(space_ids) if space_ids is not None else self.store.list_space_ids()
        per_space: Dict[str, int] = {}
        total = 0
        for sid in ids:
            count = self.space_unread_count(sid)
            per_space[sid] = count
            total += count
        return total, per_space

    def unread_total(self) -> int:
        return self.unread_totals()[0]

    def mark_channel_read(
        self,
        space_id: str,
        channel_id: str,
        through_arrival_seq: Any = None,
    ) -> Dict[str, Any]:
        cid = validate_channel_id(channel_id)
        snap = self._space_snapshot(space_id)
        self._require_channel(snap, cid, allow_archived=True)
        with self._channel_lock(space_id, cid):
            records = self._load_channel_records(space_id, cid)
            max_arrival = max((int(rec.get('arrival_seq') or 0) for rec in records), default=0)
            if through_arrival_seq is None:
                through = max_arrival
            else:
                if not _is_strict_int(through_arrival_seq) or int(through_arrival_seq) < 0:
                    raise MeshError('bad_request', 'through_arrival_seq 必须是非负整数')
                through = int(through_arrival_seq)
                if through > max_arrival:
                    raise MeshError('bad_request', 'through_arrival_seq 不能超过本机已知最大到达序号')
            with _space_aux_lock(space_id):
                read_map = self._load_read_state(space_id)
                current = int(read_map.get(cid) or 0)
                new_mark = max(current, through)
                read_map[cid] = new_mark
                self._save_read_state(space_id, read_map)
        unread_count = self.channel_unread_count(space_id, cid)
        unread_total, _ = self.unread_totals()
        self._bump()
        return {
            'success': True,
            'space_id': space_id,
            'channel_id': cid,
            'through_arrival_seq': new_mark,
            'unread_count': unread_count,
            'unread_total': unread_total,
        }

    # ── channel CRUD (signed roster commits) ──────────────────────────────

    def list_channels(self, space_id: str) -> Dict[str, Any]:
        snap = self._space_snapshot(space_id)
        channels = self._channels_map(snap)
        ident = self._identity()
        try:
            _role, caps = self.store.compute_role_and_capabilities(snap, ident)
        except Exception:
            caps = {}
        ordered = sorted(
            channels.values(),
            key=lambda ch: (
                0 if ch.get('channel_id') == 'general' else 1,
                int(ch.get('created_at') or 0),
                str(ch.get('channel_id') or ''),
            ),
        )
        out: List[Dict[str, Any]] = []
        for ch in ordered:
            cid = str(ch.get('channel_id') or '')
            out.append({
                'channel_id': cid,
                'kind': str(ch.get('kind') or 'text'),
                'name': str(ch.get('name') or ''),
                'topic': str(ch.get('topic') or ''),
                'archived': bool(ch.get('archived')),
                'created_at': int(ch.get('created_at') or 0),
                'unread_count': self.channel_unread_count(space_id, cid),
            })
        return {
            'success': True,
            'space_id': space_id,
            'channels': out,
            'can_manage': bool(caps.get('can_manage_channels')),
        }

    def _commit_roster_channels(
        self,
        space_id: str,
        base_head_id: Optional[str],
        mutator: Any,
    ) -> Dict[str, Any]:
        with self.store.lock_for(space_id):
            snap, base, head_id, ident = self.store._require_writable_head(space_id, base_head_id)
            _role, caps = self.store.compute_role_and_capabilities(snap, ident)
            if not caps.get('can_manage_channels'):
                raise MeshError('policy_permission_denied', '当前账号无权管理频道')
            channels = base.get('channels')
            if not isinstance(channels, list):
                raise MeshError('bad_request', '空间名单缺少频道目录')
            result_channel = mutator(channels)
            draft = self.store._next_roster_draft(
                base,
                parents=[head_id],
                writer_account=str(ident['account_pub']),
            )
            ros_res = self.agent.call_json('crypto.sign_space_roster', draft)
            new_roster = ros_res['roster']
            certs = dict(snap['certs'])
            certs[ident['device_key']] = ident['device_cert']
            new_id = self.store.verify_roster_candidate(
                new_roster,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                certs,
            )
            self.store._paired_commit(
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
            'channel': result_channel,
            'roster_id': new_id,
            'version': int(new_roster.get('version') or 0),
        }

    def create_channel(
        self,
        space_id: str,
        *,
        name: Any,
        topic: Any = '',
        channel_id: Any = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not isinstance(name, str):
            raise MeshError('bad_request', '频道名称必须是字符串')
        clean_name = name.strip()
        if not (1 <= len(clean_name) <= 60):
            raise MeshError('bad_request', '频道名称长度需为 1~60 个字符')
        if topic is None:
            topic_text = ''
        elif isinstance(topic, str):
            topic_text = topic
        else:
            raise MeshError('bad_request', '频道主题必须是字符串')
        if len(topic_text) > 200:
            raise MeshError('bad_request', '频道主题不能超过 200 字符')
        requested_id: Optional[str] = None
        if channel_id not in (None, ''):
            requested_id = validate_channel_id(channel_id)
            if requested_id == 'general':
                raise MeshError('bad_request', 'general 频道已存在')

        def _mutate(channels: List[Any]) -> Dict[str, Any]:
            if len(channels) >= MAX_CHANNEL_COUNT:
                raise MeshError('channel_limit', '频道数量已达上限 16')
            existing_ids = {
                str(item.get('channel_id') or '')
                for item in channels
                if isinstance(item, dict)
            }
            new_id = requested_id
            if new_id is None:
                new_id = f'ch_{uuid.uuid4().hex[:12]}'
                while new_id in existing_ids:
                    new_id = f'ch_{uuid.uuid4().hex[:12]}'
            elif new_id in existing_ids:
                raise MeshError('bad_request', f'频道标识已存在: {new_id}')
            channel = {
                'channel_id': new_id,
                'kind': 'text',
                'name': clean_name,
                'topic': topic_text,
                'archived': False,
                'created_at': now_ts(),
            }
            channels.append(channel)
            return copy.deepcopy(channel)

        res = self._commit_roster_channels(space_id, base_head_id, _mutate)
        if isinstance(res.get('channel'), dict):
            res['channel']['unread_count'] = 0
        self._after_write()
        return res

    def update_channel(
        self,
        space_id: str,
        *,
        channel_id: Any,
        name: Any = None,
        topic: Any = None,
        archived: Any = None,
        base_head_id: Optional[str] = None,
        kind: Any = None,
    ) -> Dict[str, Any]:
        cid = validate_channel_id(channel_id)
        if kind is not None and str(kind) != 'text':
            raise MeshError('bad_request', '不可修改频道 kind')
        if name is not None:
            if not isinstance(name, str):
                raise MeshError('bad_request', '频道名称必须是字符串')
            clean_name = name.strip()
            if not (1 <= len(clean_name) <= 60):
                raise MeshError('bad_request', '频道名称长度需为 1~60 个字符')
        else:
            clean_name = None
        if topic is not None:
            if not isinstance(topic, str):
                raise MeshError('bad_request', '频道主题必须是字符串')
            if len(topic) > 200:
                raise MeshError('bad_request', '频道主题不能超过 200 字符')
        if archived is not None and not isinstance(archived, bool):
            raise MeshError('bad_request', 'archived 必须是布尔值')
        if clean_name is None and topic is None and archived is None:
            raise MeshError('bad_request', '没有可更新的频道字段')

        def _mutate(channels: List[Any]) -> Dict[str, Any]:
            target: Optional[Dict[str, Any]] = None
            for item in channels:
                if isinstance(item, dict) and item.get('channel_id') == cid:
                    target = item
                    break
            if target is None:
                raise MeshError('not_found', f'频道不存在: {cid}')
            if archived is True and cid == 'general':
                raise MeshError('bad_request', 'general 频道不能归档')
            if clean_name is not None:
                target['name'] = clean_name
            if topic is not None:
                target['topic'] = topic
            if archived is not None:
                target['archived'] = bool(archived)
            return copy.deepcopy(target)

        res = self._commit_roster_channels(space_id, base_head_id, _mutate)
        if isinstance(res.get('channel'), dict):
            res['channel']['unread_count'] = self.channel_unread_count(space_id, cid)
        self._after_write()
        return res

    # ── misc helper used by API components ────────────────────────────────

    def space_summary_lan_room_count(self, space_id: str) -> int:
        coord = self._coord
        provider = getattr(coord, 'list_lan_rooms', None) if coord is not None else None
        if callable(provider):
            try:
                rooms = provider()
            except Exception:
                return 0
            if isinstance(rooms, list):
                return sum(
                    1
                    for room in rooms
                    if isinstance(room, dict) and str(room.get('space_id') or '') == space_id
                )
        return 0


def get_chat_store(coord: Any) -> ChatStore:
    existing = getattr(coord, '_groupmesh_chat_store', None)
    if isinstance(existing, ChatStore):
        return existing
    store = ChatStore(coord)
    try:
        vars(coord)['_groupmesh_chat_store'] = store
    except Exception:
        pass
    return store
