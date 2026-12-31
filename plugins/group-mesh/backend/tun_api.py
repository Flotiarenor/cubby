"""按空间隔离的虚拟局域网控制面与 Windows 提权服务安装 API 组件。"""

from __future__ import annotations

from typing import Any, Dict

from shell.groupmesh.coordinator import MeshCoordinator


class TunApi:
    """暴露无秘密 `TunnelPlan` 启停、多空间虚拟网卡状态查询及服务安装/卸载接口。"""

    def __init__(self, coord: MeshCoordinator, rules: Any) -> None:
        self._coord = coord
        self._rules = rules

    def set_space_tun(
        self,
        opts: Any = None,
        space_id: str = '',
        enabled: bool = False,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        en = bool(o.get('enabled')) if 'enabled' in o else bool(enabled)
        return self._rules.run(
            lambda: self._coord.set_space_tun(
                self._rules.require_space_id(o, space_id),
                enabled=en,
            )
        )

    def get_tun_status(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        sid = str(o.get('space_id') or space_id or '').strip()
        return self._rules.run(
            lambda: {'success': True, **self._coord.get_tun_status(sid)}
        )

    def install_tun_service(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        timeout = float(o.get('poll_timeout') or 8.0)
        return self._rules.run(lambda: self._coord.install_tun_service(poll_timeout=timeout))

    def uninstall_tun_service(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        timeout = float(o.get('poll_timeout') or 8.0)
        return self._rules.run(lambda: self._coord.uninstall_tun_service(poll_timeout=timeout))
