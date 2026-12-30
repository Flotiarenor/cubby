"""虚拟网卡隧道控制面：把身份、名单与注册表翻译成 `apply_config` 负载并下发。

组件之间不互相 import：本地 IPC 客户端由入口通过 `client_factory` 注入
（测试可注入假客户端），本文件只依赖 `shell.groupmesh` 的纯函数与协议内核。
返回给前端的结构与错误消息绝不包含设备私钥或预共享密钥。
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from shell.backend.ports import SettingsPort
from shell.groupmesh import crypto_prims as cp
from shell.groupmesh.roster import Roster
from shell.groupmesh.tun_config import (
    backfill_roster_vips,
    build_tun_config,
    default_service_runner,
    discover_hubs,
    find_netd_binary,
    find_wintun_dll,
)

log = logging.getLogger(__name__)

SERVICE_POLL_TIMEOUT = 8.0
SERVICE_POLL_INTERVAL = 0.4


def _error_result(error: Exception, default_code: str) -> Dict[str, Any]:
    code = getattr(error, 'code', None)
    message = getattr(error, 'message', None)
    return {
        'success': False,
        'error': message if isinstance(message, str) and message else (str(error) or '虚拟网卡操作失败'),
        'code': code if isinstance(code, str) and code else default_code,
    }


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return value.strip().lower() in ('1', 'true', 'yes', 'on') if isinstance(value, str) else bool(value)


class TunManager:
    def __init__(self, storage: Any, registry: Any, settings: SettingsPort,
                 rules: Any, client_factory: Any = None,
                 service_runner: Any = None, node: Any = None) -> None:
        self._storage = storage
        self._registry = registry
        self._settings = settings
        self._rules = rules
        self._client_factory = client_factory
        self._client_instance: Any = None
        self._service_runner = service_runner
        self._node = node if node is not None else getattr(settings, 'node', None)
        self._role_override: Optional[str] = None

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
            return {'available': False, 'running': False,
                    'error': str(getattr(e, 'message', None) or e or '读取虚拟网卡状态失败')}
        return status if isinstance(status, dict) else {
            'available': False, 'running': False, 'error': '虚拟网卡状态响应格式非法'}

    def _setting(self, key: str, default: Any) -> Any:
        getter = getattr(self._settings, 'setting', None)
        if not callable(getter):
            return default
        try:
            value = getter(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _current_role(self) -> str:
        override = self._role_override
        if override == 'dynamic' or override == 'hub':
            return override
        role = str(self._setting('tun_role', 'dynamic'))
        return role if role in ('dynamic', 'hub') else 'dynamic'

    def _save_role(self, role: str) -> Dict[str, Any]:
        saver = getattr(self._settings, 'save_settings', None)
        if not callable(saver):
            return {'success': True, 'saved': False}
        try:
            result = saver({'tun_role': role})
        except Exception as e:
            return _error_result(e, 'internal')
        if isinstance(result, dict) and result.get('success') is False:
            return {'success': False, 'code': 'bad_request',
                    'error': str(result.get('error') or '保存虚拟网本机角色失败')}
        return {'success': True, 'saved': True}

    def _role_after_save(self, role: str, saved: Dict[str, Any]) -> None:
        if not saved.get('saved'):
            self._role_override = role
            return
        stored = str(self._setting('tun_role', ''))
        self._role_override = None if stored == role else role

    def _ensure_roster_vips(self, identity: Any,
                            roster: Roster) -> Tuple[Roster, bool]:
        updated, changed = backfill_roster_vips(identity, roster)
        if changed:
            save_roster = getattr(self._storage, 'save_roster', None)
            if callable(save_roster):
                save_roster(updated)
        return updated, changed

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
            'role': self._current_role(),
            'can_assign_vip': False,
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
                local['can_assign_vip'] = (
                    roster.role_of(identity.principal.public_key) in ('owner', 'admin'))
                entry = roster.entry_of_device(device.public_key)
                if entry is not None:
                    local['in_roster'] = True
                    local['virtual_ip'] = entry.device_vips.get(cp.b64(device.public_key))
        discovered_hubs: List[Dict[str, Any]] = []
        try:
            ensure = getattr(self._registry, 'ensure', None)
            if callable(ensure):
                ensure()
            registry_view = getattr(self._registry, 'registry', self._registry)
            if roster is not None and registry_view is not None:
                exclude_key = identity.device.public_key if identity is not None else None
                discovered_hubs = discover_hubs(
                    roster, registry_view, exclude_device_key=exclude_key)
        except Exception as e:
            log.warning(f'[group-mesh] 发现 Hub 失败: {type(e).__name__}')
            discovered_hubs = []
        binary = find_netd_binary()
        return {
            'daemon': daemon, 'local': local, 'supported': True,
            'service': {'binary_found': binary is not None, 'can_install': os.name == 'nt' and binary is not None},
            'discovered_hubs': discovered_hubs,
        }

    def _launch_service_command(self, binary: Path,
                                args: List[str]) -> Optional[Dict[str, Any]]:
        runner = (self._service_runner if self._service_runner is not None
                  else default_service_runner)
        try:
            result = int(runner(binary, args))
        except Exception as e:
            return _error_result(e, 'internal')
        if result <= 32:
            return {'success': False, 'code': 'cancelled',
                    'error': '用户取消了提权请求，或无法启动管理员权限的服务进程'}
        return None

    def _check_service_preconditions(self) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
        if os.name != 'nt':
            return None, {'success': False, 'code': 'unsupported',
                          'error': '当前平台请通过系统权限启动 cubby-netd'}
        binary = find_netd_binary()
        if binary is None:
            return None, {'success': False, 'code': 'not_found',
                          'error': '未找到 cubby-netd.exe，请先构建或重新安装 Cubby'}
        return binary, None

    def _poll_available(self, expect_available: bool, timeout: float, interval: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        step = interval if interval > 0 else 0.01
        while True:
            client = self._get_client()
            avail = bool(client is not None and self._safe_status(client).get('available'))
            if avail == expect_available:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(step, remaining))

    def install_service(self, opts: Any = None,
                        poll_timeout: float = SERVICE_POLL_TIMEOUT,
                        poll_interval: float = SERVICE_POLL_INTERVAL) -> Dict[str, Any]:
        binary, err = self._check_service_preconditions()
        if err is not None or binary is None:
            return err or {'success': False, 'code': 'not_found', 'error': '未找到 cubby-netd.exe'}
        options = self._rules.opts(opts)
        poll_timeout = float(options.get('poll_timeout') or poll_timeout)
        poll_interval = float(options.get('poll_interval') or poll_interval)
        args = ['--install-service']
        wintun = find_wintun_dll(binary)
        if wintun is not None:
            args.extend(['--wintun', str(wintun)])
        launched = self._launch_service_command(binary, args)
        if launched is not None:
            return launched
        if self._poll_available(True, poll_timeout, poll_interval):
            return {'success': True, 'status': self.get_status()}
        return {'success': False, 'code': 'timeout',
                'error': '已请求安装服务，但尚未检测到服务响应，请稍后点重新检测',
                'status': self.get_status()}

    def uninstall_service(self, opts: Any = None,
                          poll_timeout: float = SERVICE_POLL_TIMEOUT,
                          poll_interval: float = SERVICE_POLL_INTERVAL) -> Dict[str, Any]:
        binary, err = self._check_service_preconditions()
        if err is not None or binary is None:
            return err or {'success': False, 'code': 'not_found', 'error': '未找到 cubby-netd.exe'}
        options = self._rules.opts(opts)
        poll_timeout = float(options.get('poll_timeout') or poll_timeout)
        poll_interval = float(options.get('poll_interval') or poll_interval)
        launched = self._launch_service_command(binary, ['--uninstall-service'])
        if launched is not None:
            return launched
        if self._poll_available(False, poll_timeout, poll_interval):
            return {'success': True, 'status': self.get_status()}
        return {'success': False, 'code': 'timeout', 'status': self.get_status(),
                'error': '已请求卸载服务，但服务尚未完全停止，请稍后点重新检测'}

    def _expected_state(self, opts: Any) -> Dict[str, Any]:
        options = self._rules.opts(opts)
        identity = self._storage.load_identity()
        if identity is None:
            raise ValueError('尚未创建身份，无法启动虚拟网卡隧道')
        roster = self._storage.load_roster()
        if roster is None:
            raise ValueError('尚未加入任何团体（缺少名单），无法启动虚拟网卡隧道')
        option_role = options.get('local_role')
        if option_role is not None:
            role = str(option_role)
            if role not in ('dynamic', 'hub'):
                raise ValueError(f'不支持的虚拟网本机角色: {role!r}')
        else:
            role = self._current_role()
        roster, _updated = self._ensure_roster_vips(identity, roster)
        local_b64 = cp.b64(identity.device.public_key)
        local_entry = roster.entry_of_device(identity.device.public_key)
        if local_entry is None or not local_entry.device_vips.get(local_b64):
            raise ValueError(
                '团体名单尚未给本机分配虚拟 IP，'
                '请群主开启一次虚拟局域网或更新名单后再同步')
        ensure = getattr(self._registry, 'ensure', None)
        if callable(ensure):
            ensure()
        registry = getattr(self._registry, 'registry', self._registry)
        kwargs: Dict[str, Any] = {
            'mode': str(options.get('mode') or 'auto'),
            'local_role': role,
        }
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
        options = self._rules.opts(opts)
        raw_role = options.get('local_role')
        if raw_role is not None:
            role = str(raw_role)
            if role not in ('dynamic', 'hub'):
                return {'success': False, 'code': 'bad_request',
                        'error': f'不支持的虚拟网本机角色: {role!r}'}
            saved = self._save_role(role)
            if not saved.get('success'):
                return saved
            self._role_after_save(role, saved)
        try:
            config = self._expected_state(opts)
        except ValueError as e:
            return {'success': False, 'error': str(e), 'code': 'bad_request'}
        except Exception as e:
            return _error_result(e, 'internal')

        client = self._get_client()
        if client is None:
            return {'success': False, 'error': '虚拟网卡服务不可用', 'code': 'not_running'}
        try:
            applied = client.apply_config(config)
        except Exception as e:
            return _error_result(e, 'tun_error')
        return {'success': True, 'status': self._safe_status(client), 'apply': applied}

    def set_role(self, opts: Any = None, role: str = '') -> Dict[str, Any]:
        options = self._rules.opts(opts)
        chosen = str(options.get('role') or options.get('tun_role')
                     or options.get('local_role') or role or '').strip()
        if chosen not in ('dynamic', 'hub'):
            return {'success': False, 'code': 'bad_request',
                    'error': f'不支持的虚拟网本机角色: {chosen!r}'}
        saved = self._save_role(chosen)
        if not saved.get('success'):
            return saved
        self._role_after_save(chosen, saved)
        node = self._node
        if node is not None:
            republish = getattr(node, 'republish', None)
            if callable(republish):
                try:
                    republish()
                except Exception as e:
                    log.warning(
                        f'[group-mesh] 角色变更后重新发布注册记录失败: '
                        f'{type(e).__name__}')
        sync_result = self.sync_if_running({'local_role': chosen})
        return {'success': True, 'role': chosen,
                'status': self.get_status(), 'sync': sync_result}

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
