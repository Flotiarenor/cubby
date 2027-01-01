"""多空间生命周期、两档邀请码、审批队列、DAG 冲突合并、在线服务与长轮询 API 组件。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.chat_store import get_chat_store
from shell.groupmesh.coordinator import MeshCoordinator


class SpaceApi:
    """暴露空间状态快照、成员与管理员治理、分叉合并、服务目录及 `wait_changed`。"""

    def __init__(self, coord: MeshCoordinator, rules: Any) -> None:
        self._coord = coord
        self._rules = rules
        self._chat = get_chat_store(coord)

    def _decorate_summary(self, summary: Dict[str, Any], per_space: Dict[str, int]) -> None:
        sid = str(summary.get('id') or '')
        if not sid:
            return
        summary['unread_count'] = int(per_space.get(sid, 0))
        summary['lan_discovery_enabled'] = bool(summary.get('lan_discovery_enabled'))
        opted_in = getattr(self._coord, 'is_local_lan_opted_in', None)
        summary['local_lan_opt_in'] = bool(opted_in(sid)) if callable(opted_in) else False
        summary['lan_room_count'] = int(self._chat.space_summary_lan_room_count(sid))

    def _decorate_spaces_response(self, res: Dict[str, Any]) -> Dict[str, Any]:
        total, per_space = self._chat.unread_totals()
        spaces = res.get('spaces')
        if isinstance(spaces, list):
            for item in spaces:
                if isinstance(item, dict):
                    self._decorate_summary(item, per_space)
        active = res.get('space')
        if isinstance(active, dict):
            self._decorate_summary(active, per_space)
        res['unread_total'] = int(total)
        return res

    def get_status(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        sid = str(o.get('space_id') or space_id or '').strip()
        return self._rules.run(
            lambda: self._decorate_spaces_response(self._coord.get_status(space_id=sid))
        )

    def list_spaces(self, _opts: Any = None) -> Dict[str, Any]:
        return self._rules.run(
            lambda: self._decorate_spaces_response(self._coord.list_spaces())
        )

    def create_space(
        self,
        opts: Any = None,
        name: str = '',
        icon: str = '',
        subnet: Optional[str] = None,
        admins: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.create_space(
                name=str(o.get('name') if 'name' in o else name),
                icon=str(o.get('icon') if 'icon' in o else icon),
                subnet=o.get('subnet') if 'subnet' in o else subnet,
                admins=o.get('admins') if 'admins' in o else admins,
            )
        )

    def join_space(self, opts: Any = None, invite: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        code = str(o.get('invite') if 'invite' in o else invite)
        return self._rules.run(lambda: self._coord.join_space(code))

    def get_invite(
        self,
        opts: Any = None,
        space_id: str = '',
        auto_approve: bool = False,
        ttl_minutes: int = 60,
        max_uses: int = 8,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.get_invite(
                self._rules.require_space_id(o, space_id),
                auto_approve=bool(o.get('auto_approve')) if 'auto_approve' in o else bool(auto_approve),
                ttl_minutes=int(o.get('ttl_minutes') if 'ttl_minutes' in o else ttl_minutes),
                max_uses=int(o.get('max_uses') if 'max_uses' in o else max_uses),
            )
        )

    def approve_join_request(
        self,
        opts: Any = None,
        space_id: str = '',
        device_key: str = '',
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dkey = str(o.get('device_key') or o.get('device_id') or device_key or '').strip()
        bhead = o.get('base_head_id') if 'base_head_id' in o else base_head_id
        return self._rules.run(
            lambda: self._coord.approve_join_request(
                self._rules.require_space_id(o, space_id),
                dkey,
                base_head_id=bhead,
            )
        )

    def reject_join_request(
        self,
        opts: Any = None,
        space_id: str = '',
        device_key: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dkey = str(o.get('device_key') or o.get('device_id') or device_key or '').strip()
        return self._rules.run(
            lambda: self._coord.reject_join_request(
                self._rules.require_space_id(o, space_id),
                dkey,
            )
        )

    def resend_join_request(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.resend_join_request(self._rules.require_space_id(o, space_id))
        )

    def request_device_add(
        self,
        opts: Any = None,
        space_id: str = '',
        device_key: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dkey = str(o.get('device_key') or device_key or '').strip()
        return self._rules.run(
            lambda: self._coord.request_device_add(
                self._rules.require_space_id(o, space_id),
                device_key=dkey,
            )
        )

    def set_space_admins(
        self,
        opts: Any = None,
        space_id: str = '',
        admins: Optional[List[Dict[str, Any]]] = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        adm_list = o.get('admins') if 'admins' in o else (admins or [])
        bhead = o.get('base_head_id') if 'base_head_id' in o else base_head_id
        return self._rules.run(
            lambda: self._coord.set_space_admins(
                self._rules.require_space_id(o, space_id),
                list(adm_list or []),
                base_head_id=bhead,
            )
        )

    def remove_device(
        self,
        opts: Any = None,
        space_id: str = '',
        device_key: str = '',
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dkey = str(o.get('device_key') or o.get('device_id') or device_key or '').strip()
        bhead = o.get('base_head_id') if 'base_head_id' in o else base_head_id
        return self._rules.run(
            lambda: self._coord.remove_device(
                self._rules.require_space_id(o, space_id),
                dkey,
                base_head_id=bhead,
            )
        )

    def rotate_space_subnet(
        self,
        opts: Any = None,
        space_id: str = '',
        subnet: Optional[str] = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        sub = o.get('subnet') if 'subnet' in o else subnet
        bhead = o.get('base_head_id') if 'base_head_id' in o else base_head_id
        return self._rules.run(
            lambda: self._coord.rotate_space_subnet(
                self._rules.require_space_id(o, space_id),
                subnet=sub,
                base_head_id=bhead,
            )
        )

    def update_space_meta(self, opts: Any = None, space_id: str = '', **kwargs: Any) -> Dict[str, Any]:
        o = {**kwargs, **self._rules.opts(opts)}
        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o, space_id)
            allowed = {}
            for k in (
                'announcement',
                'icon',
                'name',
                'hub_device_key',
                'lan_discovery_enabled',
                'base_head_id',
            ):
                if k in o:
                    allowed[k] = o[k]
            if 'lan_discovery_enabled' in allowed and not isinstance(allowed['lan_discovery_enabled'], bool):
                raise MeshError('bad_request', 'lan_discovery_enabled 必须是布尔值')
            return self._coord.update_space_meta(sid, **allowed)

        return self._rules.run(_act)

    def list_channels(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._chat.list_channels(self._rules.require_space_id(o))
        )

    def create_channel(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o)
            return self._chat.create_channel(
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
            return self._chat.update_channel(
                sid,
                channel_id=o.get('channel_id'),
                name=o.get('name') if 'name' in o else None,
                topic=o.get('topic') if 'topic' in o else None,
                archived=o.get('archived') if 'archived' in o else None,
                base_head_id=o.get('base_head_id'),
                kind=o.get('kind') if 'kind' in o else None,
            )

        return self._rules.run(_act)

    def leave_space(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.leave_space(self._rules.require_space_id(o, space_id))
        )

    def disband_space(
        self,
        opts: Any = None,
        space_id: str = '',
        expected_head_ids: Optional[List[str]] = None,
        selected_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        exp = o.get('expected_head_ids') if 'expected_head_ids' in o else expected_head_ids
        sel = o.get('selected_head_id') if 'selected_head_id' in o else selected_head_id
        return self._rules.run(
            lambda: self._coord.disband_space(
                self._rules.require_space_id(o, space_id),
                expected_head_ids=exp,
                selected_head_id=sel,
            )
        )

    def get_space_conflicts(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.get_space_conflicts(self._rules.require_space_id(o, space_id))
        )

    def resolve_space_conflict(
        self,
        opts: Any = None,
        space_id: str = '',
        keep_head_id: str = '',
        expected_head_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        keep = str(o.get('keep_head_id') if 'keep_head_id' in o else keep_head_id)
        exp = o.get('expected_head_ids') if 'expected_head_ids' in o else (expected_head_ids or [])
        return self._rules.run(
            lambda: self._coord.resolve_space_conflict(
                self._rules.require_space_id(o, space_id),
                keep_head_id=keep,
                expected_head_ids=list(exp or []),
            )
        )

    def get_space_history(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.get_space_history(self._rules.require_space_id(o, space_id))
        )

    def publish_service(
        self,
        opts: Any = None,
        space_id: str = '',
        name: str = '',
        port: int = 0,
        kind: str = 'other',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.publish_service(
                self._rules.require_space_id(o, space_id),
                name=str(o.get('name') if 'name' in o else name),
                port=int(o.get('port') if 'port' in o else port),
                kind=str(o.get('kind') if 'kind' in o else kind),
            )
        )

    def withdraw_service(
        self,
        opts: Any = None,
        space_id: str = '',
        service_id: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        svcid = str(o.get('service_id') if 'service_id' in o else service_id).strip()
        return self._rules.run(
            lambda: self._coord.withdraw_service(
                self._rules.require_space_id(o, space_id),
                svcid,
            )
        )

    def wait_changed(
        self,
        opts: Any = None,
        since_revision: Optional[int] = None,
        epoch: Optional[str] = None,
        timeout_s: float = 15.0,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        srev = o.get('since_revision') if 'since_revision' in o else since_revision
        ep = o.get('epoch') if 'epoch' in o else epoch
        t_out = float(o.get('timeout_s') if 'timeout_s' in o else timeout_s)
        return self._rules.run(
            lambda: self._coord.notifier.wait_changed(
                since_revision=int(srev) if srev is not None else None,
                epoch=str(ep) if ep is not None else None,
                timeout_s=t_out,
            )
        )
