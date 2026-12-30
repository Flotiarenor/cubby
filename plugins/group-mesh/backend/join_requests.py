"""入团申请队列：接收受限 join_request、供群主审批并合并申请者端点。"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from typing import Any, Dict, List, Optional

from shell.groupmesh import client as mesh_client
from shell.groupmesh import crypto_prims as cp

log = logging.getLogger(__name__)

MAX_PENDING = 32


def _b64_32(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        raw = cp.b64d(value.strip())
    except cp.CryptoError:
        return None
    return cp.b64(raw) if len(raw) == 32 else None


def _parse_endpoints(raw: Any) -> Optional[List[List[Any]]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        return None
    result: List[List[Any]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        host, port = item[0], item[1]
        if not isinstance(host, str) or isinstance(port, bool):
            return None
        try:
            parsed = ipaddress.ip_address(host.strip())
            port_i = int(port)
        except (TypeError, ValueError):
            return None
        if not 1 <= port_i <= 65535:
            return None
        pair = [str(parsed), port_i]
        if pair not in result:
            result.append(pair)
            if len(result) >= 16:
                break
    return result


def _wake_pulse(pulse: Any) -> None:
    if pulse is None:
        return
    try:
        pulse.request(roster=True, registry=True)
    except TypeError:
        pulse.request(roster_dirty=True, registry_dirty=True)


class JoinRequests:
    def __init__(self, storage: Any, registry_store: Any, group: Any,
                 discovery: Any, lock: Any = None, pulse: Any = None) -> None:
        self._storage = storage
        self._registry_store = registry_store
        self._group = group
        self._discovery = discovery
        self._lock = lock if lock is not None else threading.Lock()
        self._pulse = (pulse if pulse is not None
                       else getattr(discovery, '_pulse', None))
        self._requests: Dict[str, Dict[str, Any]] = {}

    def record(self, device_key: bytes, payload: Dict[str, Any]) -> bool:
        if not isinstance(payload, dict):
            return False
        if not isinstance(device_key, (bytes, bytearray)) or len(device_key) != 32:
            return False
        device_key = bytes(device_key)
        device_b64 = cp.b64(device_key)
        raw_device = payload.get('device')
        if raw_device is not None and _b64_32(raw_device) != device_b64:
            return False
        principal = _b64_32(payload.get('principal'))
        if principal is None:
            return False
        raw_wg = payload.get('wg_public', '')
        if raw_wg in (None, ''):
            wg_public = ''
        else:
            wg_public = _b64_32(raw_wg)
            if wg_public is None:
                return False
        name = payload.get('name')
        if not isinstance(name, str):
            return False
        endpoints = _parse_endpoints(payload.get('endpoints'))
        if endpoints is None:
            return False
        try:
            roster = self._storage.load_roster()
        except Exception:
            roster = None
        if roster is not None and roster.contains_device(device_key):
            return False
        device_id = device_key[:8].hex()
        entry = {
            'device_id': device_id,
            'name': name,
            'principal': principal,
            'device': device_b64,
            'wg_public': wg_public,
            'endpoints': endpoints,
            'requested_at': int(time.time()),
        }
        with self._lock:
            if device_id not in self._requests and len(self._requests) >= MAX_PENDING:
                oldest = next(iter(self._requests))
                self._requests.pop(oldest, None)
            self._requests[device_id] = entry
        return True

    def list_pending(self) -> List[Dict[str, Any]]:
        try:
            roster = self._storage.load_roster()
        except Exception:
            roster = None
        with self._lock:
            entries = list(self._requests.values())
            if roster is not None:
                kept: List[Dict[str, Any]] = []
                for entry in entries:
                    try:
                        key = cp.b64d(entry['device'])
                    except cp.CryptoError:
                        key = b''
                    if key and roster.contains_device(key):
                        self._requests.pop(entry['device_id'], None)
                        continue
                    kept.append(entry)
                entries = kept
            result: List[Dict[str, Any]] = []
            for entry in entries:
                copy = dict(entry)
                copy['endpoints'] = [list(item) for item in entry.get('endpoints') or []]
                result.append(copy)
            return result

    @staticmethod
    def _device_id(opts: Any, device_id: str) -> str:
        if isinstance(opts, str) and not device_id:
            return opts.strip().lower()
        options = opts if isinstance(opts, dict) else {}
        return str(options.get('device_id') or device_id or '').strip().lower()

    def _peek(self, wanted: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            if wanted in self._requests:
                return dict(self._requests[wanted])
            if wanted:
                for key, entry in self._requests.items():
                    if key.startswith(wanted) or wanted.startswith(key):
                        return dict(entry)
        return None

    def approve(self, opts: Any = None, device_id: str = '') -> Dict[str, Any]:
        entry = self._peek(self._device_id(opts, device_id))
        if entry is None:
            return {'success': False, 'error': '没有待审批的入团申请'}
        result = self._group.add_member({
            'principal': entry['principal'],
            'device': entry['device'],
            'name': entry['name'],
            'wg_public': entry['wg_public'],
        })
        if not isinstance(result, dict) or not result.get('success'):
            return (result if isinstance(result, dict)
                    else {'success': False, 'error': '入团审批失败'})
        added = 0
        endpoints = entry.get('endpoints') or []
        if endpoints:
            try:
                peers = list(self._storage.load_manual_peers() or [])
                seen = set()
                for item in peers:
                    if not isinstance(item, dict):
                        continue
                    try:
                        seen.add((str(item.get('host')),
                                  int(item.get('port') or 0)))
                    except (TypeError, ValueError):
                        continue
                for host, port in endpoints:
                    key = (str(host), int(port))
                    if key in seen:
                        continue
                    peers.append({
                        'host': str(host),
                        'port': int(port),
                        'name': entry.get('name') or '',
                        'device_id': entry.get('device_id') or '',
                    })
                    seen.add(key)
                    added += 1
                self._storage.save_manual_peers(peers)
            except Exception as e:
                log.warning(f'[group-mesh] 保存申请者端点失败: {e}')
        with self._lock:
            self._requests.pop(entry['device_id'], None)
        _wake_pulse(self._pulse)
        output = dict(result)
        output.update({
            'success': True,
            'device_id': entry['device_id'],
            'endpoints_added': added,
        })
        return output

    def reject(self, opts: Any = None, device_id: str = '') -> Dict[str, Any]:
        entry = self._peek(self._device_id(opts, device_id))
        if entry is None:
            return {'success': False, 'error': '没有待审批的入团申请'}
        with self._lock:
            self._requests.pop(entry['device_id'], None)
        return {'success': True}

    def clear(self) -> None:
        with self._lock:
            self._requests.clear()

    def send_join_requests(self, endpoints: Any, identity: Any) -> None:
        targets = _parse_endpoints(endpoints) or []
        if not targets:
            return
        threading.Thread(
            target=self._deliver_join_requests,
            args=(targets, identity),
            name='group-mesh-join-request',
            daemon=True,
        ).start()

    def _deliver_join_requests(self, endpoints: List[List[Any]],
                               identity: Any) -> None:
        try:
            roster = self._storage.load_roster()
        except Exception:
            roster = None
        if roster is None:
            return
        collector = getattr(self._group, '_collect_endpoints', None)
        local: Any = []
        if callable(collector):
            try:
                local = collector(roster)
            except Exception:
                local = []
        if not local:
            listening = getattr(getattr(self._discovery, '_node', None),
                                'listening', None)
            if listening:
                local = [[str(listening[0]), int(listening[1])]]
        payload = {
            'name': identity.principal.name,
            'principal': cp.b64(identity.principal.public_key),
            'device': cp.b64(identity.device.public_key),
            'wg_public': cp.b64(identity.device.wg_public),
            'endpoints': local,
        }
        for host, port in endpoints:
            connection = None
            try:
                connection = mesh_client.open_connection(
                    host, int(port), identity, roster)
                mesh_client.send_join_request(connection, payload)
                return
            except Exception:
                continue
            finally:
                if connection is not None:
                    try:
                        connection.close()
                    except Exception:
                        pass
