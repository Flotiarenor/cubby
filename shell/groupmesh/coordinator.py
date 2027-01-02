"""Multi-space P2P sync, inbound access-control dispatcher, pairing/recovery orchestrator,
and secret-free `TunnelPlan` compiler for `group-mesh` v2.
"""

from __future__ import annotations

import ctypes
import ipaddress
import logging
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .agent_bridge import AgentBridge, MeshError, find_netd_binary, find_wintun_dll
from .change_notifier import ChangeNotifier
from .file_plane import SpaceFilePlane
from .space_dag import (
    SpaceStore,
    _admin_perms_map,
    _all_devices_map,
    atomic_write_json,
    device_id_of,
    discover_local_ips,
    now_ts,
    raw_key_fp_hex,
    read_json_or,
)
from .subnet_pool import (
    list_local_os_ipv4_networks,
    subnet_conflicts_with_environment,
    validate_virtual_subnet,
)

log = logging.getLogger(__name__)

VALID_SERVICE_KINDS = frozenset({'game', 'http', 'tcp', 'other'})
DEFAULT_WG_PORT = 51820
PAIR_SYNC_ENDPOINT_TIMEOUT = 5.0


def _endpoint_priority(host: str) -> int:
    """Prefer physical LAN addresses over VPN/TUN, public and IPv6 endpoints."""
    try:
        ip = ipaddress.ip_address(str(host))
    except ValueError:
        return 5
    if isinstance(ip, ipaddress.IPv4Address):
        if ip in ipaddress.ip_network('192.168.0.0/16'):
            return 0
        if ip in ipaddress.ip_network('10.0.0.0/8') or ip in ipaddress.ip_network('172.16.0.0/12'):
            return 1
        if ip in ipaddress.ip_network('100.64.0.0/10'):
            return 4
        if ip.is_loopback:
            return 8
        return 2
    if ip.is_loopback:
        return 8
    if ip.is_link_local:
        return 7
    return 6


def _ordered_endpoints(endpoints: Any) -> List[List[Any]]:
    seen: set[Tuple[str, int]] = set()
    out: List[List[Any]] = []
    for ep in endpoints or []:
        if not isinstance(ep, (list, tuple)) or len(ep) != 2:
            continue
        try:
            host = str(ep[0])
            port = int(ep[1])
        except (TypeError, ValueError):
            continue
        key = (host, port)
        if key in seen:
            continue
        seen.add(key)
        out.append([host, port])
    out.sort(key=lambda item: (_endpoint_priority(item[0]), item[0], item[1]))
    return out


def default_windows_service_runner(binary: Path, args: List[str]) -> int:
    """Invoke `ShellExecuteW('runas', ...)` on Windows to trigger UAC elevation."""
    if os.name != 'nt':
        raise MeshError('unsupported', '当前平台不支持 Windows 服务提权安装')
    quoted = ' '.join(f'"{a}"' if ' ' in a else a for a in args)
    res = ctypes.windll.shell32.ShellExecuteW(None, 'runas', str(binary), quoted, None, 0)
    return int(res)


class MeshCoordinator:
    """Central runtime coordinator linking `AgentBridge`, `SpaceStore`, `SpaceFilePlane`, and `ChangeNotifier`."""

    def __init__(
        self,
        data_root: Path,
        global_data_root: Path,
        *,
        setting_getter: Optional[Callable[[str, Any], Any]] = None,
        settings_saver: Optional[Callable[[Dict[str, Any]], Any]] = None,
        agent_binary: Optional[Path] = None,
        netd_ipc_path: Optional[str] = None,
        service_runner: Optional[Callable[[Path, List[str]], int]] = None,
        is_protected: Optional[Callable[[Any], bool]] = None,
    ) -> None:
        self.root = Path(data_root).resolve()
        self.global_data_root = Path(global_data_root).resolve()
        self._setting_getter = setting_getter
        self._settings_saver = settings_saver
        self._service_runner = service_runner or default_windows_service_runner
        self._netd_ipc_path = netd_ipc_path
        self.is_protected_path = is_protected

        self.notifier = ChangeNotifier()
        self.agent = AgentBridge(
            self.root,
            binary_path=agent_binary,
            netd_ipc_path=netd_ipc_path,
            inbound_handler=self._handle_inbound_p2p,
            event_handler=self._handle_agent_event,
        )
        self.store = SpaceStore(self.root, self.agent)
        self.files = SpaceFilePlane(
            self.store,
            self.agent,
            self.global_data_root,
            download_dir_getter=lambda: str(self.setting('download_dir', '') or ''),
            max_fetch_mb_getter=lambda: int(self.setting('max_fetch_mb', 1024) or 1024),
            on_shares_changed=self._on_local_shares_changed,
        )

        self._listen_lock = threading.Lock()
        self._join_attempt_lock = threading.RLock()
        self._listen_port: Optional[int] = None
        self._listen_bind: str = '::'
        self._sync_stop = threading.Event()
        self._sync_wake = threading.Event()
        self._sync_thread: Optional[threading.Thread] = None
        self._started = False

        self._lan_gateway_hook: Optional[Callable[[List[Dict[str, Any]]], None]] = None
        self._lan_local_opt_in_provider: Optional[Callable[[str], bool]] = None
        self._lan_local_opt_in: Dict[str, bool] = {}
        self._chat_rpc_handler: Optional[
            Callable[[str, str, str, Dict[str, Any], bytes], Tuple[Dict[str, Any], bytes]]
        ] = None
        self._sticker_rpc_handler: Optional[
            Callable[[str, str, str, Dict[str, Any], bytes], Tuple[Dict[str, Any], bytes]]
        ] = None

    def setting(self, key: str, default: Any = None) -> Any:
        if callable(self._setting_getter):
            try:
                val = self._setting_getter(key, default)
                return default if val is None else val
            except Exception:
                return default
        return default

    # ── LAN gateway hooks: authoritative snapshots & local opt-in ──────────

    def set_lan_gateway_hook(
        self,
        hook: Optional[Callable[[List[Dict[str, Any]]], None]],
    ) -> None:
        self._lan_gateway_hook = hook

    def set_local_lan_opt_in_provider(
        self,
        provider: Optional[Callable[[str], bool]],
    ) -> None:
        self._lan_local_opt_in_provider = provider

    def set_local_lan_opt_in(self, space_id: str, enabled: bool) -> None:
        self._lan_local_opt_in[str(space_id)] = bool(enabled)
        self.notifier.bump()

    def is_local_lan_opted_in(self, space_id: str) -> bool:
        provider = self._lan_local_opt_in_provider
        if provider is not None:
            try:
                return bool(provider(str(space_id)))
            except Exception:
                return False
        return bool(self._lan_local_opt_in.get(str(space_id)))

    def lan_gateway_snapshots(self) -> List[Dict[str, Any]]:
        """Authoritative per-space LAN snapshot derived from effective (LCA) rosters."""
        acct = self.get_account() if self.agent.available else {}
        local_dkey = str(acct.get('device_key') or '')
        snapshots: List[Dict[str, Any]] = []
        for sid in self.store.list_space_ids():
            try:
                snap = self.store.load_space_snapshot(sid)
            except Exception:
                continue
            eff = snap.get('effective_roster')
            if not isinstance(eff, dict):
                continue
            dev_map = _all_devices_map(eff)
            local_vip = ''
            if local_dkey and local_dkey in dev_map:
                local_vip = str(dev_map[local_dkey][1].get('vip') or '')
            allowed_peers = sorted(
                (
                    {'device_key': device_id_of(dkey), 'vip': str(dev.get('vip') or '')}
                    for dkey, (_acct, dev) in dev_map.items()
                    if dkey != local_dkey and str(dev.get('vip') or '')
                ),
                key=lambda item: (item['device_key'], item['vip']),
            )
            allowed_peer_vips = sorted({item['vip'] for item in allowed_peers})
            snapshots.append({
                'space_id': sid,
                'local_vip': local_vip,
                'lan_discovery_enabled': bool(eff.get('lan_discovery_enabled')),
                'allowed_peer_vips': allowed_peer_vips,
                'allowed_peers': allowed_peers,
            })
        return snapshots

    def authoritative_lan_snapshot(self) -> List[Dict[str, Any]]:
        return self.lan_gateway_snapshots()

    def lan_gateway_snapshot(self, space_id: str) -> Optional[Dict[str, Any]]:
        for item in self.lan_gateway_snapshots():
            if item.get('space_id') == space_id:
                return item
        return None

    def lan_snapshots(self) -> List[Dict[str, Any]]:
        return self.lan_gateway_snapshots()

    def _notify_lan_gateway(self) -> None:
        hook = self._lan_gateway_hook
        if hook is None:
            return
        try:
            hook(self.lan_gateway_snapshots())
        except Exception as exc:
            log.debug('[group-mesh] lan_gateway hook skipped: %s', exc)

    def notify_lan_gateway(self) -> None:
        self._notify_lan_gateway()

    def set_chat_rpc_handler(
        self,
        handler: Optional[
            Callable[[str, str, str, Dict[str, Any], bytes], Tuple[Dict[str, Any], bytes]]
        ],
    ) -> None:
        self._chat_rpc_handler = handler

    def set_sticker_rpc_handler(
        self,
        handler: Optional[
            Callable[[str, str, str, Dict[str, Any], bytes], Tuple[Dict[str, Any], bytes]]
        ],
    ) -> None:
        self._sticker_rpc_handler = handler

    def set_chat_handler(
        self,
        handler: Optional[
            Callable[[str, str, str, Dict[str, Any], bytes], Tuple[Dict[str, Any], bytes]]
        ],
    ) -> None:
        self._chat_rpc_handler = handler

    # ── Lifecycle (`start` / `stop` / `on_settings_changed`) ───────────────

    def start(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._started = True
        self.files.restore_upload_tasks()
        if self.agent.available:
            try:
                ident = self.agent.call_json('crypto.get_public_identity')
                if ident.get('initialized'):
                    self.ensure_listener()
                    self._republish_all_registrations()
            except Exception as exc:
                log.debug('[group-mesh] skip initial listener boot: %s', exc)
        self._sync_stop.clear()
        if self._sync_thread is None or not self._sync_thread.is_alive():
            self._sync_thread = threading.Thread(
                target=self._sync_loop,
                name='group-mesh-sync',
                daemon=True,
            )
            self._sync_thread.start()

    def stop(self) -> None:
        self._started = False
        self._sync_stop.set()
        self._sync_wake.set()
        self.files.cancel_all_uploads()
        self.notifier.close()
        if self._sync_thread is not None:
            self._sync_thread.join(timeout=3.0)
            self._sync_thread = None
        self.agent.close()

    def on_settings_changed(self, changed_keys: Any) -> None:
        keys = set(changed_keys or [])
        if {'port', 'bind'} & keys:
            try:
                ident = self.agent.call_json('crypto.get_public_identity')
                if ident.get('initialized'):
                    self.ensure_listener(force_rebind=True)
                    self._republish_all_registrations()
            except Exception as exc:
                log.warning('[group-mesh] rebind on settings change failed: %s', exc)
        if 'tun_role' in keys:
            self._republish_all_registrations()
            self.reconcile_tun(ignore_unavailable=True)
        if 'sync_interval_seconds' in keys:
            self._sync_wake.set()
        self.notifier.bump()

    def ensure_listener(self, force_rebind: bool = False) -> Dict[str, Any]:
        bind_host = str(self.setting('bind', '::') or '::').strip() or '::'
        raw_port = self.setting('port', 19443)
        port = 19443 if raw_port is None else int(raw_port)
        with self._listen_lock:
            if force_rebind and self._listen_port is not None:
                try:
                    self.agent.call_json('net.stop_listener')
                except Exception:
                    pass
                self._listen_port = None
            res = self.agent.call_json('net.start_listener', {'bind': bind_host, 'port': port})
            actual_port = int(res.get('port') or port)
            self._listen_port = actual_port
            self._listen_bind = bind_host
        display_host = f'[{bind_host}]' if ':' in bind_host and not bind_host.startswith('[') else bind_host
        return {
            'success': True,
            'running': True,
            'listening': f'{display_host}:{actual_port}',
            'bind': bind_host,
            'port': actual_port,
        }

    def stop_listener(self) -> Dict[str, Any]:
        with self._listen_lock:
            self._listen_port = None
            try:
                self.agent.call_json('net.stop_listener')
            except Exception:
                pass
        return {'success': True, 'running': False, 'listening': None}

    def get_node_status(self) -> Dict[str, Any]:
        with self._listen_lock:
            port = self._listen_port
            bind_host = self._listen_bind
        if port is None:
            return {'running': False, 'listening': None, 'port': None, 'bind': bind_host}
        display_host = f'[{bind_host}]' if ':' in bind_host and not bind_host.startswith('[') else bind_host
        return {
            'running': True,
            'listening': f'{display_host}:{port}',
            'port': port,
            'bind': bind_host,
        }

    def local_endpoints(self) -> List[Tuple[str, int]]:
        status = self.ensure_listener()
        port = int(status['port'])
        bind_host = str(status['bind'])
        if bind_host in ('127.0.0.1', '::1', 'localhost'):
            host = '::1' if bind_host == '::1' else '127.0.0.1'
            return [(host, port)]
        ips = discover_local_ips()
        if bind_host not in ('::', '0.0.0.0') and bind_host not in ips:
            ips.insert(0, bind_host)
        if not ips:
            ips = ['127.0.0.1']
        ips = sorted(ips, key=_endpoint_priority)
        return [(ip, port) for ip in ips[:8]]

    # ── Agent Events & Inbound P2P RPC Whitelist Dispatcher ────────────────

    def _handle_agent_event(self, event_name: str, _body: Dict[str, Any]) -> None:
        if event_name in ('pair_request_pending', 'pq_psk_updated'):
            self.notifier.bump()

    def _handle_inbound_p2p(
        self,
        op: str,
        body: Dict[str, Any],
        payload: bytes,
    ) -> Tuple[Dict[str, Any], bytes]:
        peer_dkey = str(body.get('peer_device_key') or '')
        peer_acct = str(body.get('peer_account_pub') or '')
        peer_cert = body.get('peer_cert')
        space_id = str(body.get('space_id') or '').strip()
        raw_params = body.get('params')
        params: Dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        ident = self.agent.call_json('crypto.get_public_identity')
        if not ident.get('initialized'):
            raise MeshError('not_initialized', '对端尚未初始化账号')

        if op == 'account.sync_personal_space':
            if peer_acct != str(ident.get('account_pub') or ''):
                raise MeshError('forbidden_writer_device', '仅同账号设备可同步个人默认空间')
            if ident.get('primary') and isinstance(peer_cert, dict):
                self.store.auto_enroll_subordinate_in_owned_spaces(peer_cert)
                self._notify_lan_gateway()
            acct_meta = self.store.load_account_meta()
            personal_id = acct_meta.get('personal_space_id')
            bundles: List[Dict[str, Any]] = []
            regs_by_space: Dict[str, List[Dict[str, Any]]] = {}
            for sid in self.store.list_space_ids():
                snap = self.store.load_space_snapshot(sid)
                eff = snap.get('effective_roster')
                if sid == personal_id or (isinstance(eff, dict) and peer_dkey in _all_devices_map(eff)):
                    bundles.append(self.store.export_space_bundle(sid))
                    regs_by_space[sid] = list(self.store.load_registrations(sid).values())
            return {
                'success': True,
                'account_name': acct_meta.get('name') or ident.get('name') or '',
                'personal_space_id': personal_id,
                'bundles': bundles,
                'registrations': regs_by_space,
            }, b''

        if not space_id:
            raise MeshError('bad_request', '缺少 space_id')

        if op == 'space.join_request':
            return self._handle_inbound_join_request(space_id, peer_dkey, peer_cert, params, ident), b''

        snap = self.store.load_space_snapshot(space_id)
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        if not isinstance(policy, dict) or not isinstance(eff, dict):
            if (
                op == 'dag.push_bundle'
                and peer_acct == str(ident.get('account_pub') or '')
                and isinstance(peer_cert, dict)
                and peer_cert.get('role') == 'primary'
                and str(peer_cert.get('account_pub') or '') == peer_acct
                and str(peer_cert.get('device_key') or '') == peer_dkey
            ):
                bundle = params.get('bundle')
                if isinstance(bundle, dict):
                    policies = bundle.get('policies')
                    policy_head = bundle.get('policy_head')
                    head_policy = (
                        policies.get(policy_head)
                        if isinstance(policies, dict) and isinstance(policy_head, str)
                        else None
                    )
                    rosters = bundle.get('rosters')
                    roster_heads = bundle.get('roster_heads')
                    local_key = str(ident.get('device_key') or '')
                    seed_ok = (
                        isinstance(head_policy, dict)
                        and str(head_policy.get('owner_account') or '') == peer_acct
                        and isinstance(rosters, dict)
                        and isinstance(roster_heads, list)
                        and any(
                            isinstance(rosters.get(rh), dict)
                            and str(rosters[rh].get('owner_account') or '') == peer_acct
                            and local_key in _all_devices_map(rosters[rh])
                            for rh in roster_heads
                        )
                    )
                    if seed_ok:
                        ingested = self.store.ingest_space_bundle(
                            space_id,
                            bundle,
                            pinned_owner_account_fp=raw_key_fp_hex(peer_acct),
                        )
                        if ingested.get('accepted', 0) > 0:
                            self._check_join_settled(space_id)
                            self.reconcile_tun(ignore_unavailable=True)
                            self.notifier.bump()
                        return {'success': True, **ingested}, b''
            jdoc = snap.get('join_request')
            if op == 'dag.push_bundle' and isinstance(jdoc, dict):
                bundle = params.get('bundle')
                if not isinstance(bundle, dict):
                    raise MeshError('bad_request', '缺少 bundle')
                raw_rosters = bundle.get('rosters')
                ros_list = (
                    list(raw_rosters.values())
                    if isinstance(raw_rosters, dict)
                    else (raw_rosters if isinstance(raw_rosters, list) else [])
                )
                if not any(
                    isinstance(r, dict) and peer_dkey in _all_devices_map(r)
                    for r in ros_list
                ):
                    raise MeshError('forbidden_writer_device', '推送方设备不在候选空间名单中')
                pinned_fp = str(jdoc.get('owner_account_fp') or '').strip()
                ingested = self.store.ingest_space_bundle(
                    space_id,
                    bundle,
                    pinned_owner_account_fp=pinned_fp or None,
                )
                if ingested.get('accepted', 0) > 0:
                    self._check_join_settled(space_id)
                    self.reconcile_tun(ignore_unavailable=True)
                    self.notifier.bump()
                return {'success': True, **ingested}, b''
            raise MeshError('not_found', '空间不存在')

        in_effective_roster = peer_dkey in _all_devices_map(eff)
        is_owner_primary_recovery = (
            peer_acct == str(policy.get('owner_account') or '')
            and isinstance(peer_cert, dict)
            and peer_cert.get('role') == 'primary'
            and op in ('dag.get_heads', 'dag.pull_objects')
        )
        if not in_effective_roster and not is_owner_primary_recovery:
            raise MeshError('forbidden_writer_device', '设备未在空间当前有效名单 (LCA) 内')

        if op == 'dag.get_heads':
            return {
                'success': True,
                'policy_head': snap['policy_head'],
                'roster_heads': snap['roster_heads'],
            }, b''

        if op == 'dag.pull_objects':
            return {
                'success': True,
                'bundle': self.store.export_space_bundle(space_id),
            }, b''

        if policy.get('disbanded'):
            raise MeshError('space_disbanded', '该空间已解散')

        if op == 'dag.push_bundle':
            bundle = params.get('bundle')
            if not isinstance(bundle, dict):
                raise MeshError('bad_request', '缺少 bundle')
            ingested = self.store.ingest_space_bundle(space_id, bundle)
            if ingested.get('accepted', 0) > 0:
                self._check_join_settled(space_id)
                self.reconcile_tun(ignore_unavailable=True)
                self.notifier.bump()
            return {'success': True, **ingested}, b''

        if op == 'reg.exchange':
            incoming_regs = params.get('registrations') or []
            adopted = self.store.merge_registrations(
                space_id,
                incoming_regs if isinstance(incoming_regs, list) else [],
            )
            profile_changed = False
            incoming_profile = params.get('profile')
            if isinstance(incoming_profile, dict):
                from .profile_roles import get_profile_role_store

                dev_map = _all_devices_map(eff)
                roster_peer = dev_map.get(peer_dkey)
                roster_account = str(roster_peer[0] or '') if roster_peer else ''
                if roster_account and (not peer_acct or peer_acct == roster_account):
                    try:
                        profile_changed = get_profile_role_store(self).merge_remote_profile(
                            roster_account, incoming_profile
                        )
                    except MeshError as exc:
                        log.debug('[group-mesh] ignored invalid peer profile: %s', exc.message)
                elif roster_account and peer_acct and peer_acct != roster_account:
                    raise MeshError('forbidden_writer_device', '资料账号与设备证书不一致')
            if adopted > 0:
                self.reconcile_tun(ignore_unavailable=True)
            if adopted > 0 or profile_changed:
                self.notifier.bump()
            from .profile_roles import get_profile_role_store

            local_account = str(ident.get('account_pub') or '')
            profile = (
                get_profile_role_store(self).export_self_profile(local_account)
                if local_account
                else None
            )
            return {
                'success': True,
                'registrations': list(self.store.load_registrations(space_id).values()),
                'profile': profile,
            }, b''

        if op.startswith('file.'):
            return self.files.handle_inbound_file_op(op, space_id, peer_dkey, params, payload)

        if op.startswith('sticker.'):
            handler = self._sticker_rpc_handler
            if handler is None:
                raise MeshError('unsupported', f'表情包 P2P 操作尚未启用: {op}')
            return handler(op, space_id, peer_dkey, params, payload)

        if op in ('chat.push', 'chat.sync', 'chat.fetch_blob', 'reaction.exchange'):
            handler = self._chat_rpc_handler
            if handler is None:
                raise MeshError('unsupported', f'聊天 P2P 操作尚未启用: {op}')
            result, raw = handler(op, space_id, peer_dkey, params, payload)
            if isinstance(result, dict) and (
                result.get('accepted') is True or bool(result.get('messages'))
            ):
                self.notifier.bump()
            return result, raw

        raise MeshError('unsupported', f'未知的 P2P RPC 操作: {op}')

    def _handle_inbound_join_request(
        self,
        space_id: str,
        peer_dkey: str,
        peer_cert: Any,
        params: Dict[str, Any],
        ident: Dict[str, Any],
    ) -> Dict[str, Any]:
        if not isinstance(peer_cert, dict):
            raise MeshError('invalid_proof', '缺少有效的对端 DeviceCert')
        snap = self.store.load_space_snapshot(space_id)
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        if not isinstance(policy, dict) or not isinstance(eff, dict):
            raise MeshError('not_found', '空间不存在')
        if policy.get('disbanded'):
            raise MeshError('space_disbanded', '该空间已解散')

        account_name = str(params.get('account_name') or peer_cert.get('device_name') or 'Member')
        raw_eps = params.get('endpoints')
        endpoints: List[List[Any]] = [
            list(ep) for ep in raw_eps if isinstance(ep, (list, tuple)) and len(ep) == 2
        ] if isinstance(raw_eps, list) else []
        reg_obj = params.get('registration')
        if isinstance(reg_obj, dict):
            self.store.merge_registrations(space_id, [reg_obj])

        if peer_dkey in _all_devices_map(eff):
            return {
                'success': True,
                'state': 'approved',
                'bundle': self.store.export_space_bundle(space_id),
                'registrations': list(self.store.load_registrations(space_id).values()),
            }

        auto_token = params.get('auto_token')
        if isinstance(auto_token, dict):
            self.agent.call_json('crypto.verify_auto_token', auto_token)
            if str(auto_token.get('space_id') or '') != space_id:
                raise MeshError('token_invalid', '免审口令与目标空间不匹配')
            if int(auto_token.get('expires_at') or 0) <= now_ts():
                raise MeshError('token_expired', '免审口令已过期')
            if str(auto_token.get('issuer_device') or '') != str(ident.get('device_key') or ''):
                raise MeshError('token_invalid', '免审口令仅可在签发设备上核销')
            token_id = str(auto_token.get('token_id') or '')
            self.store.approve_member_device(
                space_id,
                peer_cert=peer_cert,
                member_name=account_name,
                auto_token_id=token_id,
            )
            self._wake_sync_and_bump(reconcile_tun=True)
            return {
                'success': True,
                'state': 'approved',
                'bundle': self.store.export_space_bundle(space_id),
                'registrations': list(self.store.load_registrations(space_id).values()),
            }

        self.store.record_pending_request(
            space_id,
            peer_cert=peer_cert,
            account_name=account_name,
            endpoints=endpoints,
        )
        self.notifier.bump()
        return {'success': True, 'state': 'pending'}

    # ── Account, Pairing & Recovery Operations ─────────────────────────────

    def create_account(self, name: str, device_name: str = '') -> Dict[str, Any]:
        clean_name = (name or '').strip()
        if not (1 <= len(clean_name) <= 60):
            raise MeshError('bad_request', '账号昵称长度需在 1~60 个字符之间')
        clean_dev = (device_name or '').strip() or self._default_device_name()
        # Start the listener before creating the account: if the configured
        # bind/port is unavailable, fail without persisting a half-created
        # identity that can never be retried through create_account.
        self.ensure_listener()
        self.agent.call_json(
            'crypto.create_account',
            {'name': clean_name, 'device_name': clean_dev},
        )
        personal = self.store.create_space(
            name='我的设备',
            icon='monitor',
            is_personal=True,
        )
        personal_id = str(personal['space_id'])
        self.store.save_account_meta({
            'name': clean_name,
            'personal_space_id': personal_id,
            'last_selected_space_id': personal_id,
        })
        self._publish_space_registration(personal_id)
        self._notify_lan_gateway()
        self.notifier.bump()
        return {
            'success': True,
            'account': self.get_account(),
            'personal_space_id': personal_id,
        }

    def get_account(self) -> Dict[str, Any]:
        if not self.agent.available:
            return {'initialized': False, 'primary': False}
        ident = self.agent.call_json('crypto.get_public_identity')
        if not ident.get('initialized'):
            return {
                'initialized': False,
                'primary': False,
                'protector': ident.get('protector'),
            }
        meta = self.store.load_account_meta()
        return {
            'initialized': True,
            'account_pub': ident.get('account_pub'),
            'name': meta.get('name') or ident.get('name') or '',
            'primary': bool(ident.get('primary')),
            'role': ident.get('role'),
            'device_id': ident.get('device_id'),
            'device_key': ident.get('device_key'),
            'device_name': ident.get('device_name'),
            'tls_pub': ident.get('tls_pub'),
            'wg_public': ident.get('wg_public'),
            'protector': ident.get('protector'),
        }

    def _collect_owned_space_locators(self, owner_acct: str) -> List[Dict[str, Any]]:
        locators: List[Dict[str, Any]] = []
        for sid in self.store.list_space_ids():
            snap = self.store.load_space_snapshot(sid)
            pol = snap.get('policy')
            eff = snap.get('effective_roster')
            if not isinstance(pol, dict) or pol.get('disbanded') or pol.get('owner_account') != owner_acct:
                continue
            enrolled = _all_devices_map(eff) if isinstance(eff, dict) else {}
            regs = self.store.load_registrations(sid)
            owner_eps: List[List[Any]] = []
            member_eps: List[List[Any]] = []
            for dkey, (acct, _dev) in enrolled.items():
                reg = regs.get(dkey)
                if not isinstance(reg, dict):
                    continue
                bucket = owner_eps if acct == owner_acct else member_eps
                for ep in reg.get('endpoints') or []:
                    if isinstance(ep, list) and len(ep) == 2 and ep not in owner_eps and ep not in member_eps:
                        bucket.append(ep)
            eps = _ordered_endpoints(owner_eps + member_eps)[:8]
            heads = snap.get('roster_heads') or []
            locators.append({
                'space_id': sid,
                'endpoints': eps,
                'last_known_roster_id': heads[0] if heads else None,
            })
        return locators

    def export_recovery_code(self, confirm: bool = False) -> Dict[str, Any]:
        if not confirm:
            raise MeshError('confirmation_required', '导出恢复码需要 confirm=True')
        res = self.agent.call_json('crypto.export_recovery_code', {'user_confirmed': True})
        return {'success': True, 'recovery_code': res['recovery_code']}

    def export_recovery_kit(self, confirm: bool = False, passphrase: str = '') -> Dict[str, Any]:
        if not confirm:
            raise MeshError('confirmation_required', '导出加密恢复包需要 confirm=True')
        if not isinstance(passphrase, str) or len(passphrase) < 12:
            raise MeshError('bad_request', '恢复包加密口令至少需要 12 个字符')
        acct = self.get_account()
        if not acct.get('initialized') or not acct.get('primary'):
            raise MeshError('owner_primary_required', '只有主设备可以导出恢复包')
        locators = self._collect_owned_space_locators(str(acct['account_pub']))
        res = self.agent.call_json(
            'crypto.export_recovery_kit',
            {
                'user_confirmed': True,
                'passphrase': passphrase,
                'owned_space_locators': locators,
            },
        )
        return {'success': True, 'kit': res['kit']}

    def import_recovery_code(self, recovery_code: str, device_name: str = '') -> Dict[str, Any]:
        clean_dev = (device_name or '').strip() or self._default_device_name()
        self.agent.call_json(
            'crypto.import_recovery_code',
            {'recovery_code': recovery_code, 'device_name': clean_dev},
        )
        self.ensure_listener()
        self._ensure_personal_space_after_recovery()
        self._notify_lan_gateway()
        self.notifier.bump()
        return {'success': True, 'account': self.get_account()}

    def import_recovery_kit(
        self,
        kit: Any,
        passphrase: str,
        device_name: str = '',
    ) -> Dict[str, Any]:
        if not isinstance(passphrase, str) or not passphrase:
            raise MeshError('bad_request', '请输入恢复包解锁口令')
        clean_dev = (device_name or '').strip() or self._default_device_name()
        res = self.agent.call_json(
            'crypto.import_recovery_kit',
            {'kit': kit, 'passphrase': passphrase, 'device_name': clean_dev},
        )
        self.ensure_listener()
        ident = self.agent.call_json('crypto.get_public_identity')
        recovered_owner_acct = str(ident.get('account_pub') or '')
        pinned_owner_fp = raw_key_fp_hex(recovered_owner_acct) if recovered_owner_acct else None
        recovered_spaces: List[str] = []
        for loc in res.get('owned_space_locators') or []:
            if not isinstance(loc, dict):
                continue
            sid = str(loc.get('space_id') or '')
            for ep in _ordered_endpoints(loc.get('endpoints') or []):
                try:
                    outer, _ = self.agent.call(
                        'net.rpc_call',
                        {
                            'endpoint': ep,
                            'space_id': sid,
                            'op': 'dag.pull_objects',
                            'params': {},
                        },
                        timeout=PAIR_SYNC_ENDPOINT_TIMEOUT,
                    )
                    rbody = outer.get('response') or {}
                    if isinstance(rbody.get('bundle'), dict):
                        self.store.ingest_space_bundle(
                            sid,
                            rbody['bundle'],
                            pinned_owner_account_fp=pinned_owner_fp,
                        )
                        snap = self.store.load_space_snapshot(sid)
                        pol = snap.get('policy')
                        if not isinstance(pol, dict) or pol.get('owner_account') != recovered_owner_acct:
                            continue
                        self._self_enroll_recovered_primary(sid)
                        recovered_spaces.append(sid)
                        break
                except Exception:
                    continue
        self._ensure_personal_space_after_recovery()
        self._notify_lan_gateway()
        self.notifier.bump()
        return {
            'success': True,
            'account': self.get_account(),
            'recovered_spaces': recovered_spaces,
        }

    def _self_enroll_recovered_primary(self, space_id: str) -> None:
        ident = self.agent.call_json('crypto.get_public_identity')
        snap = self.store.load_space_snapshot(space_id)
        if snap.get('conflicted') or not isinstance(snap.get('policy'), dict):
            return
        if snap['policy'].get('disbanded') or snap['policy'].get('owner_account') != ident.get('account_pub'):
            return
        self.store.approve_member_device(
            space_id,
            peer_cert=ident['device_cert'],
            member_name=str(ident.get('name') or 'Owner'),
        )
        self._publish_space_registration(space_id)

    def _ensure_personal_space_after_recovery(self) -> None:
        meta = self.store.load_account_meta()
        pid = meta.get('personal_space_id')
        if isinstance(pid, str) and pid in self.store.list_space_ids():
            return
        personal = self.store.create_space(name='我的设备', icon='monitor', is_personal=True)
        meta['personal_space_id'] = personal['space_id']
        meta.setdefault('last_selected_space_id', personal['space_id'])
        self.store.save_account_meta(meta)
        self._publish_space_registration(str(personal['space_id']))

    def create_pair_code(self) -> Dict[str, Any]:
        eps = [[h, p] for h, p in self.local_endpoints()]
        res = self.agent.call_json('pair.create_offer', {'endpoints': eps})
        return {'success': True, **res}

    def cancel_pair_code(self, pair_id: str) -> Dict[str, Any]:
        res = self.agent.call_json('pair.cancel_offer', {'offer_id': pair_id})
        self.notifier.bump()
        return {'success': True, **res}

    def list_pair_requests(self) -> Dict[str, Any]:
        ident = self.get_account()
        if not ident.get('initialized') or not ident.get('primary'):
            return {'success': True, 'requests': []}
        res = self.agent.call_json('pair.list_pending')
        return {'success': True, 'requests': res.get('requests') or []}

    def confirm_pair_request(self, offer_id: str, accept: bool = True) -> Dict[str, Any]:
        if not accept:
            raise MeshError('confirmation_required', '确认配对需要 accept=True')
        res = self.agent.call_json('pair.confirm', {'offer_id': offer_id, 'accept': True})
        cert = res.get('cert')
        enrolled_sids: List[str] = []
        personal_id: Optional[str] = None
        if isinstance(cert, dict):
            enrolled_sids = self.store.auto_enroll_subordinate_in_owned_spaces(cert)
            for sid in enrolled_sids:
                self._publish_space_registration(sid)
            acct_meta = self.store.load_account_meta()
            candidate = acct_meta.get('personal_space_id')
            if isinstance(candidate, str) and candidate in enrolled_sids:
                personal_id = candidate
        self._wake_sync_and_bump(reconcile_tun=bool(enrolled_sids))
        return {
            'success': True,
            'offer_id': offer_id,
            'cert': cert,
            'personal_space_id': personal_id,
            'enrolled_space_ids': enrolled_sids,
        }

    def reject_pair_request(self, offer_id: str) -> Dict[str, Any]:
        self.agent.call_json('pair.reject', {'offer_id': offer_id})
        self.notifier.bump()
        return {'success': True, 'offer_id': offer_id}

    def pair_device(self, pair_code: str, device_name: str = '') -> Dict[str, Any]:
        clean_dev = (device_name or '').strip() or self._default_device_name()
        res = self.agent.call_json(
            'pair.request_remote',
            {'pair_code': pair_code, 'device_name': clean_dev},
            timeout=310.0,
        )
        self.ensure_listener()
        primary_eps = _ordered_endpoints(res.get('primary_endpoints') or [])
        for ep in primary_eps:
            try:
                outer, _ = self.agent.call(
                    'net.rpc_call',
                    {
                        'endpoint': ep,
                        'op': 'account.sync_personal_space',
                        'params': {},
                    },
                    timeout=PAIR_SYNC_ENDPOINT_TIMEOUT,
                )
                rbody = outer.get('response') or {}
                meta = self.store.load_account_meta()
                if rbody.get('account_name'):
                    meta['name'] = rbody['account_name']
                if rbody.get('personal_space_id'):
                    meta['personal_space_id'] = rbody['personal_space_id']
                    meta.setdefault('last_selected_space_id', rbody['personal_space_id'])
                self.store.save_account_meta(meta)
                regs_map = rbody.get('registrations') or {}
                for bundle in rbody.get('bundles') or []:
                    if isinstance(bundle, dict) and isinstance(bundle.get('space_id'), str):
                        bsid = bundle['space_id']
                        self.store.ingest_space_bundle(bsid, bundle)
                        if isinstance(regs_map.get(bsid), list):
                            self.store.merge_registrations(bsid, regs_map[bsid])
                        self._publish_space_registration(bsid)
                        own_key = str(self.get_account().get('device_key') or '')
                        own_reg = self.store.load_registrations(bsid).get(own_key)
                        if isinstance(own_reg, dict):
                            for primary_ep in primary_eps:
                                try:
                                    self.agent.call(
                                        'net.rpc_call',
                                        {
                                            'endpoint': primary_ep,
                                            'space_id': bsid,
                                            'op': 'reg.exchange',
                                            'params': {
                                                'registrations': [own_reg],
                                                'profile': self._profile_sync_payload(),
                                            },
                                        },
                                        timeout=PAIR_SYNC_ENDPOINT_TIMEOUT,
                                    )
                                    break
                                except Exception:
                                    continue
                break
            except Exception as exc:
                log.debug('[group-mesh] sync_personal_space skipped: %s', exc)
        meta = self.store.load_account_meta()
        meta['primary_endpoints'] = primary_eps[:8]
        self.store.save_account_meta(meta)
        self._wake_sync_and_bump(reconcile_tun=False)
        return {'success': True, 'account': self.get_account()}

    def list_devices(self, space_id: str = '') -> Dict[str, Any]:
        acct = self.get_account()
        if not acct.get('initialized'):
            return {'success': True, 'members': [], 'devices': []}
        target_sid = space_id.strip() if space_id else str(
            self.store.load_account_meta().get('personal_space_id') or ''
        )
        if target_sid and target_sid in self.store.list_space_ids():
            snap = self.store.load_space_snapshot(target_sid)
            eff = snap.get('effective_roster')
            policy = snap.get('policy') or {}
            regs = self.store.load_registrations(target_sid)
            if isinstance(eff, dict):
                members_out: List[Dict[str, Any]] = []
                flat_devices: List[Dict[str, Any]] = []
                owner_acct = str(policy.get('owner_account') or '')
                admin_accts = set(_admin_perms_map(policy, eff).keys())
                for m in eff.get('members') or []:
                    macct = str(m.get('account_pub') or '')
                    mrole = 'owner' if macct == owner_acct else ('admin' if macct in admin_accts else 'member')
                    devs_out: List[Dict[str, Any]] = []
                    for d in m.get('devices') or []:
                        dk = str(d.get('device_key') or '')
                        did = device_id_of(dk)
                        reg = regs.get(dk) or {}
                        d_item = {
                            'device_id': did,
                            'device_key': dk,
                            'device_name': d.get('device_name') or did,
                            'vip': d.get('vip') or '',
                            'wg_public': d.get('wg_public') or '',
                            'tls_pub': d.get('tls_pub') or '',
                            'endpoints': reg.get('endpoints') or [],
                            'online': dk == acct.get('device_key') or bool(reg.get('endpoints')),
                            'is_self': dk == acct.get('device_key'),
                        }
                        devs_out.append(d_item)
                        flat_devices.append({**d_item, 'account_pub': macct, 'member_name': m.get('name') or ''})
                    members_out.append({
                        'account_pub': macct,
                        'name': m.get('name') or '',
                        'role': mrole,
                        'is_self': macct == acct.get('account_pub'),
                        'devices': devs_out,
                    })
                return {'success': True, 'space_id': target_sid, 'members': members_out, 'devices': flat_devices}

        self_dev = {
            'device_id': acct.get('device_id'),
            'device_key': acct.get('device_key'),
            'device_name': acct.get('device_name'),
            'vip': '',
            'wg_public': acct.get('wg_public'),
            'tls_pub': acct.get('tls_pub'),
            'endpoints': [[h, p] for h, p in self.local_endpoints()],
            'online': True,
            'is_self': True,
        }
        return {
            'success': True,
            'members': [{
                'account_pub': acct.get('account_pub'),
                'name': acct.get('name') or '',
                'role': 'owner' if acct.get('primary') else 'member',
                'is_self': True,
                'devices': [self_dev],
            }],
            'devices': [self_dev],
        }

    # ── Space Creation, Invites, Join Loop & Roster Mutations ──────────────

    def create_space(
        self,
        *,
        name: str,
        icon: str = '',
        subnet: Optional[str] = None,
        roles: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        self.ensure_listener()
        created = self.store.create_space(
            name=name,
            icon=icon,
            subnet=subnet,
            roles=roles,
            is_personal=False,
        )
        sid = str(created['space_id'])
        meta = self.store.load_account_meta()
        meta['last_selected_space_id'] = sid
        self.store.save_account_meta(meta)
        self._publish_space_registration(sid)
        self._notify_lan_gateway()
        self.notifier.bump()
        self._seed_space_to_same_account_devices(sid)
        return {'success': True, **created}

    def get_invite(
        self,
        space_id: str,
        *,
        auto_approve: bool = False,
        ttl_minutes: int = 60,
        max_uses: int = 8,
    ) -> Dict[str, Any]:
        eps = self.local_endpoints()
        self._publish_space_registration(space_id)
        return self.store.create_invite(
            space_id,
            endpoints=eps,
            auto_approve=auto_approve,
            ttl_minutes=ttl_minutes,
            max_uses=max_uses,
        )

    def join_space(self, invite_code: str) -> Dict[str, Any]:
        acct = self.get_account()
        if not acct.get('initialized'):
            raise MeshError('not_initialized', '请先创建或配对个人账号，再加入空间')
        parsed = SpaceStore.parse_invite(invite_code)
        space_id = str(parsed['space_id'])
        self.ensure_listener()

        sdir = self.store.space_dir(space_id)
        sdir.mkdir(parents=True, exist_ok=True)
        join_doc: Dict[str, Any] = {
            'space_id': space_id,
            'space_name': parsed.get('space_name') or '',
            'owner_account_fp': parsed['owner_account_fp'],
            'inviter_tls_fp': parsed['inviter_tls_fp'],
            'endpoints': parsed.get('endpoints') or [],
            'auto_token': parsed.get('auto_token'),
            'state': 'pending',
            'attempts': 0,
            'last_attempt_at': None,
            'targets_tried': 0,
            'last_error': None,
        }
        with self._join_attempt_lock:
            atomic_write_json(sdir / 'join-request.json', join_doc)
            if not (sdir / 'meta.json').is_file():
                self.store.save_space_meta(space_id, {'icon': '', 'tun_desired': False})

            meta = self.store.load_account_meta()
            meta['last_selected_space_id'] = space_id
            self.store.save_account_meta(meta)

            join_info = self._attempt_join_request(space_id)
        self.notifier.bump()
        return {
            'success': True,
            'space_id': space_id,
            'join': join_info,
        }

    def resend_join_request(self, space_id: str) -> Dict[str, Any]:
        with self._join_attempt_lock:
            join_info = self._attempt_join_request(space_id)
        self.notifier.bump()
        return {'success': True, 'space_id': space_id, 'join': join_info}

    def request_device_add(self, space_id: str, device_key: str = '') -> Dict[str, Any]:
        with self._join_attempt_lock:
            snap = self.store.load_space_snapshot(space_id)
            regs = self.store.load_registrations(space_id)
            eps: List[List[Any]] = []
            for dkey, reg in regs.items():
                if device_key and dkey != device_key:
                    continue
                for ep in reg.get('endpoints') or []:
                    if isinstance(ep, list) and len(ep) == 2 and ep not in eps:
                        eps.append(ep)
            join_doc = snap.get('join_request') or {
                'space_id': space_id,
                'space_name': (snap.get('effective_roster') or {}).get('name') or '',
                'owner_account_fp': (
                    raw_key_fp_hex(str(snap['policy']['owner_account']))
                    if isinstance(snap.get('policy'), dict)
                    else ''
                ),
                'inviter_tls_fp': '',
                'endpoints': eps,
                'state': 'pending',
                'attempts': 0,
                'last_attempt_at': None,
                'targets_tried': 0,
                'last_error': None,
            }
            if eps:
                join_doc['endpoints'] = eps
            atomic_write_json(self.store.space_dir(space_id) / 'join-request.json', join_doc)
            join_info = self._attempt_join_request(space_id)
        self.notifier.bump()
        return {'success': True, 'space_id': space_id, 'join': join_info}

    def _attempt_join_request(self, space_id: str) -> Dict[str, Any]:
        jpath = self.store.space_dir(space_id) / 'join-request.json'
        jdoc = read_json_or(jpath, None)
        if not isinstance(jdoc, dict):
            raise MeshError('not_found', '没有待发送的入团请求记录')

        acct = self.get_account()
        snap = self.store.load_space_snapshot(space_id)
        eff = snap.get('effective_roster')
        if isinstance(eff, dict) and str(acct.get('device_key') or '') in _all_devices_map(eff):
            jdoc['state'] = 'in_roster'
            jdoc['last_error'] = None
            atomic_write_json(jpath, jdoc)
            return self._join_state_projection(space_id, jdoc)

        endpoints = jdoc.get('endpoints') or []
        jdoc['attempts'] = int(jdoc.get('attempts') or 0) + 1
        jdoc['last_attempt_at'] = now_ts()
        if not endpoints:
            jdoc['state'] = 'no_bootstrap'
            jdoc['targets_tried'] = 0
            jdoc['last_error'] = '邀请码不包含可直连的引导端点'
            atomic_write_json(jpath, jdoc)
            return self._join_state_projection(space_id, jdoc)

        own_reg = self._publish_space_registration(space_id)
        req_params: Dict[str, Any] = {
            'account_name': acct.get('name') or acct.get('device_name') or 'Member',
            'endpoints': [[h, p] for h, p in self.local_endpoints()],
            'registration': own_reg,
        }
        if isinstance(jdoc.get('auto_token'), dict):
            req_params['auto_token'] = jdoc['auto_token']

        tried = 0
        last_err: Optional[str] = None
        pinned_tls = str(jdoc.get('inviter_tls_fp') or '')
        owner_fp = str(jdoc.get('owner_account_fp') or '')

        for ep in endpoints:
            if not (isinstance(ep, list) and len(ep) == 2):
                continue
            tried += 1
            rpc_req: Dict[str, Any] = {
                'endpoint': [str(ep[0]), int(ep[1])],
                'space_id': space_id,
                'op': 'space.join_request',
                'params': req_params,
            }
            if pinned_tls:
                rpc_req['pinned_tls_fp'] = pinned_tls
            approved_bundle: Optional[Dict[str, Any]] = None
            approved_regs: Any = None
            try:
                outer, _ = self.agent.call('net.rpc_call', rpc_req)
                resp = outer.get('response') or {}
                if resp.get('success') is False:
                    raise MeshError(
                        str(resp.get('code') or 'internal'),
                        str(resp.get('error') or '远端拒绝入团申请'),
                    )
                if resp.get('state') == 'approved' and isinstance(resp.get('bundle'), dict):
                    approved_bundle = resp['bundle']
                    approved_regs = resp.get('registrations')
                else:
                    jdoc['state'] = 'pending'
                    jdoc['targets_tried'] = tried
                    jdoc['last_error'] = None
                    atomic_write_json(jpath, jdoc)
                    return self._join_state_projection(space_id, jdoc)
            except MeshError as err:
                if err.code in ('token_expired', 'token_exhausted', 'token_invalid', 'queue_full', 'space_disbanded', 'invalid_proof'):
                    jdoc['state'] = 'failed'
                    jdoc['targets_tried'] = tried
                    jdoc['last_error'] = err.message
                    atomic_write_json(jpath, jdoc)
                    raise
                last_err = err.message
            except Exception as exc:
                last_err = str(exc)

            if approved_bundle is not None:
                try:
                    self.store.ingest_space_bundle(
                        space_id,
                        approved_bundle,
                        pinned_owner_account_fp=owner_fp or None,
                    )
                except MeshError as err:
                    if err.code in ('token_expired', 'token_exhausted', 'token_invalid', 'queue_full', 'space_disbanded', 'invalid_proof'):
                        jdoc['state'] = 'failed'
                        jdoc['targets_tried'] = tried
                        jdoc['last_error'] = err.message
                        atomic_write_json(jpath, jdoc)
                        raise
                    last_err = err.message
                    continue
                except Exception as exc:
                    last_err = str(exc)
                    continue
                if isinstance(approved_regs, list):
                    try:
                        self.store.merge_registrations(space_id, approved_regs)
                    except Exception as exc:
                        log.debug('[group-mesh] merge join registrations skipped: %s', exc)
                jdoc['state'] = 'in_roster'
                jdoc['targets_tried'] = tried
                jdoc['last_error'] = None
                jdoc.pop('auto_token', None)
                atomic_write_json(jpath, jdoc)
                self._wake_sync_and_bump(reconcile_tun=False)
                return self._join_state_projection(space_id, jdoc)

        jdoc['state'] = 'failed'
        jdoc['targets_tried'] = tried
        jdoc['last_error'] = last_err or '无法连接任何邀请人端点'
        atomic_write_json(jpath, jdoc)
        return self._join_state_projection(space_id, jdoc)

    @staticmethod
    def _join_state_projection(space_id: str, jdoc: Dict[str, Any]) -> Dict[str, Any]:
        return {
            'space_id': space_id,
            'state': str(jdoc.get('state') or 'pending'),
            'attempts': int(jdoc.get('attempts') or 0),
            'last_attempt_at': jdoc.get('last_attempt_at'),
            'targets_tried': int(jdoc.get('targets_tried') or 0),
            'last_error': jdoc.get('last_error'),
        }

    def _check_join_settled(self, space_id: str) -> None:
        jpath = self.store.space_dir(space_id) / 'join-request.json'
        jdoc = read_json_or(jpath, None)
        if not isinstance(jdoc, dict) or jdoc.get('state') == 'in_roster':
            return
        acct = self.get_account()
        snap = self.store.load_space_snapshot(space_id)
        eff = snap.get('effective_roster')
        if isinstance(eff, dict) and str(acct.get('device_key') or '') in _all_devices_map(eff):
            jdoc['state'] = 'in_roster'
            jdoc['last_error'] = None
            jdoc.pop('auto_token', None)
            atomic_write_json(jpath, jdoc)

    def approve_join_request(
        self,
        space_id: str,
        device_key: str,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        pending = self.store.list_pending_requests(space_id)
        target = next(
            (it for it in pending if it.get('device_key') == device_key or it.get('device_id') == device_key),
            None,
        )
        if not isinstance(target, dict) or not isinstance(target.get('cert'), dict):
            raise MeshError('not_found', '未找到该待审批设备的申请记录')
        res = self.store.approve_member_device(
            space_id,
            peer_cert=target['cert'],
            member_name=str(target.get('name') or target.get('device_name') or 'Member'),
            base_head_id=base_head_id,
        )
        eps = target.get('endpoints') or []
        if eps:
            self._push_bundle_to_endpoints(space_id, str(target['device_key']), eps)
        self._wake_sync_and_bump(reconcile_tun=True)
        return res

    def reject_join_request(self, space_id: str, device_key: str) -> Dict[str, Any]:
        pending = self.store.list_pending_requests(space_id)
        real_key = device_key
        for it in pending:
            if it.get('device_id') == device_key:
                real_key = str(it.get('device_key') or device_key)
                break
        res = self.store.reject_join_request(space_id, real_key)
        self.notifier.bump()
        return res

    def load_space_governance(self, space_id: str) -> Dict[str, Any]:
        return self.store.load_space_governance(space_id)

    def upsert_space_role(
        self,
        space_id: str,
        *,
        role_id: Optional[str] = None,
        name: Any = None,
        kind: Any = None,
        permissions: Any = None,
        color: Any = None,
        icon: Any = None,
        position: Any = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        res = self.store.upsert_space_role(
            space_id,
            role_id=role_id,
            name=name,
            kind=kind,
            permissions=permissions,
            color=color,
            icon=icon,
            position=position,
            base_head_id=base_head_id,
        )
        self._wake_sync_and_bump(reconcile_tun=False)
        return res

    def delete_space_role(
        self,
        space_id: str,
        role_id: Any,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        res = self.store.delete_space_role(space_id, role_id, base_head_id)
        self._wake_sync_and_bump(reconcile_tun=False)
        return res

    def set_member_roles(
        self,
        space_id: str,
        account_pub: Any,
        role_ids: Any,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        res = self.store.set_member_roles(space_id, account_pub, role_ids, base_head_id)
        self._wake_sync_and_bump(reconcile_tun=False)
        return res

    def add_member_role(
        self,
        space_id: str,
        account_pub: Any,
        role_id: Any,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        res = self.store.add_member_role(space_id, account_pub, role_id, base_head_id)
        self._wake_sync_and_bump(reconcile_tun=False)
        return res

    def remove_member(
        self,
        space_id: str,
        account_pub: Any,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        res = self.store.remove_member(space_id, account_pub, base_head_id)
        self._wake_sync_and_bump(reconcile_tun=False)
        return res

    def remove_device(
        self,
        space_id: str,
        device_key: str,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        snap = self.store.load_space_snapshot(space_id)
        eff = snap.get('effective_roster') or {}
        real_key = device_key
        for dk in _all_devices_map(eff):
            if device_id_of(dk) == device_key:
                real_key = dk
                break
        res = self.store.remove_device(space_id, real_key, base_head_id)
        self._wake_sync_and_bump(reconcile_tun=True)
        return res

    def rotate_space_subnet(
        self,
        space_id: str,
        subnet: Optional[str] = None,
        base_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        res = self.store.rotate_space_subnet(space_id, subnet, base_head_id)
        self._wake_sync_and_bump(reconcile_tun=True)
        return res

    def update_space_meta(self, space_id: str, **kwargs: Any) -> Dict[str, Any]:
        res = self.store.update_space_meta(space_id, **kwargs)
        self._wake_sync_and_bump(
            reconcile_tun='hub_device_key' in kwargs or 'lan_discovery_enabled' in kwargs
        )
        return res

    def leave_space(self, space_id: str) -> Dict[str, Any]:
        res = self.store.leave_space(space_id)
        self.reconcile_tun(ignore_unavailable=True)
        self.notifier.bump()
        return res

    def disband_space(
        self,
        space_id: str,
        expected_head_ids: Optional[List[str]] = None,
        selected_head_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        res = self.store.disband_space(space_id, expected_head_ids, selected_head_id)
        self._wake_sync_and_bump(reconcile_tun=True)
        return res

    def get_space_conflicts(self, space_id: str) -> Dict[str, Any]:
        snap = self.store.load_space_snapshot(space_id)
        if snap.get('policy') is None and snap.get('join_request') is None:
            raise MeshError('not_found', '空间不存在')
        return {
            'success': True,
            'space_id': space_id,
            'conflicted': bool(snap['conflicted']),
            'conflicts': self.store.build_conflict_summary(snap),
        }

    def resolve_space_conflict(
        self,
        space_id: str,
        keep_head_id: str,
        expected_head_ids: List[str],
    ) -> Dict[str, Any]:
        res = self.store.resolve_space_conflict(space_id, keep_head_id, expected_head_ids)
        self._wake_sync_and_bump(reconcile_tun=True)
        return res

    def get_space_history(self, space_id: str) -> Dict[str, Any]:
        snap = self.store.load_space_snapshot(space_id)
        rosters = snap['rosters']
        items: List[Dict[str, Any]] = []
        for rid, r in sorted(
            rosters.items(),
            key=lambda kv: (int(kv[1].get('version') or 0), int(kv[1].get('created_at') or 0)),
            reverse=True,
        ):
            items.append({
                'roster_id': rid,
                'version': int(r.get('version') or 1),
                'parents': list(r.get('parents') or []),
                'policy_version': int(r.get('policy_version') or 1),
                'subnet': r.get('subnet') or '',
                'subnet_epoch': int(r.get('subnet_epoch') or 0),
                'writer_account': r.get('writer_account') or '',
                'writer_device': r.get('writer_device') or '',
                'created_at': int(r.get('created_at') or 0),
                'member_count': len(r.get('members') or []),
                'is_head': rid in snap['roster_heads'],
                'resolution': r.get('resolution'),
            })
        return {
            'success': True,
            'space_id': space_id,
            'heads': snap['roster_heads'],
            'lca_roster_id': snap['lca_roster_id'],
            'history': items,
        }

    # ── Online Services (`PeerService`) ────────────────────────────────────

    def publish_service(
        self,
        space_id: str,
        *,
        name: str,
        port: int,
        kind: str = 'other',
    ) -> Dict[str, Any]:
        clean_name = (name or '').strip()
        if not (1 <= len(clean_name) <= 60):
            raise MeshError('bad_request', '服务名称长度需为 1~60 个字符')
        p_num = int(port)
        if not (1 <= p_num <= 65535):
            raise MeshError('bad_request', '服务端口需在 1~65535 之间')
        if kind not in VALID_SERVICE_KINDS:
            raise MeshError('bad_request', '服务类型必须是 game / http / tcp / other 之一')

        snap = self.store.load_space_snapshot(space_id)
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        if not isinstance(policy, dict) or not isinstance(eff, dict):
            raise MeshError('not_found', '空间不存在')
        if policy.get('disbanded'):
            raise MeshError('space_disbanded', '空间已解散')
        acct = self.get_account()
        dkey = str(acct.get('device_key') or '')
        dev_map = _all_devices_map(eff)
        if dkey not in dev_map:
            raise MeshError('forbidden_writer_device', '本机设备尚未加入该空间有效名单')
        dev_entry = dev_map[dkey][1]
        vip = str(dev_entry.get('vip') or '')

        regs = self.store.load_registrations(space_id)
        cur_svcs = list((regs.get(dkey) or {}).get('services') or [])
        svc_id = f'svc_{uuid.uuid4().hex[:16]}'
        cur_svcs.append({'id': svc_id, 'name': clean_name, 'port': p_num, 'kind': kind})
        self._publish_space_registration(space_id, services=cur_svcs)
        self._wake_sync_and_bump(reconcile_tun=False)
        return {
            'success': True,
            'service': {
                'id': svc_id,
                'name': clean_name,
                'port': p_num,
                'kind': kind,
                'space_id': space_id,
                'device_key': dkey,
                'device_name': str(dev_entry.get('device_name') or acct.get('device_name') or ''),
                'host': vip,
                'vip': vip,
                'published': True,
            },
        }

    def withdraw_service(self, space_id: str, service_id: str) -> Dict[str, Any]:
        acct = self.get_account()
        dkey = str(acct.get('device_key') or '')
        regs = self.store.load_registrations(space_id)
        cur_svcs = list((regs.get(dkey) or {}).get('services') or [])
        kept = [s for s in cur_svcs if isinstance(s, dict) and s.get('id') != service_id]
        if len(kept) == len(cur_svcs):
            raise MeshError('not_found', '未找到该本机发布的服务')
        self._publish_space_registration(space_id, services=kept)
        self._wake_sync_and_bump(reconcile_tun=False)
        return {'success': True, 'space_id': space_id, 'service_id': service_id}

    def list_space_services(self, snap: Dict[str, Any], local_dkey: str) -> List[Dict[str, Any]]:
        eff = snap.get('effective_roster')
        policy = snap.get('policy')
        if not isinstance(eff, dict) or not isinstance(policy, dict) or policy.get('disbanded'):
            return []
        space_id = snap['space_id']
        regs = self.store.load_registrations(space_id)
        dev_map = _all_devices_map(eff)
        services: List[Dict[str, Any]] = []
        for dkey, (_acct, dev_info) in dev_map.items():
            reg = regs.get(dkey)
            if not isinstance(reg, dict):
                continue
            vip = str(dev_info.get('vip') or '')
            dname = str(dev_info.get('device_name') or device_id_of(dkey))
            for svc in reg.get('services') or []:
                if not isinstance(svc, dict):
                    continue
                services.append({
                    'id': str(svc.get('id') or ''),
                    'name': str(svc.get('name') or ''),
                    'port': int(svc.get('port') or 0),
                    'kind': str(svc.get('kind') or 'other'),
                    'space_id': space_id,
                    'device_key': dkey,
                    'device_name': dname,
                    'host': vip,
                    'vip': vip,
                    'published': dkey == local_dkey,
                })
        return services

    # ── Secret-free `TunnelPlan` & Windows Service Control ─────────────────

    def _clear_all_space_tun_desired(self) -> bool:
        changed = False
        for space_id in self.store.list_space_ids():
            meta = self.store.load_space_meta(space_id)
            if not meta.get('tun_desired'):
                continue
            meta['tun_desired'] = False
            self.store.save_space_meta(space_id, meta)
            changed = True
        return changed

    def set_space_tun(self, space_id: str, enabled: bool) -> Dict[str, Any]:
        snap = self.store.load_space_snapshot(space_id)
        policy = snap.get('policy')
        eff = snap.get('effective_roster')
        if not isinstance(policy, dict) or not isinstance(eff, dict):
            raise MeshError('not_found', '空间尚未就绪')
        if policy.get('disbanded'):
            raise MeshError('space_disbanded', '已解散的空间不能开启虚拟局域网')
        if enabled and snap.get('subnet_diverged'):
            raise MeshError('space_conflicted', '空间存在子网分叉冲突，解决冲突前禁止开启该空间虚拟网')
        if enabled:
            net_obj = validate_virtual_subnet(str(eff.get('subnet') or ''))
            if subnet_conflicts_with_environment(
                net_obj,
                self.store.used_subnets(exclude_space_id=space_id),
                list_local_os_ipv4_networks(force_refresh=True),
            ):
                raise MeshError(
                    'prefix_conflict',
                    f'空间虚拟网段 {net_obj} 与本机已有网卡或路由冲突，请由群主轮换子网',
                )
            if os.name == 'nt':
                tun = self.get_tun_status(space_id)
                if not tun['service']['installed'] or not tun['daemon']['available']:
                    self.install_tun_service()

        meta = self.store.load_space_meta(space_id)
        meta['tun_desired'] = bool(enabled)
        self.store.save_space_meta(space_id, meta)
        applied = self.reconcile_tun(ignore_unavailable=not enabled)
        self.notifier.bump()
        return {
            'success': True,
            'space_id': space_id,
            'tun_desired': bool(enabled),
            'tun': self.get_tun_status(space_id),
            'applied': applied,
        }

    def compile_tunnel_plan(self) -> Dict[str, Any]:
        acct = self.get_account()
        local_dkey = str(acct.get('device_key') or '')
        is_hub_role = str(self.setting('tun_role', 'dynamic') or 'dynamic') == 'hub'

        virtual_spaces: List[Dict[str, Any]] = []
        peers_by_dkey: Dict[str, Dict[str, Any]] = {}

        if acct.get('initialized') and local_dkey:
            for sid in self.store.list_space_ids():
                snap = self.store.load_space_snapshot(sid)
                meta = snap['meta']
                policy = snap.get('policy')
                eff = snap.get('effective_roster')
                if not meta.get('tun_desired') or not isinstance(policy, dict) or not isinstance(eff, dict):
                    continue
                if policy.get('disbanded') or snap.get('subnet_diverged'):
                    continue
                dev_map = _all_devices_map(eff)
                if local_dkey not in dev_map:
                    continue
                subnet_str = str(eff.get('subnet') or '')
                try:
                    net_obj = validate_virtual_subnet(subnet_str)
                except MeshError:
                    continue
                if subnet_conflicts_with_environment(
                    net_obj,
                    self.store.used_subnets(exclude_space_id=sid),
                ):
                    continue

                local_vip = str(dev_map[local_dkey][1].get('vip') or '')
                hub_dkey = str(eff.get('hub_device_key') or '')
                hub_forwarding = is_hub_role or (hub_dkey == local_dkey)
                lan_raw_reflect = (
                    bool(eff.get('lan_discovery_enabled'))
                    and bool(local_vip)
                    and self.is_local_lan_opted_in(sid)
                )
                virtual_spaces.append({
                    'space_id': sid,
                    'subnet': subnet_str,
                    'local_vip': local_vip,
                    'enabled': True,
                    'hub_forwarding': hub_forwarding,
                    'lan_raw_reflect': lan_raw_reflect,
                })

                regs = self.store.load_registrations(sid)
                for pdkey, (_pacct, pdev) in dev_map.items():
                    if pdkey == local_dkey:
                        continue
                    pvip = str(pdev.get('vip') or '')
                    pwg = str(pdev.get('wg_public') or '')
                    if not pvip or not pwg:
                        continue
                    reg = regs.get(pdkey) or {}
                    wg_port = int(reg.get('wg_port') or DEFAULT_WG_PORT)
                    eps = reg.get('endpoints') or []
                    ep_str: Optional[str] = None
                    if eps and isinstance(eps[0], list) and len(eps[0]) == 2:
                        host = str(eps[0][0])
                        fmt_host = f'[{host}]' if ':' in host and not host.startswith('[') else host
                        ep_str = f'{fmt_host}:{wg_port}'

                    peer_plan = peers_by_dkey.get(pdkey)
                    if peer_plan is None:
                        peer_plan = {
                            'device_key': pdkey,
                            'wg_public': pwg,
                            'endpoint': ep_str,
                            'persistent_keepalive_secs': 25,
                            'allowed_ips': [],
                        }
                        peers_by_dkey[pdkey] = peer_plan
                    elif peer_plan['endpoint'] is None and ep_str is not None:
                        peer_plan['endpoint'] = ep_str
                    peer_plan['allowed_ips'].append({
                        'space_id': sid,
                        'ip': f'{pvip}/32',
                    })

        return {
            'interface_name': 'cubby0',
            'listen_port': DEFAULT_WG_PORT,
            'mtu': 1420,
            'virtual_spaces': virtual_spaces,
            'peers': list(peers_by_dkey.values()) if virtual_spaces else [],
        }

    def reconcile_tun(self, *, ignore_unavailable: bool = False) -> Dict[str, Any]:
        try:
            return self._reconcile_tun_once(ignore_unavailable=ignore_unavailable)
        finally:
            self._notify_lan_gateway()

    def _reconcile_tun_once(self, *, ignore_unavailable: bool = False) -> Dict[str, Any]:
        if not self.agent.available:
            return {'applied': False}
        acct = self.get_account()
        if not acct.get('initialized'):
            return {'applied': False}
        plan = self.compile_tunnel_plan()
        try:
            return self.agent.call_json('tun.apply_plan', {'plan': plan})
        except MeshError as err:
            if ignore_unavailable and err.code in ('tun_unavailable', 'timeout', 'ipc_unauthorized'):
                return {'applied': False, 'code': err.code, 'error': err.message}
            raise

    def _query_windows_service_state(self) -> Tuple[bool, bool, str]:
        if os.name != 'nt':
            return False, False, 'Linux 请由系统权限启动 cubby-netd 守护进程'
        binary = find_netd_binary()
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            proc = subprocess.run(
                ['sc', 'query', 'CubbyNetd'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='ignore',
                timeout=3.0,
                check=False,
                creationflags=creationflags,
            )
            out = proc.stdout or ''
            if proc.returncode != 0 or '1060' in out:
                if binary is None:
                    return True, False, '服务未安装（缺少 cubby-netd.exe）'
                return True, False, 'Windows 服务未安装'
            running = 'RUNNING' in out.upper()
            return True, True, ('服务运行中' if running else '服务已安装但未启动')
        except Exception:
            return True, False, '服务状态未知'

    def get_tun_status(self, _space_id: str = '') -> Dict[str, Any]:
        daemon_raw: Dict[str, Any] = {}
        if self.agent.available:
            try:
                daemon_raw = self.agent.call_json('tun.status')
            except Exception as exc:
                daemon_raw = {'available': False, 'running': False, 'errors': [str(exc)]}

        raw_vspaces = daemon_raw.get('virtual_spaces')
        vspaces: List[Dict[str, Any]] = list(raw_vspaces) if isinstance(raw_vspaces, list) else []
        raw_dpeers = daemon_raw.get('peers')
        d_peers: List[Dict[str, Any]] = list(raw_dpeers) if isinstance(raw_dpeers, list) else []
        daemon = {
            'available': bool(daemon_raw.get('available')),
            'running': bool(daemon_raw.get('running')),
            'degraded': bool(daemon_raw.get('degraded')),
            'data_plane_pq': bool(daemon_raw.get('data_plane_pq')),
            'interface_name': str(daemon_raw.get('interface_name') or 'cubby0'),
            'applied_config_id': daemon_raw.get('applied_config_id') or 0,
            'virtual_spaces': vspaces,
            'peers': [
                {
                    'public_key': p.get('public_key') or '',
                    'allowed_count': len(p.get('allowed_ips') or [])
                    if 'allowed_count' not in p
                    else int(p.get('allowed_count') or 0),
                    'pq_psk_active': bool(p.get('pq_psk_active')),
                    'last_handshake_unix': p.get('last_handshake_unix'),
                }
                for p in d_peers
                if isinstance(p, dict)
            ],
            'errors': list(daemon_raw.get('errors') or []),
        }

        supported = os.name == 'nt'
        _, installed, status_text = self._query_windows_service_state()
        svc_running = bool(daemon['available'])
        if svc_running and not installed and supported:
            status_text = '守护进程已在运行'
        tun_role = str(self.setting('tun_role', 'dynamic') or 'dynamic')
        if tun_role not in ('dynamic', 'hub'):
            tun_role = 'dynamic'
        active_spaces = sum(1 for vs in vspaces if isinstance(vs, dict) and vs.get('enabled'))

        return {
            'daemon': daemon,
            'service': {
                'supported': supported,
                'installed': installed,
                'running': svc_running,
                'status_text': status_text,
            },
            'local': {
                'tun_role': tun_role,
                'active_spaces': active_spaces,
            },
        }

    def install_tun_service(self, poll_timeout: float = 8.0) -> Dict[str, Any]:
        if os.name != 'nt':
            raise MeshError('unsupported', '当前平台不支持 Windows 服务安装，请由系统权限启动 cubby-netd')
        binary = find_netd_binary()
        if binary is None:
            raise MeshError('not_found', '未找到 cubby-netd.exe，请先构建 native/net')
        args = ['--install-service']
        wintun = find_wintun_dll(binary)
        if wintun is not None:
            args.extend(['--wintun', str(wintun)])
        rc = int(self._service_runner(binary, args))
        if rc <= 32:
            raise MeshError('cancelled', '用户取消了管理员提权请求')
        deadline = time.monotonic() + max(0.5, poll_timeout)
        while time.monotonic() < deadline:
            st = self.get_tun_status()
            if st['daemon']['available']:
                self.reconcile_tun(ignore_unavailable=True)
                self.notifier.bump()
                return {'success': True, 'tun': self.get_tun_status()}
            time.sleep(0.35)
        raise MeshError('timeout', '已发起服务安装，但尚未检测到 cubby-netd 响应')

    def uninstall_tun_service(self, poll_timeout: float = 8.0) -> Dict[str, Any]:
        if os.name != 'nt':
            raise MeshError('unsupported', '当前平台不支持 Windows 服务卸载')
        binary = find_netd_binary()
        if binary is None:
            raise MeshError('not_found', '未找到 cubby-netd.exe')
        try:
            self.agent.call_json('tun.stop')
        except Exception:
            pass
        self._notify_lan_gateway()
        rc = int(self._service_runner(binary, ['--uninstall-service']))
        if rc <= 32:
            raise MeshError('cancelled', '用户取消了管理员提权请求')
        deadline = time.monotonic() + max(0.5, poll_timeout)
        while time.monotonic() < deadline:
            st = self.get_tun_status()
            if not st['daemon']['available']:
                self._clear_all_space_tun_desired()
                self._notify_lan_gateway()
                self.notifier.bump()
                return {'success': True, 'tun': st, 'lan_disconnected': True}
            time.sleep(0.35)
        raise MeshError('timeout', '已发起服务卸载，但尚未确认 cubby-netd 退出')

    # ── Status Projection (`get_status` & `list_spaces`) ───────────────────

    def list_spaces(self) -> Dict[str, Any]:
        acct = self.get_account()
        tun = self.get_tun_status()
        daemon_spaces = {
            str(vs.get('space_id') or ''): vs
            for vs in (tun['daemon'].get('virtual_spaces') or [])
            if isinstance(vs, dict)
        }
        summaries = [
            self.store.build_space_summary(sid, acct, daemon_spaces)
            for sid in self.store.list_space_ids()
        ]
        last_sel = self.store.load_account_meta().get('last_selected_space_id')
        return {
            'success': True,
            'spaces': summaries,
            'last_selected_space_id': last_sel,
        }

    def get_status(self, space_id: str = '') -> Dict[str, Any]:
        acct = self.get_account()
        tun = self.get_tun_status()
        daemon_spaces = {
            str(vs.get('space_id') or ''): vs
            for vs in (tun['daemon'].get('virtual_spaces') or [])
            if isinstance(vs, dict)
        }
        space_ids = self.store.list_space_ids()
        summaries = [self.store.build_space_summary(sid, acct, daemon_spaces) for sid in space_ids]
        by_id = {s['id']: s for s in summaries}

        meta = self.store.load_account_meta()
        active_sid = (space_id or '').strip()
        if active_sid and active_sid in by_id:
            if meta.get('last_selected_space_id') != active_sid:
                meta['last_selected_space_id'] = active_sid
                self.store.save_account_meta(meta)
        else:
            saved_sel = str(meta.get('last_selected_space_id') or '')
            personal_sel = str(meta.get('personal_space_id') or '')
            if saved_sel in by_id:
                active_sid = saved_sel
            elif personal_sel in by_id:
                active_sid = personal_sel
            elif space_ids:
                active_sid = space_ids[0]
            else:
                active_sid = ''

        default_caps = {
            'can_write_roster': False,
            'can_approve': False,
            'can_reject': False,
            'can_edit_announcement': False,
            'can_remove_member': False,
            'can_issue_auto': False,
            'can_manage_roles': False,
            'can_resolve_conflict': False,
            'can_rotate_subnet': False,
            'can_publish_service': False,
            'can_toggle_tun': False,
            'can_manage_channels': False,
            'can_manage_network': False,
            'can_pair_devices': bool(acct.get('initialized') and acct.get('primary')),
        }

        if not active_sid:
            return {
                'success': True,
                'revision': self.notifier.revision,
                'epoch': self.notifier.epoch,
                'account': acct,
                'spaces': summaries,
                'space': None,
                'roster': None,
                'policy': None,
                'pending_requests': [],
                'pair_requests': self.list_pair_requests().get('requests', []),
                'services': [],
                'local_shares': [],
                'join': None,
                'conflicts': None,
                'capabilities': default_caps,
                'tun': tun,
                'node': self.get_node_status(),
                'legacy_unused': self.store.legacy_unused,
            }

        snap = self.store.load_space_snapshot(active_sid)
        role, caps = self.store.compute_role_and_capabilities(snap, acct)
        pending_items: List[Dict[str, Any]] = []
        if caps['can_approve'] or caps['can_reject'] or role in ('owner', 'admin'):
            for item in self.store.list_pending_requests(active_sid):
                pending_items.append({
                    'device_id': item.get('device_id'),
                    'device_key': item.get('device_key'),
                    'account_pub': item.get('account_pub'),
                    'name': item.get('name'),
                    'device_name': item.get('device_name'),
                    'wg_public': item.get('wg_public'),
                    'endpoints': item.get('endpoints') or [],
                    'requested_at': item.get('requested_at'),
                    'expires_at': item.get('expires_at'),
                })

        join_info = None
        if isinstance(snap.get('join_request'), dict):
            self._check_join_settled(active_sid)
            jdoc = read_json_or(self.store.space_dir(active_sid) / 'join-request.json', snap['join_request'])
            if isinstance(jdoc, dict):
                join_info = self._join_state_projection(active_sid, jdoc)

        return {
            'success': True,
            'revision': self.notifier.revision,
            'epoch': self.notifier.epoch,
            'account': acct,
            'spaces': summaries,
            'space': by_id.get(active_sid),
            'roster': snap.get('effective_roster'),
            'policy': snap.get('policy'),
            'pending_requests': pending_items,
            'pair_requests': self.list_pair_requests().get('requests', []),
            'services': self.list_space_services(snap, str(acct.get('device_key') or '')),
            'local_shares': self.files.list_local_shares(active_sid, scan_usage=False),
            'join': join_info,
            'conflicts': self.store.build_conflict_summary(snap),
            'capabilities': caps,
            'tun': tun,
            'node': self.get_node_status(),
            'legacy_unused': self.store.legacy_unused,
        }

    # ── Background P2P Sync & Registration Publishing ──────────────────────

    def _default_device_name(self) -> str:
        import socket

        return (socket.gethostname() or 'Cubby Device').strip()[:60]

    def _on_local_shares_changed(self, space_id: str) -> None:
        try:
            self._publish_space_registration(space_id)
            self._wake_sync_and_bump(reconcile_tun=False)
        except Exception as exc:
            log.debug('[group-mesh] publish registration after share change failed: %s', exc)

    def _publish_space_registration(
        self,
        space_id: str,
        *,
        services: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        acct = self.get_account()
        if not acct.get('initialized'):
            return None
        eps = self.local_endpoints()
        is_hub = str(self.setting('tun_role', 'dynamic') or 'dynamic') == 'hub'
        share_ep = self.files.share_epoch(space_id)
        return self.store.publish_own_registration(
            space_id,
            endpoints=eps,
            wg_port=DEFAULT_WG_PORT,
            share_epoch=share_ep,
            tun_hub=is_hub,
            services=services,
        )

    def _republish_all_registrations(self) -> None:
        for sid in self.store.list_space_ids():
            try:
                self._publish_space_registration(sid)
            except Exception:
                continue
        self._sync_wake.set()

    def _wake_sync_and_bump(self, *, reconcile_tun: bool) -> None:
        if reconcile_tun:
            try:
                self.reconcile_tun(ignore_unavailable=True)
            except Exception as exc:
                log.debug('[group-mesh] background TUN reconcile skipped: %s', exc)
        else:
            self._notify_lan_gateway()
        self.notifier.bump()
        self._sync_wake.set()

    def _known_endpoints_for_account_device(
        self,
        device_key: str,
        *,
        exclude_space_id: str = '',
    ) -> List[List[Any]]:
        for sid in self.store.list_space_ids():
            if sid == exclude_space_id:
                continue
            try:
                regs = self.store.load_registrations(sid)
            except Exception:
                continue
            reg = regs.get(device_key)
            if isinstance(reg, dict):
                eps = _ordered_endpoints(reg.get('endpoints') or [])
                if eps:
                    return eps
        return []

    def _seed_space_to_same_account_devices(self, space_id: str) -> None:
        """Push a newly created owner space to the account's other known devices."""
        try:
            acct = self.get_account()
            if not acct.get('initialized') or not acct.get('primary'):
                return
            local_key = str(acct.get('device_key') or '')
            owner_acct = str(acct.get('account_pub') or '')
            snap = self.store.load_space_snapshot(space_id)
            eff = snap.get('effective_roster')
            if not isinstance(eff, dict):
                return
            for member in eff.get('members') or []:
                if not isinstance(member, dict) or member.get('account_pub') != owner_acct:
                    continue
                for dev in member.get('devices') or []:
                    if not isinstance(dev, dict):
                        continue
                    pdkey = str(dev.get('device_key') or '')
                    if not pdkey or pdkey == local_key:
                        continue
                    eps = self._known_endpoints_for_account_device(
                        pdkey, exclude_space_id=space_id
                    )
                    if eps:
                        self._push_bundle_to_endpoints(space_id, pdkey, eps)
        except Exception as exc:
            log.debug('[group-mesh] seed new space to same-account devices failed: %s', exc)

    def _push_bundle_to_endpoints(
        self,
        space_id: str,
        peer_dkey: str,
        endpoints: List[Any],
    ) -> None:
        bundle = self.store.export_space_bundle(space_id)
        regs = list(self.store.load_registrations(space_id).values())
        profile = self._profile_sync_payload()
        for ep in _ordered_endpoints(endpoints):
            try:
                self.agent.call(
                    'net.rpc_call',
                    {
                        'peer_device_key': peer_dkey,
                        'endpoint': [str(ep[0]), int(ep[1])],
                        'space_id': space_id,
                        'op': 'dag.push_bundle',
                        'params': {'bundle': bundle},
                    },
                    timeout=PAIR_SYNC_ENDPOINT_TIMEOUT,
                )
                self.agent.call(
                    'net.rpc_call',
                    {
                        'peer_device_key': peer_dkey,
                        'endpoint': [str(ep[0]), int(ep[1])],
                        'space_id': space_id,
                        'op': 'reg.exchange',
                        'params': {'registrations': regs, 'profile': profile},
                    },
                    timeout=PAIR_SYNC_ENDPOINT_TIMEOUT,
                )
                break
            except Exception:
                continue

    def _profile_sync_payload(self) -> Optional[Dict[str, Any]]:
        try:
            acct = self.get_account()
            if not acct.get('initialized'):
                return None
            from .profile_roles import get_profile_role_store

            account_pub = str(acct.get('account_pub') or '')
            if not account_pub:
                return None
            return get_profile_role_store(self).export_self_profile(account_pub)
        except Exception:
            return None

    def _known_primary_endpoints(self) -> List[List[Any]]:
        acct = self.get_account()
        owner_acct = str(acct.get('account_pub') or '')
        if not owner_acct:
            return []
        meta = self.store.load_account_meta()
        personal_id = str(meta.get('personal_space_id') or '')
        space_ids = self.store.list_space_ids()
        if personal_id in space_ids:
            space_ids = [personal_id] + [sid for sid in space_ids if sid != personal_id]
        for sid in space_ids:
            try:
                snap = self.store.load_space_snapshot(sid)
            except Exception:
                continue
            eff = snap.get('effective_roster')
            certs_map = snap.get('certs') or {}
            if not isinstance(eff, dict):
                continue
            for member in eff.get('members') or []:
                if not isinstance(member, dict) or member.get('account_pub') != owner_acct:
                    continue
                for dev in member.get('devices') or []:
                    if not isinstance(dev, dict):
                        continue
                    dkey = str(dev.get('device_key') or '')
                    cert = certs_map.get(dkey)
                    if (
                        not dkey
                        or not isinstance(cert, dict)
                        or cert.get('role') != 'primary'
                    ):
                        continue
                    try:
                        own_reg = self.store.load_registrations(sid).get(dkey)
                    except Exception:
                        own_reg = None
                    if isinstance(own_reg, dict):
                        eps = _ordered_endpoints(own_reg.get('endpoints') or [])
                        if eps:
                            return eps
                    eps = self._known_endpoints_for_account_device(dkey, exclude_space_id=sid)
                    if eps:
                        return eps
        return []

    def _sync_owned_spaces_from_primary(self) -> int:
        acct = self.get_account()
        if not acct.get('initialized') or acct.get('primary'):
            return 0
        meta = self.store.load_account_meta()
        endpoints = _ordered_endpoints(meta.get('primary_endpoints') or [])
        if not endpoints:
            endpoints = self._known_primary_endpoints()
            if endpoints:
                meta['primary_endpoints'] = endpoints
                self.store.save_account_meta(meta)
        if not endpoints:
            return 0
        for ep in endpoints:
            try:
                outer, _ = self.agent.call(
                    'net.rpc_call',
                    {
                        'endpoint': ep,
                        'op': 'account.sync_personal_space',
                        'params': {},
                    },
                    timeout=PAIR_SYNC_ENDPOINT_TIMEOUT,
                )
                rbody = outer.get('response') or {}
                changed = 0
                if rbody.get('account_name'):
                    meta['name'] = rbody['account_name']
                if rbody.get('personal_space_id'):
                    meta['personal_space_id'] = rbody['personal_space_id']
                    meta.setdefault('last_selected_space_id', rbody['personal_space_id'])
                regs_map = rbody.get('registrations') or {}
                for bundle in rbody.get('bundles') or []:
                    if not (isinstance(bundle, dict) and isinstance(bundle.get('space_id'), str)):
                        continue
                    bsid = bundle['space_id']
                    try:
                        ingested = self.store.ingest_space_bundle(bsid, bundle)
                        if ingested.get('accepted', 0) > 0:
                            changed += 1
                    except Exception as exc:
                        log.debug('[group-mesh] account sync skipped bundle %s: %s', bsid, exc)
                        continue
                    if isinstance(regs_map.get(bsid), list):
                        self.store.merge_registrations(bsid, regs_map[bsid])
                    self._publish_space_registration(bsid)
                self.store.save_account_meta(meta)
                if changed:
                    self.reconcile_tun(ignore_unavailable=True)
                    self.notifier.bump()
                return changed
            except Exception as exc:
                log.debug('[group-mesh] account sync endpoint failed: %s', exc)
        return 0

    def sync_once(self) -> None:
        if not self.agent.available:
            return
        acct = self.get_account()
        if not acct.get('initialized'):
            return
        local_dkey = str(acct.get('device_key') or '')
        changed_any = bool(self._sync_owned_spaces_from_primary())

        for sid in self.store.list_space_ids():
            if self._sync_stop.is_set():
                return
            snap = self.store.load_space_snapshot(sid)
            jdoc = snap.get('join_request')
            eff = snap.get('effective_roster')
            if isinstance(jdoc, dict) and jdoc.get('state') == 'pending' and (
                not isinstance(eff, dict) or local_dkey not in _all_devices_map(eff)
            ):
                if self._join_attempt_lock.acquire(blocking=False):
                    try:
                        jres = self._attempt_join_request(sid)
                        if jres.get('state') == 'in_roster':
                            changed_any = True
                    except Exception:
                        pass
                    finally:
                        self._join_attempt_lock.release()
                continue

            if not isinstance(eff, dict):
                continue
            bundle = self.store.export_space_bundle(sid)
            local_regs = self.store.load_registrations(sid)
            if local_dkey not in local_regs:
                self._publish_space_registration(sid)
                local_regs = self.store.load_registrations(sid)

            targets: List[Tuple[str, Optional[Tuple[str, int]]]] = []
            for pdkey in _all_devices_map(eff):
                if pdkey == local_dkey:
                    continue
                eps = self.files._known_endpoints_for_device(sid, pdkey, local_regs, jdoc)
                targets.append((pdkey, eps[0] if eps else None))

            for pdkey, ep in targets:
                if self._sync_stop.is_set():
                    return
                if ep is None:
                    continue
                try:
                    heads_outer, _ = self.agent.call(
                        'net.rpc_call',
                        {
                            'peer_device_key': pdkey,
                            'endpoint': [ep[0], ep[1]],
                            'space_id': sid,
                            'op': 'dag.get_heads',
                            'params': {},
                        },
                    )
                    hresp = heads_outer.get('response') or {}
                    remote_rheads = set(hresp.get('roster_heads') or [])
                    local_rheads = set(snap['roster_heads'])
                    if remote_rheads and remote_rheads != local_rheads:
                        if not remote_rheads.issubset(set(snap['rosters'].keys())):
                            pull_outer, _ = self.agent.call(
                                'net.rpc_call',
                                {
                                    'peer_device_key': pdkey,
                                    'endpoint': [ep[0], ep[1]],
                                    'space_id': sid,
                                    'op': 'dag.pull_objects',
                                    'params': {},
                                },
                            )
                            presp = pull_outer.get('response') or {}
                            if isinstance(presp.get('bundle'), dict):
                                ing = self.store.ingest_space_bundle(sid, presp['bundle'])
                                if ing.get('accepted', 0) > 0:
                                    changed_any = True
                        self.agent.call(
                            'net.rpc_call',
                            {
                                'peer_device_key': pdkey,
                                'endpoint': [ep[0], ep[1]],
                                'space_id': sid,
                                'op': 'dag.push_bundle',
                                'params': {'bundle': bundle},
                            },
                        )

                    if not (snap.get('policy') or {}).get('disbanded'):
                        profile = self._profile_sync_payload()
                        reg_outer, _ = self.agent.call(
                            'net.rpc_call',
                            {
                                'peer_device_key': pdkey,
                                'endpoint': [ep[0], ep[1]],
                                'space_id': sid,
                                'op': 'reg.exchange',
                                'params': {
                                    'registrations': list(local_regs.values()),
                                    'profile': profile,
                                },
                            },
                        )
                        rresp = reg_outer.get('response') or {}
                        r_regs = rresp.get('registrations')
                        if isinstance(r_regs, list) and self.store.merge_registrations(sid, r_regs) > 0:
                            changed_any = True
                        remote_profile = rresp.get('profile')
                        if isinstance(remote_profile, dict):
                            peer_info = _all_devices_map(eff).get(pdkey)
                            peer_account = str(peer_info[0] or '') if peer_info else ''
                            if peer_account:
                                try:
                                    from .profile_roles import get_profile_role_store

                                    if get_profile_role_store(self).merge_remote_profile(
                                        peer_account, remote_profile
                                    ):
                                        changed_any = True
                                except MeshError as exc:
                                    log.debug('[group-mesh] ignored invalid peer profile: %s', exc.message)
                except Exception:
                    continue

        if changed_any:
            self.reconcile_tun(ignore_unavailable=True)
            self.notifier.bump()

    def _sync_loop(self) -> None:
        while not self._sync_stop.is_set():
            interval = max(5.0, float(self.setting('sync_interval_seconds', 60) or 60))
            self._sync_wake.wait(timeout=interval)
            self._sync_wake.clear()
            if self._sync_stop.is_set():
                break
            try:
                self.sync_once()
            except Exception as exc:
                log.debug('[group-mesh] background sync tick error: %s', exc)
