"""表情包与表情包组 API 组件：列表、目录导入、聊天收藏、移除、删包与发送。

`StickersApi.store` 暴露给壳的只读路由 `/api/group-mesh/sticker-blob/<sha256>`
读取本地表情文件；所有持久化与校验由 `shell.groupmesh.stickers.StickerStore` 承担。
"""

from __future__ import annotations

import base64
from typing import Any, Callable, Dict, Optional

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.chat_blobs import ChatBlobStore
from shell.groupmesh.chat_store import get_chat_store
from shell.groupmesh.coordinator import MeshCoordinator
from shell.groupmesh.space_dag import _all_devices_map, read_json_or
from shell.groupmesh.stickers import (
    MAX_PACK_ITEMS,
    MAX_STICKER_BYTES,
    STICKER_MIME_WHITELIST,
    StickerStore,
    _detect_image_mime,
)


class StickersApi:
    """暴露 6 个表情包 API 方法，并持有供文件路由读取的 `store`。"""

    def __init__(
        self,
        coord: MeshCoordinator,
        rules: Any,
        chat_api: Any = None,
        is_protected: Optional[Callable[[Any], bool]] = None,
    ) -> None:
        self._coord = coord
        self._rules = rules
        self._is_protected = is_protected
        chat_store: Any = getattr(chat_api, 'store', None) if chat_api is not None else None
        chat_blobs: Any = getattr(chat_api, 'blobs', None) if chat_api is not None else None
        if chat_store is None:
            chat_store = get_chat_store(coord)
        if chat_blobs is None:
            chat_blobs = getattr(chat_store, '_blobs', None)
        if chat_blobs is None:
            chat_blobs = ChatBlobStore(
                coord,
                notifier=getattr(coord, 'notifier', None),
                download_dir_getter=lambda: str(coord.files.downloads_base_dir()),
                chat_store=chat_store,
            )
            chat_store.set_blobs(chat_blobs)
        self.store = StickerStore(
            coord,
            notifier=getattr(coord, 'notifier', None),
            chat_store=chat_store,
            chat_blobs=chat_blobs,
        )
        set_rpc = getattr(coord, 'set_sticker_rpc_handler', None)
        if callable(set_rpc):
            set_rpc(self.store.handle_inbound_rpc)

    def list_sticker_packs(self, opts: Any = None) -> Dict[str, Any]:
        del opts
        return self._rules.run(lambda: self.store.list_packs())

    def _local_device_key(self) -> str:
        acct = self._coord.get_account()
        return str(acct.get('device_key') or '')

    def _peer_endpoints(self, space_id: str, device_key: str) -> list[tuple[str, int]]:
        regs = self._coord.store.load_registrations(space_id)
        reg = regs.get(device_key) or {}
        out: list[tuple[str, int]] = []
        for item in reg.get('endpoints') or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    out.append((str(item[0]), int(item[1])))
                except (TypeError, ValueError):
                    continue
        join_req = read_json_or(
            self._coord.store.space_dir(space_id) / 'join-request.json', None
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
    ) -> tuple[Dict[str, Any], bytes]:
        endpoints = self._peer_endpoints(space_id, peer_device_key)
        if not endpoints:
            raise MeshError('not_found', '对端当前没有可用连接地址')
        last: Optional[MeshError] = None
        for host, port in endpoints:
            try:
                outer, raw = self._coord.agent.call(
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
        chunks: list[bytes] = []
        offset = 0
        while True:
            resp, chunk = self._peer_rpc(
                space_id,
                peer_device_key,
                'sticker.fetch_blob',
                {'sha256': sha256, 'offset': offset, 'length': 256 * 1024},
            )
            if not chunk:
                raise MeshError('not_found', '对端返回了空表情文件')
            if len(chunk) > 256 * 1024:
                raise MeshError('size_exceeded', '对端返回的表情分块超过上限')
            size_raw = resp.get('size', 0)
            try:
                size = int(size_raw)
            except (TypeError, ValueError) as exc:
                raise MeshError('bad_request', '对端声明的表情大小非法') from exc
            if size <= 0 or size > MAX_STICKER_BYTES:
                raise MeshError('size_exceeded', '对端表情文件大小超出限制')
            if offset + len(chunk) > size:
                raise MeshError('size_exceeded', '表情分块总长度超过声明大小')
            chunks.append(chunk)
            offset += len(chunk)
            if resp.get('eof') is True or offset >= size:
                break
            if len(chunks) > 1024:
                raise MeshError('size_exceeded', '表情文件分块数量超过上限')
        data = b''.join(chunks)
        if len(data) != int(resp.get('size', len(data))):
            raise MeshError('bad_request', '表情文件长度不完整')
        return data

    def list_peer_sticker_packs(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            space_id = self._rules.require_space_id(o)
            snap = self._coord.store.load_space_snapshot(space_id)
            eff = snap.get('effective_roster')
            devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
            acct = self._coord.get_account()
            local_device = str(acct.get('device_key') or '')
            peers: list[Dict[str, Any]] = []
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
                packs: list[Dict[str, Any]] = []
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

        return self._rules.run(_act)

    def get_peer_sticker_pack(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            space_id = self._rules.require_space_id(o)
            peer_device_key = str(o.get('peer_device_key') or '')
            pack_id = str(o.get('pack_id') or '')
            sha = str(o.get('sha256') or '')
            if not peer_device_key:
                raise MeshError('bad_request', '必须提供 peer_device_key')
            if peer_device_key == self._local_device_key():
                raw_views: Any = self.store._remote_pack_views()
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
            if pack is None and sha:
                pack = next(
                    (
                        item for item in views
                        if isinstance(item, dict)
                        and any(
                            isinstance(entry, dict)
                            and entry.get('sha256') == sha
                            for entry in (item.get('items') or [])
                        )
                    ),
                    None,
                )
            if not isinstance(pack, dict):
                raise MeshError('not_found', '该表情没有可复制的整套表情包')
            already_exists = self.store.find_equivalent_pack(
                str(pack.get('name') or ''),
                pack.get('items') if isinstance(pack.get('items'), list) else [],
            ) is not None
            return {'success': True, 'pack': pack, 'already_exists': already_exists}

        return self._rules.run(_act)

    def get_peer_sticker_blob(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            space_id = self._rules.require_space_id(o)
            peer_device_key = str(o.get('peer_device_key') or '')
            sha256 = str(o.get('sha256') or '')
            if not peer_device_key:
                raise MeshError('bad_request', '必须提供 peer_device_key')
            if len(sha256) != 64 or any(ch not in '0123456789abcdef' for ch in sha256):
                raise MeshError('bad_request', 'sha256 必须是 64 位小写十六进制')
            if peer_device_key == self._local_device_key():
                return self.store.read_local_blob(sha256)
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

        return self._rules.run(_act)

    def add_peer_sticker_pack(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            space_id = self._rules.require_space_id(o)
            peer_device_key = str(o.get('peer_device_key') or '')
            pack_id = str(o.get('pack_id') or '')
            if not peer_device_key or not pack_id:
                raise MeshError('bad_request', '必须提供 peer_device_key 与 pack_id')
            if peer_device_key == self._local_device_key():
                local_pack = next(
                    (
                        item for item in self.store._remote_pack_views()
                        if item.get('pack_id') == pack_id
                    ),
                    None,
                )
                if not isinstance(local_pack, dict):
                    raise MeshError('not_found', '表情包不存在或已删除')
                return self.store.create_imported_pack(
                    str(local_pack.get('name') or ''),
                    local_pack.get('items'),
                )
            resp, _raw = self._peer_rpc(
                space_id, peer_device_key, 'sticker.list_packs', {}
            )
            raw_packs = resp.get('packs')
            packs: list[Any] = raw_packs if isinstance(raw_packs, list) else []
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
            total = 0
            imported_items: list[Dict[str, Any]] = []
            for raw_item in items[:MAX_PACK_ITEMS]:
                if not isinstance(raw_item, dict):
                    continue
                sha = str(raw_item.get('sha256') or '')
                if len(sha) != 64 or any(ch not in '0123456789abcdef' for ch in sha):
                    continue
                data = self._fetch_peer_blob(space_id, peer_device_key, sha)
                total += len(data)
                if total > 64 * 1024 * 1024:
                    raise MeshError('size_exceeded', '表情包总大小超过 64 MiB')
                imported = self.store.import_remote_blob(
                    sha,
                    raw_item.get('mime'),
                    data,
                    str(raw_item.get('name') or ''),
                )
                imported_items.append(imported)
            return self.store.create_imported_pack(name, imported_items)

        return self._rules.run(_act)

    def import_sticker_folder(
        self,
        opts: Any = None,
        folder_path: str = '',
        name: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        raw_path = (
            o.get('folder_path') if 'folder_path' in o
            else (o.get('path') if 'path' in o else folder_path)
        )
        raw_name = o.get('name') if 'name' in o else name
        return self._rules.run(
            lambda: self.store.import_folder(
                raw_path,
                name=raw_name,
                is_protected=self._is_protected,
            )
        )

    def add_sticker_from_chat(
        self,
        opts: Any = None,
        space_id: str = '',
        sha256: str = '',
        pack_id: str = 'favorites',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        raw_sha = o.get('sha256') if 'sha256' in o else sha256
        raw_pack = o.get('pack_id') if 'pack_id' in o else pack_id
        return self._rules.run(
            lambda: self.store.add_from_chat(
                self._rules.require_space_id(o, space_id),
                raw_sha,
                pack_id=raw_pack,
            )
        )

    def remove_sticker(
        self,
        opts: Any = None,
        pack_id: str = 'favorites',
        sha256: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        raw_pack = o.get('pack_id') if 'pack_id' in o else pack_id
        raw_sha = o.get('sha256') if 'sha256' in o else sha256
        return self._rules.run(
            lambda: self.store.remove_sticker(raw_pack, raw_sha)
        )

    def delete_sticker_pack(
        self,
        opts: Any = None,
        pack_id: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        raw_pack = o.get('pack_id') if 'pack_id' in o else pack_id
        return self._rules.run(lambda: self.store.delete_pack(raw_pack))

    def send_sticker(
        self,
        opts: Any = None,
        space_id: str = '',
        channel_id: str = '',
        sha256: str = '',
        client_nonce: str = '',
        reply_to: str = '',
        pack_id: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        raw_channel = o.get('channel_id') if 'channel_id' in o else channel_id
        raw_sha = o.get('sha256') if 'sha256' in o else sha256
        raw_nonce = o.get('client_nonce') if 'client_nonce' in o else client_nonce
        raw_reply = o.get('reply_to') if 'reply_to' in o else reply_to
        raw_pack = o.get('pack_id') if 'pack_id' in o else pack_id

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o, space_id)
            return self.store.send_sticker(
                sid,
                raw_channel,
                raw_sha,
                raw_nonce,
                reply_to=raw_reply,
                pack_id=raw_pack,
            )

        return self._rules.run(_act)
