"""group-mesh v2 插件端到端契约测试：账号配对确认、恢复包、未入册 P2P 白名单、服务目录与无秘密 TunnelPlan。"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend.settings_store import SettingsStore
from shell.groupmesh.agent_bridge import find_agent_binary

_HAS_AGENT = find_agent_binary() is not None

EXPECTED_V2_APIS = {
    'get_status',
    'list_spaces',
    'create_account',
    'get_account',
    'export_recovery_code',
    'export_recovery_kit',
    'import_recovery_code',
    'import_recovery_kit',
    'create_pair_code',
    'cancel_pair_code',
    'pair_device',
    'list_pair_requests',
    'confirm_pair_request',
    'reject_pair_request',
    'list_devices',
    'create_space',
    'join_space',
    'get_invite',
    'approve_join_request',
    'reject_join_request',
    'resend_join_request',
    'request_device_add',
    'list_space_roles',
    'upsert_space_role',
    'delete_space_role',
    'set_member_roles',
    'add_member_role',
    'remove_member',
    'remove_device',
    'rotate_space_subnet',
    'update_space_meta',
    'leave_space',
    'disband_space',
    'get_space_conflicts',
    'resolve_space_conflict',
    'get_space_history',
    'set_space_tun',
    'get_tun_status',
    'install_tun_service',
    'uninstall_tun_service',
    'publish_service',
    'withdraw_service',
    'wait_changed',
    'get_self_activity',
    'get_settings',
    'save_settings',
    'add_share',
    'remove_share',
    'refresh_share_roots',
    'list_peers',
    'list_remote',
    'download_remote',
    'upload_remote',
    'upload_status',
    'cancel_upload',
    'materialize_remote',
    'mirror_share',
    'remote_cache',
    'clear_remote_cache',
}


def _load_plugin_class():
    manifest_path = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    entry = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'backend' / 'main.py'
    spec = importlib.util.spec_from_file_location('test_v2_group_mesh_main', str(entry))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.GroupMeshPlugin, manifest


@unittest.skipUnless(_HAS_AGENT, '需要已构建的 cubby-mesh-agent 原生二进制')
class GroupMeshV2PluginTests(unittest.TestCase):
    """插件完整 API 表面、多设备配对确认、Argon2id 恢复包、非成员白名单与无秘密 TunnelPlan。"""

    def setUp(self) -> None:
        self._root = Path(tempfile.mkdtemp(prefix='cubby-gm-v2-plugin-'))
        self.addCleanup(shutil.rmtree, self._root, True)
        self._cls, self._manifest = _load_plugin_class()

    def _boot_plugin(self, label: str, *, create_legacy: bool = False):
        inst_root = self._root / label
        data_root = inst_root / 'data'
        cfg_root = inst_root / '.config' / 'plugins'
        data_root.mkdir(parents=True, exist_ok=True)
        cfg_root.mkdir(parents=True, exist_ok=True)
        if create_legacy:
            legacy = data_root / 'group-mesh' / 'identity'
            legacy.mkdir(parents=True, exist_ok=True)
            (legacy / 'legacy-v1.json').write_text('{"v1":true}', encoding='utf-8')

        initial_settings = {'bind': '127.0.0.1', 'port': 0, 'sync_interval_seconds': 60}
        (cfg_root / 'group-mesh.json').write_text(
            json.dumps(initial_settings, ensure_ascii=False),
            encoding='utf-8',
        )
        store = SettingsStore(str(cfg_root))
        plugin = self._cls(
            manifest=self._manifest,
            config={'directories': {'data_root': str(data_root)}},
        )
        plugin._settings_store = store
        plugin._resolved_config = dict(initial_settings)
        plugin.on_load()
        self.addCleanup(plugin.on_unload)
        return plugin

    def test_api_table_legacy_isolation_and_protected_paths(self) -> None:
        plugin = self._boot_plugin('legacy_check', create_legacy=True)
        apis = plugin.register_api()
        missing = EXPECTED_V2_APIS - set(apis.keys())
        self.assertEqual(missing, set(), f'缺少规范性 API: {missing}')

        st = apis['get_status']()
        self.assertTrue(st['success'])
        self.assertFalse(st['account']['initialized'])
        self.assertTrue(st['legacy_unused'])
        # 旧 identity/ 目录保持原位不动，且与新 account/ 一并受保护
        legacy_file = plugin.get_data_root() / 'identity' / 'legacy-v1.json'
        self.assertTrue(legacy_file.is_file())
        protected = {p.resolve() for p in plugin.get_protected_paths()}
        self.assertIn((plugin.get_data_root() / 'identity').resolve(), protected)
        self.assertIn((plugin.get_data_root() / 'account').resolve(), protected)

    def test_activity_custom_labels_follow_source_app(self) -> None:
        plugin = self._boot_plugin('activity_labels')
        api = plugin.register_api()
        dsh = 'app:d:\\demo\\dsh.exe'
        self.assertTrue(api['save_settings']({'activity_source': dsh, 'activity_custom_text': '正在填写提示词'})['success'])
        self.assertEqual(api['get_settings']()['activity_custom_text'], '正在填写提示词')
        # 切到别的来源：旧文案不会带过去
        self.assertTrue(api['save_settings']({'activity_source': 'music:qqmusic.exe', 'activity_custom_text': '正在填写提示词'})['success'])
        self.assertEqual(api['get_settings']()['activity_custom_text'], '')
        # 换回原来源：它自己的文案自动恢复
        self.assertTrue(api['save_settings']({'activity_source': dsh, 'activity_custom_text': ''})['success'])
        self.assertEqual(api['get_settings']()['activity_custom_text'], '正在填写提示词')
        # 在同一来源下改成新文案
        self.assertTrue(api['save_settings']({'activity_source': dsh, 'activity_custom_text': '正在写代码'})['success'])
        self.assertEqual(api['get_settings']()['activity_custom_text'], '正在写代码')
        # 清空：恢复默认文案
        self.assertTrue(api['save_settings']({'activity_source': dsh, 'activity_custom_text': ''})['success'])
        self.assertEqual(api['get_settings']()['activity_custom_text'], '')
        # 弹窗里清空旧来源模板后直接切换并保存：删除与新来源模板在同一次保存里落盘
        self.assertTrue(api['save_settings']({'activity_source': dsh, 'activity_custom_text': '正在写代码'})['success'])
        self.assertTrue(api['save_settings']({'activity_source': 'music:qqmusic.exe', 'activity_custom_text': '正在优雅地听{name}'})['success'])
        res = api['save_settings']({
            'activity_source': 'music:qqmusic.exe',
            'activity_custom_text': '正在优雅地听{name}',
            '__option_drafts': {'activity_source': {dsh: {'activity_custom_text': ''}}},
        })
        self.assertTrue(res['success'])
        formats = plugin.setting('activity_formats') or {}
        self.assertNotIn(dsh, formats)
        self.assertEqual(formats.get('music:qqmusic.exe'), '正在优雅地听{name}')

    def test_device_pairing_confirmation_and_personal_space_auto_enrollment(self) -> None:
        primary = self._boot_plugin('primary')
        sub = self._boot_plugin('subordinate')
        p_api = primary.register_api()
        s_api = sub.register_api()

        c_res = p_api['create_account']({'name': 'Alice', 'device_name': 'Alice-Desktop'})
        self.assertTrue(c_res['success'], c_res)
        personal_sid = c_res['personal_space_id']

        offer = p_api['create_pair_code']()
        self.assertTrue(offer['success'], offer)
        pair_code = offer['pair_code']
        offer_id = offer['offer_id']

        pair_outcome: Dict[str, Any] = {}

        def run_sub_pair() -> None:
            pair_outcome['res'] = s_api['pair_device'](
                {'pair_code': pair_code, 'device_name': 'Alice-Laptop'}
            )

        t = threading.Thread(target=run_sub_pair, daemon=True)
        t.start()

        # 等待主设备收到待确认配对请求
        deadline = time.monotonic() + 10.0
        pending_req = None
        while time.monotonic() < deadline:
            reqs = p_api['list_pair_requests']().get('requests') or []
            if reqs and reqs[0].get('state') == 'pending':
                pending_req = reqs[0]
                break
            time.sleep(0.05)
        self.assertIsNotNone(pending_req, '主设备未收到待确认的 cubby.pair-auth/1 请求')
        assert pending_req is not None
        self.assertEqual(pending_req['device_name'], 'Alice-Laptop')
        self.assertEqual(len(pending_req['device_key_fp']), 64)

        # 未传 accept=True 必须返回 confirmation_required
        unconfirmed = p_api['confirm_pair_request']({'offer_id': offer_id, 'accept': False})
        self.assertFalse(unconfirmed['success'])
        self.assertEqual(unconfirmed['code'], 'confirmation_required')

        # 确认后签发 subordinate DeviceCert，并自动入册「我的设备」空间
        confirmed = p_api['confirm_pair_request']({'offer_id': offer_id, 'accept': True})
        self.assertTrue(confirmed['success'], confirmed)
        self.assertEqual(confirmed['personal_space_id'], personal_sid)

        t.join(timeout=10.0)
        self.assertTrue(pair_outcome.get('res', {}).get('success'), pair_outcome)

        sub_status = s_api['get_status']({'space_id': personal_sid})
        self.assertTrue(sub_status['account']['initialized'])
        self.assertFalse(sub_status['account']['primary'])
        self.assertEqual(sub_status['account']['role'], 'subordinate')
        self.assertEqual(sub_status['space']['id'], personal_sid)
        self.assertEqual(sub_status['space']['device_count'], 2)

        # 同账号设备自动加入主设备之后新建的空间
        created = p_api['create_space']({
            'name': '同账号自动加入空间',
            'subnet': '10.166.8.0/24',
        })
        self.assertTrue(created['success'], created)
        created_sid = created['space_id']
        deadline = time.monotonic() + 8.0
        joined_status = None
        while time.monotonic() < deadline:
            status_now = s_api['get_status']({'space_id': created_sid})
            if status_now.get('success') and status_now.get('space'):
                joined_status = status_now
                break
            time.sleep(0.05)
        self.assertIsNotNone(joined_status, '从属设备未自动同步主设备新建的空间')
        assert joined_status is not None
        self.assertEqual(joined_status['space']['id'], created_sid)
        self.assertEqual(joined_status['space']['device_count'], 2)
        self.assertIn(
            'Alice-Laptop',
            [
                dev.get('device_name')
                for member in joined_status['roster']['members']
                for dev in member.get('devices') or []
            ],
        )

        # 旧配对数据没有保存主设备端点时，从已同步空间反查并周期拉取新空间
        legacy_meta = sub.coord.store.load_account_meta()
        legacy_meta.pop('primary_endpoints', None)
        sub.coord.store.save_account_meta(legacy_meta)
        fallback_created = primary.coord.store.create_space(
            name='旧配对回退拉取空间',
            subnet='10.166.9.0/24',
        )
        fallback_sid = fallback_created['space_id']
        sub.coord.sync_once()
        fallback_status = s_api['get_status']({'space_id': fallback_sid})
        self.assertTrue(fallback_status.get('success'), fallback_status)
        self.assertEqual((fallback_status.get('space') or {}).get('id'), fallback_sid)

        # 从属设备不允许导出恢复包
        denied_exp = s_api['export_recovery_code']({'confirm': True})
        self.assertFalse(denied_exp['success'])
        self.assertEqual(denied_exp['code'], 'owner_primary_required')

    def test_recovery_kit_argon2id_validation_and_owned_space_restore(self) -> None:
        owner = self._boot_plugin('rec_owner')
        member = self._boot_plugin('rec_member')
        o_api = owner.register_api()
        m_api = member.register_api()

        o_acct = o_api['create_account']({'name': 'OwnerRec'})['account']
        m_api['create_account']({'name': 'MemberKeeper'})

        sp = o_api['create_space']({'name': '持久化空间', 'subnet': '100.95.1.0/24'})
        sid = sp['space_id']
        inv = o_api['get_invite']({'space_id': sid, 'auto_approve': True})['invite']
        self.assertTrue(m_api['join_space']({'invite': inv})['success'])
        # 让 Owner 同步到 Member 的在线注册端点（供恢复包写入 owned_space_locators）
        owner.coord.sync_once()

        # 口令少于 12 字符 -> bad_request；未确认 -> confirmation_required
        self.assertEqual(
            o_api['export_recovery_kit']({'confirm': False, 'passphrase': 'correct-horse-battery'})['code'],
            'confirmation_required',
        )
        self.assertEqual(
            o_api['export_recovery_kit']({'confirm': True, 'passphrase': 'short'})['code'],
            'bad_request',
        )

        kit_res = o_api['export_recovery_kit'](
            {'confirm': True, 'passphrase': 'correct-horse-battery-staple'}
        )
        self.assertTrue(kit_res['success'], kit_res)
        kit = kit_res['kit']

        # 新机器恢复：错误口令返回 bad_recovery_code；正确口令恢复原 account_pub 并拉回自有空间
        fresh = self._boot_plugin('rec_fresh')
        f_api = fresh.register_api()
        wrong = f_api['import_recovery_kit']({'kit': kit, 'passphrase': 'wrong-passphrase-12345'})
        self.assertFalse(wrong['success'])
        self.assertEqual(wrong['code'], 'bad_recovery_code')

        restored = f_api['import_recovery_kit'](
            {
                'kit': kit,
                'passphrase': 'correct-horse-battery-staple',
                'device_name': 'Recovered-PC',
            }
        )
        self.assertTrue(restored['success'], restored)
        self.assertEqual(restored['account']['account_pub'], o_acct['account_pub'])
        self.assertTrue(restored['account']['primary'])
        self.assertIn(sid, restored['recovered_spaces'])

    def test_non_member_p2p_whitelist_tier1_approval_services_and_secret_free_tunnel_plan(self) -> None:
        owner = self._boot_plugin('wl_owner')
        outsider = self._boot_plugin('wl_outsider')
        o_api = owner.register_api()
        x_api = outsider.register_api()

        o_api['create_account']({'name': 'HostOwner'})
        x_acct = x_api['create_account']({'name': 'Applicant'})['account']

        sp = o_api['create_space']({'name': '联机房', 'subnet': '10.166.7.0/24'})
        sid = sp['space_id']
        share_dir = self._root / 'host_shared'
        share_dir.mkdir()
        (share_dir / 'secret.txt').write_text('group-only', encoding='utf-8')
        self.assertTrue(
            o_api['add_share']({'space_id': sid, 'share_id': 'docs', 'path': str(share_dir)})['success']
        )

        # 未入册对端即使通过 X25519MLKEM768 + cubby.auth/1，直接调用 file.list_shares 也必须被白名单拒绝
        owner_ep = owner.coord.local_endpoints()[0]
        outer, _ = outsider.coord.agent.call(
            'net.rpc_call',
            {
                'endpoint': [owner_ep[0], owner_ep[1]],
                'space_id': sid,
                'op': 'file.list_shares',
                'params': {},
            },
        )
        self.assertFalse(outer['response']['success'])
        self.assertEqual(outer['response']['code'], 'forbidden_writer_device')

        # DeviceRegistration 不得泄漏共享目录名称（仅含 share_epoch 与 wg_port）
        regs = owner.coord.store.load_registrations(sid)
        owner_reg = next(iter(regs.values()))
        self.assertEqual(owner_reg['share_epoch'], 1)
        self.assertEqual(owner_reg['wg_port'], 51820)
        self.assertNotIn('docs', json.dumps(owner_reg))

        # 普通短邀请（Tier 1）：入团进入 pending -> 群主审批 -> 自动推送收敛为 in_roster
        short_inv = o_api['get_invite']({'space_id': sid, 'auto_approve': False})['invite']
        joined = x_api['join_space']({'invite': short_inv})
        self.assertTrue(joined['success'], joined)
        self.assertEqual(joined['join']['state'], 'pending')

        st_owner = o_api['get_status']({'space_id': sid})
        self.assertEqual(len(st_owner['pending_requests']), 1)
        approved = o_api['approve_join_request'](
            {'space_id': sid, 'device_key': x_acct['device_key']}
        )
        self.assertTrue(approved['success'], approved)

        st_applicant = x_api['get_status']({'space_id': sid})
        self.assertEqual(st_applicant['join']['state'], 'in_roster')
        self.assertEqual(st_applicant['space']['role'], 'member')

        # 在线服务发布与撤回
        svc_res = o_api['publish_service'](
            {'space_id': sid, 'name': 'Terraria 联机', 'port': 7777, 'kind': 'game'}
        )
        self.assertTrue(svc_res['success'], svc_res)
        svc = svc_res['service']
        self.assertEqual(svc['host'], '10.166.7.1')
        self.assertEqual(svc['vip'], '10.166.7.1')
        self.assertEqual(len(o_api['get_status']({'space_id': sid})['services']), 1)
        self.assertTrue(
            o_api['withdraw_service']({'space_id': sid, 'service_id': svc['id']})['success']
        )
        self.assertEqual(len(o_api['get_status']({'space_id': sid})['services']), 0)

        # 无秘密 TunnelPlan 校验：未开启任何空间 TUN 时输出空 virtual_spaces；开启后仍不含任何私钥或 PSK
        empty_plan = owner.coord.compile_tunnel_plan()
        self.assertEqual(empty_plan['virtual_spaces'], [])
        self.assertEqual(empty_plan['peers'], [])

        owner.coord.store.save_space_meta(sid, {'icon': '', 'tun_desired': True})
        active_plan = owner.coord.compile_tunnel_plan()
        plan_json = json.dumps(active_plan)
        self.assertEqual(len(active_plan['virtual_spaces']), 1)
        self.assertEqual(active_plan['virtual_spaces'][0]['local_vip'], '10.166.7.1')
        self.assertEqual(len(active_plan['peers']), 1)
        self.assertNotIn('private_key', plan_json)
        self.assertNotIn('preshared_key', plan_json)


if __name__ == '__main__':
    unittest.main()
