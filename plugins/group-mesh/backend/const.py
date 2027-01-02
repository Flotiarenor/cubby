"""group-mesh 后端共享常量、设置项 schema 与无状态调用归一工具。

仅由入口 `main.py` 通过 `load_sibling` 加载，并作为构造参数注入各 API 组件，
满足组件间零相互导入的分层约束。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from shell.groupmesh.agent_bridge import MeshError

log = logging.getLogger(__name__)

DEFAULT_PORT = 19443


class MeshRules:
    """无状态的入参解包与错误字典包装器。"""

    @staticmethod
    def opts(value: Any) -> Dict[str, Any]:
        return value if isinstance(value, dict) else {}

    @staticmethod
    def run(action: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        try:
            return action()
        except MeshError as err:
            return err.to_dict()
        except (TypeError, ValueError) as err:
            return {'success': False, 'code': 'bad_request', 'error': str(err)}
        except Exception as err:
            log.warning('[group-mesh] API error: %s', err)
            return {'success': False, 'code': 'internal', 'error': str(err)}

    @staticmethod
    def require_space_id(options: Dict[str, Any], explicit: str = '') -> str:
        sid = str(options.get('space_id') or explicit or '').strip()
        if not sid:
            raise MeshError('bad_request', '必须提供 space_id')
        return sid


RULES = MeshRules()

_BASE_SETTINGS_SCHEMA: List[Dict[str, Any]] = [
    {
        'key': 'port',
        'label': '监听端口',
        'type': 'number',
        'default': DEFAULT_PORT,
        'min': 1024,
        'max': 65535,
        'section': 'node',
        'sectionTitle': '节点与网络',
        'sectionDescription': '控制面 P2P TLS 1.3 监听地址、端口与后台同步周期。',
        'sectionOrder': 10,
        'order': 10,
        'help': '伴生进程对外监听的 TCP 端口（默认 19443），保存后立即重绑生效。',
    },
    {
        'key': 'bind',
        'label': '监听地址',
        'type': 'text',
        'default': '::',
        'section': 'node',
        'sectionTitle': '节点与网络',
        'sectionDescription': '控制面 P2P TLS 1.3 监听地址、端口与后台同步周期。',
        'sectionOrder': 10,
        'order': 20,
        'help': '默认 :: 同时接受 IPv6 与 IPv4 连接。',
    },
    {
        'key': 'sync_interval_seconds',
        'label': '后台同步间隔（秒）',
        'type': 'number',
        'default': 60,
        'min': 5,
        'max': 3600,
        'section': 'node',
        'sectionTitle': '节点与网络',
        'sectionDescription': '控制面 P2P TLS 1.3 监听地址、端口与后台同步周期。',
        'sectionOrder': 10,
        'order': 30,
        'help': '定期对账各空间名单 DAG head 与设备端点注册记录的周期。',
    },
    {
        'key': 'tun_role',
        'label': '虚拟网本机角色',
        'type': 'select',
        'default': 'dynamic',
        'options': [
            {'value': 'dynamic', 'label': '普通节点（动态地址）'},
            {'value': 'hub', 'label': '中继节点（Hub，具备公网或稳定地址）'},
        ],
        'section': 'node',
        'sectionTitle': '节点与网络',
        'sectionDescription': '虚拟局域网拓扑与节点转发角色。',
        'sectionOrder': 10,
        'order': 40,
        'help': '中继节点可为同空间内开启虚拟局域网的成员转发同空间 IPv4 流量。',
    },
    {
        'key': 'rendezvous_url',
        'label': '会合信令地址（预留）',
        'type': 'text',
        'default': '',
        'placeholder': '留空（当前版本仅使用直连与引导端点，不发起公网会合连接）',
        'section': 'node',
        'sectionTitle': '节点与网络',
        'sectionDescription': '后续阶段公网打洞会合配置预留槽位。',
        'sectionOrder': 10,
        'order': 50,
        'help': '预留配置项：当前版本保存但不建立外部会合连接。',
    },
    {
        'key': 'download_dir',
        'label': '远端下载目录',
        'type': 'directory',
        'local_only': True,
        'admin_only': True,
        'default': '',
        'placeholder': '默认：数据根/group-mesh/downloads/<空间ID>',
        'section': 'transfer',
        'sectionTitle': '文件传输与缓存',
        'sectionDescription': '从空间成员取回文件时的落点与按需取回单文件上限。',
        'sectionOrder': 20,
        'order': 10,
        'help': '按空间子目录隔离存放下载文件；修改该目录需要管理员权限。',
    },
    {
        'key': 'max_fetch_mb',
        'label': '按需取回单文件上限（MiB）',
        'type': 'number',
        'default': 1024,
        'min': 0,
        'max': 102400,
        'section': 'transfer',
        'sectionTitle': '文件传输与缓存',
        'sectionDescription': '从空间成员取回文件时的落点与按需取回单文件上限。',
        'sectionOrder': 20,
        'order': 20,
        'help': '物化占位文件首次读取时允许自动拉取的最大体积（0 表示不限制）。',
    },
]

_DEFAULT_SOURCE_OPTIONS: List[Dict[str, Any]] = [
    {'value': 'auto', 'label': '自动（游戏优先）'},
]


def _activity_fields(source_options: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    options = list(source_options) if source_options else list(_DEFAULT_SOURCE_OPTIONS)
    return [
        {
            'key': 'activity_visible',
            'label': '展示当前活动',
            'type': 'switch',
            'default': True,
            'section': 'activity',
            'sectionTitle': '活动展示',
            'sectionDescription': '在成员列表与个人资料页展示活动；成员列表里会用活动覆盖个人简介的位置。',
            'sectionOrder': 30,
            'order': 10,
            'help': '关闭后不展示任何活动；开启后按下面的选择展示。',
        },
        {
            'key': 'activity_source',
            'label': '选择展示',
            'type': 'select',
            'default': 'auto',
            'options': options,
            'section': 'activity',
            'sectionTitle': '活动展示',
            'sectionDescription': '在成员列表与个人资料页展示活动；成员列表里会用活动覆盖个人简介的位置。',
            'sectionOrder': 30,
            'order': 20,
            'help': '优先列出正在运行的游戏与音乐软件，其次是其他软件。默认为自动：游戏优先，没有游戏时展示正在播放的音乐；选中音乐软件后优先展示它，选中其他软件则展示该软件。',
        },
        {
            'key': 'activity_custom_text',
            'label': '外部显示格式',
            'type': 'text',
            'default': '',
            'placeholder': '例如：我爬塔 / 爬塔{time} / 正在优雅地听{name}',
            'section': 'activity',
            'sectionTitle': '活动展示',
            'sectionDescription': '在成员列表与个人资料页展示活动；成员列表里会用活动覆盖个人简介的位置。',
            'sectionOrder': 30,
            'order': 30,
            'help': '只改成员列表外侧的文案，个人资料里仍显示原来的应用名。支持 {name}（应用名或歌名）与 {time}（已持续时间）；每个应用/游戏/音乐软件分别保存，切换来源不会带上，换回时自动恢复，留空恢复默认。刚在上方切换来源时，先保存一次再回来填写。',
        },
    ]


def build_settings_schema(source_options: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """生成完整设置 schema；``source_options`` 为活动下拉框的动态候选项。"""
    return [*_BASE_SETTINGS_SCHEMA, *_activity_fields(source_options)]


SETTINGS_SCHEMA: List[Dict[str, Any]] = build_settings_schema()
