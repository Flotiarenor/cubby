"""个人账号、一次性配对发证（含主设备确认队列）与恢复包 API 组件。"""

from __future__ import annotations

from typing import Any, Dict

from shell.groupmesh.coordinator import MeshCoordinator


class AccountApi:
    """暴露账号初始化、多设备配对确认与 Argon2id 恢复包接口。"""

    def __init__(self, coord: MeshCoordinator, rules: Any) -> None:
        self._coord = coord
        self._rules = rules

    def create_account(
        self,
        opts: Any = None,
        name: str = '',
        device_name: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.create_account(
                name=str(o.get('name') if 'name' in o else name),
                device_name=str(o.get('device_name') if 'device_name' in o else device_name),
            )
        )

    def get_account(self, _opts: Any = None) -> Dict[str, Any]:
        return self._rules.run(lambda: {'success': True, 'account': self._coord.get_account()})

    def export_recovery_code(self, opts: Any = None, confirm: bool = False) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        confirmed = bool(o.get('confirm')) if 'confirm' in o else bool(confirm)
        return self._rules.run(lambda: self._coord.export_recovery_code(confirm=confirmed))

    def export_recovery_kit(
        self,
        opts: Any = None,
        confirm: bool = False,
        passphrase: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        confirmed = bool(o.get('confirm')) if 'confirm' in o else bool(confirm)
        pw = str(o.get('passphrase') if 'passphrase' in o else passphrase)
        return self._rules.run(
            lambda: self._coord.export_recovery_kit(confirm=confirmed, passphrase=pw)
        )

    def import_recovery_code(
        self,
        opts: Any = None,
        recovery_code: str = '',
        device_name: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        code = str(o.get('recovery_code') if 'recovery_code' in o else recovery_code)
        dname = str(o.get('device_name') if 'device_name' in o else device_name)
        return self._rules.run(
            lambda: self._coord.import_recovery_code(recovery_code=code, device_name=dname)
        )

    def import_recovery_kit(
        self,
        opts: Any = None,
        kit: Any = None,
        passphrase: str = '',
        device_name: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        kit_val = o.get('kit') if 'kit' in o else kit
        pw = str(o.get('passphrase') if 'passphrase' in o else passphrase)
        dname = str(o.get('device_name') if 'device_name' in o else device_name)
        return self._rules.run(
            lambda: self._coord.import_recovery_kit(kit=kit_val, passphrase=pw, device_name=dname)
        )

    def create_pair_code(self, _opts: Any = None) -> Dict[str, Any]:
        return self._rules.run(self._coord.create_pair_code)

    def cancel_pair_code(self, opts: Any = None, pair_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        pid = str(o.get('pair_id') or o.get('offer_id') or pair_id or '').strip()
        return self._rules.run(lambda: self._coord.cancel_pair_code(pid))

    def pair_device(
        self,
        opts: Any = None,
        pair_code: str = '',
        device_name: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        code = str(o.get('pair_code') if 'pair_code' in o else pair_code)
        dname = str(o.get('device_name') if 'device_name' in o else device_name)
        return self._rules.run(
            lambda: self._coord.pair_device(pair_code=code, device_name=dname)
        )

    def list_pair_requests(self, _opts: Any = None) -> Dict[str, Any]:
        return self._rules.run(self._coord.list_pair_requests)

    def confirm_pair_request(
        self,
        opts: Any = None,
        offer_id: str = '',
        accept: bool = False,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        oid = str(o.get('offer_id') or offer_id or '').strip()
        acc = bool(o.get('accept')) if 'accept' in o else bool(accept)
        return self._rules.run(
            lambda: self._coord.confirm_pair_request(offer_id=oid, accept=acc)
        )

    def reject_pair_request(self, opts: Any = None, offer_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        oid = str(o.get('offer_id') or offer_id or '').strip()
        return self._rules.run(lambda: self._coord.reject_pair_request(offer_id=oid))

    def list_devices(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        sid = str(o.get('space_id') or space_id or '').strip()
        return self._rules.run(lambda: self._coord.list_devices(space_id=sid))
