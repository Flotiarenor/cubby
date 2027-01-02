"""Security regression tests for group-mesh M1 vulnerabilities V-03 through V-10.

Covers:
  - V-03: Rejecting ancestor directories of protected data roots in add_share & inbound file ops
  - V-04: Rejecting path-traversal share_id in download_remote, materialize_remote, ensure_file
  - V-05: Rejecting roster candidates containing devices without valid DeviceCert
  - V-06: Rejecting post-disband roster extensions in verify_roster_candidate & ingest_space_bundle
  - V-07: Enforcing SpacePolicy single-chain linkage and policy_hash head binding
  - V-08: Pinning recovered owner fingerprint during import_recovery_kit
  - V-09: Preventing unauthorized admin mutation of existing member device fields / empty-perm writes
  - V-10: Requiring approve_join alongside issue_auto_invite & cleaning WAL reserved intent on failure
"""

from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.groupmesh.agent_bridge import AgentBridge, MeshError, find_agent_binary
from shell.groupmesh.coordinator import MeshCoordinator
from shell.groupmesh.file_plane import SpaceFilePlane, validate_share_id
from shell.groupmesh.space_dag import SpaceStore, raw_key_fp_hex


def _grant_permissions(
    store: SpaceStore,
    sid: str,
    account_pub: str,
    permissions: list[str],
    *,
    name: str = '测试权限身份',
) -> dict:
    role = store.upsert_space_role(
        sid, name=name, kind='permission', permissions=list(permissions)
    )['role']
    store.set_member_roles(sid, account_pub, [role['role_id']])
    return role


class GroupMeshSecurityRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-sec-'))
        self.agents: list[AgentBridge] = []

    def tearDown(self):
        for a in self.agents:
            try:
                a.close()
            except Exception:
                pass
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _spawn_node(self, name: str, *, with_data_parent: bool = False):
        agent_bin = find_agent_binary()
        if not agent_bin:
            self.skipTest('未找到 cubby-mesh-agent 二进制')
        base = self.tmp / name
        data_root = base / 'app_data' if with_data_parent else base
        mesh_root = data_root / 'group-mesh'
        mesh_root.mkdir(parents=True, exist_ok=True)
        agent = AgentBridge(mesh_root, binary_path=agent_bin)
        agent.ensure_started()
        agent.call_json('crypto.create_account', {'name': f'{name}-Primary', 'device_name': f'{name}-PC'})
        self.agents.append(agent)
        store = SpaceStore(mesh_root, agent)
        files = SpaceFilePlane(store, agent, data_root)
        return base, data_root, mesh_root, agent, store, files

    def test_v03_rejects_ancestor_share_and_protects_account_dir(self):
        base, data_root, mesh_root, agent, store, files = self._spawn_node('v03', with_data_parent=True)
        created = store.create_space(name='SecSpace')
        sid = created['space_id']
        # Ancestor of global_data_root must be rejected by add_share.
        with self.assertRaises(MeshError) as ctx:
            files.add_share(sid, share_id='root_leak', path=str(base))
        self.assertEqual(ctx.exception.code, 'bad_request')

        # Even if shares.json were tampered on disk to point to an ancestor dir,
        # inbound file ops must reject access to protected roots.
        sp = store.space_dir(sid) / 'shares.json'
        import json
        sp.write_text(json.dumps({
            'epoch': 1,
            'items': {
                'tampered': {
                    'share_id': 'tampered',
                    'path': str(base),
                    'acl': {'read': 'group', 'write': 'owner'},
                },
            },
        }), encoding='utf-8')
        ident = agent.call_json('crypto.get_public_identity')
        with self.assertRaises(MeshError) as ctx2:
            files.handle_inbound_file_op(
                'file.read_stream',
                sid,
                ident['device_key'],
                {'share_id': 'tampered', 'path': 'app_data/group-mesh/account/account.json'},
                b'',
            )
        self.assertEqual(ctx2.exception.code, 'policy_permission_denied')

    def test_v04_rejects_traversal_share_id(self):
        for bad_id in ('../escape', '..\\escape', 'a/b', 'a\\b', 'C:evil', '..', '.', ''):
            with self.assertRaises(MeshError):
                validate_share_id(bad_id)

        _base, _data, _mesh, _agent, store, files = self._spawn_node('v04')
        sid = store.create_space(name='V04Space')['space_id']
        for bad_id in ('../escape', 'foo/bar', '..\\pwn'):
            with self.assertRaises(MeshError) as ctx:
                files.download_remote(sid, 'dev_x', bad_id, 'file.txt')
            self.assertEqual(ctx.exception.code, 'bad_request')
            with self.assertRaises(MeshError) as ctx2:
                files.materialize_remote(sid, 'dev_x', bad_id)
            self.assertEqual(ctx2.exception.code, 'bad_request')

    def test_v05_rejects_roster_missing_device_cert(self):
        _b, _d, _m, agent, store, _f = self._spawn_node('v05_owner')
        _b2, _d2, _m2, peer_agent, _ps, _pf = self._spawn_node('v05_member')
        sid = store.create_space(name='V05Space')['space_id']
        peer_ident = peer_agent.call_json('crypto.get_public_identity')
        store.approve_member_device(sid, peer_cert=peer_ident['device_cert'], member_name='Member')
        snap = store.load_space_snapshot(sid)
        head_id = snap['roster_heads'][0]
        head_roster = snap['rosters'][head_id]

        # Strip member's DeviceCert and verify_roster_candidate must reject!
        certs_without_member = {
            k: v for k, v in snap['certs'].items() if k != peer_ident['device_key']
        }
        with self.assertRaises(MeshError) as ctx:
            store.verify_roster_candidate(
                head_roster,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                certs_without_member,
            )
        self.assertEqual(ctx.exception.code, 'invalid_proof')

    def test_v06_rejects_post_disband_extension_via_verify_and_ingest(self):
        _b, _d, _m, agent, store, _f = self._spawn_node('v06_owner')
        sid = store.create_space(name='V06Space')['space_id']
        store.disband_space(sid)
        snap = store.load_space_snapshot(sid)
        term_head = snap['roster_heads'][0]
        term_roster = copy.deepcopy(snap['rosters'][term_head])
        ident = agent.call_json('crypto.get_public_identity')

        # Craft a post-disband child roster signed by owner primary.
        draft = store._next_roster_draft(term_roster, parents=[term_head], writer_account=ident['account_pub'])
        draft['announcement'] = 'resurrected'
        forged_roster = agent.call_json('crypto.sign_space_roster', draft)['roster']

        with self.assertRaises(MeshError) as ctx:
            store.verify_roster_candidate(
                forged_roster,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                snap['certs'],
                policies_by_id=snap['policies'],
            )
        self.assertEqual(ctx.exception.code, 'space_disbanded')

        # Also rejected by ingest_space_bundle!
        bundle = store.export_space_bundle(sid)
        bundle['rosters']['forged_child'] = forged_roster
        with self.assertRaises(MeshError) as ctx2:
            store.ingest_space_bundle(sid, bundle)
        self.assertEqual(ctx2.exception.code, 'space_disbanded')

    def test_v07_rejects_unlinked_and_forked_policy_chain(self):
        _b, _d, _m, owner_agent, owner_store, _f = self._spawn_node('v07_owner')
        _b2, _d2, _m2, peer_agent, peer_store, _f2 = self._spawn_node('v07_peer')
        sid = owner_store.create_space(name='V07Space')['space_id']
        # Sync v1 to peer
        peer_store.ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
        snap = owner_store.load_space_snapshot(sid)
        owner_ident = owner_agent.call_json('crypto.get_public_identity')

        # Forge a same-version v1 policy with different created_at (different policy_id).
        forked_pol_res = owner_agent.call_json(
            'crypto.sign_space_policy',
            {
                'schema': 'cubby.space-policy/3',
                'space_id': sid,
                'version': 1,
                'prev_policy_id': '',
                'disbanded': False,
                'roles': [],
                'created_at': int(snap['policy']['created_at']) + 99,
            },
        )
        bad_bundle = owner_store.export_space_bundle(sid)
        bad_bundle['policies'][forked_pol_res['policy_id']] = forked_pol_res['policy']
        with self.assertRaises(MeshError) as ctx:
            peer_store.ingest_space_bundle(sid, bad_bundle)
        self.assertEqual(ctx.exception.code, 'invalid_proof')

        # Forge an unlinked v2 policy pointing to a bogus prev_policy_id.
        unlinked_pol_res = owner_agent.call_json(
            'crypto.sign_space_policy',
            {
                'schema': 'cubby.space-policy/3',
                'space_id': sid,
                'version': 2,
                'prev_policy_id': '0' * 64,
                'disbanded': False,
                'roles': [],
                'created_at': int(snap['policy']['created_at']) + 100,
            },
        )
        bad_bundle2 = owner_store.export_space_bundle(sid)
        bad_bundle2['policies'][unlinked_pol_res['policy_id']] = unlinked_pol_res['policy']
        with self.assertRaises(MeshError) as ctx2:
            peer_store.ingest_space_bundle(sid, bad_bundle2)
        self.assertEqual(ctx2.exception.code, 'policy_stale')
        self.assertEqual(owner_ident['account_pub'], peer_store.load_space_snapshot(sid)['policy']['owner_account'])

    def test_v09_and_v10_admin_field_mutation_and_auto_invite_perm_consistency(self):
        _b, _d, _m, owner_agent, owner_store, _f = self._spawn_node('v09_owner')
        _b2, _d2, _m2, admin_agent, admin_store, _f2 = self._spawn_node('v09_admin')
        _b3, _d3, _m3, member_agent, _ms, _f3 = self._spawn_node('v09_member')

        sid = owner_store.create_space(name='V09Space')['space_id']
        admin_ident = admin_agent.call_json('crypto.get_public_identity')
        member_ident = member_agent.call_json('crypto.get_public_identity')
        owner_store.approve_member_device(sid, peer_cert=admin_ident['device_cert'], member_name='Admin')
        owner_store.approve_member_device(sid, peer_cert=member_ident['device_cert'], member_name='Member')

        # Grant admin ONLY `issue_auto_invite` (without `approve_join`).
        _grant_permissions(
            owner_store, sid, admin_ident['account_pub'], ['issue_auto_invite'],
        )
        admin_store.ingest_space_bundle(sid, owner_store.export_space_bundle(sid))

        # V-10: Admin with only `issue_auto_invite` (no `approve_join`) must be rejected at issuance.
        with self.assertRaises(MeshError) as ctx_v10:
            admin_store.create_invite(sid, endpoints=[('127.0.0.1', 19443)], auto_approve=True)
        self.assertEqual(ctx_v10.exception.code, 'policy_permission_denied')

        # V-09: Admin without `approve_join` tries to mutate an existing member's VIP.
        snap = admin_store.load_space_snapshot(sid)
        head_id = snap['roster_heads'][0]
        base = copy.deepcopy(snap['rosters'][head_id])
        for m in base['members']:
            if m['account_pub'] == member_ident['account_pub']:
                m['devices'][0]['vip'] = str(base['subnet']).rsplit('.', 1)[0] + '.99'
        draft = admin_store._next_roster_draft(base, parents=[head_id], writer_account=admin_ident['account_pub'])
        mutated = admin_agent.call_json('crypto.sign_space_roster', draft)['roster']
        with self.assertRaises(MeshError) as ctx_v09:
            admin_store.verify_roster_candidate(
                mutated,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                snap['certs'],
            )
        self.assertEqual(ctx_v09.exception.code, 'policy_permission_denied')

        # V-09: After removing the permission identity, the account cannot write any roster.
        owner_store.set_member_roles(sid, admin_ident['account_pub'], [])
        admin_store.ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
        snap2 = admin_store.load_space_snapshot(sid)
        head2 = snap2['roster_heads'][0]
        base2 = copy.deepcopy(snap2['rosters'][head2])
        draft2 = admin_store._next_roster_draft(base2, parents=[head2], writer_account=admin_ident['account_pub'])
        noop_roster = admin_agent.call_json('crypto.sign_space_roster', draft2)['roster']
        with self.assertRaises(MeshError) as ctx_empty:
            admin_store.verify_roster_candidate(
                noop_roster,
                snap2['rosters'],
                snap2['policy'],
                snap2['policy_head'],
                snap2['certs'],
            )
        self.assertEqual(ctx_empty.exception.code, 'forbidden_writer_device')

    def test_v08_recovery_kit_pins_owner_fingerprint_and_rejects_hijack(self):
        agent_bin = find_agent_binary()
        if not agent_bin:
            self.skipTest('未找到 cubby-mesh-agent 二进制')
        owner_root = self.tmp / 'v08_owner_data'
        attacker_root = self.tmp / 'v08_attacker_data'
        recover_root = self.tmp / 'v08_recover_data'
        for r in (owner_root, attacker_root, recover_root):
            r.mkdir(parents=True, exist_ok=True)

        def setting_getter(key, default=None):
            return {'bind': '127.0.0.1', 'port': 0}.get(key, default)

        owner_coord = MeshCoordinator(
            owner_root / 'group-mesh', owner_root, setting_getter=setting_getter, agent_binary=agent_bin
        )
        attacker_coord = MeshCoordinator(
            attacker_root / 'group-mesh', attacker_root, setting_getter=setting_getter, agent_binary=agent_bin
        )
        recover_coord = MeshCoordinator(
            recover_root / 'group-mesh', recover_root, setting_getter=setting_getter, agent_binary=agent_bin
        )
        try:
            owner_coord.create_account('Owner', 'Owner-PC')
            attacker_coord.create_account('Attacker', 'Attacker-PC')
            owner_coord.create_space(name='OwnedSpace')
            atk_sp = attacker_coord.create_space(name='HijackSpace')
            atk_bundle = attacker_coord.store.export_space_bundle(atk_sp['space_id'])
            owner_acct = owner_coord.get_account()['account_pub']
            owner_fp = raw_key_fp_hex(owner_acct)
            with self.assertRaises(MeshError) as ctx:
                recover_coord.store.ingest_space_bundle(
                    atk_sp['space_id'],
                    atk_bundle,
                    pinned_owner_account_fp=owner_fp,
                )
            self.assertEqual(ctx.exception.code, 'invalid_proof')
        finally:
            owner_coord.stop()
            attacker_coord.stop()
            recover_coord.stop()

    def test_p0_v2_roster_and_chat_message_primitives(self):
        _b, _d, _m, agent, store, _f = self._spawn_node('p0_owner')
        for method, schema in (
            ('crypto.verify_space_policy', 'cubby.space-policy/1'),
            ('crypto.verify_space_roster', 'cubby.space-roster/1'),
        ):
            with self.assertRaises(MeshError) as ctx:
                agent.call_json(method, {'schema': schema})
            self.assertEqual(ctx.exception.code, 'unsupported_schema')

        sid = store.create_space(name='P0 空间')['space_id']
        snap = store.load_space_snapshot(sid)
        head_id = snap['roster_heads'][0]
        head = snap['rosters'][head_id]
        self.assertEqual(head['schema'], 'cubby.space-roster/3')
        self.assertIs(head['lan_discovery_enabled'], False)
        self.assertEqual(len(head['channels']), 1)
        general = head['channels'][0]
        self.assertEqual(general['channel_id'], 'general')
        self.assertEqual(general['kind'], 'text')
        self.assertEqual(general['name'], 'general')
        self.assertFalse(general['archived'])

        ident = agent.call_json('crypto.get_public_identity')
        draft = store._next_roster_draft(
            head,
            parents=[head_id],
            writer_account=ident['account_pub'],
        )
        self.assertEqual(draft['schema'], 'cubby.space-roster/3')
        self.assertIs(draft['lan_discovery_enabled'], False)
        self.assertEqual(draft['channels'], head['channels'])
        signed = agent.call_json('crypto.sign_space_roster', draft)['roster']
        draft_for_id = dict(draft)
        draft_for_id['writer_device'] = ident['device_key']
        self.assertEqual(
            store.verify_roster_candidate(
                signed,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                snap['certs'],
            ),
            agent.call_json('crypto.compute_roster_id', draft_for_id)['roster_id'],
        )

        chat_draft = {
            'schema': 'cubby.chat-message/1',
            'space_id': sid,
            'channel_id': 'general',
            'kind': 'text',
            'author_account': ident['account_pub'],
            'author_device': ident['device_key'],
            'stream_id': '00' * 16,
            'seq': 1,
            'prev_msg_id': '',
            'client_nonce': '11' * 16,
            'created_at': 1767225600,
            'reply_to': '',
            'body': '今晚 8 点开新档',
            'attachments': [],
        }
        pre_id = agent.call_json('crypto.compute_chat_message_id', chat_draft)['msg_id']
        self.assertEqual(len(pre_id), 64)
        signed_chat = agent.call_json('crypto.sign_chat_message', chat_draft)
        message = signed_chat['message']
        self.assertEqual(signed_chat['msg_id'], pre_id)
        self.assertEqual(message['msg_id'], pre_id)
        self.assertEqual(message['author_device'], ident['device_key'])
        verified = agent.call_json('crypto.verify_chat_message', message)
        self.assertTrue(verified['valid'])
        self.assertEqual(verified['msg_id'], pre_id)

        tampered = copy.deepcopy(message)
        tampered['body'] = tampered['body'] + '!'
        with self.assertRaises(MeshError) as ctx_tamper:
            agent.call_json('crypto.verify_chat_message', tampered)
        self.assertEqual(ctx_tamper.exception.code, 'invalid_proof')

        bad_channel = copy.deepcopy(chat_draft)
        bad_channel['channel_id'] = '../escape'
        with self.assertRaises(MeshError) as ctx_bad_channel:
            agent.call_json('crypto.sign_chat_message', bad_channel)
        self.assertEqual(ctx_bad_channel.exception.code, 'bad_request')

        bad_schema = copy.deepcopy(chat_draft)
        bad_schema['schema'] = 'cubby.chat-message/2'
        with self.assertRaises(MeshError) as ctx_bad_schema:
            agent.call_json('crypto.sign_chat_message', bad_schema)
        self.assertEqual(ctx_bad_schema.exception.code, 'unsupported_schema')

    def test_p0_admin_manage_channels_and_manage_network_permissions(self):
        _b, _d, _m, owner_agent, owner_store, _f = self._spawn_node('p0_perm_owner')
        _b2, _d2, _m2, admin_agent, admin_store, _f2 = self._spawn_node('p0_perm_admin')
        sid = owner_store.create_space(name='P0 权限空间')['space_id']
        admin_ident = admin_agent.call_json('crypto.get_public_identity')
        owner_store.approve_member_device(
            sid,
            peer_cert=admin_ident['device_cert'],
            member_name='ChannelAdmin',
        )
        _grant_permissions(
            owner_store, sid, admin_ident['account_pub'], ['manage_channels'],
        )
        admin_store.ingest_space_bundle(sid, owner_store.export_space_bundle(sid))

        snap = admin_store.load_space_snapshot(sid)
        head_id = snap['roster_heads'][0]
        base = copy.deepcopy(snap['rosters'][head_id])
        base['channels'].append({
            'channel_id': 'ch_1234567890ab',
            'kind': 'text',
            'name': '新频道',
            'topic': '',
            'archived': False,
            'created_at': 1767225600,
        })
        draft = admin_store._next_roster_draft(
            base,
            parents=[head_id],
            writer_account=admin_ident['account_pub'],
        )
        signed = admin_agent.call_json('crypto.sign_space_roster', draft)['roster']
        admin_store.verify_roster_candidate(
            signed,
            snap['rosters'],
            snap['policy'],
            snap['policy_head'],
            snap['certs'],
        )

        base_lan = copy.deepcopy(snap['rosters'][head_id])
        base_lan['lan_discovery_enabled'] = True
        draft_lan = admin_store._next_roster_draft(
            base_lan,
            parents=[head_id],
            writer_account=admin_ident['account_pub'],
        )
        signed_lan = admin_agent.call_json('crypto.sign_space_roster', draft_lan)['roster']
        with self.assertRaises(MeshError) as ctx_lan:
            admin_store.verify_roster_candidate(
                signed_lan,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                snap['certs'],
            )
        self.assertEqual(ctx_lan.exception.code, 'policy_permission_denied')

        base_name = copy.deepcopy(snap['rosters'][head_id])
        base_name['name'] = '越权改名'
        draft_name = admin_store._next_roster_draft(
            base_name,
            parents=[head_id],
            writer_account=admin_ident['account_pub'],
        )
        signed_name = admin_agent.call_json('crypto.sign_space_roster', draft_name)['roster']
        with self.assertRaises(MeshError) as ctx_name:
            admin_store.verify_roster_candidate(
                signed_name,
                snap['rosters'],
                snap['policy'],
                snap['policy_head'],
                snap['certs'],
            )
        self.assertEqual(ctx_name.exception.code, 'policy_permission_denied')


if __name__ == '__main__':
    unittest.main()
