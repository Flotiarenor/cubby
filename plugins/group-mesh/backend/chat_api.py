"""多文字频道、签名消息、未读与聊天附件 API 组件。"""

from __future__ import annotations

import logging
from typing import Any, Dict, Tuple

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.chat_blobs import ChatBlobStore
from shell.groupmesh.chat_store import get_chat_store, validate_channel_id, validate_sha256
from shell.groupmesh.coordinator import MeshCoordinator
from shell.groupmesh.profile_roles import get_profile_role_store
from shell.groupmesh.space_dag import _all_devices_map

log = logging.getLogger(__name__)


class ChatApi:
    """暴露频道、消息、未读与附件 API；持久化与同步委托给聊天存储与附件组件。"""

    def __init__(self, coord: MeshCoordinator, rules: Any) -> None:
        self._coord = coord
        self._rules = rules
        self.store = get_chat_store(coord)
        self.blobs = ChatBlobStore(
            coord,
            notifier=coord.notifier,
            download_dir_getter=lambda: str(coord.files.downloads_base_dir()),
            chat_store=self.store,
        )
        self.store.set_blobs(self.blobs)
        self.store.recover_all_stream_states()
        self._store = self.store
        self._blobs = self.blobs
        self._profiles = get_profile_role_store(coord)
        coord.set_chat_rpc_handler(self.store.handle_inbound_rpc)
        original_sync = getattr(coord, 'sync_once', None)
        if callable(original_sync) and not getattr(coord, '_groupmesh_chat_sync_wrapped', False):
            def _sync_with_chat(*args: Any, **kwargs: Any) -> Any:
                result = original_sync(*args, **kwargs)
                try:
                    self.store.sync_once()
                except Exception as exc:
                    log.debug('[group-mesh] chat sync tick skipped: %s', exc)
                return result

            vars(coord)['_groupmesh_chat_sync_wrapped'] = True
            vars(coord)['sync_once'] = _sync_with_chat

    def handle_inbound_rpc(
        self,
        op: str,
        space_id: str,
        peer_device_key: str,
        params: Dict[str, Any],
        payload: bytes = b'',
    ) -> Tuple[Dict[str, Any], bytes]:
        return self.store.handle_inbound_rpc(op, space_id, peer_device_key, params, payload)

    def list_channels(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self.store.list_channels(self._rules.require_space_id(o))
        )

    def create_channel(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.store.create_channel(
                sid,
                name=o.get('name'),
                topic=o.get('topic', ''),
                channel_id=o.get('channel_id'),
                base_head_id=o.get('base_head_id'),
            )

        return self._rules.run(_act)

    def update_channel(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.store.update_channel(
                sid,
                channel_id=o.get('channel_id'),
                name=o.get('name') if 'name' in o else None,
                topic=o.get('topic') if 'topic' in o else None,
                archived=o.get('archived') if 'archived' in o else None,
                base_head_id=o.get('base_head_id'),
                kind=o.get('kind') if 'kind' in o else None,
            )

        return self._rules.run(_act)

    def list_messages(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            limit = o.get('limit') if 'limit' in o else None
            return self.store.list_messages(
                sid,
                str(o.get('channel_id') or ''),
                before_cursor=o.get('before_cursor'),
                limit=limit,
            )

        return self._rules.run(_act)

    def send_message(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.store.send_message(
                sid,
                channel_id=o.get('channel_id'),
                body=o.get('body'),
                reply_to=o.get('reply_to', ''),
                attachments=o.get('attachments', []),
                client_nonce=o.get('client_nonce'),
            )

        return self._rules.run(_act)

    def mark_channel_read(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            through = o.get('through_arrival_seq') if 'through_arrival_seq' in o else None
            return self.store.mark_channel_read(
                sid,
                str(o.get('channel_id') or ''),
                through_arrival_seq=through,
            )

        return self._rules.run(_act)

    def toggle_reaction(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            cid = validate_channel_id(o.get('channel_id'))
            msg_id = validate_sha256(o.get('msg_id'), field='msg_id')
            raw_emoji = o.get('emoji')
            if not isinstance(raw_emoji, str) or not raw_emoji.strip() or len(raw_emoji.strip()) > 16:
                raise MeshError('bad_request', 'emoji 长度需为 1~16 个字符')
            emoji = raw_emoji.strip()
            snap = self.store._space_snapshot(sid)
            if (snap.get('policy') or {}).get('disbanded'):
                raise MeshError('space_disbanded', '空间已解散')
            self.store._require_channel(snap, cid, allow_archived=True)
            ident = self.store._identity()
            if not ident.get('initialized'):
                raise MeshError('not_initialized', '尚未初始化账号')
            account = str(ident.get('account_pub') or '')
            device = str(ident.get('device_key') or '')
            eff = snap.get('effective_roster')
            devs = _all_devices_map(eff) if isinstance(eff, dict) else {}
            if device not in devs or devs[device][0] != account:
                raise MeshError('forbidden', '本机设备不在该空间当前有效名单内')
            records = self.store._load_channel_records(sid, cid)
            if self.store._find_message_record(records, msg_id=msg_id) is None:
                raise MeshError('not_found', '消息不存在')
            reactions = self._profiles.toggle_reaction(sid, cid, msg_id, account, emoji)
            wake = getattr(self._coord, '_wake_sync_and_bump', None)
            if callable(wake):
                wake(reconcile_tun=False)
            else:
                notifier = getattr(self._coord, 'notifier', None)
                if notifier is not None and hasattr(notifier, 'bump'):
                    notifier.bump()
            return {
                'success': True,
                'space_id': sid,
                'channel_id': cid,
                'msg_id': msg_id,
                'emoji': emoji,
                'reactions': reactions,
            }

        return self._rules.run(_act)

    def chat_begin_attachment_upload(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.blobs.begin_upload(
                sid,
                name=o.get('name'),
                mime=o.get('mime'),
                total_size=o.get('total_size'),
                expected_sha256=o.get('expected_sha256'),
                thumb_b64=o.get('thumb_b64'),
                thumb_mime=o.get('thumb_mime'),
                duration_ms=o.get('duration_ms'),
            )

        return self._rules.run(_act)

    def chat_append_attachment_chunk(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.blobs.append_chunk(
                sid,
                upload_id=o.get('upload_id'),
                offset=o.get('offset'),
                data_b64=o.get('data_b64'),
            )

        return self._rules.run(_act)

    def chat_finish_attachment_upload(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.blobs.finish_upload(sid, o.get('upload_id'))

        return self._rules.run(_act)

    def chat_abort_attachment_upload(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.blobs.abort_upload(sid, o.get('upload_id'))

        return self._rules.run(_act)

    def fetch_chat_attachment(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            peer = o.get('peer_device_key', o.get('peer_device_id', ''))
            return self.blobs.fetch_attachment(sid, o.get('sha256'), peer)

        return self._rules.run(_act)

    def get_chat_attachment_status(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.blobs.attachment_status(sid, o.get('sha256'))

        return self._rules.run(_act)

    def get_chat_attachment_thumb(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self.blobs.get_attachment_thumb(sid, o.get('sha256'))

        return self._rules.run(_act)

    def save_chat_attachment(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            overwrite = o.get('overwrite', False)
            return self.blobs.save_attachment(
                sid,
                o.get('sha256'),
                destination=o.get('destination'),
                overwrite=overwrite,
            )

        return self._rules.run(_act)
