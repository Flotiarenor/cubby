"""group-mesh M2-B 聊天持久化、多流同步、附件状态机、未读分页与频道 API 契约测试。"""

from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.change_notifier import ChangeNotifier
from shell.groupmesh.chat_blobs import (
    INLINE_IMAGE_MIME_WHITELIST,
    INLINE_VIDEO_MIME_WHITELIST,
    is_inline_image_mime,
    is_inline_preview_mime,
    is_inline_video_mime,
    response_headers_for_attachment,
)
from shell.groupmesh.chat_store import ChatStore
from shell.groupmesh.coordinator import MeshCoordinator
from shell.groupmesh.profile_roles import ProfileRoleStore
from shell.groupmesh.space_dag import SpaceStore, device_id_of
from shell.groupmesh.stickers import StickerStore


def _b64(tag: str) -> str:
    raw = (tag.encode('utf-8') * 16)[:32]
    return base64.b64encode(raw).decode('ascii')


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _hash_obj(kind: str, payload: Dict[str, Any]) -> str:
    digest = hashlib.sha256()
    digest.update(kind.encode('utf-8') + b'\0')
    digest.update(_canonical(payload))
    return digest.hexdigest()


class FakeAgent:
    """In-process deterministic replacement for the native signing agent in unit tests."""

    def __init__(self, label: str, *, role: str = 'primary') -> None:
        self.label = label
        self.account_pub = _b64(f'{label}-acct')
        self.device_key = _b64(f'{label}-dev')
        self.tls_pub = _b64(f'{label}-tls')
        self.wg_public = _b64(f'{label}-wg')
        self.device_cert = {
            'schema': 'cubby.device-cert/1',
            'account_pub': self.account_pub,
            'device_key': self.device_key,
            'tls_pub': self.tls_pub,
            'wg_public': self.wg_public,
            'device_name': f'{label}-pc',
            'role': role,
            'issued_at': 1700000000,
        }
        self.identity = {
            'initialized': True,
            'account_pub': self.account_pub,
            'name': label,
            'primary': role == 'primary',
            'role': role,
            'device_id': device_id_of(self.device_key),
            'device_key': self.device_key,
            'device_name': f'{label}-pc',
            'tls_pub': self.tls_pub,
            'wg_public': self.wg_public,
            'device_cert': copy.deepcopy(self.device_cert),
        }
        self.fail_sign = False
        self.rpc_targets: Dict[str, Any] = {}

    def _chat_id(self, draft: Dict[str, Any]) -> str:
        base = copy.deepcopy(draft)
        base.pop('sig', None)
        base['msg_id'] = ''
        return _hash_obj('chat-id', base)

    def _policy_id(self, policy: Dict[str, Any]) -> str:
        return _hash_obj('policy', {k: v for k, v in policy.items() if k != 'sig'})

    def _roster_id(self, roster: Dict[str, Any]) -> str:
        return _hash_obj('roster', {k: v for k, v in roster.items() if k != 'sig'})

    def call_json(self, method: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = body if isinstance(body, dict) else {}
        if method == 'crypto.get_public_identity':
            return copy.deepcopy(self.identity)
        if method == 'crypto.verify_device_cert':
            return {'valid': True}
        if method == 'crypto.verify_registration':
            return {'valid': True}
        if method == 'crypto.sign_registration':
            reg = dict(payload)
            reg['device_key'] = self.device_key
            reg['sig'] = _hash_obj('registration-sig', reg)
            return {'registration': reg}
        if method == 'crypto.sign_space_policy':
            policy = dict(payload)
            policy['owner_account'] = policy.get('owner_account') or self.account_pub
            policy['sig'] = _hash_obj('policy-sig', policy)
            return {'policy': policy, 'policy_id': self._policy_id(policy)}
        if method == 'crypto.verify_space_policy':
            return {'policy_id': self._policy_id(payload)}
        if method == 'crypto.sign_space_roster':
            roster = dict(payload)
            roster['writer_device'] = self.device_key
            roster['sig'] = _hash_obj('roster-sig', roster)
            return {'roster': roster, 'roster_id': self._roster_id(roster)}
        if method == 'crypto.verify_space_roster':
            return {'roster_id': self._roster_id(payload)}
        if method == 'crypto.compute_roster_id':
            roster = dict(payload)
            roster.setdefault('writer_device', self.device_key)
            return {'roster_id': self._roster_id(roster)}
        if method == 'crypto.compute_chat_message_id':
            return {'msg_id': self._chat_id(payload)}
        if method == 'crypto.sign_chat_message':
            if self.fail_sign:
                raise MeshError('bad_request', 'simulated signing failure')
            draft = copy.deepcopy(payload)
            draft.pop('sig', None)
            draft['author_device'] = self.device_key
            msg_id = self._chat_id(draft)
            signed = copy.deepcopy(draft)
            signed['msg_id'] = msg_id
            signed.pop('sig', None)
            signed['sig'] = _hash_obj('chat-sig', signed)
            return {'message': signed, 'msg_id': msg_id}
        if method == 'crypto.verify_chat_message':
            message = copy.deepcopy(payload)
            if not isinstance(message, dict):
                raise MeshError('bad_request', 'message must be object')
            if message.get('schema') != 'cubby.chat-message/1':
                raise MeshError('unsupported_schema', 'unsupported chat schema')
            claimed = str(message.get('msg_id') or '')
            sig = message.pop('sig', None)
            expected_id = self._chat_id(message)
            if claimed != expected_id:
                raise MeshError('invalid_proof', 'bad chat message id')
            expected_sig = _hash_obj('chat-sig', {**message, 'msg_id': claimed})
            if sig != expected_sig:
                raise MeshError('invalid_proof', 'bad chat signature')
            return {'valid': True, 'msg_id': claimed}
        raise MeshError('unsupported', f'fake agent missing method {method}')

    def call(
        self,
        method: str,
        body: Optional[Dict[str, Any]] = None,
        payload: bytes = b'',
        *,
        timeout: float = 30.0,
    ) -> Tuple[Dict[str, Any], bytes]:
        del timeout
        if method != 'net.rpc_call':
            return self.call_json(method, body), b''
        request: Dict[str, Any] = body if isinstance(body, dict) else {}
        target = str(request.get('peer_device_key') or '')
        handler = self.rpc_targets.get(target)
        if handler is None:
            raise MeshError('not_found', f'fake rpc target unavailable: {target}')
        op = str(request.get('op') or '')
        space_id = str(request.get('space_id') or '')
        params: Dict[str, Any] = (
            request.get('params') if isinstance(request.get('params'), dict) else {}
        )
        try:
            resp, raw = handler(op, space_id, self.device_key, params, payload)
        except MeshError as err:
            return {'response': err.to_dict()}, b''
        return {'response': resp}, raw

    def close(self) -> None:
        pass


class _Rules:
    @staticmethod
    def opts(value: Any) -> Dict[str, Any]:
        return value if isinstance(value, dict) else {}

    @staticmethod
    def run(action: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        try:
            return action()
        except MeshError as err:
            return err.to_dict()
        except (TypeError, ValueError) as err:
            return {'success': False, 'code': 'bad_request', 'error': str(err)}
        except Exception as err:
            return {'success': False, 'code': 'internal', 'error': str(err)}

    @staticmethod
    def require_space_id(options: Dict[str, Any], explicit: str = '') -> str:
        sid = str(options.get('space_id') or explicit or '').strip()
        if not sid:
            raise MeshError('bad_request', '必须提供 space_id')
        return sid


RULES = _Rules()


class _FakeFiles:
    def __init__(self, base: Path) -> None:
        self._base = base

    def downloads_base_dir(self) -> Path:
        return self._base


class FakeCoord:
    """Minimal coordinator surface consumed by SpaceApi/ChatApi in unit tests."""

    def __init__(self, store: SpaceStore, agent: FakeAgent, downloads_base: Path) -> None:
        self.store = store
        self.agent = agent
        self.notifier = ChangeNotifier()
        self.root = store.root
        self.files = _FakeFiles(downloads_base)
        self._rpc_handler: Any = None

    def set_chat_rpc_handler(self, handler: Any) -> None:
        self._rpc_handler = handler

    def is_local_lan_opted_in(self, space_id: str) -> bool:
        del space_id
        return False

    def _wake_sync_and_bump(self, *, reconcile_tun: bool = False) -> int:
        del reconcile_tun
        return int(self.notifier.bump())

    def get_status(self, space_id: str = '') -> Dict[str, Any]:
        ident = self.agent.call_json('crypto.get_public_identity')
        ids = self.store.list_space_ids()
        active = space_id or (ids[0] if ids else '')
        summaries = [self.store.build_space_summary(sid, ident, {}) for sid in ids]
        active_summary = next((s for s in summaries if s['id'] == active), None)
        caps: Dict[str, bool] = {}
        snapshot: Optional[Dict[str, Any]] = None
        if active:
            snapshot = self.store.load_space_snapshot(active)
            _role, caps = self.store.compute_role_and_capabilities(snapshot, ident)
        result: Dict[str, Any] = {
            'success': True,
            'revision': self.notifier.revision,
            'epoch': self.notifier.epoch,
            'account': ident,
            'spaces': summaries,
            'space': active_summary,
            'capabilities': caps,
        }
        if isinstance(snapshot, dict):
            result['roster'] = snapshot.get('effective_roster')
            result['policy'] = snapshot.get('policy')
        return result

    def list_spaces(self) -> Dict[str, Any]:
        ident = self.agent.call_json('crypto.get_public_identity')
        ids = self.store.list_space_ids()
        return {
            'success': True,
            'spaces': [self.store.build_space_summary(sid, ident, {}) for sid in ids],
            'last_selected_space_id': ids[0] if ids else None,
        }

    def update_space_meta(self, space_id: str, **kwargs: Any) -> Dict[str, Any]:
        res = self.store.update_space_meta(space_id, **kwargs)
        self.notifier.bump()
        return res


_API_MODULES: Optional[Tuple[Any, Any, Any, Any]] = None


def _load_api_modules() -> Tuple[Any, Any, Any, Any]:
    global _API_MODULES
    cached = _API_MODULES
    if cached is not None:
        return cached
    root = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'backend'
    chat_spec = importlib.util.spec_from_file_location('test_gm_chat_api_mod', str(root / 'chat_api.py'))
    space_spec = importlib.util.spec_from_file_location('test_gm_space_api_mod', str(root / 'space_api.py'))
    governance_spec = importlib.util.spec_from_file_location(
        'test_gm_governance_api_mod', str(root / 'governance_api.py')
    )
    stickers_spec = importlib.util.spec_from_file_location(
        'test_gm_stickers_api_mod', str(root / 'stickers_api.py')
    )
    assert chat_spec is not None
    assert chat_spec.loader is not None
    assert space_spec is not None
    assert space_spec.loader is not None
    assert governance_spec is not None
    assert governance_spec.loader is not None
    assert stickers_spec is not None
    assert stickers_spec.loader is not None
    chat_mod = importlib.util.module_from_spec(chat_spec)
    chat_spec.loader.exec_module(chat_mod)
    space_mod = importlib.util.module_from_spec(space_spec)
    space_spec.loader.exec_module(space_mod)
    governance_mod = importlib.util.module_from_spec(governance_spec)
    governance_spec.loader.exec_module(governance_mod)
    stickers_mod = importlib.util.module_from_spec(stickers_spec)
    stickers_spec.loader.exec_module(stickers_mod)
    modules = (chat_mod, space_mod, stickers_mod, governance_mod)
    _API_MODULES = modules
    return modules


def _make_api(store: SpaceStore, agent: FakeAgent, downloads_base: Path) -> Dict[str, Any]:
    coord = FakeCoord(store, agent, downloads_base)
    chat_mod, space_mod, stickers_mod, governance_mod = _load_api_modules()
    chat_api = chat_mod.ChatApi(coord, RULES)
    space_api = space_mod.SpaceApi(coord, RULES)
    governance_api = governance_mod.GovernanceApi(coord, RULES)
    stickers_api = stickers_mod.StickersApi(coord, RULES, chat_api=chat_api)
    return {
        'coord': coord,
        'chat_api': chat_api,
        'space_api': space_api,
        'governance': governance_api,
        'stickers_api': stickers_api,
        'stickers_store': stickers_api.store,
        'store': store,
        'agent': agent,
        'notifier': coord.notifier,
        'chat_store': chat_api.store,
        'blobs': chat_api.blobs,
        'sid': store.list_space_ids()[0],
    }


def _build_env(tmp: Path, label: str, subnet: str) -> Dict[str, Any]:
    agent = FakeAgent(label)
    store = SpaceStore(tmp / f'{label}-root', agent)
    created = store.create_space(name='聊天空间', subnet=subnet)
    env = _make_api(store, agent, tmp / 'downloads')
    env['sid'] = created['space_id']
    return env


def _add_peer(
    tmp: Path,
    owner_env: Dict[str, Any],
    label: str = 'peer',
) -> Dict[str, Any]:
    owner_store: SpaceStore = owner_env['store']
    sid = owner_env['sid']
    peer_agent = FakeAgent(label)
    owner_store.approve_member_device(
        sid,
        peer_cert=peer_agent.device_cert,
        member_name=label,
    )
    peer_store = SpaceStore(tmp / f'{label}-root', peer_agent)
    peer_store.ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
    peer_env = _make_api(peer_store, peer_agent, tmp / 'downloads')
    peer_env['sid'] = sid
    owner_env['agent'].rpc_targets[peer_env['agent'].device_key] = peer_env['chat_store'].handle_inbound_rpc
    peer_env['agent'].rpc_targets[owner_env['agent'].device_key] = owner_env['chat_store'].handle_inbound_rpc
    return peer_env


def _grant_permissions(
    store: SpaceStore,
    sid: str,
    account_pub: str,
    permissions: List[str],
    *,
    name: str = '测试权限身份',
) -> Dict[str, Any]:
    role = store.upsert_space_role(
        sid,
        name=name,
        kind='permission',
        permissions=list(permissions),
    )['role']
    store.set_member_roles(sid, account_pub, [role['role_id']])
    return role


def _signed_message(
    agent: FakeAgent,
    space_id: str,
    *,
    channel_id: str = 'general',
    stream_id: str = 'a1' * 16,
    seq: int = 1,
    body: str,
    nonce: str,
    created_at: Optional[int] = None,
    reply_to: str = '',
    attachments: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    draft = {
        'schema': 'cubby.chat-message/1',
        'space_id': space_id,
        'channel_id': channel_id,
        'kind': 'text',
        'author_account': agent.identity['account_pub'],
        'author_device': agent.identity['device_key'],
        'stream_id': stream_id,
        'seq': seq,
        'prev_msg_id': '',
        'client_nonce': nonce,
        'created_at': int(time.time()) if created_at is None else created_at,
        'reply_to': reply_to,
        'body': body,
        'attachments': attachments or [],
    }
    return agent.call_json('crypto.sign_chat_message', draft)['message']


class ChatPersistenceTests(unittest.TestCase):
    """本地持久化、幂等、崩溃恢复、同步向量、未读与分页。"""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-chat-'))
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def _env(self, label: str = 'owner', subnet: str = '100.111.10.0/24') -> Dict[str, Any]:
        return _build_env(self._tmp / label, label, subnet)

    def test_nonce_idempotency_clock_skew_pagination_unread_and_cross_space_total(self) -> None:
        env = self._env('owner1', '100.111.10.0/24')
        sid = env['sid']
        chat_api = env['chat_api']
        space_api = env['space_api']
        chat_store = env['chat_store']
        notifier = env['notifier']
        peer_env = _add_peer(self._tmp, env, 'peer1')
        peer_agent = peer_env['agent']
        peer_key = peer_agent.device_key

        nonce1 = '11' * 16
        sent = chat_api.send_message(
            {'space_id': sid, 'channel_id': 'general', 'body': 'hello', 'client_nonce': nonce1}
        )
        self.assertTrue(sent['success'], sent)
        msg1 = sent['message']
        self.assertEqual(msg1['seq'], 1)
        self.assertEqual(len(msg1['stream_id']), 32)
        self.assertIn('delivered_peers', sent)
        self.assertIn('failed_peers', sent)

        rev_after_send = notifier.revision
        retry = chat_api.send_message(
            {'space_id': sid, 'channel_id': 'general', 'body': 'hello', 'client_nonce': nonce1}
        )
        self.assertTrue(retry['success'], retry)
        self.assertTrue(retry.get('idempotent'))
        self.assertEqual(retry['message']['msg_id'], msg1['msg_id'])
        self.assertEqual(notifier.revision, rev_after_send)
        conflict = chat_api.send_message(
            {'space_id': sid, 'channel_id': 'general', 'body': 'different', 'client_nonce': nonce1}
        )
        self.assertFalse(conflict['success'])
        self.assertEqual(conflict['code'], 'nonce_conflict')

        invalid_nonce = chat_api.send_message(
            {'space_id': sid, 'channel_id': 'general', 'body': 'x', 'client_nonce': 'short'}
        )
        self.assertEqual(invalid_nonce['code'], 'bad_request')
        too_large = chat_api.send_message(
            {
                'space_id': sid,
                'channel_id': 'general',
                'body': 'x' * 4001,
                'client_nonce': '12' * 16,
            }
        )
        self.assertEqual(too_large['code'], 'message_too_large')

        for idx in range(5):
            res = chat_api.send_message(
                {
                    'space_id': sid,
                    'channel_id': 'general',
                    'body': f'm{idx}',
                    'client_nonce': f'{idx + 20:032x}',
                }
            )
            self.assertTrue(res['success'], res)

        # 入站消息：真实推送、clockskew、非法签名与重复幂等。
        old_ts = int(time.time()) - 5000
        peer_msg = _signed_message(
            peer_agent,
            sid,
            stream_id='b2' * 16,
            seq=1,
            body='from-peer-old-ts',
            nonce='31' * 16,
            created_at=old_ts,
        )
        pushed = chat_store.handle_inbound_rpc(
            'chat.push', sid, peer_key, {'channel_id': 'general', 'message': peer_msg}
        )[0]
        self.assertTrue(pushed['success'], pushed)
        dup = chat_store.handle_inbound_rpc(
            'chat.push', sid, peer_key, {'message': peer_msg}
        )[0]
        self.assertTrue(dup.get('duplicate'))
        skew_msg = _signed_message(
            peer_agent,
            sid,
            stream_id='b2' * 16,
            seq=2,
            body='future',
            nonce='32' * 16,
            created_at=int(time.time()) + 1000,
        )
        with self.assertRaises(MeshError) as ctx_skew:
            chat_store.handle_inbound_rpc('chat.push', sid, peer_key, {'message': skew_msg})
        self.assertEqual(ctx_skew.exception.code, 'clock_skew')
        tampered = copy.deepcopy(peer_msg)
        tampered['body'] = 'tampered'
        with self.assertRaises(MeshError) as ctx_bad_sig:
            chat_store.handle_inbound_rpc('chat.push', sid, peer_key, {'message': tampered})
        self.assertEqual(ctx_bad_sig.exception.code, 'bad_request')
        wrong_author = copy.deepcopy(peer_msg)
        wrong_author['msg_id'] = '0' * 64
        wrong_author['author_device'] = env['agent'].device_key
        with self.assertRaises(MeshError) as ctx_wrong_author:
            chat_store.handle_inbound_rpc(
                'chat.push', sid, peer_key, {'message': wrong_author}
            )
        self.assertEqual(ctx_wrong_author.exception.code, 'forbidden')

        # 未读按 arrival_seq 计数：旧 created_at 的新到消息计未读。
        read_res = chat_api.list_channels({'space_id': sid})
        self.assertTrue(read_res['success'], read_res)
        general = next(ch for ch in read_res['channels'] if ch['channel_id'] == 'general')
        self.assertEqual(general['unread_count'], 1)
        self.assertGreaterEqual(notifier.revision, rev_after_send)

        status = space_api.get_status({'space_id': sid})
        self.assertTrue(status['success'], status)
        self.assertEqual(status['unread_total'], 1)
        summary = status['spaces'][0]
        self.assertEqual(summary['unread_count'], 1)
        self.assertIn('lan_discovery_enabled', summary)
        self.assertIn('local_lan_opt_in', summary)
        self.assertEqual(summary['lan_room_count'], 0)
        spaces_res = space_api.list_spaces({})
        self.assertEqual(spaces_res['unread_total'], 1)
        self.assertEqual(spaces_res['spaces'][0]['unread_count'], 1)

        before_mark = notifier.revision
        marked = chat_api.mark_channel_read({'space_id': sid, 'channel_id': 'general'})
        self.assertTrue(marked['success'], marked)
        self.assertEqual(marked['unread_count'], 0)
        self.assertEqual(marked['unread_total'], 0)
        self.assertGreater(notifier.revision, before_mark)
        bad_mark = chat_api.mark_channel_read(
            {'space_id': sid, 'channel_id': 'general', 'through_arrival_seq': 99999}
        )
        self.assertEqual(bad_mark['code'], 'bad_request')

        peer_msg2 = _signed_message(
            peer_agent,
            sid,
            stream_id='b2' * 16,
            seq=2,
            body='second-old-ts',
            nonce='33' * 16,
            created_at=old_ts,
        )
        chat_store.handle_inbound_rpc('chat.push', sid, peer_key, {'message': peer_msg2})
        self.assertEqual(chat_store.channel_unread_count(sid, 'general'), 1)

        # 跨空间未读合计。
        sid2 = env['store'].create_space(name='第二空间', subnet='100.111.11.0/24')['space_id']
        env['store'].approve_member_device(sid2, peer_cert=peer_agent.device_cert, member_name='peer1')
        msg_s2 = _signed_message(
            peer_agent,
            sid2,
            stream_id='c3' * 16,
            seq=1,
            body='space2',
            nonce='34' * 16,
            created_at=old_ts,
        )
        chat_store.handle_inbound_rpc('chat.push', sid2, peer_key, {'message': msg_s2})
        total_status = space_api.get_status({'space_id': sid})
        self.assertEqual(total_status['unread_total'], 2)
        per_space = {item['id']: item['unread_count'] for item in total_status['spaces']}
        self.assertEqual(per_space[sid], 1)
        self.assertEqual(per_space[sid2], 1)
        mark_s1 = chat_api.mark_channel_read({'space_id': sid, 'channel_id': 'general'})
        self.assertEqual(mark_s1['unread_total'], 1)

        # 稳定分页：按 (created_at, msg_id) 升序，游标为不透明字符串。
        page1 = chat_api.list_messages({'space_id': sid, 'channel_id': 'general', 'limit': 3})
        self.assertTrue(page1['success'], page1)
        self.assertEqual(len(page1['messages']), 3)
        self.assertTrue(page1['has_more'])
        self.assertIn('next_cursor', page1)
        cursor = page1['next_cursor']
        page2 = chat_api.list_messages(
            {'space_id': sid, 'channel_id': 'general', 'limit': 3, 'before_cursor': cursor}
        )
        self.assertTrue(page2['success'], page2)
        combined = page2['messages'] + page1['messages']
        keys = [(m['created_at'], m['msg_id']) for m in combined]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len({m['msg_id'] for m in combined}), len(combined))
        self.assertIn('local', page1['messages'][0])
        self.assertIn('arrival_seq', page1['messages'][0]['local'])
        self.assertIn('attachment_state', page1['messages'][0]['local'])
        bad_cursor = chat_api.list_messages(
            {'space_id': sid, 'channel_id': 'general', 'before_cursor': 'not-a-cursor'}
        )
        self.assertEqual(bad_cursor['code'], 'bad_request')
        bad_limit = chat_api.list_messages(
            {'space_id': sid, 'channel_id': 'general', 'limit': 101}
        )
        self.assertEqual(bad_limit['code'], 'bad_request')
        missing_channel = chat_api.list_messages(
            {'space_id': sid, 'channel_id': 'missing', 'limit': 10}
        )
        self.assertEqual(missing_channel['code'], 'not_found')

    def test_crash_recovery_reserved_intent_re_sign_commit_retire_and_corruption(self) -> None:
        env = self._env('owner2', '100.111.20.0/24')
        sid = env['sid']
        chat_api = env['chat_api']
        chat_store = env['chat_store']
        agent = env['agent']
        store = env['store']
        state_path = chat_store.stream_state_path(sid, 'general')
        messages_path = chat_store.messages_path(sid, 'general')

        first = chat_api.send_message(
            {'space_id': sid, 'channel_id': 'general', 'body': 'one', 'client_nonce': '41' * 16}
        )
        self.assertTrue(first['success'], first)
        msg1 = first['message']
        state = json.loads(state_path.read_text(encoding='utf-8'))
        old_stream = state['stream_id']
        self.assertEqual(state['pending']['state'], 'committed')
        self.assertEqual(state['next_seq'], 2)

        # 崩溃在签名前：reserved 且无消息 -> 以同 seq/msg_id/created_at 重新签名补写。
        draft2 = {
            'schema': 'cubby.chat-message/1',
            'space_id': sid,
            'channel_id': 'general',
            'kind': 'text',
            'author_account': agent.identity['account_pub'],
            'author_device': agent.device_key,
            'stream_id': old_stream,
            'seq': 2,
            'prev_msg_id': msg1['msg_id'],
            'client_nonce': '42' * 16,
            'created_at': int(time.time()),
            'reply_to': '',
            'body': 'two',
            'attachments': [],
        }
        msg_id2 = agent.call_json('crypto.compute_chat_message_id', draft2)['msg_id']
        state['pending'] = {
            'stream_id': old_stream,
            'seq': 2,
            'msg_id': msg_id2,
            'payload_hash': hashlib.sha256(b'two').hexdigest(),
            'client_nonce': '42' * 16,
            'created_at': draft2['created_at'],
            'state': 'reserved',
            'draft': draft2,
            'attachment_refs': [],
        }
        state_path.write_text(json.dumps(state), encoding='utf-8')
        recovered_store = ChatStore(store, agent, notifier=ChangeNotifier())
        recovered_state = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertEqual(recovered_state['pending']['state'], 'committed')
        self.assertEqual(recovered_state['next_seq'], 3)
        self.assertEqual(recovered_state['last_signed_msg_id'], msg_id2)
        records = recovered_store._load_channel_records(sid, 'general')
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1]['message']['msg_id'], msg_id2)
        self.assertEqual(records[1]['message']['seq'], 2)

        # 崩溃在追加后、committed 前：消息已在但状态仍 reserved -> 只补标 committed，不重复追加。
        draft3 = dict(draft2)
        draft3.update({
            'seq': 3,
            'prev_msg_id': msg_id2,
            'client_nonce': '43' * 16,
            'created_at': int(time.time()) + 1,
            'body': 'three',
        })
        signed3 = agent.call_json('crypto.sign_chat_message', draft3)['message']
        msg_id3 = signed3['msg_id']
        with open(messages_path, 'ab') as handle:
            handle.write(
                (json.dumps({
                    'arrival_seq': 3,
                    'received_at': int(time.time()),
                    'source': 'local',
                    'message': signed3,
                }, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
            )
        state = json.loads(state_path.read_text(encoding='utf-8'))
        state['pending'] = {
            'stream_id': old_stream,
            'seq': 3,
            'msg_id': msg_id3,
            'payload_hash': hashlib.sha256(b'three').hexdigest(),
            'client_nonce': '43' * 16,
            'created_at': draft3['created_at'],
            'state': 'reserved',
            'draft': draft3,
            'attachment_refs': [],
        }
        state_path.write_text(json.dumps(state), encoding='utf-8')
        recovered2 = ChatStore(store, agent, notifier=ChangeNotifier())
        recovered2_state = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertEqual(recovered2_state['pending']['state'], 'committed')
        self.assertEqual(recovered2_state['next_seq'], 4)
        records = recovered2._load_channel_records(sid, 'general')
        self.assertEqual(len(records), 3)
        self.assertEqual(sum(1 for r in records if r['message']['msg_id'] == msg_id3), 1)

        # 无法重建同一内容：reserved 退休旧流，从新 stream seq=1 开始，绝不复用旧流旧号。
        state = json.loads(state_path.read_text(encoding='utf-8'))
        state['pending'] = {
            'stream_id': old_stream,
            'seq': 4,
            'msg_id': 'f' * 64,
            'payload_hash': '0' * 64,
            'client_nonce': '44' * 16,
            'created_at': int(time.time()),
            'state': 'reserved',
            'draft': None,
            'attachment_refs': [],
        }
        state_path.write_text(json.dumps(state), encoding='utf-8')
        recovered3 = ChatStore(store, agent, notifier=ChangeNotifier())
        retired_state = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertIsNone(retired_state['pending'])
        self.assertNotEqual(retired_state['stream_id'], old_stream)
        self.assertEqual(retired_state['next_seq'], 1)
        self.assertTrue(any(item.get('stream_id') == old_stream for item in retired_state['retired_streams']))
        self.assertEqual(len(recovered3._load_channel_records(sid, 'general')), 3)
        new_send = recovered3.send_message(
            sid,
            channel_id='general',
            body='after-retire',
            client_nonce='45' * 16,
        )
        self.assertTrue(new_send['success'], new_send)
        self.assertEqual(new_send['message']['seq'], 1)
        self.assertEqual(new_send['message']['stream_id'], retired_state['stream_id'])
        self.assertNotEqual(new_send['message']['stream_id'], old_stream)
        self.assertEqual(len(recovered3._load_channel_records(sid, 'general')), 4)

        # 损坏 state 文件：丢弃旧流状态，生成全新 stream_id 从 seq=1，不猜测日志 max(seq)+1。
        state_path.write_text('{broken', encoding='utf-8')
        recovered4 = ChatStore(store, agent, notifier=ChangeNotifier())
        corrupt_send = recovered4.send_message(
            sid,
            channel_id='general',
            body='after-corrupt',
            client_nonce='46' * 16,
        )
        self.assertTrue(corrupt_send['success'], corrupt_send)
        self.assertEqual(corrupt_send['message']['seq'], 1)
        self.assertNotEqual(corrupt_send['message']['stream_id'], retired_state['stream_id'])
        self.assertEqual(len(recovered4._load_channel_records(sid, 'general')), 5)

    def test_equivocation_evidence_cap_and_stream_eviction_pinning(self) -> None:
        env = self._env('owner3', '100.111.30.0/24')
        sid = env['sid']
        chat_store = env['chat_store']
        peer_env = _add_peer(self._tmp, env, 'peer3')
        peer_agent = peer_env['agent']
        peer_key = peer_agent.device_key

        stream_a = 'a1' * 16
        msg_a = _signed_message(
            peer_agent, sid, stream_id=stream_a, seq=1, body='A', nonce='51' * 16
        )
        res_a = chat_store.handle_inbound_rpc('chat.push', sid, peer_key, {'message': msg_a})[0]
        self.assertTrue(res_a['success'], res_a)
        msg_b = _signed_message(
            peer_agent, sid, stream_id=stream_a, seq=1, body='B', nonce='52' * 16
        )
        res_b = chat_store.handle_inbound_rpc('chat.push', sid, peer_key, {'message': msg_b})[0]
        self.assertTrue(res_b.get('equivocation'), res_b)
        eq_file = chat_store.equivocations_path(sid)
        lines = eq_file.read_text(encoding='utf-8').splitlines()
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertEqual(entry['existing_msg_id'], msg_a['msg_id'])
        self.assertEqual(entry['new_msg_id'], msg_b['msg_id'])
        self.assertEqual(entry['existing_message']['body'], 'A')
        self.assertEqual(entry['new_message']['body'], 'B')
        repeat = chat_store.handle_inbound_rpc('chat.push', sid, peer_key, {'message': msg_b})[0]
        self.assertTrue(repeat.get('equivocation'), repeat)
        counts = json.loads(chat_store.equivocation_counts_path(sid).read_text(encoding='utf-8'))
        self.assertEqual(counts['channels']['general']['written'], 1)
        self.assertEqual(counts['channels']['general']['total'], 1)

        for idx in range(205):
            conflict = _signed_message(
                peer_agent,
                sid,
                stream_id=stream_a,
                seq=1,
                body=f'conflict-{idx}',
                nonce=f'{idx + 100:032x}',
            )
            chat_store.handle_inbound_rpc('chat.push', sid, peer_key, {'message': conflict})
        lines = eq_file.read_text(encoding='utf-8').splitlines()
        self.assertLessEqual(len(lines), 200)
        counts = json.loads(chat_store.equivocation_counts_path(sid).read_text(encoding='utf-8'))
        self.assertEqual(counts['channels']['general']['written'], 200)
        self.assertGreaterEqual(counts['channels']['general']['overflow'], 1)

        # 16 流上限：全部被留存消息引用时 pinned，不可淘汰，新流限速拒绝。
        env2 = self._env('owner3b', '100.111.31.0/24')
        sid2 = env2['sid']
        chat2 = env2['chat_store']
        peer2 = _add_peer(self._tmp, env2, 'peer3b')
        agent2 = peer2['agent']
        key2 = agent2.device_key
        stream_ids = [f'{idx:032x}' for idx in range(1, 18)]
        for idx in range(16):
            msg = _signed_message(
                agent2,
                sid2,
                stream_id=stream_ids[idx],
                seq=1,
                body=f'stream-{idx}',
                nonce=f'{idx + 500:032x}',
            )
            res = chat2.handle_inbound_rpc('chat.push', sid2, key2, {'message': msg})[0]
            self.assertTrue(res['success'], res)
        msg17 = _signed_message(
            agent2,
            sid2,
            stream_id=stream_ids[16],
            seq=1,
            body='stream-16',
            nonce=f'{600:032x}',
        )
        with self.assertRaises(MeshError) as ctx:
            chat2.handle_inbound_rpc('chat.push', sid2, key2, {'message': msg17})
        self.assertEqual(ctx.exception.code, 'rate_limited')

        import shell.groupmesh.chat_store as cs
        old_limit = cs.MAX_RETAINED_MESSAGES
        cs.MAX_RETAINED_MESSAGES = 1
        try:
            with chat2._channel_lock(sid2, 'general'):
                trimmed = chat2._enforce_retention_locked(sid2, 'general')
            self.assertGreaterEqual(trimmed['dropped'], 1)
        finally:
            cs.MAX_RETAINED_MESSAGES = old_limit
        msg17_retry = _signed_message(
            agent2,
            sid2,
            stream_id=stream_ids[16],
            seq=1,
            body='stream-16-again',
            nonce=f'{601:032x}',
        )
        res17 = chat2.handle_inbound_rpc('chat.push', sid2, key2, {'message': msg17_retry})[0]
        self.assertTrue(res17['success'], res17)
        meta = json.loads(chat2.streams_meta_path(sid2, 'general').read_text(encoding='utf-8'))
        author_streams = [v for v in meta['streams'].values() if v.get('author_device') == key2]
        self.assertLessEqual(len(author_streams), 16)

    def test_sync_vectors_discover_gaps_terminal_removed_fair_rotation_and_budget(self) -> None:
        env = self._env('owner4', '100.111.40.0/24')
        sid = env['sid']
        chat_store = env['chat_store']
        owner_key = env['agent'].device_key
        peer_env = _add_peer(self._tmp, env, 'peer4')
        peer_agent = peer_env['agent']
        peer_key = peer_agent.device_key
        stream = 'a4' * 16
        seqs = [1, 2, 3, 4, 6, 7]
        signed_messages: Dict[int, Dict[str, Any]] = {}
        for idx, seq in enumerate(seqs):
            msg = _signed_message(
                peer_agent,
                sid,
                stream_id=stream,
                seq=seq,
                body=f'gap-{seq}',
                nonce=f'{idx + 700:032x}',
            )
            signed_messages[seq] = msg
            res = chat_store.handle_inbound_rpc('chat.push', sid, peer_key, {'message': msg})[0]
            self.assertTrue(res['success'], res)
        state = chat_store.compute_stream_state(sid, 'general', peer_key, stream)
        self.assertEqual(state['floor_seq'], 1)
        self.assertEqual(state['contiguous_to'], 4)
        self.assertEqual(state['gap_at'], 5)
        self.assertEqual(state['gap_status'], 'missing')
        self.assertFalse(state['removed'])

        empty_discover = chat_store.handle_inbound_rpc(
            'chat.sync',
            sid,
            owner_key,
            {'channel_id': 'general', 'streams': {}, 'discover_streams': True},
        )[0]
        self.assertTrue(empty_discover['success'], empty_discover)
        self.assertEqual(empty_discover['messages'], [])
        found = [
            item for item in empty_discover['available_streams']
            if item['author_device'] == peer_key and item['stream_id'] == stream
        ]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['contiguous_to'], 4)
        self.assertFalse(found[0]['removed'])

        key = f'{peer_key}:{stream}'
        gap_resp = chat_store.handle_inbound_rpc(
            'chat.sync',
            sid,
            owner_key,
            {
                'channel_id': 'general',
                'streams': {key: {'contiguous_to': 4}},
                'discover_streams': False,
                'max_messages': 50,
            },
        )[0]
        self.assertEqual(gap_resp['stream_states'][key]['contiguous_to'], 4)
        self.assertEqual(gap_resp['stream_states'][key]['gap_at'], 5)
        self.assertEqual(gap_resp['stream_states'][key]['gap_status'], 'missing')
        self.assertEqual([m['seq'] for m in gap_resp['messages']], [6, 7])

        # 请求方收到缺口后水位不推进；全部候选穷尽后进入 unrecoverable 终态。
        reader_store = peer_env['store']
        reader_agent = peer_env['agent']
        reader_chat = ChatStore(reader_store, reader_agent, notifier=ChangeNotifier())
        reader_chat.apply_sync_response(
            sid,
            'general',
            {
                'success': True,
                'space_id': sid,
                'channel_id': 'general',
                'messages': [signed_messages[seq] for seq in (1, 2, 3, 4)],
                'stream_states': {},
                'available_streams': [],
                'has_more': False,
            },
            peer_device_key=owner_key,
            online_peer_keys=[owner_key, 'other-online-peer'],
        )
        reader_chat.apply_sync_response(
            sid,
            'general',
            gap_resp,
            peer_device_key=owner_key,
            online_peer_keys=[owner_key, 'other-online-peer'],
        )
        reader_state = reader_chat.compute_stream_state(sid, 'general', peer_key, stream)
        self.assertEqual(reader_state['contiguous_to'], 4)
        self.assertEqual(reader_state['gap_at'], 5)
        self.assertEqual(reader_state['gap_status'], 'missing')
        listed = reader_chat.list_messages(sid, 'general', limit=50)
        self.assertEqual(sorted(m['seq'] for m in listed['messages']), sorted(seqs))
        self.assertIn('floor_notice', listed)
        self.assertTrue(listed['floor_notice']['missing_history'])

        reader_chat.apply_sync_response(
            sid,
            'general',
            gap_resp,
            peer_device_key=owner_key,
            online_peer_keys=[owner_key],
        )
        terminal_state = reader_chat.compute_stream_state(sid, 'general', peer_key, stream)
        self.assertEqual(terminal_state['gap_status'], 'unrecoverable')

        # 移除作者后：removed 终态、不转播消息，但本机历史保留只读。
        env['store'].remove_device(sid, peer_key)
        removed_resp = chat_store.handle_inbound_rpc(
            'chat.sync',
            sid,
            owner_key,
            {
                'channel_id': 'general',
                'streams': {key: {'contiguous_to': 0}},
                'discover_streams': True,
            },
        )[0]
        self.assertTrue(removed_resp['stream_states'][key]['removed'])
        self.assertEqual(removed_resp['messages'], [])
        self.assertFalse(any(
            item['author_device'] == peer_key for item in removed_resp['available_streams']
        ))
        kept_history = chat_store.list_messages(sid, 'general', limit=50)
        self.assertEqual(sorted(m['seq'] for m in kept_history['messages']), sorted(seqs))

        # 公平轮转与响应字节预算。
        env_fair = self._env('owner4b', '100.111.41.0/24')
        sid_fair = env_fair['sid']
        chat_fair = env_fair['chat_store']
        peer_fair = _add_peer(self._tmp, env_fair, 'peer4b')
        agent_fair = peer_fair['agent']
        key_fair = agent_fair.device_key
        streams = ['a5' * 16, 'b5' * 16, 'c5' * 16]
        for s_idx, stream_id in enumerate(streams):
            for seq in range(1, 6):
                body = 'x' * 1000 if s_idx == 0 else f'body-{seq}'
                msg = _signed_message(
                    agent_fair,
                    sid_fair,
                    stream_id=stream_id,
                    seq=seq,
                    body=body,
                    nonce=f'{s_idx * 100 + seq + 800:032x}',
                )
                res = chat_fair.handle_inbound_rpc(
                    'chat.push', sid_fair, key_fair, {'message': msg}
                )[0]
                self.assertTrue(res['success'], res)
        vec = {
            f'{key_fair}:{streams[0]}': {'contiguous_to': 0},
            f'{key_fair}:{streams[1]}': {'contiguous_to': 0},
            f'{key_fair}:{streams[2]}': {'contiguous_to': 0},
        }
        fair_resp = chat_fair.handle_inbound_rpc(
            'chat.sync',
            sid_fair,
            env_fair['agent'].device_key,
            {
                'channel_id': 'general',
                'streams': vec,
                'discover_streams': False,
                'max_messages': 10,
            },
        )[0]
        self.assertEqual(len(fair_resp['messages']), 10)
        self.assertTrue(fair_resp['has_more'])
        first_three = [m['stream_id'] for m in fair_resp['messages'][:3]]
        self.assertEqual(first_three, streams)
        counts = {sid_: 0 for sid_ in streams}
        for msg in fair_resp['messages']:
            counts[msg['stream_id']] += 1
        self.assertEqual(sorted(counts.values()), [3, 3, 4])
        self.assertLessEqual(len(_canonical(fair_resp)), 512 * 1024)

        import shell.groupmesh.chat_store as cs
        old_sync_bytes = cs.MAX_SYNC_BYTES
        cs.MAX_SYNC_BYTES = 4500
        try:
            budget_resp = chat_fair.handle_inbound_rpc(
                'chat.sync',
                sid_fair,
                env_fair['agent'].device_key,
                {
                    'channel_id': 'general',
                    'streams': vec,
                    'discover_streams': False,
                    'max_messages': 50,
                },
            )[0]
            self.assertLessEqual(len(_canonical(budget_resp)), 4500)
            self.assertLess(len(budget_resp['messages']), 15)
            self.assertTrue(budget_resp['has_more'])
        finally:
            cs.MAX_SYNC_BYTES = old_sync_bytes

    def test_chat_sync_request_limits_rate_limit_and_metadata_budget(self) -> None:
        env = self._env('owner_sync_hard', '100.111.42.0/24')
        sid = env['sid']
        chat_store = env['chat_store']
        peer_key = env['agent'].device_key
        import shell.groupmesh.chat_store as cs

        too_many = {
            f"{'a' * 16}:{idx:032x}": {'contiguous_to': 0}
            for idx in range(cs.MAX_SYNC_REQUEST_STREAMS + 1)
        }
        with self.assertRaises(MeshError) as ctx:
            chat_store.handle_inbound_rpc(
                'chat.sync',
                sid,
                peer_key,
                {'channel_id': 'general', 'streams': too_many},
            )
        self.assertEqual(ctx.exception.code, 'bad_request')

        chat_store._sync_times.clear()
        old_rate_limit = cs.SYNC_RATE_LIMIT_PER_MINUTE
        cs.SYNC_RATE_LIMIT_PER_MINUTE = 2
        try:
            for _ in range(2):
                ok = chat_store.handle_inbound_rpc(
                    'chat.sync',
                    sid,
                    peer_key,
                    {'channel_id': 'general', 'streams': {}, 'discover_streams': False},
                )[0]
                self.assertTrue(ok['success'], ok)
            with self.assertRaises(MeshError) as ctx_rate:
                chat_store.handle_inbound_rpc(
                    'chat.sync',
                    sid,
                    peer_key,
                    {'channel_id': 'general', 'streams': {}, 'discover_streams': False},
                )
            self.assertEqual(ctx_rate.exception.code, 'rate_limited')
        finally:
            cs.SYNC_RATE_LIMIT_PER_MINUTE = old_rate_limit

        long_author = 'a' * 3000
        vectors = {
            f'{long_author}:{idx:032x}': {'contiguous_to': 0}
            for idx in range(cs.MAX_SYNC_REQUEST_STREAMS)
        }
        response = chat_store._build_sync_response(
            sid,
            'general',
            vectors,
            False,
            50,
        )
        encoded = json.dumps(response, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.assertLessEqual(len(encoded), cs.MAX_SYNC_BYTES)
        self.assertTrue(response.get('truncated'))
        self.assertTrue(response['has_more'])
        self.assertLess(len(response['stream_states']), len(vectors))

    def test_dag_stale_policy_leaf_does_not_block_and_real_conflict_still_does(self) -> None:
        env = self._env('owner_dag_leaf', '100.111.43.0/24')
        sid = env['sid']
        owner_store = env['store']
        peer1 = _add_peer(self._tmp, env, 'dag_leaf_p1')
        peer2 = _add_peer(self._tmp, env, 'dag_leaf_p2')
        role1 = _grant_permissions(
            owner_store, sid, peer1['agent'].account_pub,
            ['manage_channels', 'manage_network'], name='旧分支权限身份',
        )
        _grant_permissions(
            owner_store, sid, peer2['agent'].account_pub,
            ['manage_channels', 'manage_network'], name='新分支权限身份',
        )
        base_bundle = owner_store.export_space_bundle(sid)
        peer1['store'].ingest_space_bundle(sid, base_bundle)
        peer2['store'].ingest_space_bundle(sid, base_bundle)

        old_branch = peer1['chat_api'].create_channel(
            {'space_id': sid, 'name': 'old-policy-branch'}
        )
        self.assertTrue(old_branch['success'], old_branch)
        old_snap = peer1['store'].load_space_snapshot(sid)
        old_head = old_snap['roster_heads'][0]
        old_roster = copy.deepcopy(old_snap['rosters'][old_head])

        upgraded = owner_store.upsert_space_role(
            sid, role_id=role1['role_id'], name='已更新权限身份',
        )
        self.assertTrue(upgraded['success'], upgraded)
        self.assertGreater(upgraded['policy_version'], old_snap['policy']['version'])
        combined = owner_store.export_space_bundle(sid)
        ordered_rosters = {old_head: old_roster}
        for rid, roster in combined['rosters'].items():
            if rid != old_head:
                ordered_rosters[rid] = roster
        combined['rosters'] = ordered_rosters
        peer2['store'].ingest_space_bundle(sid, combined)
        snap = peer2['store'].load_space_snapshot(sid)
        self.assertFalse(snap['conflicted'])
        self.assertEqual(len(snap['roster_heads']), 1)
        self.assertIn(old_head, snap['rosters'])
        self.assertNotIn(old_head, snap['roster_heads'])

        created = peer2['chat_api'].create_channel(
            {'space_id': sid, 'name': 'after-policy-upgrade'}
        )
        self.assertTrue(created['success'], created)
        lan = peer2['space_api'].update_space_meta(
            {'space_id': sid, 'lan_discovery_enabled': True}
        )
        self.assertTrue(lan['success'], lan)

        conflict_env = self._env('owner_dag_conflict', '100.111.44.0/24')
        conflict_sid = conflict_env['sid']
        conflict_owner = conflict_env['store']
        conflict_peer = _add_peer(self._tmp, conflict_env, 'dag_conflict_peer')
        conflict_peer['store'].ingest_space_bundle(
            conflict_sid, conflict_owner.export_space_bundle(conflict_sid)
        )
        _grant_permissions(
            conflict_owner, conflict_sid, conflict_peer['agent'].account_pub,
            ['manage_channels', 'manage_network'],
        )
        conflict_bundle = conflict_owner.export_space_bundle(conflict_sid)
        conflict_peer['store'].ingest_space_bundle(conflict_sid, conflict_bundle)
        self.assertTrue(
            conflict_env['chat_api'].create_channel(
                {'space_id': conflict_sid, 'name': 'owner-side'}
            )['success']
        )
        self.assertTrue(
            conflict_peer['chat_api'].create_channel(
                {'space_id': conflict_sid, 'name': 'peer-side'}
            )['success']
        )
        conflict_owner.ingest_space_bundle(
            conflict_sid, conflict_peer['store'].export_space_bundle(conflict_sid)
        )
        conflicted_snap = conflict_owner.load_space_snapshot(conflict_sid)
        self.assertTrue(conflicted_snap['conflicted'])
        refused_channel = conflict_env['chat_api'].create_channel(
            {'space_id': conflict_sid, 'name': 'must-fail'}
        )
        self.assertEqual(refused_channel['code'], 'space_conflicted')
        refused_lan = conflict_env['space_api'].update_space_meta(
            {'space_id': conflict_sid, 'lan_discovery_enabled': True}
        )
        self.assertEqual(refused_lan['code'], 'space_conflicted')

    def test_attachment_metadata_filters_invalid_authors_and_prefers_local_size_match(self) -> None:
        env = self._env('owner_meta_decoy', '100.111.45.0/24')
        sid = env['sid']
        owner_chat = env['chat_store']
        owner_store = env['store']
        real_peer = _add_peer(self._tmp, env, 'meta_real_peer')
        decoy_peer = _add_peer(self._tmp, env, 'meta_decoy_peer')
        created = env['chat_api'].create_channel({
            'space_id': sid,
            'name': 'aa-decoy',
            'channel_id': 'aa-decoy',
        })
        self.assertTrue(created['success'], created)

        real_data = b'\x89PNG\r\n\x1a\n' + b'real-data'
        real_sha = hashlib.sha256(real_data).hexdigest()
        pinned_dir = owner_store.space_dir(sid) / 'chat-blobs' / 'pinned'
        pinned_dir.mkdir(parents=True, exist_ok=True)
        (pinned_dir / real_sha).write_bytes(real_data)

        decoy_msg = _signed_message(
            decoy_peer['agent'],
            sid,
            channel_id='aa-decoy',
            stream_id='b1' * 16,
            seq=1,
            body='',
            nonce='d1' * 16,
            attachments=[{
                'kind': 'image',
                'name': 'evil.png',
                'mime': 'image/png',
                'size': 999999,
                'sha256': real_sha,
            }],
        )
        pushed_decoy = owner_chat.handle_inbound_rpc(
            'chat.push',
            sid,
            decoy_peer['agent'].device_key,
            {'message': decoy_msg},
        )[0]
        self.assertTrue(pushed_decoy['success'], pushed_decoy)
        real_msg = _signed_message(
            real_peer['agent'],
            sid,
            channel_id='general',
            stream_id='b2' * 16,
            seq=1,
            body='',
            nonce='d2' * 16,
            attachments=[{
                'kind': 'image',
                'name': 'real.png',
                'mime': 'image/png',
                'size': len(real_data),
                'sha256': real_sha,
            }],
        )
        pushed_real = owner_chat.handle_inbound_rpc(
            'chat.push',
            sid,
            real_peer['agent'].device_key,
            {'message': real_msg},
        )[0]
        self.assertTrue(pushed_real['success'], pushed_real)
        meta = owner_chat.attachment_meta_for_sha(sid, real_sha)
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertEqual(meta['name'], 'real.png')
        self.assertEqual(meta['size'], len(real_data))

        outsider = FakeAgent('meta_outsider')
        outsider_data = b'\x89PNG\r\n\x1a\n' + b'outsider'
        outsider_sha = hashlib.sha256(outsider_data).hexdigest()
        outsider_msg = _signed_message(
            outsider,
            sid,
            channel_id='general',
            stream_id='b3' * 16,
            seq=1,
            body='',
            nonce='d3' * 16,
            attachments=[{
                'kind': 'image',
                'name': 'outsider.png',
                'mime': 'image/png',
                'size': len(outsider_data),
                'sha256': outsider_sha,
            }],
        )
        record = {
            'arrival_seq': 9999,
            'received_at': int(time.time()),
            'source': 'push',
            'message': outsider_msg,
        }
        with owner_chat.messages_path(sid, 'general').open('ab') as handle:
            handle.write(
                (json.dumps(record, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
            )
        self.assertIsNone(owner_chat.attachment_meta_for_sha(sid, outsider_sha))

    def test_upload_cleanup_uses_latest_activity_and_serializes_quota_reservation(self) -> None:
        env = self._env('owner_upload_ttl', '100.111.46.0/24')
        sid = env['sid']
        blobs = env['blobs']
        data = b'slow-upload'
        sha = hashlib.sha256(data).hexdigest()
        began = blobs.begin_upload(
            sid,
            name='slow.bin',
            mime='application/octet-stream',
            total_size=len(data),
            expected_sha256=sha,
        )
        upload_id = began['upload_id']
        part = blobs.part_path(sid, upload_id)
        part.write_bytes(b's')
        old_ts = int(time.time()) - 1200
        meta = blobs._load_upload_meta(sid, upload_id)
        assert isinstance(meta, dict)
        meta['created_at'] = old_ts
        meta['updated_at'] = int(time.time())
        blobs.meta_path(sid, upload_id).write_text(
            json.dumps(meta, ensure_ascii=False), encoding='utf-8'
        )
        os.utime(part, None)
        self.assertEqual(blobs.cleanup_orphans(sid), 0)
        self.assertTrue(blobs.meta_path(sid, upload_id).is_file())
        meta['updated_at'] = old_ts
        blobs.meta_path(sid, upload_id).write_text(
            json.dumps(meta, ensure_ascii=False), encoding='utf-8'
        )
        os.utime(part, (old_ts, old_ts))
        self.assertGreaterEqual(blobs.cleanup_orphans(sid), 1)
        self.assertFalse(blobs.meta_path(sid, upload_id).exists())

        ready_began = blobs.begin_upload(
            sid,
            name='ready.bin',
            mime='application/octet-stream',
            total_size=len(data),
            expected_sha256=sha,
        )
        ready_id = ready_began['upload_id']
        appended = blobs.append_chunk(
            sid,
            upload_id=ready_id,
            offset=0,
            data_b64=base64.b64encode(data).decode('ascii'),
        )
        self.assertTrue(appended['success'], appended)
        finished = blobs.finish_upload(sid, ready_id)
        self.assertTrue(finished['success'], finished)
        ready_meta = blobs._load_upload_meta(sid, ready_id)
        assert isinstance(ready_meta, dict)
        ready_meta['created_at'] = old_ts
        ready_meta['finished_at'] = int(time.time())
        ready_meta['updated_at'] = int(time.time())
        blobs.meta_path(sid, ready_id).write_text(
            json.dumps(ready_meta, ensure_ascii=False), encoding='utf-8'
        )
        os.utime(blobs.ready_path(sid, ready_id), None)
        self.assertEqual(blobs.cleanup_orphans(sid), 0)
        self.assertTrue(blobs.meta_path(sid, ready_id).is_file())
        ready_meta['finished_at'] = old_ts
        ready_meta['updated_at'] = old_ts
        blobs.meta_path(sid, ready_id).write_text(
            json.dumps(ready_meta, ensure_ascii=False), encoding='utf-8'
        )
        os.utime(blobs.ready_path(sid, ready_id), (old_ts, old_ts))
        self.assertGreaterEqual(blobs.cleanup_orphans(sid), 1)
        self.assertFalse(blobs.meta_path(sid, ready_id).exists())

        barrier = threading.Barrier(12)

        def begin_one(idx: int) -> Dict[str, Any]:
            barrier.wait(timeout=5.0)
            try:
                return blobs.begin_upload(
                    sid,
                    name=f'parallel-{idx}.bin',
                    mime='application/octet-stream',
                    total_size=1,
                    expected_sha256=hashlib.sha256(b'x').hexdigest(),
                )
            except MeshError as err:
                return {'success': False, **err.to_dict()}

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(begin_one, range(12)))
        success_ids = [item['upload_id'] for item in results if item.get('success')]
        self.assertEqual(len(success_ids), 8, results)
        for uid in success_ids:
            blobs.abort_upload(sid, uid)

    def test_attachment_upload_state_machine_pinned_save_and_protected_paths(self) -> None:
        env = self._env('owner5', '100.111.50.0/24')
        sid = env['sid']
        chat_api = env['chat_api']
        blobs = env['blobs']
        store = env['store']

        data = b'\x89PNG\r\n\x1a\n' + b'p' * (300 * 1024)
        sha = hashlib.sha256(data).hexdigest()
        bad_name = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': '../evil.png',
                'mime': 'image/png',
                'total_size': len(data),
                'expected_sha256': sha,
            }
        )
        self.assertEqual(bad_name['code'], 'bad_request')
        bad_mime = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'ok.png',
                'mime': 'not-a-mime',
                'total_size': len(data),
                'expected_sha256': sha,
            }
        )
        self.assertEqual(bad_mime['code'], 'bad_request')
        too_big = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'big.png',
                'mime': 'image/png',
                'total_size': 256 * 1024 * 1024 + 1,
                'expected_sha256': sha,
            }
        )
        self.assertEqual(too_big['code'], 'size_exceeded')

        began = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'map.png',
                'mime': 'image/png',
                'total_size': len(data),
                'expected_sha256': sha,
            }
        )
        self.assertTrue(began['success'], began)
        upload_id = began['upload_id']
        self.assertEqual(len(upload_id), 32)
        self.assertEqual(began['chunk_size'], 262144)
        self.assertEqual(began['state'], 'uploading')

        first_chunk = data[:262144]
        second_chunk = data[262144:]
        wrong_offset = chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': upload_id,
                'offset': 10,
                'data_b64': base64.b64encode(first_chunk).decode('ascii'),
            }
        )
        self.assertEqual(wrong_offset['code'], 'invalid_offset')
        oversized_chunk = chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': upload_id,
                'offset': 0,
                'data_b64': base64.b64encode(b'z' * 262145).decode('ascii'),
            }
        )
        self.assertEqual(oversized_chunk['code'], 'size_exceeded')
        appended = chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': upload_id,
                'offset': 0,
                'data_b64': base64.b64encode(first_chunk).decode('ascii'),
            }
        )
        self.assertTrue(appended['success'], appended)
        self.assertEqual(appended['received_bytes'], len(first_chunk))
        duplicate = chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': upload_id,
                'offset': 0,
                'data_b64': base64.b64encode(first_chunk).decode('ascii'),
            }
        )
        self.assertTrue(duplicate['success'], duplicate)
        self.assertEqual(duplicate['received_bytes'], len(first_chunk))
        unfinished = chat_api.chat_finish_attachment_upload(
            {'space_id': sid, 'upload_id': upload_id}
        )
        self.assertEqual(unfinished['code'], 'blob_mismatch')
        appended2 = chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': upload_id,
                'offset': len(first_chunk),
                'data_b64': base64.b64encode(second_chunk).decode('ascii'),
            }
        )
        self.assertTrue(appended2['success'], appended2)
        self.assertEqual(appended2['received_bytes'], len(data))
        finished = chat_api.chat_finish_attachment_upload(
            {'space_id': sid, 'upload_id': upload_id}
        )
        self.assertTrue(finished['success'], finished)
        self.assertEqual(finished['state'], 'ready')
        ref = finished['attachment_ref']
        self.assertEqual(ref['kind'], 'image')
        self.assertEqual(ref['size'], len(data))
        self.assertEqual(ref['sha256'], sha)
        second_finish = chat_api.chat_finish_attachment_upload(
            {'space_id': sid, 'upload_id': upload_id}
        )
        self.assertFalse(second_finish['success'])

        mismatch_begin = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'wrong.bin',
                'mime': 'application/octet-stream',
                'total_size': 3,
                'expected_sha256': hashlib.sha256(b'abc').hexdigest(),
            }
        )
        mismatch_id = mismatch_begin['upload_id']
        chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': mismatch_id,
                'offset': 0,
                'data_b64': base64.b64encode(b'xyz').decode('ascii'),
            }
        )
        mismatch_finish = chat_api.chat_finish_attachment_upload(
            {'space_id': sid, 'upload_id': mismatch_id}
        )
        self.assertEqual(mismatch_finish['code'], 'blob_mismatch')
        aborted = chat_api.chat_abort_attachment_upload(
            {'space_id': sid, 'upload_id': mismatch_id}
        )
        self.assertTrue(aborted['success'], aborted)
        aborted_again = chat_api.chat_abort_attachment_upload(
            {'space_id': sid, 'upload_id': mismatch_id}
        )
        self.assertTrue(aborted_again['success'], aborted_again)

        over_begin = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'over.bin',
                'mime': 'application/octet-stream',
                'total_size': 2,
                'expected_sha256': hashlib.sha256(b'12').hexdigest(),
            }
        )
        over_id = over_begin['upload_id']
        over_chunk = chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': over_id,
                'offset': 0,
                'data_b64': base64.b64encode(b'123').decode('ascii'),
            }
        )
        self.assertEqual(over_chunk['code'], 'size_exceeded')
        after_abort = chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': over_id,
                'offset': 0,
                'data_b64': base64.b64encode(b'12').decode('ascii'),
            }
        )
        self.assertEqual(after_abort['code'], 'upload_not_found')

        # 并发上传上限 8 与 staging 配额。
        ids = []
        for idx in range(8):
            res = chat_api.chat_begin_attachment_upload(
                {
                    'space_id': sid,
                    'name': f'f{idx}.bin',
                    'mime': 'application/octet-stream',
                    'total_size': 1,
                    'expected_sha256': hashlib.sha256(b'a').hexdigest(),
                }
            )
            self.assertTrue(res['success'], res)
            ids.append(res['upload_id'])
        ninth = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'f9.bin',
                'mime': 'application/octet-stream',
                'total_size': 1,
                'expected_sha256': hashlib.sha256(b'a').hexdigest(),
            }
        )
        self.assertEqual(ninth['code'], 'rate_limited')
        for uid in ids:
            chat_api.chat_abort_attachment_upload({'space_id': sid, 'upload_id': uid})
        import shell.groupmesh.chat_blobs as cb
        old_staging = cb.MAX_STAGING_BYTES
        cb.MAX_STAGING_BYTES = 10
        try:
            quota = chat_api.chat_begin_attachment_upload(
                {
                    'space_id': sid,
                    'name': 'quota.bin',
                    'mime': 'application/octet-stream',
                    'total_size': 11,
                    'expected_sha256': hashlib.sha256(b'a').hexdigest(),
                }
            )
            self.assertEqual(quota['code'], 'chat_storage_full')
        finally:
            cb.MAX_STAGING_BYTES = old_staging

        # 发送持有引用并转 pinned；相同 nonce 重试在上传元数据已清理后仍幂等。
        sent = chat_api.send_message(
            {
                'space_id': sid,
                'channel_id': 'general',
                'body': 'see map',
                'attachments': [{'upload_id': upload_id, 'sha256': sha}],
                'client_nonce': 'f1' * 16,
            }
        )
        self.assertTrue(sent['success'], sent)
        pinned = store.space_dir(sid) / 'chat-blobs' / 'pinned' / sha
        self.assertTrue(pinned.is_file())
        self.assertEqual(pinned.read_bytes(), data)
        self.assertFalse(blobs.ready_path(sid, upload_id).exists())
        self.assertFalse(blobs.meta_path(sid, upload_id).exists())
        listed = chat_api.list_messages({'space_id': sid, 'channel_id': 'general'})
        att_state = listed['messages'][0]['local']['attachment_state']
        self.assertEqual(att_state[sha], 'pinned')
        listed_att = listed['messages'][0]['attachments'][0]
        self.assertFalse(listed_att['has_thumb'])
        self.assertIsNone(listed_att['duration_ms'])
        idempotent = chat_api.send_message(
            {
                'space_id': sid,
                'channel_id': 'general',
                'body': 'see map',
                'attachments': [{'upload_id': upload_id, 'sha256': sha}],
                'client_nonce': 'f1' * 16,
            }
        )
        self.assertTrue(idempotent['success'], idempotent)
        self.assertEqual(idempotent['message']['msg_id'], sent['message']['msg_id'])

        # save_chat_attachment 默认不覆盖 + 受保护路径 + 符号链接/相对路径拒绝。
        saved = chat_api.save_chat_attachment({'space_id': sid, 'sha256': sha})
        self.assertTrue(saved['success'], saved)
        saved_path = Path(saved['local_path'])
        self.assertTrue(saved_path.is_file())
        self.assertEqual(saved_path.read_bytes(), data)
        self.assertEqual(saved['bytes'], len(data))
        saved2 = chat_api.save_chat_attachment({'space_id': sid, 'sha256': sha})
        self.assertTrue(saved2['success'], saved2)
        self.assertNotEqual(saved2['local_path'], saved['local_path'])
        self.assertTrue(Path(saved2['local_path']).name.startswith('map ('))

        dest_dir = self._tmp / 'save-dest'
        dest_dir.mkdir()
        explicit = chat_api.save_chat_attachment(
            {'space_id': sid, 'sha256': sha, 'destination': str(dest_dir)}
        )
        self.assertTrue(explicit['success'], explicit)
        target = Path(explicit['local_path'])
        target.write_bytes(b'old')
        overwrite_false = chat_api.save_chat_attachment(
            {'space_id': sid, 'sha256': sha, 'destination': str(dest_dir)}
        )
        self.assertTrue(overwrite_false['success'], overwrite_false)
        self.assertNotEqual(overwrite_false['local_path'], explicit['local_path'])
        self.assertEqual(target.read_bytes(), b'old')
        overwrite_true = chat_api.save_chat_attachment(
            {
                'space_id': sid,
                'sha256': sha,
                'destination': str(dest_dir),
                'overwrite': True,
            }
        )
        self.assertTrue(overwrite_true['success'], overwrite_true)
        self.assertEqual(Path(overwrite_true['local_path']).read_bytes(), data)
        protected_dest = store.space_dir(sid) / 'chat-blobs' / 'staging'
        protected_dest.mkdir(parents=True, exist_ok=True)
        denied = chat_api.save_chat_attachment(
            {'space_id': sid, 'sha256': sha, 'destination': str(protected_dest)}
        )
        self.assertEqual(denied['code'], 'policy_permission_denied')
        denied_file = chat_api.save_chat_attachment(
            {
                'space_id': sid,
                'sha256': sha,
                'destination': str(store.space_dir(sid) / 'auto-invites.json'),
            }
        )
        self.assertEqual(denied_file['code'], 'policy_permission_denied')
        relative = chat_api.save_chat_attachment(
            {'space_id': sid, 'sha256': sha, 'destination': 'relative-dir'}
        )
        self.assertEqual(relative['code'], 'bad_request')
        bad_overwrite = chat_api.save_chat_attachment(
            {'space_id': sid, 'sha256': sha, 'overwrite': 'yes'}
        )
        self.assertEqual(bad_overwrite['code'], 'bad_request')

        self.assertEqual(INLINE_IMAGE_MIME_WHITELIST, frozenset({
            'image/png', 'image/jpeg', 'image/webp', 'image/gif',
        }))
        self.assertEqual(INLINE_VIDEO_MIME_WHITELIST, frozenset({'video/mp4', 'video/webm'}))
        self.assertTrue(is_inline_preview_mime('image/webp'))
        self.assertTrue(is_inline_preview_mime('video/mp4'))
        self.assertTrue(is_inline_video_mime('video/webm'))
        self.assertTrue(is_inline_image_mime('image/png'))
        self.assertFalse(is_inline_image_mime('video/mp4'))
        self.assertFalse(is_inline_preview_mime('image/svg+xml'))
        self.assertFalse(is_inline_preview_mime('text/html'))
        inline_headers = response_headers_for_attachment('map.png', 'image/png')
        self.assertEqual(inline_headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(inline_headers['Content-Type'], 'image/png')
        video_headers = response_headers_for_attachment('clip.mp4', 'video/mp4')
        self.assertEqual(video_headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(video_headers['Content-Type'], 'video/mp4')
        self.assertTrue(video_headers['Content-Disposition'].startswith('inline'))
        file_headers = response_headers_for_attachment('x.svg', 'image/svg+xml')
        self.assertEqual(file_headers['Content-Type'], 'application/octet-stream')
        self.assertTrue(file_headers['Content-Disposition'].startswith('attachment'))
        html_headers = response_headers_for_attachment('x.html', 'text/html')
        self.assertEqual(html_headers['Content-Type'], 'application/octet-stream')
        self.assertTrue(html_headers['Content-Disposition'].startswith('attachment'))

        # 孤儿 staging 清理：过期未引用文件被移除。
        orphan = blobs.staging_root(sid) / 'orphan.part'
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_bytes(b'old')
        old_ts = time.time() - 1200
        os.utime(orphan, (old_ts, old_ts))
        cleaned = blobs.cleanup_orphans(sid)
        self.assertGreaterEqual(cleaned, 1)
        self.assertFalse(orphan.exists())

    def test_attachment_thumb_duration_preview_and_limits(self) -> None:
        env = self._env('owner5b', '100.111.51.0/24')
        sid = env['sid']
        chat_api = env['chat_api']
        blobs = env['blobs']
        store = env['store']

        import shell.groupmesh.chat_blobs as cb
        self.assertEqual(cb.MAX_ATTACHMENT_BYTES, 256 * 1024 * 1024)
        self.assertEqual(cb.MAX_STAGING_TOTAL_BYTES, 512 * 1024 * 1024)
        self.assertEqual(cb.MAX_CACHE_BYTES, 1024 * 1024 * 1024)
        max_began = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'max.bin',
                'mime': 'application/octet-stream',
                'total_size': 256 * 1024 * 1024,
                'expected_sha256': hashlib.sha256(b'max').hexdigest(),
            }
        )
        self.assertTrue(max_began['success'], max_began)
        chat_api.chat_abort_attachment_upload(
            {'space_id': sid, 'upload_id': max_began['upload_id']}
        )

        thumb = b'\xff\xd8\xff\xe0' + b'j' * 100
        thumb_b64 = base64.b64encode(thumb).decode('ascii')
        png_thumb = b'\x89PNG\r\n\x1a\n' + b'p' * 16
        bad_thumbs = [
            ({'thumb_b64': '!!!', 'thumb_mime': 'image/png'}, 'bad_request'),
            (
                {
                    'thumb_b64': base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'x' * (32 * 1024)).decode('ascii'),
                    'thumb_mime': 'image/png',
                },
                'size_exceeded',
            ),
            (
                {'thumb_b64': thumb_b64, 'thumb_mime': 'image/gif'},
                'bad_request',
            ),
            (
                {
                    'thumb_b64': base64.b64encode(png_thumb).decode('ascii'),
                    'thumb_mime': 'image/jpeg',
                },
                'bad_request',
            ),
            ({'duration_ms': -1}, 'bad_request'),
            ({'duration_ms': 86_400_001}, 'bad_request'),
            ({'duration_ms': '1200'}, 'bad_request'),
            ({'duration_ms': True}, 'bad_request'),
        ]
        for extra, expected_code in bad_thumbs:
            res = chat_api.chat_begin_attachment_upload(
                {
                    'space_id': sid,
                    'name': 'clip.mp4',
                    'mime': 'video/mp4',
                    'total_size': 1024,
                    'expected_sha256': hashlib.sha256(b'video').hexdigest(),
                    **extra,
                }
            )
            self.assertEqual(res['code'], expected_code, (extra, res))

        video_data = b'\x00\x00\x00\x18ftypmp42' + b'v' * 2048
        video_sha = hashlib.sha256(video_data).hexdigest()
        began = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'clip.mp4',
                'mime': 'video/mp4',
                'total_size': len(video_data),
                'expected_sha256': video_sha,
                'thumb_b64': thumb_b64,
                'thumb_mime': 'image/jpeg',
                'duration_ms': 196000,
            }
        )
        self.assertTrue(began['success'], began)
        upload_id = began['upload_id']
        appended = chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': upload_id,
                'offset': 0,
                'data_b64': base64.b64encode(video_data).decode('ascii'),
            }
        )
        self.assertTrue(appended['success'], appended)
        finished = chat_api.chat_finish_attachment_upload(
            {'space_id': sid, 'upload_id': upload_id}
        )
        self.assertTrue(finished['success'], finished)
        thumb_file = store.space_dir(sid) / 'chat-blobs' / 'thumbs' / video_sha
        thumb_meta_file = store.space_dir(sid) / 'chat-blobs' / 'thumbs' / f'{video_sha}.json'
        self.assertEqual(thumb_file.read_bytes(), thumb)
        thumb_meta = json.loads(thumb_meta_file.read_text(encoding='utf-8'))
        self.assertEqual(thumb_meta['mime'], 'image/jpeg')
        self.assertEqual(thumb_meta['duration_ms'], 196000)

        unreferenced_thumb = chat_api.get_chat_attachment_thumb(
            {'space_id': sid, 'sha256': video_sha}
        )
        self.assertFalse(unreferenced_thumb['success'])
        self.assertEqual(unreferenced_thumb['code'], 'not_found')

        sent = chat_api.send_message(
            {
                'space_id': sid,
                'channel_id': 'general',
                'body': 'video clip',
                'attachments': [{'upload_id': upload_id, 'sha256': video_sha}],
                'client_nonce': 'f4' * 16,
            }
        )
        self.assertTrue(sent['success'], sent)
        fetched_thumb = chat_api.get_chat_attachment_thumb(
            {'space_id': sid, 'sha256': video_sha}
        )
        self.assertTrue(fetched_thumb['success'], fetched_thumb)
        self.assertEqual(fetched_thumb['sha256'], video_sha)
        self.assertEqual(fetched_thumb['mime'], 'image/jpeg')
        self.assertEqual(fetched_thumb['data_b64'], thumb_b64)
        self.assertEqual(fetched_thumb['duration_ms'], 196000)
        self.assertEqual(
            chat_api.get_chat_attachment_thumb({'space_id': sid, 'sha256': 'bad'})['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.get_chat_attachment_thumb({'space_id': sid, 'sha256': '0' * 64})['code'],
            'not_found',
        )

        listed = chat_api.list_messages({'space_id': sid, 'channel_id': 'general'})
        video_msg = next(
            m for m in listed['messages']
            if any(att.get('sha256') == video_sha for att in m.get('attachments') or [])
        )
        video_att = next(
            att for att in video_msg['attachments'] if att.get('sha256') == video_sha
        )
        self.assertTrue(video_att['has_thumb'])
        self.assertEqual(video_att['duration_ms'], 196000)
        detail_state = video_msg['local']['attachment_states'][video_sha]
        self.assertEqual(detail_state['state'], 'pinned')
        self.assertTrue(detail_state['has_thumb'])
        self.assertEqual(detail_state['duration_ms'], 196000)
        preview = blobs.get_attachment_preview_info(sid, video_sha)
        self.assertTrue(preview['success'], preview)
        self.assertTrue(preview['inline'])
        self.assertTrue(preview['inline_video'])
        self.assertFalse(preview['inline_image'])
        self.assertEqual(preview['preview_type'], 'video')
        self.assertTrue(preview['has_thumb'])
        self.assertEqual(preview['duration_ms'], 196000)
        self.assertEqual(preview['headers']['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(preview['headers']['Content-Type'], 'video/mp4')
        self.assertTrue(preview['headers']['Content-Disposition'].startswith('inline'))

        other_sid = store.create_space(name='另一空间', subnet='100.111.52.0/24')['space_id']
        cross_space = chat_api.get_chat_attachment_thumb(
            {'space_id': other_sid, 'sha256': video_sha}
        )
        self.assertEqual(cross_space['code'], 'not_found')

        # 仅 duration_ms：记录 JSON、无缩略图文件，列表返回 duration_ms 且 has_thumb 为 false。
        duration_data = b'duration-only-attachment'
        duration_sha = hashlib.sha256(duration_data).hexdigest()
        duration_began = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'voice.bin',
                'mime': 'application/octet-stream',
                'total_size': len(duration_data),
                'expected_sha256': duration_sha,
                'duration_ms': 15000,
            }
        )
        self.assertTrue(duration_began['success'], duration_began)
        duration_upload_id = duration_began['upload_id']
        chat_api.chat_append_attachment_chunk(
            {
                'space_id': sid,
                'upload_id': duration_upload_id,
                'offset': 0,
                'data_b64': base64.b64encode(duration_data).decode('ascii'),
            }
        )
        duration_finished = chat_api.chat_finish_attachment_upload(
            {'space_id': sid, 'upload_id': duration_upload_id}
        )
        self.assertTrue(duration_finished['success'], duration_finished)
        duration_thumb_file = (
            store.space_dir(sid) / 'chat-blobs' / 'thumbs' / duration_sha
        )
        duration_meta_file = (
            store.space_dir(sid) / 'chat-blobs' / 'thumbs' / f'{duration_sha}.json'
        )
        self.assertFalse(duration_thumb_file.exists())
        duration_meta = json.loads(duration_meta_file.read_text(encoding='utf-8'))
        self.assertEqual(duration_meta['duration_ms'], 15000)
        sent2 = chat_api.send_message(
            {
                'space_id': sid,
                'channel_id': 'general',
                'body': 'voice',
                'attachments': [{'upload_id': duration_upload_id, 'sha256': duration_sha}],
                'client_nonce': 'f5' * 16,
            }
        )
        self.assertTrue(sent2['success'], sent2)
        listed2 = chat_api.list_messages({'space_id': sid, 'channel_id': 'general'})
        duration_msg = next(
            m for m in listed2['messages']
            if any(att.get('sha256') == duration_sha for att in m.get('attachments') or [])
        )
        duration_att = next(
            att for att in duration_msg['attachments'] if att.get('sha256') == duration_sha
        )
        self.assertFalse(duration_att['has_thumb'])
        self.assertEqual(duration_att['duration_ms'], 15000)
        self.assertEqual(
            chat_api.get_chat_attachment_thumb(
                {'space_id': sid, 'sha256': duration_sha}
            )['code'],
            'not_found',
        )
        duration_preview = blobs.get_attachment_preview_info(sid, duration_sha)
        self.assertTrue(duration_preview['success'], duration_preview)
        self.assertFalse(duration_preview['inline'])
        self.assertFalse(duration_preview['has_thumb'])
        self.assertEqual(duration_preview['duration_ms'], 15000)
        zero_duration = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'zero.bin',
                'mime': 'application/octet-stream',
                'total_size': 1,
                'expected_sha256': hashlib.sha256(b'z').hexdigest(),
                'duration_ms': 0,
            }
        )
        self.assertTrue(zero_duration['success'], zero_duration)
        chat_api.chat_abort_attachment_upload(
            {'space_id': sid, 'upload_id': zero_duration['upload_id']}
        )

    def test_background_fetch_fetch_blob_errors_pinned_demotion_cache_eviction_refetch(self) -> None:
        env = self._env('owner6', '100.111.60.0/24')
        sid = env['sid']
        chat_api = env['chat_api']
        blobs = env['blobs']
        store = env['store']
        owner_agent = env['agent']
        peer_env = _add_peer(self._tmp, env, 'peer6')
        peer_agent = peer_env['agent']
        peer_key = peer_agent.device_key
        peer_store = peer_env['store']
        peer_chat = peer_env['chat_store']

        data = b'JPEGDATA' * 40000
        sha = hashlib.sha256(data).hexdigest()
        began = chat_api.chat_begin_attachment_upload(
            {
                'space_id': sid,
                'name': 'photo.jpg',
                'mime': 'image/jpeg',
                'total_size': len(data),
                'expected_sha256': sha,
            }
        )
        upload_id = began['upload_id']
        for offset in range(0, len(data), 262144):
            chunk = data[offset: offset + 262144]
            res = chat_api.chat_append_attachment_chunk(
                {
                    'space_id': sid,
                    'upload_id': upload_id,
                    'offset': offset,
                    'data_b64': base64.b64encode(chunk).decode('ascii'),
                }
            )
            self.assertTrue(res['success'], res)
        finished = chat_api.chat_finish_attachment_upload(
            {'space_id': sid, 'upload_id': upload_id}
        )
        self.assertTrue(finished['success'], finished)
        sent = chat_api.send_message(
            {
                'space_id': sid,
                'channel_id': 'general',
                'body': 'photo',
                'attachments': [{'upload_id': upload_id, 'sha256': sha}],
                'client_nonce': 'f2' * 16,
            }
        )
        self.assertTrue(sent['success'], sent)
        signed_message = sent['message']

        # 对端接收同一消息并持有 pinned blob，供本机后台拉取。
        pushed_peer = peer_chat.handle_inbound_rpc(
            'chat.push', sid, owner_agent.device_key, {'message': signed_message}
        )[0]
        self.assertTrue(pushed_peer['success'], pushed_peer)
        peer_pinned = peer_store.space_dir(sid) / 'chat-blobs' / 'pinned' / sha
        peer_pinned.parent.mkdir(parents=True, exist_ok=True)
        peer_pinned.write_bytes(data)

        # P2P fetch_blob 契约：成功、越界/非法长度、未引用与未授权。
        ok_resp, first_raw = peer_chat.handle_inbound_rpc(
            'chat.fetch_blob',
            sid,
            owner_agent.device_key,
            {'sha256': sha, 'offset': 0, 'length': 262144},
        )
        self.assertTrue(ok_resp['success'], ok_resp)
        self.assertEqual(first_raw, data[:262144])
        self.assertFalse(ok_resp['eof'])
        with self.assertRaises(MeshError) as ctx_size:
            peer_env['chat_api'].handle_inbound_rpc(
                'chat.fetch_blob',
                sid,
                owner_agent.device_key,
                {'sha256': sha, 'offset': 0, 'length': 262145},
            )
        self.assertEqual(ctx_size.exception.code, 'size_exceeded')
        with self.assertRaises(MeshError) as ctx_missing:
            peer_env['chat_api'].handle_inbound_rpc(
                'chat.fetch_blob',
                sid,
                owner_agent.device_key,
                {'sha256': '0' * 64, 'offset': 0, 'length': 10},
            )
        self.assertEqual(ctx_missing.exception.code, 'not_found')
        with self.assertRaises(MeshError) as ctx_outsider:
            peer_env['chat_api'].handle_inbound_rpc(
                'chat.fetch_blob',
                sid,
                'outsider-device',
                {'sha256': sha, 'offset': 0, 'length': 10},
            )
        self.assertEqual(ctx_outsider.exception.code, 'forbidden')
        peer_chat._peer_fetch_active[owner_agent.device_key] = 2
        try:
            with self.assertRaises(MeshError) as ctx_limited:
                peer_env['chat_api'].handle_inbound_rpc(
                    'chat.fetch_blob',
                    sid,
                    owner_agent.device_key,
                    {'sha256': sha, 'offset': 0, 'length': 10},
                )
            self.assertEqual(ctx_limited.exception.code, 'rate_limited')
        finally:
            peer_chat._peer_fetch_active.pop(owner_agent.device_key, None)

        # 本机删除本地副本后后台拉取。
        owner_pinned = store.space_dir(sid) / 'chat-blobs' / 'pinned' / sha
        owner_pinned.unlink()
        rev_before_fetch = env['notifier'].revision
        fetch_res = chat_api.fetch_chat_attachment(
            {'space_id': sid, 'sha256': sha, 'peer_device_key': peer_key}
        )
        self.assertTrue(fetch_res['success'], fetch_res)
        self.assertIn(fetch_res['state'], ('fetching', 'cached'))
        status_res: Dict[str, Any] = {}
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            status_res = chat_api.get_chat_attachment_status({'space_id': sid, 'sha256': sha})
            if status_res.get('state') in ('cached', 'failed'):
                break
            time.sleep(0.02)
        self.assertEqual(status_res.get('state'), 'cached', status_res)
        owner_cache = store.space_dir(sid) / 'chat-blobs' / 'cache' / sha
        self.assertTrue(owner_cache.is_file())
        self.assertEqual(owner_cache.read_bytes(), data)
        self.assertGreater(env['notifier'].revision, rev_before_fetch)
        cached_fetch = chat_api.fetch_chat_attachment(
            {'space_id': sid, 'sha256': sha, 'peer_device_key': peer_key}
        )
        self.assertEqual(cached_fetch['state'], 'cached')
        unreferenced_fetch = chat_api.fetch_chat_attachment(
            {'space_id': sid, 'sha256': '1' * 64}
        )
        self.assertEqual(unreferenced_fetch['code'], 'not_found')

        # pinned 在留存窗口滚出后降级到 cache；cache 驱逐后仍可重新拉取。
        owner_pinned.write_bytes(data)
        owner_cache.unlink()
        import shell.groupmesh.chat_store as cs
        old_retain = cs.MAX_RETAINED_MESSAGES
        cs.MAX_RETAINED_MESSAGES = 0
        try:
            trigger = chat_api.send_message(
                {
                    'space_id': sid,
                    'channel_id': 'general',
                    'body': 'trim-trigger',
                    'client_nonce': 'f3' * 16,
                }
            )
            self.assertTrue(trigger['success'], trigger)
        finally:
            cs.MAX_RETAINED_MESSAGES = old_retain
        self.assertFalse(owner_pinned.exists())
        self.assertTrue(owner_cache.is_file())

        import shell.groupmesh.chat_blobs as cb
        old_cache_bytes = cb.MAX_CACHE_BYTES
        cb.MAX_CACHE_BYTES = 1
        try:
            removed = blobs.enforce_cache_lru(sid)
            self.assertGreaterEqual(removed, 1)
        finally:
            cb.MAX_CACHE_BYTES = old_cache_bytes
        self.assertFalse(owner_cache.exists())
        rev_refetch = env['notifier'].revision
        refetch = chat_api.fetch_chat_attachment(
            {'space_id': sid, 'sha256': sha, 'peer_device_key': peer_key}
        )
        self.assertTrue(refetch['success'], refetch)
        deadline = time.monotonic() + 8.0
        final_status: Dict[str, Any] = {}
        while time.monotonic() < deadline:
            final_status = chat_api.get_chat_attachment_status({'space_id': sid, 'sha256': sha})
            if final_status.get('state') in ('cached', 'failed'):
                break
            time.sleep(0.02)
        self.assertEqual(final_status.get('state'), 'cached', final_status)
        self.assertTrue(owner_cache.is_file())
        self.assertGreaterEqual(env['notifier'].revision, rev_refetch)

    def test_channel_crud_permissions_status_and_notifier_bumps(self) -> None:
        env = self._env('owner7', '100.111.70.0/24')
        sid = env['sid']
        chat_api = env['chat_api']
        space_api = env['space_api']
        store = env['store']
        notifier = env['notifier']

        listed = chat_api.list_channels({'space_id': sid})
        self.assertTrue(listed['success'], listed)
        self.assertTrue(listed['can_manage'])
        self.assertEqual(len(listed['channels']), 1)
        general = listed['channels'][0]
        self.assertEqual(general['channel_id'], 'general')
        self.assertEqual(general['kind'], 'text')
        self.assertFalse(general['archived'])
        self.assertEqual(general['unread_count'], 0)

        self.assertEqual(chat_api.list_channels({})['code'], 'bad_request')
        self.assertEqual(
            chat_api.list_channels({'space_id': '0' * 32})['code'], 'not_found'
        )
        self.assertEqual(
            chat_api.create_channel({'space_id': sid, 'name': 'x', 'channel_id': 'general'})['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.create_channel({'space_id': sid, 'name': 'x', 'channel_id': '../escape'})['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.create_channel({'space_id': sid, 'name': ''})['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.create_channel({'space_id': sid, 'name': 'x', 'topic': 't' * 201})['code'],
            'bad_request',
        )
        rev_before_create = notifier.revision
        created = chat_api.create_channel(
            {'space_id': sid, 'name': '闲聊', 'topic': '话题', 'channel_id': 'chat-room'}
        )
        self.assertTrue(created['success'], created)
        self.assertGreater(notifier.revision, rev_before_create)
        channel = created['channel']
        self.assertEqual(channel['channel_id'], 'chat-room')
        self.assertEqual(channel['kind'], 'text')
        self.assertEqual(channel['name'], '闲聊')
        self.assertEqual(channel['topic'], '话题')
        self.assertFalse(channel['archived'])
        self.assertIn('roster_id', created)
        self.assertEqual(created['version'], 2)
        dup = chat_api.create_channel(
            {'space_id': sid, 'name': 'again', 'channel_id': 'chat-room'}
        )
        self.assertEqual(dup['code'], 'bad_request')
        generated = chat_api.create_channel({'space_id': sid, 'name': '自动标识'})
        self.assertTrue(generated['success'], generated)
        self.assertRegex(generated['channel']['channel_id'], r'^ch_[0-9a-f]{12}$')
        stale_create = chat_api.create_channel(
            {'space_id': sid, 'name': 'stale', 'base_head_id': 'f' * 64}
        )
        self.assertEqual(stale_create['code'], 'stale_head')

        rev_before_update = notifier.revision
        updated = chat_api.update_channel(
            {'space_id': sid, 'channel_id': 'chat-room', 'name': '改名', 'topic': '新话题'}
        )
        self.assertTrue(updated['success'], updated)
        self.assertGreater(notifier.revision, rev_before_update)
        self.assertEqual(updated['channel']['name'], '改名')
        archived = chat_api.update_channel(
            {'space_id': sid, 'channel_id': 'chat-room', 'archived': True}
        )
        self.assertTrue(archived['success'], archived)
        self.assertTrue(archived['channel']['archived'])
        archived_send = chat_api.send_message(
            {
                'space_id': sid,
                'channel_id': 'chat-room',
                'body': 'should fail',
                'client_nonce': 'aa' * 16,
            }
        )
        self.assertEqual(archived_send['code'], 'channel_archived')
        unarchive = chat_api.update_channel(
            {'space_id': sid, 'channel_id': 'chat-room', 'archived': False}
        )
        self.assertTrue(unarchive['success'], unarchive)
        unarchived_send = chat_api.send_message(
            {
                'space_id': sid,
                'channel_id': 'chat-room',
                'body': 'works again',
                'client_nonce': 'ab' * 16,
            }
        )
        self.assertTrue(unarchived_send['success'], unarchived_send)
        self.assertEqual(
            chat_api.update_channel(
                {'space_id': sid, 'channel_id': 'general', 'archived': True}
            )['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.update_channel(
                {'space_id': sid, 'channel_id': 'chat-room', 'kind': 'voice'}
            )['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.update_channel(
                {'space_id': sid, 'channel_id': 'chat-room', 'archived': 'yes'}
            )['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.update_channel(
                {'space_id': sid, 'channel_id': 'missing', 'name': 'x'}
            )['code'],
            'not_found',
        )
        self.assertEqual(
            chat_api.update_channel(
                {
                    'space_id': sid,
                    'channel_id': 'chat-room',
                    'name': 'stale',
                    'base_head_id': 'e' * 64,
                }
            )['code'],
            'stale_head',
        )
        listed_after = chat_api.list_channels({'space_id': sid})
        self.assertEqual(listed_after['channels'][0]['channel_id'], 'general')

        # 非管理员成员无频道/网络权限；授权后读写可用。
        member_agent = FakeAgent('member7')
        store.approve_member_device(
            sid, peer_cert=member_agent.device_cert, member_name='member7'
        )
        member_store = SpaceStore(self._tmp / 'member7-root', member_agent)
        member_store.ingest_space_bundle(sid, store.export_space_bundle(sid))
        member_env = _make_api(member_store, member_agent, self._tmp / 'downloads')
        member_env['sid'] = sid
        member_chat = member_env['chat_api']
        member_space = member_env['space_api']
        member_channels = member_chat.list_channels({'space_id': sid})
        self.assertTrue(member_channels['success'], member_channels)
        self.assertFalse(member_channels['can_manage'])
        self.assertEqual(
            member_chat.create_channel({'space_id': sid, 'name': 'no'})['code'],
            'policy_permission_denied',
        )
        self.assertEqual(
            member_chat.update_channel(
                {'space_id': sid, 'channel_id': 'chat-room', 'name': 'no'}
            )['code'],
            'policy_permission_denied',
        )
        self.assertEqual(
            member_space.update_space_meta(
                {'space_id': sid, 'lan_discovery_enabled': True}
            )['code'],
            'policy_permission_denied',
        )
        owner_lan = space_api.update_space_meta(
            {'space_id': sid, 'lan_discovery_enabled': True}
        )
        self.assertTrue(owner_lan['success'], owner_lan)
        self.assertIn('roster_id', owner_lan)
        self.assertEqual(space_api.get_status({'space_id': sid})['spaces'][0]['lan_discovery_enabled'], True)
        bad_bool = space_api.update_space_meta(
            {'space_id': sid, 'lan_discovery_enabled': 'yes'}
        )
        self.assertEqual(bad_bool['code'], 'bad_request')

        _grant_permissions(
            env['store'], sid, member_agent.account_pub,
            ['manage_channels', 'manage_network'],
        )
        member_store.ingest_space_bundle(sid, store.export_space_bundle(sid))
        granted_channels = member_chat.list_channels({'space_id': sid})
        self.assertTrue(granted_channels['can_manage'])
        member_created = member_chat.create_channel({'space_id': sid, 'name': '管理员频道'})
        self.assertTrue(member_created['success'], member_created)
        member_lan = member_space.update_space_meta(
            {'space_id': sid, 'lan_discovery_enabled': False}
        )
        self.assertTrue(member_lan['success'], member_lan)
        store.ingest_space_bundle(sid, member_store.export_space_bundle(sid))
        self.assertEqual(space_api.get_status({'space_id': sid})['spaces'][0]['lan_discovery_enabled'], False)

        # 16 频道上限在独立新空间验证，避免占用本空间名额影响成员建频道。
        limit_sid = store.create_space(name='频道上限空间', subnet='100.111.71.0/24')['space_id']
        for idx in range(15):
            res = chat_api.create_channel({'space_id': limit_sid, 'name': f'频道{idx}'})
            self.assertTrue(res['success'], res)
        limit = chat_api.create_channel({'space_id': limit_sid, 'name': '超过上限'})
        self.assertEqual(limit['code'], 'channel_limit')


class ProfileRolesReactionsTests(unittest.TestCase):
    """可变账号资料、sha256 头像缓存、空间自定义角色/标签与消息表情回应契约。"""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-profile-'))
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def _env(self, label: str = 'profileowner', subnet: str = '100.121.10.0/24') -> Dict[str, Any]:
        return _build_env(self._tmp / label, label, subnet)

    def test_profile_bio_avatar_cache_and_status_display_names(self) -> None:
        env = self._env()
        sid = env['sid']
        space_api = env['space_api']
        store: SpaceStore = env['store']
        agent = env['agent']
        acct = agent.account_pub

        updated = space_api.update_profile({'display_name': '  新昵称  ', 'bio': '这里是简介'})
        self.assertTrue(updated['success'], updated)
        self.assertEqual(updated['account_pub'], acct)
        self.assertEqual(updated['display_name'], '新昵称')
        self.assertEqual(updated['bio'], '这里是简介')
        self.assertEqual(updated['avatar_sha256'], '')
        self.assertIsInstance(updated['updated_at'], int)
        self.assertEqual(updated['profile']['display_name'], '新昵称')
        self.assertEqual(store.load_account_meta().get('name'), '新昵称')
        for bad in ('', '   ', 'x' * 41):
            self.assertEqual(
                space_api.update_profile({'display_name': bad})['code'], 'bad_request'
            )
        self.assertEqual(
            space_api.update_profile({'bio': 'b' * 201})['code'], 'bad_request'
        )
        self.assertEqual(
            space_api.update_profile({'display_name': 123})['code'], 'bad_request'
        )

        status = space_api.get_status({'space_id': sid})
        self.assertTrue(status['success'], status)
        self.assertEqual(status['account']['name'], '新昵称')
        self.assertEqual(status['profiles'][acct]['display_name'], '新昵称')
        self.assertEqual(status['profiles'][acct]['bio'], '这里是简介')
        self.assertTrue(status['roles'])

        png = b'\x89PNG\r\n\x1a\n' + b'p' * 256
        sha = hashlib.sha256(png).hexdigest()
        b64 = base64.b64encode(png).decode('ascii')
        uploaded = space_api.update_profile({'avatar_b64': b64, 'avatar_mime': 'image/png'})
        self.assertTrue(uploaded['success'], uploaded)
        self.assertEqual(uploaded['avatar_sha256'], sha)
        self.assertEqual(uploaded['display_name'], '新昵称')
        self.assertEqual((store.root / 'avatars' / sha).read_bytes(), png)
        fetched = space_api.get_avatar({'avatar_sha256': sha})
        self.assertTrue(fetched['success'], fetched)
        self.assertEqual(fetched['mime'], 'image/png')
        self.assertEqual(fetched['data_b64'], b64)
        self.assertEqual(
            space_api.get_avatar({'avatar_sha256': '0' * 64})['code'], 'not_found'
        )
        self.assertEqual(
            space_api.get_avatar({'avatar_sha256': 'bad'})['code'], 'bad_request'
        )
        again = space_api.update_profile({'avatar_b64': b64, 'avatar_mime': 'image/png'})
        self.assertEqual(again['avatar_sha256'], sha)

        self.assertEqual(
            space_api.update_profile({
                'avatar_b64': base64.b64encode(b'not-png').decode('ascii'),
                'avatar_mime': 'image/png',
            })['code'],
            'bad_request',
        )
        self.assertEqual(
            space_api.update_profile({'avatar_b64': '!!!', 'avatar_mime': 'image/png'})['code'],
            'bad_request',
        )
        big = b'\x89PNG\r\n\x1a\n' + b'x' * (64 * 1024)
        self.assertEqual(
            space_api.update_profile({
                'avatar_b64': base64.b64encode(big).decode('ascii'),
                'avatar_mime': 'image/png',
            })['code'],
            'size_exceeded',
        )
        self.assertEqual(
            space_api.update_profile({'avatar_b64': b64, 'avatar_mime': 'image/gif'})['code'],
            'bad_request',
        )
        cleared = space_api.update_profile({'avatar_b64': ''})
        self.assertTrue(cleared['success'], cleared)
        self.assertEqual(cleared['avatar_sha256'], '')
        self.assertEqual(space_api.get_avatar({'avatar_sha256': sha})['mime'], 'image/png')

        banner = b'\x89PNG\r\n\x1a\n' + b'b' * 1024
        banner_sha = hashlib.sha256(banner).hexdigest()
        banner_b64 = base64.b64encode(banner).decode('ascii')
        banner_uploaded = space_api.update_profile({
            'banner_b64': banner_b64, 'banner_mime': 'image/png',
        })
        self.assertTrue(banner_uploaded['success'], banner_uploaded)
        self.assertEqual(banner_uploaded['banner_sha256'], banner_sha)
        self.assertEqual((store.root / 'banners' / banner_sha).read_bytes(), banner)
        banner_fetched = space_api.get_banner({'banner_sha256': banner_sha})
        self.assertTrue(banner_fetched['success'], banner_fetched)
        self.assertEqual(banner_fetched['mime'], 'image/png')
        self.assertEqual(banner_fetched['data_b64'], banner_b64)
        self.assertEqual(space_api.get_banner({'banner_sha256': '0' * 64})['code'], 'not_found')
        self.assertEqual(space_api.get_banner({'banner_sha256': 'bad'})['code'], 'bad_request')
        self.assertEqual(
            space_api.update_profile({
                'banner_b64': base64.b64encode(b'not-png').decode('ascii'),
                'banner_mime': 'image/png',
            })['code'],
            'bad_request',
        )
        self.assertEqual(
            space_api.update_profile({
                'banner_b64': banner_b64, 'banner_mime': 'image/gif',
            })['code'],
            'bad_request',
        )
        huge_banner = b'\x89PNG\r\n\x1a\n' + b'x' * (512 * 1024)
        self.assertEqual(
            space_api.update_profile({
                'banner_b64': base64.b64encode(huge_banner).decode('ascii'),
                'banner_mime': 'image/png',
            })['code'],
            'size_exceeded',
        )
        banner_kept = space_api.update_profile({'bio': '图下留影'})
        self.assertEqual(banner_kept['banner_sha256'], banner_sha)
        banner_cleared = space_api.update_profile({'banner_b64': ''})
        self.assertEqual(banner_cleared['banner_sha256'], '')
        self.assertEqual(space_api.get_banner({'banner_sha256': banner_sha})['mime'], 'image/png')

        peer_env = _add_peer(self._tmp, env, 'profilepeer')
        peer_acct = peer_env['agent'].account_pub
        ProfileRoleStore(store).update_profile(peer_acct, display_name='伙伴', bio='同行')
        status2 = space_api.get_status({'space_id': sid})
        self.assertIn(peer_acct, status2['profiles'])
        member = next(
            m for m in status2['roster']['members'] if m['account_pub'] == peer_acct
        )
        self.assertEqual(member['name'], '伙伴')
        self.assertEqual(member['display_name'], '伙伴')
        self.assertEqual(status2['profiles'][peer_acct]['bio'], '同行')

    def test_space_roles_defaults_custom_rename_assign_delete(self) -> None:
        env = self._env('rolesowner', '100.121.20.0/24')
        sid = env['sid']
        space_api = env['space_api']
        governance = env['governance']
        acct = env['agent'].account_pub

        listed = governance.list_space_roles({'space_id': sid})
        self.assertTrue(listed['success'], listed)
        roles = {item['role_id']: item for item in listed['roles']}
        self.assertNotIn('owner', roles)
        self.assertNotIn('member', roles)
        self.assertEqual(roles['admin']['name'], '管理员')
        self.assertEqual(roles['admin']['kind'], 'permission')
        self.assertEqual(roles['senior_admin']['name'], '高级管理员')
        self.assertEqual(roles['senior_admin']['kind'], 'permission')
        self.assertIn('remove_member', roles['senior_admin']['permissions'])
        self.assertIn('manage_channels', roles['senior_admin']['permissions'])
        self.assertIn('manage_network', roles['senior_admin']['permissions'])
        self.assertIn('issue_auto_invite', roles['admin']['permissions'])
        self.assertEqual(listed['member_roles'], {})
        ordered = [(item['position'], item['role_id']) for item in listed['roles']]
        self.assertEqual(ordered, sorted(ordered))

        renamed = governance.upsert_space_role({
            'space_id': sid, 'role_id': 'admin', 'name': '总管',
            'color': '#FFAA00', 'icon': '👑',
        })
        self.assertTrue(renamed['success'], renamed)
        self.assertEqual(renamed['role']['role_id'], 'admin')
        self.assertEqual(renamed['role']['name'], '总管')
        self.assertEqual(renamed['role']['color'], '#FFAA00')
        self.assertEqual(renamed['role']['kind'], 'permission')

        for bad in (
            {'name': ''},
            {'name': 'x' * 33},
            {'name': 'ok', 'color': 'red'},
            {'name': 'ok', 'color': '#12345'},
            {'name': 'ok', 'icon': '123456789'},
            {'role_id': 'vip', 'name': 'VIP'},
            {'name': '空权限', 'kind': 'permission', 'permissions': []},
            {'name': '假标签', 'kind': 'display', 'permissions': ['announcement']},
        ):
            res = governance.upsert_space_role({'space_id': sid, **bad})
            self.assertEqual(res['code'], 'bad_request', (bad, res))

        created = governance.upsert_space_role({
            'space_id': sid, 'name': 'VIP', 'kind': 'display',
            'color': '#00aa00', 'icon': '⭐', 'position': 2,
        })
        self.assertTrue(created['success'], created)
        role = created['role']
        self.assertRegex(role['role_id'], r'^role_[0-9a-f]{8}$')
        self.assertEqual(role['kind'], 'display')
        self.assertEqual(role['permissions'], [])
        self.assertEqual(role['position'], 2)
        rid = role['role_id']
        after = governance.list_space_roles({'space_id': sid})['roles']
        self.assertEqual([item['role_id'] for item in after], [rid, 'admin', 'senior_admin'])

        edited = governance.upsert_space_role({
            'space_id': sid, 'role_id': rid, 'name': '星标',
        })
        self.assertEqual(edited['role']['name'], '星标')
        self.assertEqual(edited['role']['color'], '#00aa00')

        peer_env = _add_peer(self._tmp, env, 'rolespeer')
        peer_acct = peer_env['agent'].account_pub
        assigned = governance.set_member_roles({
            'space_id': sid, 'account_pub': peer_acct, 'role_ids': [rid],
        })
        self.assertTrue(assigned['success'], assigned)
        self.assertEqual(assigned['role_ids'], [rid])
        roles2 = {
            item['role_id']: item
            for item in governance.list_space_roles({'space_id': sid})['roles']
        }
        self.assertEqual(roles2[rid]['member_accounts'], [peer_acct])
        self.assertEqual(
            governance.set_member_roles({
                'space_id': sid, 'account_pub': peer_acct, 'role_ids': ['owner'],
            })['code'],
            'bad_request',
        )
        self.assertEqual(
            governance.set_member_roles({
                'space_id': sid, 'account_pub': peer_acct, 'role_ids': ['role_deadbeef'],
            })['code'],
            'bad_request',
        )
        self.assertEqual(
            governance.set_member_roles({
                'space_id': sid, 'account_pub': peer_acct, 'role_ids': 'not-a-list',
            })['code'],
            'bad_request',
        )
        self.assertEqual(
            governance.set_member_roles({
                'space_id': sid, 'account_pub': acct, 'role_ids': ['admin'],
            })['code'],
            'bad_request',
        )
        owner_tag = governance.set_member_roles({
            'space_id': sid, 'account_pub': acct, 'role_ids': [rid],
        })
        self.assertTrue(owner_tag['success'], owner_tag)
        self.assertEqual(owner_tag['role_ids'], [rid])
        cleared = governance.set_member_roles({
            'space_id': sid, 'account_pub': peer_acct, 'role_ids': [],
        })
        self.assertTrue(cleared['success'], cleared)
        self.assertEqual(cleared['role_ids'], [])

        self.assertEqual(
            governance.delete_space_role({'space_id': sid, 'role_id': 'owner'})['code'],
            'not_found',
        )
        self.assertEqual(
            governance.delete_space_role({'space_id': sid, 'role_id': 'role_deadbeef'})['code'],
            'not_found',
        )
        deleted = governance.delete_space_role({'space_id': sid, 'role_id': rid})
        self.assertTrue(deleted['success'], deleted)
        self.assertTrue(deleted['deleted'])
        self.assertNotIn(rid, [item['role_id'] for item in deleted['roles']])

        status = space_api.get_status({'space_id': sid})
        self.assertIn('profiles', status)
        self.assertIn('roles', status)
        self.assertTrue(any(
            item['role_id'] == 'admin' and item['name'] == '总管'
            for item in status['roles']
        ))

    def test_space_admin_role_management_is_owner_only(self) -> None:
        env = self._env('rolesadmin', '100.121.25.0/24')
        sid = env['sid']
        owner_store = env['store']
        admin_peer = _add_peer(self._tmp, env, 'rolesadminpeer')
        member_peer = _add_peer(self._tmp, env, 'rolesmemberpeer')
        _grant_permissions(owner_store, sid, admin_peer['agent'].account_pub, ['manage_channels'])
        bundle = owner_store.export_space_bundle(sid)
        admin_peer['store'].ingest_space_bundle(sid, bundle)
        member_peer['store'].ingest_space_bundle(sid, bundle)

        # Permission identities and assignments are owner-only even for administrators.
        admin_created = admin_peer['governance'].upsert_space_role(
            {'space_id': sid, 'name': '管理员标签'}
        )
        self.assertEqual(admin_created['code'], 'forbidden_owner_only')
        admin_assign = admin_peer['governance'].set_member_roles({
            'space_id': sid,
            'account_pub': member_peer['agent'].account_pub,
            'role_ids': ['admin'],
        })
        self.assertEqual(admin_assign['code'], 'forbidden_owner_only')

        member_denied = member_peer['governance'].upsert_space_role(
            {'space_id': sid, 'name': '普通成员标签'}
        )
        self.assertEqual(member_denied['code'], 'forbidden_owner_only')

    def test_display_tags_union_permissions_and_member_kick(self) -> None:
        env = self._env('roleskick', '100.121.26.0/24')
        sid = env['sid']
        owner_store = env['store']
        owner_acct = env['agent'].account_pub
        senior = _add_peer(self._tmp, env, 'senior_peer')
        member = _add_peer(self._tmp, env, 'kick_member_peer')
        second_admin = _add_peer(self._tmp, env, 'second_admin_peer')

        display = owner_store.upsert_space_role(
            sid, name='高级管理员', kind='display', permissions=[], color='#fb7185', icon='⭐',
        )['role']
        self.assertEqual(display['permissions'], [])
        tagged = owner_store.set_member_roles(sid, member['agent'].account_pub, [display['role_id']])
        self.assertTrue(tagged['success'], tagged)
        member['store'].ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
        member_status = member['space_api'].get_status({'space_id': sid})
        self.assertFalse(member_status['capabilities']['can_remove_member'])
        self.assertFalse(member_status['capabilities']['can_manage_channels'])
        self.assertIn(display['role_id'], member_status['role_assignments'][member['agent'].account_pub])

        # The channel owner may wear display tags but never a permission identity.
        owner_tag = owner_store.set_member_roles(sid, owner_acct, [display['role_id']])
        self.assertTrue(owner_tag['success'], owner_tag)
        with self.assertRaises(MeshError) as owner_perm_ctx:
            owner_store.set_member_roles(sid, owner_acct, ['senior_admin'])
        self.assertEqual(owner_perm_ctx.exception.code, 'bad_request')

        # Assigning a real permission identity grants the union of its permissions.
        role_a = owner_store.upsert_space_role(
            sid, name='频道管理甲', kind='permission', permissions=['manage_channels'],
        )['role']
        role_b = owner_store.upsert_space_role(
            sid, name='频道管理乙', kind='permission', permissions=['manage_channels'],
        )['role']
        owner_store.set_member_roles(
            sid, senior['agent'].account_pub,
            ['senior_admin', role_a['role_id'], role_b['role_id'], display['role_id']],
        )
        senior['store'].ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
        senior_status = senior['space_api'].get_status({'space_id': sid})
        self.assertTrue(senior_status['capabilities']['can_remove_member'])
        self.assertTrue(senior_status['capabilities']['can_manage_channels'])
        self.assertTrue(senior_status['capabilities']['can_manage_network'])
        self.assertFalse(senior_status['capabilities']['can_manage_roles'])

        # Removing one duplicate-permission identity keeps the permission granted by the other.
        owner_store.set_member_roles(
            sid, senior['agent'].account_pub,
            ['senior_admin', role_b['role_id'], display['role_id']],
        )
        senior['store'].ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
        still = senior['space_api'].get_status({'space_id': sid})
        self.assertTrue(still['capabilities']['can_manage_channels'])

        # A display tag grants no authority, so a high administrator may kick that ordinary member.
        kicked = senior['governance'].remove_member({
            'space_id': sid,
            'account_pub': member['agent'].account_pub,
        })
        self.assertTrue(kicked['success'], kicked)
        owner_store.ingest_space_bundle(sid, senior['store'].export_space_bundle(sid))
        snap = owner_store.load_space_snapshot(sid)
        remaining = {m['account_pub'] for m in snap['effective_roster']['members']}
        self.assertNotIn(member['agent'].account_pub, remaining)
        assignments = snap['effective_roster']['role_assignments']
        self.assertNotIn(member['agent'].account_pub, {
            entry['account_pub'] for entry in assignments
        })

        # Administrators cannot kick another permission-identity holder, and nobody can kick the owner.
        _grant_permissions(
            owner_store, sid, second_admin['agent'].account_pub, ['approve_join'],
        )
        senior['store'].ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
        denied_peer = senior['governance'].remove_member({
            'space_id': sid,
            'account_pub': second_admin['agent'].account_pub,
        })
        self.assertEqual(denied_peer['code'], 'policy_permission_denied')
        denied_owner = senior['governance'].remove_member({
            'space_id': sid,
            'account_pub': owner_acct,
        })
        self.assertEqual(denied_owner['code'], 'bad_request')
        denied_self = senior['governance'].remove_member({
            'space_id': sid,
            'account_pub': senior['agent'].account_pub,
        })
        self.assertEqual(denied_self['code'], 'policy_permission_denied')

    def test_add_member_role_is_add_only_and_revocation_advances_policy(self) -> None:
        env = self._env('rolesadd', '100.121.27.0/24')
        sid = env['sid']
        owner_store = env['store']
        peer = _add_peer(self._tmp, env, 'roles_add_peer')
        peer_acct = peer['agent'].account_pub
        tag = owner_store.upsert_space_role(
            sid, name='夜猫子', kind='display', permissions=[],
        )['role']
        added = env['governance'].add_member_role({
            'space_id': sid,
            'account_pub': peer_acct,
            'role_id': tag['role_id'],
        })
        self.assertTrue(added['success'], added)
        self.assertEqual(added['role_ids'], [tag['role_id']])
        again = env['governance'].add_member_role({
            'space_id': sid,
            'account_pub': peer_acct,
            'role_id': tag['role_id'],
        })
        self.assertTrue(again['success'], again)
        self.assertTrue(again.get('already_assigned'))

        before = owner_store.load_space_snapshot(sid)['policy']['version']
        granted = _grant_permissions(
            owner_store, sid, peer_acct, ['remove_member'],
        )
        after_grant = owner_store.load_space_snapshot(sid)['policy']['version']
        self.assertGreater(after_grant, before)
        peer['store'].ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
        self.assertTrue(peer['space_api'].get_status({'space_id': sid})['capabilities']['can_remove_member'])

        revoked = owner_store.set_member_roles(sid, peer_acct, [tag['role_id']])
        self.assertGreater(revoked['policy_version'], after_grant)
        peer['store'].ingest_space_bundle(sid, owner_store.export_space_bundle(sid))
        self.assertFalse(peer['space_api'].get_status({'space_id': sid})['capabilities']['can_remove_member'])
        self.assertIn(granted['role_id'], [item['role_id'] for item in owner_store.load_space_governance(sid)['roles']])

    def test_reactions_toggle_limits_channel_map_and_api_validation(self) -> None:
        env = self._env('reactowner', '100.121.30.0/24')
        sid = env['sid']
        chat_api = env['chat_api']
        space_api = env['space_api']
        store: SpaceStore = env['store']
        notifier = env['notifier']
        acct = env['agent'].account_pub

        sent = chat_api.send_message({
            'space_id': sid, 'channel_id': 'general', 'body': 'react me',
            'client_nonce': '91' * 16,
        })
        self.assertTrue(sent['success'], sent)
        msg_id = sent['message']['msg_id']
        revision = notifier.revision
        toggled = chat_api.toggle_reaction({
            'space_id': sid, 'channel_id': 'general', 'msg_id': msg_id, 'emoji': '👍',
        })
        self.assertTrue(toggled['success'], toggled)
        self.assertGreater(notifier.revision, revision)
        self.assertEqual(toggled['reactions'], [{
            'emoji': '👍', 'count': 1, 'reacted_by_me': True, 'reactors': [acct],
        }])

        listed = chat_api.list_messages({'space_id': sid, 'channel_id': 'general'})
        self.assertTrue(listed['success'], listed)
        wire = next(m for m in listed['messages'] if m['msg_id'] == msg_id)
        self.assertEqual(wire['reactions'][0]['emoji'], '👍')
        self.assertEqual(wire['reactions'][0]['count'], 1)
        self.assertTrue(wire['reactions'][0]['reacted_by_me'])

        sent2 = chat_api.send_message({
            'space_id': sid, 'channel_id': 'general', 'body': 'no reactions',
            'client_nonce': '92' * 16,
        })
        self.assertTrue(sent2['success'], sent2)
        msg2_id = sent2['message']['msg_id']
        listed2 = chat_api.list_messages({'space_id': sid, 'channel_id': 'general'})
        wire2 = next(m for m in listed2['messages'] if m['msg_id'] == msg2_id)
        self.assertEqual(wire2['reactions'], [])

        off = chat_api.toggle_reaction({
            'space_id': sid, 'channel_id': 'general', 'msg_id': msg_id, 'emoji': '👍',
        })
        self.assertEqual(off['reactions'], [])
        chat_api.toggle_reaction({
            'space_id': sid, 'channel_id': 'general', 'msg_id': msg_id, 'emoji': '👍',
        })
        chat_api.toggle_reaction({
            'space_id': sid, 'channel_id': 'general', 'msg_id': msg_id, 'emoji': '❤️',
        })
        channel_map = ProfileRoleStore(store).get_channel_reactions(sid, 'general', acct)
        self.assertIn(msg_id, channel_map)
        by_emoji = {item['emoji']: item for item in channel_map[msg_id]}
        self.assertEqual(by_emoji['👍']['count'], 1)
        self.assertTrue(by_emoji['❤️']['reacted_by_me'])

        peer_acct = FakeAgent('reactpeer').account_pub
        peer_reactions = ProfileRoleStore(store).toggle_reaction(
            sid, 'general', msg_id, peer_acct, '👍'
        )
        peer_by_emoji = {item['emoji']: item for item in peer_reactions}
        self.assertEqual(peer_by_emoji['👍']['count'], 2)
        self.assertTrue(peer_by_emoji['👍']['reacted_by_me'])
        self.assertIn(peer_acct, peer_by_emoji['👍']['reactors'])
        ProfileRoleStore(store).toggle_reaction(sid, 'general', msg_id, peer_acct, '🔥')
        owner_map = ProfileRoleStore(store).get_channel_reactions(sid, 'general', acct)
        owner_emoji = next(item for item in owner_map[msg_id] if item['emoji'] == '👍')
        self.assertTrue(owner_emoji['reacted_by_me'])
        owner_fire = next(item for item in owner_map[msg_id] if item['emoji'] == '🔥')
        self.assertFalse(owner_fire['reacted_by_me'])
        self.assertEqual(owner_fire['reactors'], [peer_acct])

        self.assertEqual(
            chat_api.toggle_reaction({
                'space_id': sid, 'channel_id': 'general', 'msg_id': msg_id, 'emoji': '',
            })['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.toggle_reaction({
                'space_id': sid, 'channel_id': 'general', 'msg_id': msg_id, 'emoji': 'x' * 17,
            })['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.toggle_reaction({
                'space_id': sid, 'channel_id': 'general', 'msg_id': '0' * 64, 'emoji': '👍',
            })['code'],
            'not_found',
        )
        self.assertEqual(
            chat_api.toggle_reaction({
                'space_id': sid, 'channel_id': 'general', 'msg_id': 'bad', 'emoji': '👍',
            })['code'],
            'bad_request',
        )
        self.assertEqual(
            chat_api.toggle_reaction({
                'space_id': sid, 'channel_id': 'missing', 'msg_id': msg_id, 'emoji': '👍',
            })['code'],
            'not_found',
        )

        outsider = FakeAgent('reactoutsider')
        out_store = SpaceStore(self._tmp / 'reactoutsider-root', outsider)
        out_store.ingest_space_bundle(sid, store.export_space_bundle(sid))
        out_env = _make_api(out_store, outsider, self._tmp / 'downloads')
        out_env['sid'] = sid
        forbidden = out_env['chat_api'].toggle_reaction({
            'space_id': sid, 'channel_id': 'general', 'msg_id': msg_id, 'emoji': '👍',
        })
        self.assertEqual(forbidden['code'], 'forbidden')

        fresh = chat_api.send_message({
            'space_id': sid, 'channel_id': 'general', 'body': 'limit',
            'client_nonce': '93' * 16,
        })
        limit_id = fresh['message']['msg_id']
        for idx in range(24):
            res = chat_api.toggle_reaction({
                'space_id': sid, 'channel_id': 'general', 'msg_id': limit_id,
                'emoji': chr(0x1F600 + idx),
            })
            self.assertTrue(res['success'], res)
        over = chat_api.toggle_reaction({
            'space_id': sid, 'channel_id': 'general', 'msg_id': limit_id,
            'emoji': chr(0x1F600 + 24),
        })
        self.assertEqual(over['code'], 'bad_request')
        off_one = chat_api.toggle_reaction({
            'space_id': sid, 'channel_id': 'general', 'msg_id': limit_id,
            'emoji': chr(0x1F600),
        })
        self.assertTrue(off_one['success'], off_one)
        added = chat_api.toggle_reaction({
            'space_id': sid, 'channel_id': 'general', 'msg_id': limit_id,
            'emoji': chr(0x1F600 + 24),
        })
        self.assertTrue(added['success'], added)
        self.assertTrue(
            (store.space_dir(sid) / 'chat' / 'general.reactions.json').is_file()
        )
        status = space_api.get_status({'space_id': sid})
        self.assertTrue(status['success'], status)

    def test_profile_and_media_export_merge_between_stores(self) -> None:
        env = self._env('profilesync')
        api = env['space_api']
        store: SpaceStore = env['store']
        acct = env['agent'].account_pub
        png = b'\x89PNG\r\n\x1a\n' + b'p' * 48
        banner = b'\x89PNG\r\n\x1a\n' + b'b' * 96
        updated = api.update_profile({
            'display_name': '同步昵称',
            'bio': '同步简介',
            'avatar_b64': base64.b64encode(png).decode('ascii'),
            'avatar_mime': 'image/png',
            'banner_b64': base64.b64encode(banner).decode('ascii'),
            'banner_mime': 'image/png',
        })
        self.assertTrue(updated['success'], updated)
        source = ProfileRoleStore(store)
        record = source.export_self_profile(acct)
        self.assertIsInstance(record, dict)
        assert isinstance(record, dict)
        target = ProfileRoleStore(self._tmp / 'profile-target')
        self.assertTrue(target.merge_remote_profile(acct, record))
        merged = target.get_all_profiles()[acct]
        self.assertEqual(merged['display_name'], '同步昵称')
        self.assertEqual(merged['bio'], '同步简介')
        avatar = target.get_avatar(merged['avatar_sha256'])
        self.assertEqual(base64.b64decode(avatar['data_b64']), png)
        remote_banner = target.get_banner(merged['banner_sha256'])
        self.assertEqual(base64.b64decode(remote_banner['data_b64']), banner)
        stale = dict(record)
        stale['updated_at'] = 0
        stale['bio'] = '旧资料'
        self.assertFalse(target.merge_remote_profile(acct, stale))
        self.assertEqual(target.get_all_profiles()[acct]['bio'], '同步简介')

    def test_account_reactions_replace_for_sync(self) -> None:
        env = self._env('reactionsync')
        store: SpaceStore = env['store']
        acct = env['agent'].account_pub
        sid = env['sid']
        msg_id = 'a' * 64
        source = ProfileRoleStore(store)
        source.toggle_reaction(sid, 'general', msg_id, acct, '👍')
        source.toggle_reaction(sid, 'general', msg_id, acct, '🔥')
        mine = source.get_account_reactions(sid, 'general', acct)
        self.assertEqual(mine, {msg_id: ['👍', '🔥']})
        target = ProfileRoleStore(self._tmp / 'reaction-target')
        self.assertTrue(target.replace_account_reactions(sid, 'general', acct, mine))
        self.assertEqual(target.get_account_reactions(sid, 'general', acct), mine)
        self.assertTrue(target.replace_account_reactions(sid, 'general', acct, {}))
        self.assertEqual(target.get_account_reactions(sid, 'general', acct), {})
        with self.assertRaises(MeshError):
            target.replace_account_reactions(sid, 'general', acct, {'bad': ['👍']})


class StickerPackTests(unittest.TestCase):
    """表情包导入、聊天收藏、发送、移除与默认收藏包保护。"""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-stickers-'))
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def _env(self, label: str, subnet: str) -> Dict[str, Any]:
        return _build_env(self._tmp / label, label, subnet)

    def _upload_and_send_attachment(
        self,
        env: Dict[str, Any],
        data: bytes,
        name: str,
        mime: str,
        nonce: str,
    ) -> str:
        chat_api = env['chat_api']
        sid = env['sid']
        sha = hashlib.sha256(data).hexdigest()
        began = chat_api.chat_begin_attachment_upload({
            'space_id': sid,
            'name': name,
            'mime': mime,
            'total_size': len(data),
            'expected_sha256': sha,
        })
        self.assertTrue(began['success'], began)
        upload_id = began['upload_id']
        chunk_size = int(began.get('chunk_size') or 256 * 1024)
        for offset in range(0, len(data), chunk_size):
            chunk = data[offset:offset + chunk_size]
            appended = chat_api.chat_append_attachment_chunk({
                'space_id': sid,
                'upload_id': upload_id,
                'offset': offset,
                'data_b64': base64.b64encode(chunk).decode('ascii'),
            })
            self.assertTrue(appended['success'], appended)
        finished = chat_api.chat_finish_attachment_upload({
            'space_id': sid,
            'upload_id': upload_id,
        })
        self.assertTrue(finished['success'], finished)
        sent = chat_api.send_message({
            'space_id': sid,
            'channel_id': 'general',
            'body': '',
            'attachments': [{'upload_id': upload_id, 'sha256': sha}],
            'client_nonce': nonce,
        })
        self.assertTrue(sent['success'], sent)
        return sha

    def test_import_folder_valid_and_invalid_skip(self) -> None:
        env = self._env('sticker_import', '100.112.10.0/24')
        api = env['stickers_api']
        store = env['stickers_store']
        folder = self._tmp / 'sticker-src'
        folder.mkdir()
        png_bytes = b'\x89PNG\r\n\x1a\n' + b'png-body' * 4
        gif_bytes = b'GIF89a' + b'gif-body'
        jpg_bytes = b'\xff\xd8\xff' + b'jpg-body'
        (folder / '1.png').write_bytes(png_bytes)
        (folder / '2.gif').write_bytes(gif_bytes)
        (folder / '10.jpg').write_bytes(jpg_bytes)
        (folder / 'huge.png').write_bytes(
            b'\x89PNG\r\n\x1a\n' + b'x' * (2 * 1024 * 1024)
        )
        (folder / 'note.txt').write_text('not an image', encoding='utf-8')

        result = api.import_sticker_folder({'folder_path': str(folder), 'name': '我的表情'})
        self.assertTrue(result['success'], result)
        self.assertEqual(result['imported_count'], 3)
        self.assertEqual(result['skipped_count'], 2)
        pack = result['pack']
        self.assertRegex(pack['pack_id'], r'^pack_[0-9a-f]{8}$')
        self.assertEqual(pack['name'], '我的表情')
        self.assertFalse(pack['is_default'])
        self.assertEqual(pack['count'], 3)
        self.assertEqual(
            [item['name'] for item in pack['items']],
            ['1.png', '2.gif', '10.jpg'],
        )
        png_sha = hashlib.sha256(png_bytes).hexdigest()
        self.assertEqual(pack['cover_sha256'], png_sha)
        self.assertEqual(
            pack['cover_url'],
            f'/api/group-mesh/sticker-blob/{png_sha}',
        )
        first_item = pack['items'][0]
        self.assertEqual(first_item['sha256'], png_sha)
        self.assertEqual(first_item['mime'], 'image/png')
        self.assertEqual(first_item['size'], len(png_bytes))
        self.assertEqual(
            first_item['url'],
            f'/api/group-mesh/sticker-blob/{png_sha}',
        )
        blob_meta_path = store.root / 'blobs' / f'{png_sha}.json'
        self.assertTrue((store.root / 'blobs' / png_sha).is_file())
        blob_meta = json.loads(blob_meta_path.read_text(encoding='utf-8'))
        self.assertEqual(set(blob_meta.keys()), {'sha256', 'mime', 'size', 'name'})
        self.assertEqual(blob_meta['sha256'], png_sha)
        self.assertEqual(blob_meta['mime'], 'image/png')
        self.assertEqual(blob_meta['size'], len(png_bytes))
        self.assertEqual(blob_meta['name'], '1.png')

        resolved_path, resolved_mime = store.resolve_blob_for_http(png_sha)
        self.assertIsNotNone(resolved_path)
        assert resolved_path is not None
        self.assertEqual(resolved_path, store.root / 'blobs' / png_sha)
        self.assertEqual(resolved_mime, 'image/png')
        self.assertEqual(store.resolve_blob_for_http('not-a-sha'), (None, ''))
        self.assertEqual(store.resolve_blob_for_http('0' * 64), (None, ''))

        listed = api.list_sticker_packs()
        self.assertTrue(listed['success'], listed)
        packs = listed['packs']
        favorites = next(item for item in packs if item['pack_id'] == 'favorites')
        self.assertEqual(favorites['name'], '收藏')
        self.assertTrue(favorites['is_default'])
        self.assertEqual(favorites['cover_sha256'], '')
        self.assertEqual(favorites['cover_url'], '')
        self.assertEqual(favorites['count'], 0)
        self.assertEqual(favorites['items'], [])
        custom = next(item for item in packs if item['pack_id'] == pack['pack_id'])
        self.assertEqual(custom['count'], 3)

        blocked = store.import_folder(
            str(folder),
            name='blocked',
            is_protected=lambda _path: True,
        )
        self.assertFalse(blocked['success'])
        self.assertEqual(blocked['code'], 'forbidden')

        bad_folder = self._tmp / 'sticker-bad'
        bad_folder.mkdir()
        (bad_folder / 'readme.txt').write_text('invalid', encoding='utf-8')
        bad = api.import_sticker_folder({'folder_path': str(bad_folder)})
        self.assertFalse(bad['success'])
        self.assertEqual(bad['code'], 'bad_request')
        too_long = api.import_sticker_folder({
            'folder_path': str(folder),
            'name': 'x' * 41,
        })
        self.assertEqual(too_long['code'], 'bad_request')

    def test_add_sticker_from_chat_favorites_and_dedup(self) -> None:
        env = self._env('sticker_fav', '100.112.11.0/24')
        api = env['stickers_api']
        sid = env['sid']
        data = b'\x89PNG\r\n\x1a\n' + b'favorite-body'
        sha = self._upload_and_send_attachment(
            env,
            data,
            'favorite.png',
            'image/png',
            'f1' * 16,
        )
        added = api.add_sticker_from_chat({'space_id': sid, 'sha256': sha})
        self.assertTrue(added['success'], added)
        self.assertEqual(added['pack_id'], 'favorites')
        sticker = added['sticker']
        self.assertEqual(sticker['sha256'], sha)
        self.assertEqual(sticker['name'], 'favorite.png')
        self.assertEqual(sticker['mime'], 'image/png')
        self.assertEqual(sticker['size'], len(data))
        self.assertEqual(sticker['url'], f'/api/group-mesh/sticker-blob/{sha}')
        deduped = api.add_sticker_from_chat({'space_id': sid, 'sha256': sha})
        self.assertTrue(deduped['success'], deduped)
        packs = api.list_sticker_packs({'space_id': sid})['packs']
        favorites = next(item for item in packs if item['pack_id'] == 'favorites')
        self.assertEqual(favorites['count'], 1)
        self.assertEqual(favorites['cover_sha256'], sha)
        self.assertEqual(favorites['items'][0]['sha256'], sha)

        unreferenced_data = b'\xff\xd8\xff' + b'unreferenced-body'
        unreferenced_sha = hashlib.sha256(unreferenced_data).hexdigest()
        pinned_dir = env['store'].space_dir(sid) / 'chat-blobs' / 'pinned'
        pinned_dir.mkdir(parents=True, exist_ok=True)
        (pinned_dir / unreferenced_sha).write_bytes(unreferenced_data)
        unreferenced = api.add_sticker_from_chat({
            'space_id': sid,
            'sha256': unreferenced_sha,
        })
        self.assertFalse(unreferenced['success'])
        self.assertEqual(unreferenced['code'], 'not_found')

        outsider = FakeAgent('stickeroutsider')
        out_store = SpaceStore(self._tmp / 'stickeroutsider-root', outsider)
        out_store.ingest_space_bundle(sid, env['store'].export_space_bundle(sid))
        out_env = _make_api(out_store, outsider, self._tmp / 'downloads')
        out_env['sid'] = sid
        forbidden = out_env['stickers_api'].add_sticker_from_chat({
            'space_id': sid,
            'sha256': sha,
        })
        self.assertFalse(forbidden['success'])
        self.assertEqual(forbidden['code'], 'forbidden')

    def test_send_sticker_emits_marker_attachment_message(self) -> None:
        env = self._env('sticker_send', '100.112.12.0/24')
        api = env['stickers_api']
        store = env['store']
        sid = env['sid']
        folder = self._tmp / 'send-src'
        folder.mkdir()
        data = b'GIF89a' + b'send-sticker-body'
        (folder / 'wave.gif').write_bytes(data)
        imported = api.import_sticker_folder({'folder_path': str(folder), 'name': '发送测试'})
        self.assertTrue(imported['success'], imported)
        sha = hashlib.sha256(data).hexdigest()
        sent = api.send_sticker({
            'space_id': sid,
            'channel_id': 'general',
            'sha256': sha,
            'client_nonce': 'ab' * 16,
        })
        self.assertTrue(sent['success'], sent)
        message = sent['message']
        self.assertEqual(message['body'], '')
        self.assertEqual(len(message['attachments']), 1)
        attachment = message['attachments'][0]
        pack_id = imported['pack']['pack_id']
        self.assertEqual(attachment['name'], f'__sticker__{pack_id}__{sha[:8]}.gif')
        self.assertEqual(attachment['mime'], 'image/gif')
        self.assertEqual(attachment['kind'], 'image')
        self.assertEqual(attachment['sha256'], sha)
        self.assertEqual(attachment['size'], len(data))
        pinned = store.space_dir(sid) / 'chat-blobs' / 'pinned' / sha
        self.assertTrue(pinned.is_file())
        self.assertEqual(pinned.read_bytes(), data)
        listed = env['chat_api'].list_messages({'space_id': sid, 'channel_id': 'general'})
        self.assertTrue(listed['success'], listed)
        found = next(m for m in listed['messages'] if m['msg_id'] == message['msg_id'])
        self.assertEqual(found['attachments'][0]['name'], attachment['name'])

        retry = api.send_sticker({
            'space_id': sid,
            'channel_id': 'general',
            'sha256': sha,
            'client_nonce': 'ab' * 16,
        })
        self.assertTrue(retry['success'], retry)
        self.assertEqual(retry['message']['msg_id'], message['msg_id'])

        missing = api.send_sticker({
            'space_id': sid,
            'channel_id': 'general',
            'sha256': '0' * 64,
            'client_nonce': 'ac' * 16,
        })
        self.assertFalse(missing['success'])
        self.assertEqual(missing['code'], 'not_found')

    def test_send_sticker_failure_aborts_staging_upload(self) -> None:
        env = self._env('sticker_send_fail', '100.112.14.0/24')
        api = env['stickers_api']
        blobs = env['blobs']
        sid = env['sid']
        folder = self._tmp / 'send-fail-src'
        folder.mkdir()
        data = b'GIF89a' + b'sticker-failure-cleanup'
        (folder / 'fail.gif').write_bytes(data)
        imported = api.import_sticker_folder({'folder_path': str(folder), 'name': '失败清理'})
        self.assertTrue(imported['success'], imported)
        sha = hashlib.sha256(data).hexdigest()
        before = set(blobs.staging_root(sid).glob('*.meta.json'))
        failed = api.send_sticker({
            'space_id': sid,
            'channel_id': 'missing-channel',
            'sha256': sha,
            'client_nonce': 'ef' * 16,
        })
        self.assertFalse(failed['success'])
        after = set(blobs.staging_root(sid).glob('*.meta.json'))
        self.assertEqual(after, before)
        self.assertEqual(list(blobs.ready_root(sid).glob('*')), [])

    def test_remove_sticker_and_protect_favorites_pack(self) -> None:
        env = self._env('sticker_remove', '100.112.13.0/24')
        api = env['stickers_api']
        folder = self._tmp / 'remove-src'
        folder.mkdir()
        first = b'\x89PNG\r\n\x1a\n' + b'first-remove'
        second = b'\x89PNG\r\n\x1a\n' + b'second-remove'
        (folder / 'a.png').write_bytes(first)
        (folder / 'b.png').write_bytes(second)
        imported = api.import_sticker_folder({'folder_path': str(folder), 'name': '移除测试'})
        self.assertTrue(imported['success'], imported)
        pack_id = imported['pack']['pack_id']
        first_sha = hashlib.sha256(first).hexdigest()
        second_sha = hashlib.sha256(second).hexdigest()
        removed = api.remove_sticker({'pack_id': pack_id, 'sha256': first_sha})
        self.assertTrue(removed['success'], removed)
        packs = api.list_sticker_packs()['packs']
        custom = next(item for item in packs if item['pack_id'] == pack_id)
        self.assertEqual(custom['count'], 1)
        self.assertEqual(custom['items'][0]['sha256'], second_sha)
        self.assertEqual(custom['cover_sha256'], second_sha)
        removed_again = api.remove_sticker({'pack_id': pack_id, 'sha256': first_sha})
        self.assertTrue(removed_again['success'], removed_again)

        denied = api.delete_sticker_pack({'pack_id': 'favorites'})
        self.assertFalse(denied['success'])
        self.assertEqual(denied['code'], 'bad_request')
        deleted = api.delete_sticker_pack({'pack_id': pack_id})
        self.assertTrue(deleted['success'], deleted)
        after = api.list_sticker_packs()['packs']
        self.assertEqual([item['pack_id'] for item in after], ['favorites'])
        still_there = api.remove_sticker({'pack_id': 'favorites', 'sha256': second_sha})
        self.assertTrue(still_there['success'], still_there)
        deleted_again = api.delete_sticker_pack({'pack_id': pack_id})
        self.assertTrue(deleted_again['success'], deleted_again)

    def test_remote_pack_view_roundtrip_and_import(self) -> None:
        env = self._env('sticker_remote', '100.112.15.0/24')
        api = env['stickers_api']
        source = env['stickers_store']
        folder = self._tmp / 'remote-src'
        folder.mkdir()
        png = b'\x89PNG\r\n\x1a\n' + b'remote-png'
        gif = b'GIF89a' + b'remote-gif'
        (folder / '1.png').write_bytes(png)
        (folder / '2.gif').write_bytes(gif)
        res = api.import_sticker_folder({
            'folder_path': str(folder),
            'name': '整套复制',
        })
        self.assertTrue(res['success'], res)
        views = source._remote_pack_views()
        pack = next(item for item in views if item['name'] == '整套复制')
        self.assertEqual(pack['count'], 2)
        target = StickerStore(root=self._tmp / 'remote-target')
        imported_items = []
        for item in pack['items']:
            raw = (source.blobs_dir / item['sha256']).read_bytes()
            imported_items.append(target.import_remote_blob(
                item['sha256'], item['mime'], raw, item['name']
            ))
        imported = target.create_imported_pack(str(pack['name']), imported_items)
        self.assertTrue(imported['success'], imported)
        self.assertFalse(imported['already_exists'])
        self.assertEqual(imported['pack']['count'], 2)
        again = target.create_imported_pack(str(pack['name']), imported_items)
        self.assertTrue(again['success'], again)
        self.assertTrue(again['already_exists'])


class TunServiceFlowTests(unittest.TestCase):
    """虚拟网卡服务自动安装/卸载后的局域网状态收敛。"""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-tun-flow-'))
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.coord = MeshCoordinator(
            self._tmp / 'root',
            self._tmp / 'global',
            setting_getter=lambda _key, default: default,
        )
        agent = FakeAgent('tunflow')
        agent.available = True  # type: ignore[attr-defined]
        self.coord.agent = agent
        self.coord.store.agent = agent
        self.sid = self.coord.store.create_space(
            name='联机空间', subnet='100.111.50.0/24'
        )['space_id']

    def test_enabling_tun_auto_installs_missing_service_then_reconciles(self) -> None:
        events: List[str] = []
        self.coord.get_tun_status = lambda _sid='': {
            'daemon': {'available': False},
            'service': {'supported': True, 'installed': False, 'running': False},
        }
        self.coord.install_tun_service = lambda poll_timeout=8.0: (
            events.append('install') or {'success': True}
        )
        self.coord.reconcile_tun = lambda **kwargs: (
            events.append('reconcile') or {'applied': True}
        )
        with mock.patch('shell.groupmesh.coordinator.os.name', 'nt'), mock.patch(
            'shell.groupmesh.coordinator.subnet_conflicts_with_environment',
            return_value=False,
        ):
            res = self.coord.set_space_tun(self.sid, True)
        self.assertTrue(res['success'], res)
        self.assertEqual(events, ['install', 'reconcile'])
        self.assertTrue(self.coord.store.load_space_meta(self.sid)['tun_desired'])

    def test_enabling_tun_skips_install_when_service_is_reachable(self) -> None:
        events: List[str] = []
        self.coord.get_tun_status = lambda _sid='': {
            'daemon': {'available': True},
            'service': {'supported': True, 'installed': True, 'running': True},
        }
        self.coord.install_tun_service = lambda poll_timeout=8.0: (
            events.append('install') or {'success': True}
        )
        self.coord.reconcile_tun = lambda **kwargs: (
            events.append('reconcile') or {'applied': True}
        )
        with mock.patch('shell.groupmesh.coordinator.os.name', 'nt'), mock.patch(
            'shell.groupmesh.coordinator.subnet_conflicts_with_environment',
            return_value=False,
        ):
            res = self.coord.set_space_tun(self.sid, True)
        self.assertTrue(res['success'], res)
        self.assertEqual(events, ['reconcile'])

    def test_lan_snapshot_uses_short_device_fingerprint(self) -> None:
        peer = FakeAgent('lanpeer')
        self.coord.store.approve_member_device(
            self.sid, peer_cert=peer.device_cert, member_name='lanpeer'
        )
        snap = next(
            item for item in self.coord.lan_gateway_snapshots()
            if item['space_id'] == self.sid
        )
        peer_ids = [item['device_key'] for item in snap['allowed_peers']]
        self.assertIn(device_id_of(peer.device_key), peer_ids)
        self.assertNotIn(peer.device_key, peer_ids)
        for device_id in peer_ids:
            self.assertLessEqual(len(device_id), 24)

    def test_uninstall_service_clears_all_tun_desired_and_notifies_lan(self) -> None:
        second = self.coord.store.create_space(
            name='第二空间', subnet='100.111.51.0/24'
        )['space_id']
        for sid in (self.sid, second):
            meta = self.coord.store.load_space_meta(sid)
            meta['tun_desired'] = True
            self.coord.store.save_space_meta(sid, meta)
        self.coord.get_tun_status = lambda _sid='': {
            'daemon': {'available': False},
            'service': {'supported': True, 'installed': False, 'running': False},
        }
        self.coord._service_runner = lambda _binary, _args: 42
        snapshots: List[Any] = []
        self.coord.set_lan_gateway_hook(lambda items: snapshots.append(items))
        with mock.patch('shell.groupmesh.coordinator.os.name', 'nt'), mock.patch(
            'shell.groupmesh.coordinator.find_netd_binary',
            return_value=self._tmp / 'cubby-netd.exe',
        ):
            res = self.coord.uninstall_tun_service()
        self.assertTrue(res['success'], res)
        self.assertTrue(res['lan_disconnected'])
        for sid in (self.sid, second):
            self.assertFalse(self.coord.store.load_space_meta(sid)['tun_desired'])
        self.assertTrue(snapshots)


if __name__ == '__main__':
    unittest.main()
