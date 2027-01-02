"""group-mesh v2 插件入口：组件装配、完整 API 登记与壳生命周期钩子。

只做组件装配、API 表声明与壳钩子委派；密码学原语与二进制多路复用传输由伴生进程
`cubby-mesh-agent` 承担，多空间 DAG、文件平面与无秘密 `TunnelPlan` 协调位于
`shell.groupmesh`。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List

from shell.backend.freshness import engine_for
from shell.backend.plugin_base import PluginBase
from shell.backend.plugin_utils import load_sibling
from shell.groupmesh.coordinator import MeshCoordinator

_const = load_sibling(__file__, 'const', 'group_mesh')
_account_api = load_sibling(__file__, 'account_api', 'group_mesh')
_space_api = load_sibling(__file__, 'space_api', 'group_mesh')
_governance_api = load_sibling(__file__, 'governance_api', 'group_mesh')
_tun_api = load_sibling(__file__, 'tun_api', 'group_mesh')
_files_api = load_sibling(__file__, 'files_api', 'group_mesh')
_chat_api = load_sibling(__file__, 'chat_api', 'group_mesh')
_stickers_api = load_sibling(__file__, 'stickers_api', 'group_mesh')
_activity_api = load_sibling(__file__, 'activity_api', 'group_mesh')


class GroupMeshPlugin(PluginBase):
    """团体组网 v2 插件入口。"""

    settings_schema: ClassVar[List[Dict[str, Any]]] = _const.SETTINGS_SCHEMA

    def __init__(self, manifest: dict, config: dict) -> None:
        super().__init__(manifest, config)
        rules = _const.RULES
        global_data_root = Path(self.config['directories']['data_root']).resolve()
        plugin_root = global_data_root / self.name
        self.coord = MeshCoordinator(
            plugin_root,
            global_data_root,
            setting_getter=self.setting,
            settings_saver=self.save_settings,
            is_protected=self.is_protected_path,
        )
        self.accounts = _account_api.AccountApi(self.coord, rules)
        self.spaces = _space_api.SpaceApi(self.coord, rules)
        self.governance = _governance_api.GovernanceApi(self.coord, rules)
        self.tun = _tun_api.TunApi(self.coord, rules)
        self.files = _files_api.FilesApi(self.coord, rules, lambda: engine_for(self))
        self.chat = _chat_api.ChatApi(self.coord, rules)
        self.stickers = _stickers_api.StickersApi(
            self.coord,
            rules,
            chat_api=self.chat,
            is_protected=self.is_protected_path,
        )
        self.activity = _activity_api.ActivityApi(
            rules,
            setting_getter=self.setting,
            formats_getter=lambda: self.setting('activity_formats'),
        )

    def register_api(self) -> Dict[str, Callable]:
        return {
            'get_status': self.spaces.get_status,
            'list_spaces': self.spaces.list_spaces,
            'create_account': self.accounts.create_account,
            'get_account': self.accounts.get_account,
            'export_recovery_code': self.accounts.export_recovery_code,
            'export_recovery_kit': self.accounts.export_recovery_kit,
            'import_recovery_code': self.accounts.import_recovery_code,
            'import_recovery_kit': self.accounts.import_recovery_kit,
            'create_pair_code': self.accounts.create_pair_code,
            'cancel_pair_code': self.accounts.cancel_pair_code,
            'pair_device': self.accounts.pair_device,
            'list_pair_requests': self.accounts.list_pair_requests,
            'confirm_pair_request': self.accounts.confirm_pair_request,
            'reject_pair_request': self.accounts.reject_pair_request,
            'list_devices': self.accounts.list_devices,
            'create_space': self.spaces.create_space,
            'join_space': self.spaces.join_space,
            'get_invite': self.spaces.get_invite,
            'approve_join_request': self.spaces.approve_join_request,
            'reject_join_request': self.spaces.reject_join_request,
            'resend_join_request': self.spaces.resend_join_request,
            'request_device_add': self.spaces.request_device_add,
            'remove_member': self.governance.remove_member,
            'remove_device': self.spaces.remove_device,
            'rotate_space_subnet': self.spaces.rotate_space_subnet,
            'update_space_meta': self.spaces.update_space_meta,
            'leave_space': self.spaces.leave_space,
            'disband_space': self.spaces.disband_space,
            'get_space_conflicts': self.spaces.get_space_conflicts,
            'resolve_space_conflict': self.spaces.resolve_space_conflict,
            'get_space_history': self.spaces.get_space_history,
            'set_space_tun': self.tun.set_space_tun,
            'get_tun_status': self.tun.get_tun_status,
            'install_tun_service': self.tun.install_tun_service,
            'uninstall_tun_service': self.tun.uninstall_tun_service,
            'publish_service': self.spaces.publish_service,
            'withdraw_service': self.spaces.withdraw_service,
            'wait_changed': self.spaces.wait_changed,
            'get_settings': self.get_settings,
            'save_settings': self.save_settings,
            'update_profile': self.spaces.update_profile,
            'get_avatar': self.spaces.get_avatar,
            'get_banner': self.spaces.get_banner,
            'list_space_roles': self.governance.list_space_roles,
            'upsert_space_role': self.governance.upsert_space_role,
            'delete_space_role': self.governance.delete_space_role,
            'set_member_roles': self.governance.set_member_roles,
            'add_member_role': self.governance.add_member_role,
            'add_share': self.files.add_share,
            'remove_share': self.files.remove_share,
            'refresh_share_roots': self.files.refresh_share_roots,
            'list_peers': self.files.list_peers,
            'list_remote': self.files.list_remote,
            'download_remote': self.files.download_remote,
            'upload_remote': self.files.upload_remote,
            'upload_status': self.files.upload_status,
            'cancel_upload': self.files.cancel_upload,
            'materialize_remote': self.files.materialize_remote,
            'mirror_share': self.files.mirror_share,
            'remote_cache': self.files.remote_cache,
            'clear_remote_cache': self.files.clear_remote_cache,
            'get_node_status': self.coord.get_node_status,
            'list_channels': self.chat.list_channels,
            'create_channel': self.chat.create_channel,
            'update_channel': self.chat.update_channel,
            'list_messages': self.chat.list_messages,
            'send_message': self.chat.send_message,
            'mark_channel_read': self.chat.mark_channel_read,
            'toggle_reaction': self.chat.toggle_reaction,
            'chat_begin_attachment_upload': self.chat.chat_begin_attachment_upload,
            'chat_append_attachment_chunk': self.chat.chat_append_attachment_chunk,
            'chat_finish_attachment_upload': self.chat.chat_finish_attachment_upload,
            'chat_abort_attachment_upload': self.chat.chat_abort_attachment_upload,
            'fetch_chat_attachment': self.chat.fetch_chat_attachment,
            'get_chat_attachment_status': self.chat.get_chat_attachment_status,
            'get_chat_attachment_thumb': self.chat.get_chat_attachment_thumb,
            'save_chat_attachment': self.chat.save_chat_attachment,
        'list_sticker_packs': self.stickers.list_sticker_packs,
        'list_peer_sticker_packs': self.stickers.list_peer_sticker_packs,
        'get_peer_sticker_pack': self.stickers.get_peer_sticker_pack,
        'get_peer_sticker_blob': self.stickers.get_peer_sticker_blob,
        'add_peer_sticker_pack': self.stickers.add_peer_sticker_pack,
        'import_sticker_folder': self.stickers.import_sticker_folder,
            'add_sticker_from_chat': self.stickers.add_sticker_from_chat,
            'remove_sticker': self.stickers.remove_sticker,
            'delete_sticker_pack': self.stickers.delete_sticker_pack,
            'send_sticker': self.stickers.send_sticker,
            'list_lan_interfaces': self.tun.list_lan_interfaces,
            'set_local_lan_discovery': self.tun.set_local_lan_discovery,
            'publish_manual_lan_room': self.tun.publish_manual_lan_room,
            'withdraw_lan_room': self.tun.withdraw_lan_room,
            'get_lan_gateway_status': self.tun.get_lan_gateway_status,
            'get_self_activity': self.activity.get_self_activity,
        }

    def get_settings_schema(self) -> List[Dict[str, Any]]:
        """壳设置弹窗每次打开时调用：活动来源下拉框按当前运行的应用动态生成。"""
        return _const.build_settings_schema(self.activity.source_options())

    def get_settings(self) -> Dict[str, Any]:
        return self.activity.get_settings_with_formats(super().get_settings())

    def save_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        return self.activity.apply_save(
            settings,
            super().save_settings,
            lambda formats: self.update_setting('activity_formats', formats),
        )

    # ── 壳按名调用的钩子 ──────────────────────────────────────────────────

    def get_data_root(self) -> Path:
        return self.coord.root

    def get_file_roots(self) -> List[Path]:
        roots = [self.coord.root]
        dl = self.downloads_dir
        if dl != (self.coord.root / 'downloads'):
            roots.append(dl)
        return roots

    def get_protected_paths(self) -> List[Path]:
        base = PluginBase.get_protected_paths(self)
        protected = [
            *base,
            self.coord.store.legacy_identity_dir,
            self.coord.store.account_dir,
        ]
        spaces_dir = self.coord.store.spaces_dir
        if spaces_dir.is_dir():
            for entry in sorted(spaces_dir.iterdir(), key=lambda p: p.name):
                if not entry.is_dir():
                    continue
                name = entry.name
                if len(name) != 32 or not all(c in '0123456789abcdef' for c in name):
                    continue
                protected.extend([
                    entry / 'auto-invites.json',
                    entry / 'policies',
                    entry / 'rosters',
                    entry / 'chat-blobs' / 'staging',
                ])
        return protected

    def get_extensions(self) -> List[dict]:
        return [{
            'placement': 'network-location',
            'id': 'group-mesh',
            'label': '团体组网',
            'icon': 'icon:network',
            'description': '把某台成员设备上的共享项取到本地一个目录，再加进列表',
            'embedUrl': '/plugins/group-mesh/frontend/network-location.html',
        }]

    def is_content_placeholder(self, path: Any) -> bool:
        return self.coord.files.is_content_placeholder(path)

    def ensure_file(self, path: Any) -> None:
        return self.coord.files.ensure_file(path)

    def freshness_spec(self) -> Dict[str, Any]:
        return self.files.freshness_spec()

    @property
    def cache_dir(self) -> Path:
        return self.coord.root / '.cache'

    @property
    def downloads_dir(self) -> Path:
        return self.coord.files.downloads_base_dir()

    def on_settings_changed(self, changed_keys: Any) -> None:
        self.coord.on_settings_changed(changed_keys)

    def on_load(self) -> None:
        self.coord.start()

    def on_unload(self) -> None:
        self.coord.stop()
