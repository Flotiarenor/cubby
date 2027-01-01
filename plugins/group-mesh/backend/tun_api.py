"""按空间隔离的虚拟局域网控制面与 Minecraft LAN 网关 API 适配层。"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Set, Tuple

from shell.groupmesh.coordinator import MeshCoordinator
from shell.groupmesh.lan_gateway import LanGateway, discover_lan_interfaces


class TunApi:
    """暴露无秘密 `TunnelPlan` 启停、多空间虚拟网卡状态与 LAN 发现网关接口。"""

    def __init__(self, coord: MeshCoordinator, rules: Any) -> None:
        self._coord = coord
        self._rules = rules
        self._lan = LanGateway(
            coord,
            rules,
            interface_provider=self._lan_interfaces,
        )

    # ── Observer compatibility for the local LAN gateway state ─────────────

    @property
    def _lan_lock(self) -> threading.RLock:
        return self._lan._lan_lock

    @property
    def _lan_rooms(self) -> Dict[Tuple[str, str], Dict[str, Any]]:
        return self._lan._lan_rooms

    def _lan_interfaces(self) -> List[Dict[str, Any]]:
        return discover_lan_interfaces()

    def _lan_echo_entries(self) -> Set[Tuple[int, str]]:
        return self._lan._lan_echo_entries()

    def _lan_is_echo_packet(self, announced_port: int, motd: str) -> bool:
        return self._lan._lan_is_echo_packet(announced_port, motd)

    # ── TUN APIs ──────────────────────────────────────────────────────────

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

    # ── LAN gateway APIs ──────────────────────────────────────────────────

    def list_lan_interfaces(self, _opts: Any = None) -> Dict[str, Any]:
        return self._lan.list_lan_interfaces(_opts)

    def set_local_lan_discovery(self, opts: Any = None) -> Dict[str, Any]:
        return self._lan.set_local_lan_discovery(opts)

    def publish_manual_lan_room(self, opts: Any = None) -> Dict[str, Any]:
        return self._lan.publish_manual_lan_room(opts)

    def withdraw_lan_room(self, opts: Any = None) -> Dict[str, Any]:
        return self._lan.withdraw_lan_room(opts)

    def get_lan_gateway_status(self, opts: Any = None) -> Dict[str, Any]:
        return self._lan.get_lan_gateway_status(opts)
