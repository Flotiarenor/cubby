"""频道主独占的身份治理 API：权限身份/展示标签定义、成员分配与账号级踢出。"""

from __future__ import annotations

from typing import Any, Dict

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.coordinator import MeshCoordinator


class GovernanceApi:
    """薄封装协调层的签名治理操作，返回统一 `{success:false,code,error}`。"""

    def __init__(self, coord: MeshCoordinator, rules: Any) -> None:
        self._coord = coord
        self._rules = rules

    def _sid(self, opts: Dict[str, Any]) -> str:
        return str(self._rules.require_space_id(opts, ''))

    def _governance_method(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        fn: Any = getattr(self._coord, method_name, None)
        fallback = False
        if not callable(fn):
            store = getattr(self._coord, 'store', None)
            fn = getattr(store, method_name, None)
            fallback = True
        if not callable(fn):
            raise MeshError('internal', f'缺少空间治理方法: {method_name}')
        res = fn(*args, **kwargs)
        if fallback:
            wake: Any = getattr(self._coord, '_wake_sync_and_bump', None)
            if callable(wake):
                wake(reconcile_tun=False)
            else:
                notifier = getattr(self._coord, 'notifier', None)
                bump: Any = getattr(notifier, 'bump', None)
                if callable(bump):
                    bump()
        return res

    def list_space_roles(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            doc = self._governance_method('load_space_governance', sid)
            return {
                'success': True,
                'space_id': sid,
                'roles': doc.get('roles') or [],
                'assignments': doc.get('assignments') or [],
                'member_roles': doc.get('member_roles') or {},
                'head_id': doc.get('head_id') or '',
            }

        return self._rules.run(_act)

    def upsert_space_role(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            return self._governance_method(
                'upsert_space_role',
                sid,
                role_id=o.get('role_id'),
                name=o.get('name'),
                kind=o.get('kind'),
                permissions=o.get('permissions'),
                color=o.get('color'),
                icon=o.get('icon'),
                position=o.get('position'),
                base_head_id=o.get('base_head_id'),
            )

        return self._rules.run(_act)

    def delete_space_role(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            return self._governance_method(
                'delete_space_role',
                sid,
                o.get('role_id'),
                base_head_id=o.get('base_head_id'),
            )

        return self._rules.run(_act)

    def set_member_roles(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            return self._governance_method(
                'set_member_roles',
                sid,
                o.get('account_pub'),
                o.get('role_ids'),
                base_head_id=o.get('base_head_id'),
            )

        return self._rules.run(_act)

    def add_member_role(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            return self._governance_method(
                'add_member_role',
                sid,
                o.get('account_pub'),
                o.get('role_id'),
                base_head_id=o.get('base_head_id'),
            )

        return self._rules.run(_act)

    def remove_member(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            return self._governance_method(
                'remove_member',
                sid,
                o.get('account_pub'),
                base_head_id=o.get('base_head_id'),
            )

        return self._rules.run(_act)
