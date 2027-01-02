"""表情包与表情包组 API 组件：列表、目录导入、聊天收藏、移除、删包与发送。

`StickersApi.store` 暴露给壳的只读路由 `/api/group-mesh/sticker-blob/<sha256>`
读取本地表情文件；所有持久化、校验与 P2P 对端拉取由
`shell.groupmesh.stickers.StickerStore` 承担。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from shell.groupmesh.chat_blobs import ChatBlobStore
from shell.groupmesh.chat_store import get_chat_store
from shell.groupmesh.coordinator import MeshCoordinator
from shell.groupmesh.stickers import StickerStore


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

    def list_peer_sticker_packs(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self.store.list_peer_sticker_packs(
                self._rules.require_space_id(o)
            )
        )

    def get_peer_sticker_pack(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self.store.get_peer_sticker_pack(
                self._rules.require_space_id(o),
                str(o.get('peer_device_key') or ''),
                str(o.get('pack_id') or ''),
                str(o.get('sha256') or ''),
            )
        )

    def get_peer_sticker_blob(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self.store.get_peer_sticker_blob(
                self._rules.require_space_id(o),
                str(o.get('peer_device_key') or ''),
                str(o.get('sha256') or ''),
            )
        )

    def add_peer_sticker_pack(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self.store.add_peer_sticker_pack(
                self._rules.require_space_id(o),
                str(o.get('peer_device_key') or ''),
                str(o.get('pack_id') or ''),
            )
        )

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
