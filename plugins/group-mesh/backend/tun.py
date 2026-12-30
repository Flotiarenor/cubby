"""虚拟网卡隧道控制面：把身份、名单与注册表翻译成 `apply_config` 负载并下发。

组件之间不互相 import：本地 IPC 客户端由入口通过 `client_factory` 注入
（测试可注入假客户端），本文件只依赖 `shell.groupmesh` 的纯函数与协议内核。
返回给前端的结构与错误消息绝不包含设备私钥或预共享密钥。
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from shell.backend.ports import SettingsPort
from shell.groupmesh import crypto_prims as cp
from shell.groupmesh.tun_config import build_tun_config

log = logging.getLogger(__name__)


def _error_result(error: Exception, default_code: str) -> Dict[str, Any]:
    code = getattr(error, 'code', None)
    if not isinstance(code, str) or not code:
        code = default_code
    message = getattr(error, 'message', None)
    if not isinstance(message, str) or not message:
        message = str(error) or '虚拟网卡操作失败'
    return {'success': False, 'error': message, 'code': code}


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


class TunManager:
    def __init__(self, storage: Any, registry: Any, settings: SettingsPort,
                 rules: Any, client_factory: Any = None) -> None:
        self._storage = storage
        self._registry = registry
        self._settings = settings
        self._rules = rules
        self._client_factory = client_factory
        self._client_instance: Any = None

    def _get_client(self) -> Any:
        if self._client_instance is not None:
            return self._client_instance
        if self._client_factory is None:
            return None
        try:
            self._client_instance = self._client_factory()
        except Exception as e:
            log.warning(f'[group-mesh] 创建虚拟网卡 IPC 客户端失败: {type(e).__name__}: {e}')
            return None
        return self._client_instance

    @staticmethod
    def _safe_status(client: Any) -> Dict[str, Any]:
        try:
            status = client.safe_status()
        except Exception as e:
            message = getattr(e, 'message', None)
            if not isinstance(message, str) or not message:
                message = str(e) or '读取虚拟网卡状态失败'
            return {'available': False, 'running': False, 'error': message}
        if isinstance(status, dict):
            return status
        return {'available': False, 'running': False, 'error': '虚拟网卡状态响应格式非法'}

    def get_status(self) -> Dict[str, Any]:
        """返回守护进程状态与本机设备信息（仅公钥/虚拟地址，不含私钥）。"""
        client = self._get_client()
        if client is None:
            daemon: Dict[str, Any] = {
                'available': False, 'running': False,
                'error': '虚拟网卡服务客户端不可用',
            }
        else:
            daemon = self._safe_status(client)

        local: Dict[str, Any] = {
            'device_id': None,
            'wg_public': None,
            'virtual_ip': None,
            'in_roster': False,
        }
        try:
            identity = self._storage.load_identity()
            roster = self._storage.load_roster()
        except Exception as e:
            identity = None
            roster = None
            log.warning(f'[group-mesh] 读取虚拟网卡本机状态失败: {type(e).__name__}')
        if identity is not None:
            device = identity.device
            local['device_id'] = device.id
            local['wg_public'] = cp.b64(device.wg_public) if device.wg_public else None
            if roster is not None:
                entry = roster.entry_of_device(device.public_key)
                if entry is not None:
                    local['in_roster'] = True
                    local['virtual_ip'] = entry.device_vips.get(cp.b64(device.public_key))
        return {'daemon': daemon, 'local': local, 'supported': True}

    def _expected_state(self, opts: Any) -> Dict[str, Any]:
        options = self._rules.opts(opts)
        identity = self._storage.load_identity()
        if identity is None:
            raise ValueError('尚未创建身份，无法启动虚拟网卡隧道')
        roster = self._storage.load_roster()
        if roster is None:
            raise ValueError('尚未加入任何团体（缺少名单），无法启动虚拟网卡隧道')
        ensure = getattr(self._registry, 'ensure', None)
        if callable(ensure):
            ensure()
        registry = getattr(self._registry, 'registry', self._registry)
        kwargs: Dict[str, Any] = {'mode': str(options.get('mode') or 'mesh')}
        for key in ('hub_device_pub', 'subnet_cidr', 'interface_name', 'preshared_keys'):
            if key in options and options[key] is not None:
                kwargs[key] = options[key]
        for key in ('listen_port', 'wg_port', 'mtu'):
            if key in options and options[key] not in (None, ''):
                try:
                    kwargs[key] = int(options[key])
                except (TypeError, ValueError) as e:
                    raise ValueError(f'{key} 必须是整数') from e
        if 'enable_forward' in options and options['enable_forward'] is not None:
            kwargs['enable_forward'] = _as_bool(options['enable_forward'])
        return build_tun_config(identity, roster, registry, **kwargs)

    def start(self, opts: Any = None) -> Dict[str, Any]:
        try:
            config = self._expected_state(opts)
        except ValueError as e:
            return {'success': False, 'error': str(e), 'code': 'bad_request'}
        except Exception as e:
            return _error_result(e, 'internal')

        client = self._get_client()
        if client is None:
            return {'success': False, 'error': '虚拟网卡服务不可用',
                    'code': 'not_running'}
        try:
            applied = client.apply_config(config)
        except Exception as e:
            return _error_result(e, 'tun_error')
        return {'success': True, 'status': self._safe_status(client),
                'apply': applied}

    def stop(self) -> Dict[str, Any]:
        client = self._get_client()
        if client is None:
            return {'success': True, 'running': False, 'available': False}
        try:
            client.stop_tunnel()
        except Exception as e:
            code = getattr(e, 'code', None)
            if code == 'not_running' or type(e).__name__ == 'NetDaemonUnavailableError':
                return {'success': True, 'running': False, 'available': False}
            return _error_result(e, 'tun_error')
        return {'success': True, 'running': False, 'available': True}

    def sync_if_running(self, opts: Any = None) -> Dict[str, Any]:
        client = self._get_client()
        if client is None:
            return {'success': True, 'synced': False,
                    'available': False, 'running': False}
        status = self._safe_status(client)
        available = bool(status.get('available'))
        running = bool(status.get('running'))
        if not (available and running):
            return {'success': True, 'synced': False,
                    'available': available, 'running': running, 'status': status}
        try:
            config = self._expected_state(opts)
        except ValueError as e:
            return {'success': False, 'error': str(e),
                    'code': 'bad_request', 'synced': False}
        except Exception as e:
            result = _error_result(e, 'internal')
            result['synced'] = False
            return result
        try:
            applied = client.apply_config(config)
        except Exception as e:
            result = _error_result(e, 'tun_error')
            result['synced'] = False
            return result
        return {'success': True, 'synced': True,
                'status': self._safe_status(client), 'apply': applied}
