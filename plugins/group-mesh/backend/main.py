"""group-mesh 插件入口：装配、API 表与壳钩子。

只做组件装配、API 声明与壳钩子委派；业务逻辑在组件里（R2 限制入口行数），
常量与 schema 在 `const.py`。数据布局位于 `get_data_root()` 下的插件目录：
`identity/`（密钥与名单/注册表，受保护）、`downloads/`、`.cache/`。
"""

import threading
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List

from shell.backend.freshness import engine_for
from shell.backend.plugin_base import PluginBase
from shell.backend.plugin_utils import load_sibling

_const = load_sibling(__file__, 'const', 'group_mesh')
_pulse = load_sibling(__file__, 'pulse', 'group_mesh')
_peer_facts = load_sibling(__file__, 'peer_facts', 'group_mesh')
_storage = load_sibling(__file__, 'storage', 'group_mesh')
_registry = load_sibling(__file__, 'registry', 'group_mesh')
_connections = load_sibling(__file__, 'connections', 'group_mesh')
_node = load_sibling(__file__, 'node', 'group_mesh')
_discovery = load_sibling(__file__, 'discovery', 'group_mesh')
_peers = load_sibling(__file__, 'peers', 'group_mesh')
_group = load_sibling(__file__, 'group', 'group_mesh')
_shares = load_sibling(__file__, 'shares', 'group_mesh')
_share_paths = load_sibling(__file__, 'share_paths', 'group_mesh')
_status = load_sibling(__file__, 'status', 'group_mesh')
_remote = load_sibling(__file__, 'remote', 'group_mesh')
_materialize = load_sibling(__file__, 'materialize', 'group_mesh')
_mirror = load_sibling(__file__, 'mirror', 'group_mesh')
_fetch = load_sibling(__file__, 'fetch', 'group_mesh')
_uploads = load_sibling(__file__, 'uploads', 'group_mesh')
_upload = load_sibling(__file__, 'upload', 'group_mesh')
_net_client = load_sibling(__file__, 'net_client', 'group_mesh')
_tun = load_sibling(__file__, 'tun', 'group_mesh')
_join_requests = load_sibling(__file__, 'join_requests', 'group_mesh')


class GroupMeshPlugin(PluginBase):
    """团体组网插件入口。"""

    #: 设置项声明是纯数据，放在 const.py（入口只做装配与委派）。
    settings_schema: ClassVar[List[Dict[str, Any]]] = _const.SETTINGS_SCHEMA

    def __init__(self, manifest: dict, config: dict) -> None:
        super().__init__(manifest, config)
        rules = _const.RULES
        # 一把共用的锁：迁移前它就同时保护连接池、注册表合并与共享项读改写，
        # 拆成多把会改变并发行为（见各组件顶部的说明）。
        shared_lock = threading.Lock()
        global_data_root = Path(self.config['directories']['data_root']).resolve()
        root = global_data_root / self.name
        self.pulse = _pulse.SyncPulse(self)
        self.facts = _peer_facts.PeerFacts(shared_lock)
        self.storage = _storage.Storage(root, self, self.pulse)
        self.registry_store = _registry.MeshRegistry(self.storage, shared_lock)
        self.connections = _connections.ConnectionPool(shared_lock)
        self.node = _node.Node(self.storage, self.registry_store, self.connections,
                               self.pulse, self, _const.DEFAULT_PORT,
                               on_topology_changed=self._on_topology_changed)
        self.discovery = _discovery.Discovery(
            self.storage, self.registry_store, self.connections, self.pulse,
            self.facts, self.node,
            on_topology_changed=self._on_topology_changed)
        self.peers = _peers.Peers(self.storage, self.registry_store, self.discovery,
                                  self.node, self.facts, self.pulse, rules)
        self.identity = _group.Group(self.storage, self, rules,
                                     on_leave=self._on_leave,
                                     on_topology_changed=self._on_topology_changed)
        self.join_requests = _join_requests.JoinRequests(
            self.storage, self.registry_store, self.identity,
            self.discovery, shared_lock, self.pulse)
        self.node._join_request_handler = self.join_requests.record
        self.identity._on_join_pending = self.join_requests.send_join_requests
        self.shares = _shares.Shares(
            self.storage, self.node, self, shared_lock, rules,
            global_data_root, lambda: engine_for(self),
            paths=_share_paths.SharePaths())
        self.report = _status.StatusReport(self.storage, self.node, self.discovery,
                                           self.pulse, self.shares, self.facts, self,
                                           _const.DEFAULT_PORT, self.join_requests)
        self.remote = _remote.Remote(self.storage, self.registry_store, self.connections,
                                     rules)
        self.materialize = _materialize.Materialize(
            self.storage, self.registry_store, self.connections, rules)
        self.mirror = _mirror.Mirror(self.storage, self.registry_store, self.connections,
                                     self.materialize, rules, self.is_protected_path)
        self.fetch = _fetch.Fetch(self.storage, self.materialize, self.remote, self, rules)
        self.uploads = _uploads.UploadQueue(self.storage, rules)
        self.upload = _upload.Uploader(self.storage, self.registry_store, self.uploads, rules)
        self.tun = _tun.TunManager(self.storage, self.registry_store, self, rules,
                                   client_factory=_net_client.NetDaemonClient)

    def register_api(self) -> Dict[str, Callable]:
        return {
            'get_status': self.report.get_status,
            'init_identity': self.identity.init_identity,
            'get_device_keys': self.identity.get_device_keys,
            'create_group': self.identity.create_group,
            'join_group': self.identity.join_group,
            'leave_group': self.identity.leave_group,
            'approve_join_request': self.join_requests.approve,
            'reject_join_request': self.join_requests.reject,
            'get_invite': self.identity.get_invite,
            'add_member': self.identity.add_member,
            'add_share': self.shares.add_share,
            'remove_share': self.shares.remove_share,
            'refresh_share_roots': self.shares.refresh_share_roots,
            'peers': self.peers.action,
            'my_endpoint': self.peers.my_endpoint,
            'list_peers': self.peers.list_peers,
            'list_remote': self.remote.list_remote,
            'download_remote': self.remote.download_remote,
            'upload_remote': self.upload.upload_remote,
            'upload_status': self.uploads.status,
            'cancel_upload': self.uploads.cancel,
            'materialize_remote': self.materialize.materialize_remote,
            'mirror_share': self.mirror.mirror_share,
            'remote_cache': self.fetch.remote_cache,
            'clear_remote_cache': self.fetch.clear_remote_cache,
            'start_node': self.node.start,
            'stop_node': self.node.stop,
            'get_node_status': self.node.status,
            'get_tun_status': self.tun.get_status,
            'start_tun': self.tun.start,
            'stop_tun': self.tun.stop,
            'set_tun_role': self.tun.set_role,
            'install_tun_service': self.tun.install_service,
            'uninstall_tun_service': self.tun.uninstall_service,
            # 前端的「设置」按钮走壳的统一设置弹窗（`frontend/js/app.js` 的
            # openSettingsModal），它内部用 `Bridge.call('get_settings')` 取值、
            # `Bridge.call('save_settings')` 落盘，即 `POST /api/group-mesh__<方法>`；
            # 而 PluginManager 只会额外登记 `<插件>__get_settings_schema`。此前两个都没
            # 登记，于是弹窗里全是 schema 默认值、点保存必然"保存失败"（与 image-cleaner
            # 同一类缺陷，守卫见 tools/check_plugins.py 的设置 API 登记检查）。
            'get_settings': self.get_settings,
            'save_settings': self.save_settings,
        }

    @staticmethod
    def _safe_call(action: Any, *args: Any, **kwargs: Any) -> None:
        try:
            action(*args, **kwargs)
        except Exception:
            pass

    def _on_topology_changed(self) -> None:
        self._safe_call(self.tun.sync_if_running)

    def _on_leave(self) -> None:
        lock = getattr(self.discovery, '_sync_lock', None)
        if lock is not None:
            with lock:
                self._leave_cleanup()
        else:
            self._leave_cleanup()

    def _leave_cleanup(self) -> None:
        self._safe_call(self.tun.stop)
        self._safe_call(self.node.stop)
        self._safe_call(self.connections.close_all)
        self.node._auto_start_attempted = False
        self.node._auto_start_error = None
        if hasattr(self.storage, '_roster_history_store'):
            self.storage._roster_history_store = None
        self._safe_call(self.pulse.clear, roster=True, registry=True)
        identity_dir = self.storage.identity_dir
        for name in ('roster.json', 'roster-history.json', 'registry.json',
                     'state.json', 'shares.json', 'share_roots.json'):
            try:
                (identity_dir / name).unlink()
            except OSError:
                pass
        self._safe_call(self.storage.save_manual_peers, [])
        self._safe_call(self.facts.clear_all)
        self._safe_call(self.join_requests.clear)
        self._safe_call(self.registry_store.reload)

    # ===== 壳按名调用的钩子：名字与签名与迁移前完全一致 =====

    def get_data_root(self) -> Path:
        return self.storage.root

    def get_protected_paths(self) -> List[Path]:
        return self.storage.protected_paths(PluginBase.get_protected_paths(self))

    def get_extensions(self) -> List[dict]:
        """把自己注册成"网络位置"提供方。"""
        return [{
            'placement': 'network-location',
            'id': 'group-mesh',
            'label': '团体组网',
            'icon': 'icon:network',
            'description': '把某台成员设备上的共享项取到本地一个目录，再加进列表',
            'embedUrl': '/plugins/group-mesh/frontend/network-location.html',
        }]

    def is_content_placeholder(self, path: Any) -> bool:
        return self.fetch.is_content_placeholder(path)

    def ensure_file(self, path: Any) -> None:
        return self.fetch.ensure_file(path)

    def freshness_spec(self) -> Dict[str, Any]:
        return self.shares.spec()

    def get_node_status(self) -> Dict[str, Any]:
        return self.node.status()

    def get_sync_status(self) -> Dict[str, Any]:
        return self.discovery.status()

    def get_share_roots(self) -> List[Dict[str, Any]]:
        return self.shares.get_share_roots()

    @property
    def cache_dir(self) -> Path:
        """可重建派生数据的目录（实例上的路径访问器）。"""
        return self.storage.cache_dir

    @property
    def downloads_dir(self) -> Path:
        """取回文件的落点（实例上的路径访问器）。"""
        return self.storage.downloads_dir

    def on_settings_changed(self, changed_keys) -> None:
        self.node.on_settings_changed(changed_keys)

    def on_load(self) -> None:
        self.storage.root.mkdir(parents=True, exist_ok=True)
        self.uploads.begin_load()
        self.uploads.restore()
        # 后台同步随插件加载启动；`on_unload` 必须把它停掉，否则重载会留下线程。
        self.discovery.start()

    def on_unload(self) -> None:
        # 插件卸载必须留不下监听线程、上传线程与出站连接，否则重载会撞端口占用。
        # 先立起卸载标志：取消是到分块边界才生效，避免新实例抢同一个数据根。
        self.uploads.begin_unload()
        self.discovery.stop()
        self.uploads.cancel_all()
        self.connections.close_all()
        self.node.stop()
