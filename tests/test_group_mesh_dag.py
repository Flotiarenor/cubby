"""group-mesh v2 多空间 DAG、三级多私网地址池、LCA 冲突投影、WAL 免审对账与长轮询测试。"""

from __future__ import annotations

import copy
import ipaddress
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.groupmesh.agent_bridge import AgentBridge, MeshError, find_agent_binary
from shell.groupmesh.change_notifier import ChangeNotifier
from shell.groupmesh.coordinator import _ordered_endpoints
from shell.groupmesh.space_dag import (
    TIER1_INVITE_MAX_BYTES,
    TIER2_INVITE_MAX_BYTES,
    SpaceStore,
    _all_devices_map,
    atomic_write_json,
    read_json_or,
)
from shell.groupmesh.subnet_pool import (
    allocate_next_vip,
    pick_free_subnet,
    reassign_members_vips,
    validate_virtual_subnet,
)

_HAS_AGENT = find_agent_binary() is not None


class SubnetPoolTests(unittest.TestCase):
    """三级多私网地址池选段、192.168 排除与 VIP 分配/轮换。"""

    def test_validates_three_legal_pools_and_rejects_192_168(self) -> None:
        self.assertEqual(str(validate_virtual_subnet('100.88.12.0/24')), '100.88.12.0/24')
        self.assertEqual(str(validate_virtual_subnet('10.200.5.0/24')), '10.200.5.0/24')
        self.assertEqual(str(validate_virtual_subnet('172.26.9.0/24')), '172.26.9.0/24')

        for illegal in ('192.168.1.0/24', '100.64.0.0/16', '127.0.0.0/24', '10.0.0.5/24'):
            with self.assertRaises(MeshError) as ctx:
                validate_virtual_subnet(illegal)
            self.assertEqual(ctx.exception.code, 'bad_request')

    def test_three_tier_cold_first_fallback_avoids_os_route_conflicts(self) -> None:
        sid = 'a' * 32
        # 无冲突时默认落在第 1 级 100.64.0.0/10
        s1 = ipaddress.IPv4Network(pick_free_subnet(sid, 0, [], os_networks=[]))
        self.assertTrue(s1.subnet_of(ipaddress.IPv4Network('100.64.0.0/10')))

        # 本机存在 Tailscale / 运营商 CGNAT 100.64.0.0/10 宽路由时自动切入第 2 级 10.128.0.0/9
        tailscale_routes = [ipaddress.IPv4Network('100.64.0.0/10')]
        s2 = ipaddress.IPv4Network(pick_free_subnet(sid, 0, [], os_networks=tailscale_routes))
        self.assertTrue(s2.subnet_of(ipaddress.IPv4Network('10.128.0.0/9')))

        # 第 1、2 级均被宽路由占用时自动落入第 3 级 172.24.0.0/13（避开 Docker 172.17..23）
        heavy_routes = [
            ipaddress.IPv4Network('100.64.0.0/10'),
            ipaddress.IPv4Network('10.0.0.0/8'),
            ipaddress.IPv4Network('172.17.0.0/16'),
        ]
        s3 = ipaddress.IPv4Network(pick_free_subnet(sid, 0, [], os_networks=heavy_routes))
        self.assertTrue(s3.subnet_of(ipaddress.IPv4Network('172.24.0.0/13')))

        # 全部候选池均被覆盖时返回 prefix_conflict
        all_blocked = [
            ipaddress.IPv4Network('100.64.0.0/10'),
            ipaddress.IPv4Network('10.0.0.0/8'),
            ipaddress.IPv4Network('172.16.0.0/12'),
        ]
        with self.assertRaises(MeshError) as ctx:
            pick_free_subnet(sid, 0, [], os_networks=all_blocked)
        self.assertEqual(ctx.exception.code, 'prefix_conflict')

    def test_vip_allocation_and_subnet_rotation_reassignment(self) -> None:
        vip1 = allocate_next_vip('10.140.8.0/24', [])
        vip2 = allocate_next_vip('10.140.8.0/24', [vip1])
        self.assertEqual((vip1, vip2), ('10.140.8.1', '10.140.8.2'))

        members = [
            {'account_pub': 'acct1', 'devices': [{'device_key': 'd1', 'vip': '100.70.1.1'}]},
            {'account_pub': 'acct2', 'devices': [{'device_key': 'd2', 'vip': '100.70.1.2'}]},
        ]
        rotated = reassign_members_vips(members, '172.28.4.0/24')
        self.assertEqual(rotated[0]['devices'][0]['vip'], '172.28.4.1')
        self.assertEqual(rotated[1]['devices'][0]['vip'], '172.28.4.2')


class ChangeNotifierTests(unittest.TestCase):
    """实例级单调版本号长轮询与 64 等待者上限。"""

    def test_wait_changed_wakes_on_bump_and_enforces_waiter_limit(self) -> None:
        notifier = ChangeNotifier(max_waiters=2)
        initial = notifier.wait_changed(since_revision=None, timeout_s=0.0)
        self.assertTrue(initial['changed'])
        rev = initial['revision']
        epoch = initial['epoch']

        # 无变化且 timeout=0 立即返回 changed=False
        same = notifier.wait_changed(since_revision=rev, epoch=epoch, timeout_s=0.0)
        self.assertFalse(same['changed'])

        # epoch 不一致立即返回 changed=True
        mismatch = notifier.wait_changed(since_revision=rev, epoch='stale_epoch', timeout_s=5.0)
        self.assertTrue(mismatch['changed'])

        # 并发超过上限返回 too_many_waiters，bump 唤醒全部阻塞等待者
        entered = threading.Barrier(3)
        results = []

        def waiter() -> None:
            entered.wait(timeout=3.0)
            results.append(notifier.wait_changed(since_revision=rev, epoch=epoch, timeout_s=5.0))

        t1 = threading.Thread(target=waiter, daemon=True)
        t2 = threading.Thread(target=waiter, daemon=True)
        t1.start()
        t2.start()
        entered.wait(timeout=3.0)
        # 给两个线程进入 cond.wait 的微小窗口
        threading.Event().wait(0.05)

        with self.assertRaises(MeshError) as ctx:
            notifier.wait_changed(since_revision=rev, epoch=epoch, timeout_s=1.0)
        self.assertEqual(ctx.exception.code, 'too_many_waiters')

        new_rev = notifier.bump()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r['changed'] and r['revision'] == new_rev for r in results))
        notifier.close()


@unittest.skipUnless(_HAS_AGENT, '需要已构建的 cubby-mesh-agent 原生二进制')
class PairEndpointOrderingTests(unittest.TestCase):
    def test_pair_endpoints_prefer_lan_over_vpn_tun_public_and_ipv6(self) -> None:
        endpoints = [
            ['26.234.197.234', 19443],
            ['2409:8a60:2ab1:94b0:612e:e9dd:1846:68f9', 19443],
            ['100.112.234.1', 19443],
            ['172.28.80.1', 19443],
            ['192.168.31.4', 19443],
            ['192.168.31.4', 19443],
        ]
        ordered = _ordered_endpoints(endpoints)
        self.assertEqual(
            [item[0] for item in ordered],
            [
                '192.168.31.4',
                '172.28.80.1',
                '26.234.197.234',
                '100.112.234.1',
                '2409:8a60:2ab1:94b0:612e:e9dd:1846:68f9',
            ],
        )


class SpaceDagAndWalTests(unittest.TestCase):
    """多空间成对原子提交、管理员权限边界、DAG 分叉 LCA 投影、策略防回退、解散与 WAL 对账。"""

    def setUp(self) -> None:
        self._root = Path(tempfile.mkdtemp(prefix='cubby-dag-test-'))
        self.addCleanup(shutil.rmtree, self._root, True)
        self._bridges: list[AgentBridge] = []

    def _make_node(self, name: str) -> tuple[AgentBridge, SpaceStore, dict]:
        droot = self._root / name
        bridge = AgentBridge(droot)
        self._bridges.append(bridge)
        self.addCleanup(bridge.close)
        bridge.call_json(
            'crypto.create_account',
            {'name': name, 'device_name': f'{name}-pc'},
        )
        ident = bridge.call_json('crypto.get_public_identity')
        return bridge, SpaceStore(droot, bridge), ident

    def _make_subordinate_cert(self, owner_bridge: AgentBridge, name: str) -> dict:
        sub_dir = self._root / f'subordinate_{name}'
        sub_bridge = AgentBridge(sub_dir)
        self._bridges.append(sub_bridge)
        self.addCleanup(sub_bridge.close)
        dev_info = sub_bridge.call_json('crypto.create_device', {'device_name': name})
        return owner_bridge.call_json(
            'crypto.sign_device_cert',
            {
                'schema': 'cubby.device-cert/1',
                'device_key': dev_info['device_key'],
                'tls_pub': dev_info['tls_pub'],
                'wg_public': dev_info['wg_public'],
                'device_name': name,
                'role': 'subordinate',
                'issued_at': 1700000000,
            },
        )['cert']

    def test_admin_permissions_fork_lca_policy_stale_and_owner_resolution(self) -> None:
        _ba, store_owner, id_owner = self._make_node('alice')
        _bb, store_admin, id_admin = self._make_node('bob')
        _bc, _sc, id_charlie = self._make_node('charlie')
        _bd, _sd, id_dave = self._make_node('dave')

        created = store_owner.create_space(name='研发空间', subnet='100.90.10.0/24')
        sid = created['space_id']

        # 群主先批准 Bob 入团，再授予 Bob approve_join 与 announcement 权限（不含 remove_member）
        store_owner.approve_member_device(
            sid,
            peer_cert=id_admin['device_cert'],
            member_name='bob',
        )
        role = store_owner.upsert_space_role(
            sid,
            name='内容管理员',
            kind='permission',
            permissions=['announcement', 'approve_join'],
        )['role']
        pol_update = store_owner.set_member_roles(
            sid, id_admin['account_pub'], [role['role_id']]
        )
        self.assertTrue(pol_update['success'], pol_update)
        self.assertEqual(pol_update['policy_version'], 3)

        # Bob 同步空间包
        store_admin.ingest_space_bundle(sid, store_owner.export_space_bundle(sid))

        # Bob 可以修改公告，但不能改空间名、不能轮换子网、也不能移除成员
        store_admin.update_space_meta(sid, announcement='管理员更新的公告')
        with self.assertRaises(MeshError) as ctx_name:
            store_admin.update_space_meta(sid, name='越权改名')
        self.assertEqual(ctx_name.exception.code, 'forbidden_owner_only')

        with self.assertRaises(MeshError) as ctx_rot:
            store_admin.rotate_space_subnet(sid)
        self.assertEqual(ctx_rot.exception.code, 'forbidden_owner_only')

        # 构造并行分叉：Owner 在自己本地批准 Charlie，Bob 在自己本地并发批准 Dave
        store_owner.approve_member_device(
            sid,
            peer_cert=id_charlie['device_cert'],
            member_name='charlie',
        )
        store_admin.approve_member_device(
            sid,
            peer_cert=id_dave['device_cert'],
            member_name='dave',
        )

        # Owner 吸收 Bob 的并行分支 -> 进入多 head 冲突态，有效名单退回最近共同祖先 LCA
        ing = store_owner.ingest_space_bundle(sid, store_admin.export_space_bundle(sid))
        self.assertEqual(len(ing['roster_heads']), 2)
        snap_conflict = store_owner.load_space_snapshot(sid)
        self.assertTrue(snap_conflict['conflicted'])
        eff_accts = {m['account_pub'] for m in snap_conflict['effective_roster']['members']}
        self.assertEqual(eff_accts, {id_owner['account_pub'], id_admin['account_pub']})

        # 冲突期间普通写入必须返回 space_conflicted，且管理员无权调用 resolve_space_conflict
        with self.assertRaises(MeshError) as ctx_cw:
            store_owner.update_space_meta(sid, announcement='冲突期间禁止普通写')
        self.assertEqual(ctx_cw.exception.code, 'space_conflicted')

        store_admin.ingest_space_bundle(sid, store_owner.export_space_bundle(sid))
        heads = sorted(snap_conflict['roster_heads'])
        with self.assertRaises(MeshError) as ctx_admin_res:
            store_admin.resolve_space_conflict(sid, keep_head_id=heads[0], expected_head_ids=heads)
        self.assertEqual(ctx_admin_res.exception.code, 'forbidden_owner_only')

        # expected_head_ids 不匹配必须返回 heads_changed
        with self.assertRaises(MeshError) as ctx_hc:
            store_owner.resolve_space_conflict(sid, keep_head_id=heads[0], expected_head_ids=[heads[0]])
        self.assertEqual(ctx_hc.exception.code, 'heads_changed')

        # 群主合并冲突后收敛为单 head
        resolved = store_owner.resolve_space_conflict(
            sid,
            keep_head_id=heads[0],
            expected_head_ids=heads,
        )
        self.assertTrue(resolved['success'])
        snap_after = store_owner.load_space_snapshot(sid)
        self.assertFalse(snap_after['conflicted'])
        self.assertEqual(len(snap_after['roster_heads']), 1)

        # 群主撤销 Bob 管理员权限（推进策略版本）；Bob 离线基于旧策略版本签发的分支必须被 policy_stale 拒收
        old_admin_bundle_before_revoke = store_owner.export_space_bundle(sid)
        store_admin.ingest_space_bundle(sid, old_admin_bundle_before_revoke)
        revoked = store_owner.set_member_roles(sid, id_admin['account_pub'], [])
        self.assertEqual(revoked['policy_version'], 4)

        # Bob 仍停留在旧策略版本，离线改公告产生旧策略分支
        store_admin.update_space_meta(sid, announcement='被撤权前的离线旧策略写入')
        stale_bundle = store_admin.export_space_bundle(sid)
        with self.assertRaises(MeshError) as ctx_stale:
            store_owner.ingest_space_bundle(sid, stale_bundle)
        self.assertEqual(ctx_stale.exception.code, 'policy_stale')

    def test_disband_space_is_terminal_and_blocks_all_mutations(self) -> None:
        _ba, store_owner, _id_owner = self._make_node('owner_disband')
        created = store_owner.create_space(name='临时空间', subnet='10.150.20.0/24')
        sid = created['space_id']
        store_owner.save_space_meta(sid, {'icon': ' box', 'tun_desired': True})

        res = store_owner.disband_space(sid)
        self.assertTrue(res['disbanded'])
        snap = store_owner.load_space_snapshot(sid)
        self.assertTrue(snap['policy']['disbanded'])
        self.assertFalse(snap['meta']['tun_desired'])

        with self.assertRaises(MeshError) as ctx:
            store_owner.update_space_meta(sid, announcement='已解散后写入')
        self.assertEqual(ctx.exception.code, 'space_disbanded')

    def test_bounded_pending_queue_32_cap_and_wal_auto_invite_reconciliation(self) -> None:
        bridge_owner, store_owner, _id_owner = self._make_node('wal_owner')
        created = store_owner.create_space(name='免审与队列空间', subnet='172.25.10.0/24')
        sid = created['space_id']

        # 两档邀请码体积边界校验
        short_inv = store_owner.create_invite(sid, endpoints=[('127.0.0.1', 19443)], auto_approve=False)
        self.assertLessEqual(len(short_inv['invite'].encode('ascii')), TIER1_INVITE_MAX_BYTES)
        parsed_short = SpaceStore.parse_invite(short_inv['invite'])
        self.assertNotIn('auto_token', parsed_short)

        auto_inv = store_owner.create_invite(
            sid,
            endpoints=[('127.0.0.1', 19443)],
            auto_approve=True,
            max_uses=1,
        )
        self.assertLessEqual(len(auto_inv['invite'].encode('ascii')), TIER2_INVITE_MAX_BYTES)
        parsed_auto = SpaceStore.parse_invite(auto_inv['invite'])
        token_id = parsed_auto['auto_token']['token_id']

        # 模拟 WAL 崩溃场景 1：存在未落盘 roster 的 reserved 预占记录 -> 对账后自动释放额度
        wal_path = store_owner.space_dir(sid) / 'auto-invites.json'
        ledger = read_json_or(wal_path, {})
        ledger['tokens'][token_id]['intents'].append({
            'token_id': token_id,
            'device_key': 'uncommitted_ghost_dev',
            'state': 'reserved',
            'target_roster_id': '0' * 64,
            'target_version': 99,
        })
        atomic_write_json(wal_path, ledger)
        reconciled = store_owner.reconcile_auto_invite_wal(sid)
        self.assertEqual(reconciled['tokens'][token_id]['intents'], [])
        self.assertEqual(reconciled['tokens'][token_id]['used_by'], [])

        # 真实核销该 max_uses=1 的免审口令 -> 成功占满额度，第二台设备再用返回 token_exhausted
        _b1, _s1, id_joiner1 = self._make_node('joiner1')
        _b2, _s2, id_joiner2 = self._make_node('joiner2')
        store_owner.approve_member_device(
            sid,
            peer_cert=id_joiner1['device_cert'],
            member_name='joiner1',
            auto_token_id=token_id,
        )
        # 幂等重放同一已核销设备不抛错
        again = store_owner.approve_member_device(
            sid,
            peer_cert=id_joiner1['device_cert'],
            member_name='joiner1',
            auto_token_id=token_id,
        )
        self.assertTrue(again.get('already_member'))

        # 新设备超出 max_uses=1 -> token_exhausted
        with self.assertRaises(MeshError) as ctx_ex:
            store_owner.approve_member_device(
                sid,
                peer_cert=id_joiner2['device_cert'],
                member_name='joiner2',
                auto_token_id=token_id,
            )
        self.assertEqual(ctx_ex.exception.code, 'token_exhausted')

        # 模拟 WAL 崩溃场景 2：候选 roster 已落盘但崩溃在回写 granted 之前 -> 对账自动补标 granted
        auto_inv2 = store_owner.create_invite(
            sid,
            endpoints=[('127.0.0.1', 19443)],
            auto_approve=True,
            max_uses=1,
        )
        tid2 = SpaceStore.parse_invite(auto_inv2['invite'])['auto_token']['token_id']
        store_owner.approve_member_device(
            sid,
            peer_cert=id_joiner2['device_cert'],
            member_name='joiner2',
            auto_token_id=tid2,
        )
        snap_now = store_owner.load_space_snapshot(sid)
        committed_rid = snap_now['roster_heads'][0]
        ledger2 = read_json_or(wal_path, {})
        ledger2['tokens'][tid2]['used_by'] = []
        ledger2['tokens'][tid2]['intents'] = [{
            'token_id': tid2,
            'device_key': id_joiner2['device_key'],
            'state': 'reserved',
            'target_roster_id': committed_rid,
            'target_version': snap_now['rosters'][committed_rid]['version'],
        }]
        atomic_write_json(wal_path, ledger2)
        rec2 = store_owner.reconcile_auto_invite_wal(sid)
        self.assertIn(id_joiner2['device_key'], rec2['tokens'][tid2]['used_by'])
        self.assertEqual(rec2['tokens'][tid2]['intents'][0]['state'], 'granted')

        # 待审批队列 32 条上限：用主设备账号密钥签发 33 张不同从属设备证书测试有界队列
        certs_33 = []
        for idx in range(33):
            sub_dir = self._root / f'pending_sub_{idx}'
            sub_bridge = AgentBridge(sub_dir)
            self._bridges.append(sub_bridge)
            self.addCleanup(sub_bridge.close)
            dev_info = sub_bridge.call_json('crypto.create_device', {'device_name': f'sub-{idx}'})
            cert = bridge_owner.call_json(
                'crypto.sign_device_cert',
                {
                    'schema': 'cubby.device-cert/1',
                    'device_key': dev_info['device_key'],
                    'tls_pub': dev_info['tls_pub'],
                    'wg_public': dev_info['wg_public'],
                    'device_name': f'sub-{idx}',
                    'role': 'subordinate',
                    'issued_at': 1700000000 + idx,
                },
            )['cert']
            certs_33.append(cert)

        for cert in certs_33[:32]:
            store_owner.record_pending_request(
                sid,
                peer_cert=cert,
                account_name='sub',
                endpoints=[['127.0.0.1', 19443]],
            )
        # 同设备重传覆盖自身，不触发 queue_full
        store_owner.record_pending_request(
            sid,
            peer_cert=copy.deepcopy(certs_33[0]),
            account_name='sub-retry',
            endpoints=[['127.0.0.1', 19444]],
        )
        # 第 33 台新设备必须被 queue_full 拒绝，且原有 32 条不得被淘汰
        with self.assertRaises(MeshError) as ctx_qf:
            store_owner.record_pending_request(
                sid,
                peer_cert=certs_33[32],
                account_name='sub-overflow',
                endpoints=[['127.0.0.1', 19443]],
            )
        self.assertEqual(ctx_qf.exception.code, 'queue_full')
        self.assertEqual(len(store_owner.list_pending_requests(sid)), 32)

    def test_removed_subordinate_device_is_not_auto_re_enrolled(self) -> None:
        bridge_owner, store_owner, _id_owner = self._make_node('owner_revoked')
        created = store_owner.create_space(
            name='同账号撤销空间',
            subnet='100.90.33.0/24',
        )
        sid = created['space_id']
        cert = self._make_subordinate_cert(bridge_owner, 'laptop')
        sub_key = cert['device_key']
        self.assertEqual(store_owner.auto_enroll_subordinate_in_owned_spaces(cert), [sid])
        snap = store_owner.load_space_snapshot(sid)
        self.assertIn(sub_key, _all_devices_map(snap['effective_roster']))

        bad_cert = copy.deepcopy(cert)
        bad_cert['account_pub'] = 'not-the-owner-account'
        self.assertEqual(store_owner.auto_enroll_subordinate_in_owned_spaces(bad_cert), [])

        removed = store_owner.remove_device(sid, sub_key)
        self.assertTrue(removed['success'], removed)
        self.assertIn(sub_key, store_owner.load_removed_devices(sid))
        after_remove = store_owner.load_space_snapshot(sid)
        self.assertNotIn(sub_key, _all_devices_map(after_remove['effective_roster']))

        # 下一次同账号同步触发的自动入团必须跳过已被移除的设备。
        self.assertEqual(store_owner.auto_enroll_subordinate_in_owned_spaces(cert), [])
        after_sync = store_owner.load_space_snapshot(sid)
        self.assertNotIn(sub_key, _all_devices_map(after_sync['effective_roster']))
        self.assertEqual(after_sync['roster_heads'], after_remove['roster_heads'])

        # 显式重新批准同一设备后清除撤销记录，之后可按正常流程重新入册。
        re_approved = store_owner.approve_member_device(
            sid,
            peer_cert=cert,
            member_name='Owner',
        )
        self.assertTrue(re_approved['success'], re_approved)
        self.assertNotIn(sub_key, store_owner.load_removed_devices(sid))
        self.assertIn(
            sub_key,
            _all_devices_map(store_owner.load_space_snapshot(sid)['effective_roster']),
        )

    def test_remove_last_device_of_role_member_cleans_assignment_and_policy(self) -> None:
        _bridge_owner, store_owner, id_owner = self._make_node('owner_role_remove')
        _bridge_peer, _store_peer, id_peer = self._make_node('peer_role_remove')
        sid = store_owner.create_space(
            name='角色设备移除空间',
            subnet='100.90.34.0/24',
        )['space_id']
        store_owner.approve_member_device(
            sid,
            peer_cert=id_peer['device_cert'],
            member_name='RoleMember',
        )
        permission_role = store_owner.upsert_space_role(
            sid,
            name='测试权限身份',
            kind='permission',
            permissions=['remove_member'],
        )['role']
        display_role = store_owner.upsert_space_role(
            sid,
            name='测试展示标签',
            kind='display',
            permissions=[],
            color='#fb7185',
            icon='⭐',
        )['role']
        store_owner.set_member_roles(
            sid,
            id_peer['account_pub'],
            [permission_role['role_id'], display_role['role_id']],
        )
        snap_before = store_owner.load_space_snapshot(sid)
        policy_version_before = int(snap_before['policy']['version'])

        removed = store_owner.remove_device(sid, id_peer['device_key'])
        self.assertTrue(removed['success'], removed)
        self.assertEqual(removed['policy_version'], policy_version_before + 1)

        snap_after = store_owner.load_space_snapshot(sid)
        self.assertEqual(int(snap_after['policy']['version']), policy_version_before + 1)
        effective = snap_after['effective_roster']
        self.assertNotIn(id_peer['account_pub'], {
            str(member.get('account_pub') or '')
            for member in effective.get('members') or []
        })
        self.assertNotIn(id_peer['account_pub'], {
            str(entry.get('account_pub') or '')
            for entry in effective.get('role_assignments') or []
            if isinstance(entry, dict)
        })

        head_id = snap_after['roster_heads'][0]
        certs = dict(snap_after['certs'])
        certs[id_owner['device_key']] = id_owner['device_cert']
        store_owner.verify_roster_candidate(
            snap_after['rosters'][head_id],
            snap_after['rosters'],
            snap_after['policy'],
            snap_after['policy_head'],
            certs,
            policies_by_id=snap_after['policies'],
        )


if __name__ == '__main__':
    unittest.main()
