"""多空间生命周期、两档邀请码、审批队列、DAG 冲突合并、在线服务与长轮询 API 组件。"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.chat_store import get_chat_store
from shell.groupmesh.coordinator import MeshCoordinator
from shell.groupmesh.profile_roles import get_profile_role_store


class SpaceApi:
    """暴露空间状态快照、成员与管理员治理、分叉合并、服务目录及 `wait_changed`。"""

    def __init__(self, coord: MeshCoordinator, rules: Any) -> None:
        self._coord = coord
        self._rules = rules
        self._chat = get_chat_store(coord)
        self._profiles = get_profile_role_store(coord)

    @staticmethod
    def _arg(o: Dict[str, Any], key: str, default: Any) -> Any:
        return o.get(key) if key in o else default

    def _sid(self, o: Dict[str, Any], space_id: str = '') -> str:
        return self._rules.require_space_id(o, space_id)

    def _decorate_summary(self, summary: Dict[str, Any], per_space: Dict[str, int]) -> None:
        sid = str(summary.get('id') or '')
        if not sid:
            return
        opted_in = getattr(self._coord, 'is_local_lan_opted_in', None)
        summary['unread_count'] = int(per_space.get(sid, 0))
        summary['lan_discovery_enabled'] = bool(summary.get('lan_discovery_enabled'))
        summary['local_lan_opt_in'] = bool(opted_in(sid)) if callable(opted_in) else False
        summary['lan_room_count'] = int(self._chat.space_summary_lan_room_count(sid))

    def _decorate_spaces_response(self, res: Dict[str, Any]) -> Dict[str, Any]:
        total, per_space = self._chat.unread_totals()
        spaces = res.get('spaces')
        for item in (spaces if isinstance(spaces, list) else []):
            if isinstance(item, dict):
                self._decorate_summary(item, per_space)
        active = res.get('space')
        if isinstance(active, dict):
            self._decorate_summary(active, per_space)
        res['unread_total'] = int(total)
        return res

    def _notify_changed(self) -> None:
        wake = getattr(self._coord, '_wake_sync_and_bump', None)
        if callable(wake):
            wake(reconcile_tun=False)
            return
        notifier = getattr(self._coord, 'notifier', None)
        if notifier is not None and hasattr(notifier, 'bump'):
            notifier.bump()

    def _store_obj(self) -> Any:
        return getattr(self._coord, 'store', None)

    def _local_account(self) -> Dict[str, Any]:
        get_account = getattr(self._coord, 'get_account', None)
        if callable(get_account):
            acct = get_account()
            if isinstance(acct, dict) and acct.get('account_pub'):
                return acct
        agent = getattr(self._coord, 'agent', None)
        if agent is not None and hasattr(agent, 'call_json'):
            ident = agent.call_json('crypto.get_public_identity')
            if isinstance(ident, dict):
                return ident
        return {}

    def _decorate_profile_status(self, res: Dict[str, Any], requested_sid: str) -> Dict[str, Any]:
        profiles = self._profiles.get_all_profiles()
        space = res.get('space')
        active_sid = str((space.get('id') if isinstance(space, dict) else '') or requested_sid or '')
        try:
            roles = self._profiles.list_space_roles(active_sid) if active_sid else []
        except Exception:
            roles = []
        res['profiles'] = profiles
        res['roles'] = roles
        acct = res.get('account')
        if isinstance(acct, dict):
            profile = profiles.get(str(acct.get('account_pub') or ''))
            if isinstance(profile, dict):
                display = str(profile.get('display_name') or '')
                acct['display_name'] = display
                acct['bio'] = str(profile.get('bio') or '')
                acct['avatar_sha256'] = str(profile.get('avatar_sha256') or '')
                acct['banner_sha256'] = str(profile.get('banner_sha256') or '')
                if display:
                    acct['name'] = display
        roster = res.get('roster')
        if roster is None and active_sid:
            store = self._store_obj()
            if store is not None:
                try:
                    roster = store.load_space_snapshot(active_sid).get('effective_roster')
                except Exception:
                    roster = None
        if isinstance(roster, dict):
            roster = copy.deepcopy(roster)
            for member in (roster.get('members') or []):
                if not isinstance(member, dict):
                    continue
                profile = profiles.get(str(member.get('account_pub') or ''))
                if isinstance(profile, dict):
                    display = str(profile.get('display_name') or '')
                    if display:
                        member['name'] = display
                    member['display_name'] = display or str(member.get('name') or '')
            res['roster'] = roster
        return res

    def get_status(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        sid = str(o.get('space_id') or space_id or '').strip()

        def _act() -> Dict[str, Any]:
            res = self._decorate_spaces_response(self._coord.get_status(space_id=sid))
            return self._decorate_profile_status(res, sid)

        return self._rules.run(_act)

    def list_spaces(self, _opts: Any = None) -> Dict[str, Any]:
        return self._rules.run(lambda: self._decorate_spaces_response(self._coord.list_spaces()))

    def update_profile(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            account_pub = str(self._local_account().get('account_pub') or '')
            if not account_pub:
                raise MeshError('not_initialized', '尚未初始化账号')
            profile = self._profiles.update_profile(
                account_pub, self._arg(o, 'display_name', None), self._arg(o, 'bio', None),
                self._arg(o, 'avatar_b64', None), self._arg(o, 'avatar_mime', None),
                self._arg(o, 'banner_b64', None), self._arg(o, 'banner_mime', None),
            )
            if o.get('display_name') is not None:
                store = self._store_obj()
                if store is not None:
                    meta = store.load_account_meta()
                    if isinstance(meta, dict):
                        meta['name'] = profile['display_name']
                        store.save_account_meta(meta)
            self._notify_changed()
            return {**profile, 'success': True, 'profile': profile}

        return self._rules.run(_act)

    def _get_profile_media(self, kind: str, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        field = f'{kind}_sha256'
        sha = o.get(field) if field in o else o.get('sha256')
        acct = str(self._local_account().get('account_pub') or '')
        return self._rules.run(lambda: self._profiles.get_profile_media(kind, sha, acct))

    def get_avatar(self, opts: Any = None) -> Dict[str, Any]:
        return self._get_profile_media('avatar', opts)

    def get_banner(self, opts: Any = None) -> Dict[str, Any]:
        return self._get_profile_media('banner', opts)

    def list_space_roles(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            self._profiles.require_space_member(str(self._local_account().get('account_pub') or ''), sid)
            return {'success': True, 'space_id': sid, 'roles': self._profiles.list_space_roles(sid)}

        return self._rules.run(_act)

    def upsert_space_role(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            self._profiles.require_space_admin(str(self._local_account().get('account_pub') or ''), sid)
            role = self._profiles.upsert_space_role(
                sid, o.get('role_id'), o.get('name'), o.get('color'), o.get('icon'), o.get('position')
            )
            self._notify_changed()
            return {**role, 'success': True, 'role': role, 'roles': self._profiles.list_space_roles(sid)}

        return self._rules.run(_act)

    def delete_space_role(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            self._profiles.require_space_admin(str(self._local_account().get('account_pub') or ''), sid)
            res = self._profiles.delete_space_role(sid, o.get('role_id'))
            self._notify_changed()
            res['space_id'] = sid
            res['roles'] = self._profiles.list_space_roles(sid)
            return res

        return self._rules.run(_act)

    def set_member_roles(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._sid(o)
            self._profiles.require_space_admin(str(self._local_account().get('account_pub') or ''), sid)
            res = self._profiles.set_member_roles(sid, o.get('account_pub'), o.get('role_ids'))
            self._notify_changed()
            res['space_id'] = sid
            res['roles'] = self._profiles.list_space_roles(sid)
            return res

        return self._rules.run(_act)

    def create_space(
        self, opts: Any = None, name: str = '', icon: str = '',
        subnet: Optional[str] = None, admins: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._coord.create_space(
            name=str(self._arg(o, 'name', name)), icon=str(self._arg(o, 'icon', icon)),
            subnet=self._arg(o, 'subnet', subnet), admins=self._arg(o, 'admins', admins),
        ))

    def join_space(self, opts: Any = None, invite: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        code = str(self._arg(o, 'invite', invite))
        return self._rules.run(lambda: self._coord.join_space(code))

    def get_invite(
        self, opts: Any = None, space_id: str = '',
        auto_approve: bool = False, ttl_minutes: int = 60, max_uses: int = 8,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        a = self._arg
        return self._rules.run(lambda: self._coord.get_invite(
            self._sid(o, space_id), auto_approve=bool(a(o, 'auto_approve', auto_approve)),
            ttl_minutes=int(a(o, 'ttl_minutes', ttl_minutes)), max_uses=int(a(o, 'max_uses', max_uses)),
        ))

    def approve_join_request(
        self, opts: Any = None, space_id: str = '',
        device_key: str = '', base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dkey = str(o.get('device_key') or o.get('device_id') or device_key or '').strip()
        return self._rules.run(lambda: self._coord.approve_join_request(
            self._sid(o, space_id), dkey, base_head_id=self._arg(o, 'base_head_id', base_head_id),
        ))

    def reject_join_request(self, opts: Any = None, space_id: str = '', device_key: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dkey = str(o.get('device_key') or o.get('device_id') or device_key or '').strip()
        return self._rules.run(lambda: self._coord.reject_join_request(self._sid(o, space_id), dkey))

    def resend_join_request(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._coord.resend_join_request(self._sid(o, space_id)))

    def request_device_add(self, opts: Any = None, space_id: str = '', device_key: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dkey = str(o.get('device_key') or device_key or '').strip()
        return self._rules.run(lambda: self._coord.request_device_add(self._sid(o, space_id), device_key=dkey))

    def set_space_admins(
        self, opts: Any = None, space_id: str = '',
        admins: Optional[List[Dict[str, Any]]] = None, base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        adm_list = self._arg(o, 'admins', admins or [])
        return self._rules.run(lambda: self._coord.set_space_admins(
            self._sid(o, space_id), list(adm_list or []),
            base_head_id=self._arg(o, 'base_head_id', base_head_id),
        ))

    def remove_device(
        self, opts: Any = None, space_id: str = '',
        device_key: str = '', base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dkey = str(o.get('device_key') or o.get('device_id') or device_key or '').strip()
        return self._rules.run(lambda: self._coord.remove_device(
            self._sid(o, space_id), dkey, base_head_id=self._arg(o, 'base_head_id', base_head_id),
        ))

    def rotate_space_subnet(
        self, opts: Any = None, space_id: str = '',
        subnet: Optional[str] = None, base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._coord.rotate_space_subnet(
            self._sid(o, space_id), subnet=self._arg(o, 'subnet', subnet),
            base_head_id=self._arg(o, 'base_head_id', base_head_id),
        ))

    def update_space_meta(self, opts: Any = None, space_id: str = '', **kwargs: Any) -> Dict[str, Any]:
        o = {**kwargs, **self._rules.opts(opts)}

        def _act() -> Dict[str, Any]:
            sid = self._sid(o, space_id)
            keys = ('announcement', 'icon', 'name', 'hub_device_key', 'lan_discovery_enabled', 'base_head_id')
            allowed = {k: o[k] for k in keys if k in o}
            if 'lan_discovery_enabled' in allowed and not isinstance(allowed['lan_discovery_enabled'], bool):
                raise MeshError('bad_request', 'lan_discovery_enabled 必须是布尔值')
            return self._coord.update_space_meta(sid, **allowed)

        return self._rules.run(_act)

    def list_channels(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._chat.list_channels(self._sid(o)))

    def create_channel(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._chat.create_channel(
            self._sid(o), name=o.get('name'), topic=self._arg(o, 'topic', ''),
            channel_id=o.get('channel_id'), base_head_id=o.get('base_head_id'),
        ))

    def update_channel(self, opts: Any = None) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._chat.update_channel(
            self._sid(o), channel_id=o.get('channel_id'),
            name=o.get('name') if 'name' in o else None,
            topic=o.get('topic') if 'topic' in o else None,
            archived=o.get('archived') if 'archived' in o else None,
            base_head_id=o.get('base_head_id'), kind=o.get('kind') if 'kind' in o else None,
        ))

    def leave_space(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._coord.leave_space(self._sid(o, space_id)))

    def disband_space(
        self, opts: Any = None, space_id: str = '',
        expected_head_ids: Optional[List[str]] = None, selected_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._coord.disband_space(
            self._sid(o, space_id),
            expected_head_ids=self._arg(o, 'expected_head_ids', expected_head_ids),
            selected_head_id=self._arg(o, 'selected_head_id', selected_head_id),
        ))

    def get_space_conflicts(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._coord.get_space_conflicts(self._sid(o, space_id)))

    def resolve_space_conflict(
        self, opts: Any = None, space_id: str = '',
        keep_head_id: str = '', expected_head_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        exp = self._arg(o, 'expected_head_ids', expected_head_ids or [])
        return self._rules.run(lambda: self._coord.resolve_space_conflict(
            self._sid(o, space_id), keep_head_id=str(self._arg(o, 'keep_head_id', keep_head_id)),
            expected_head_ids=list(exp or []),
        ))

    def get_space_history(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._coord.get_space_history(self._sid(o, space_id)))

    def publish_service(
        self, opts: Any = None, space_id: str = '',
        name: str = '', port: int = 0, kind: str = 'other',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(lambda: self._coord.publish_service(
            self._sid(o, space_id), name=str(self._arg(o, 'name', name)),
            port=int(self._arg(o, 'port', port)), kind=str(self._arg(o, 'kind', kind)),
        ))

    def withdraw_service(self, opts: Any = None, space_id: str = '', service_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        svcid = str(self._arg(o, 'service_id', service_id)).strip()
        return self._rules.run(lambda: self._coord.withdraw_service(self._sid(o, space_id), svcid))

    def wait_changed(
        self, opts: Any = None, since_revision: Optional[int] = None,
        epoch: Optional[str] = None, timeout_s: float = 15.0,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        srev = self._arg(o, 'since_revision', since_revision)
        ep = self._arg(o, 'epoch', epoch)
        t_out = float(self._arg(o, 'timeout_s', timeout_s))
        return self._rules.run(lambda: self._coord.notifier.wait_changed(
            since_revision=int(srev) if srev is not None else None,
            epoch=str(ep) if ep is not None else None, timeout_s=t_out,
        ))
