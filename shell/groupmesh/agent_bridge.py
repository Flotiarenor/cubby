"""Python client bridge for the user-mode `cubby-mesh-agent` companion process.

Communicates exclusively over parent-child anonymous `stdin`/`stdout` pipes using
the 16-byte Binary Multiplexed Hybrid Frame format:
`magic(0x43) | ver(0x01) | frame_type(1B) | flags(1B) | stream_id(4B BE) | header_len(4B BE) | payload_len(4B BE)`
followed by `header_bytes` (UTF-8 JSON) and `raw_payload_bytes` (raw binary, zero Base64).
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from shell.backend import native_platform

log = logging.getLogger(__name__)

FRAME_MAGIC = 0x43
FRAME_VERSION = 0x01
HEADER_STRUCT = struct.Struct('>BBBBIII')
FRAME_TYPE_AUTH = 1
FRAME_TYPE_CONTROL = 2
FRAME_TYPE_DATA = 3
FRAME_TYPE_EVENT = 4

FLAG_FIN = 0x01
FLAG_ERR = 0x02
FLAG_PRIO = 0x04

MAX_HEADER_BYTES = 1024 * 1024
MAX_PAYLOAD_BYTES = 4 * 1024 * 1024

InboundHandler = Callable[[str, Dict[str, Any], bytes], Tuple[Dict[str, Any], bytes]]
EventHandler = Callable[[str, Dict[str, Any]], None]


class MeshError(Exception):
    """Structured error carrying an M1 normative error code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f'{code}: {message}')

    def to_dict(self) -> Dict[str, Any]:
        return {
            'success': False,
            'code': self.code,
            'error': self.message,
        }


def _runtime_roots() -> List[Path]:
    """返回按优先级排列的资源根目录（POSIX/Windows 同一语义）。

    冻结态与 `paths.get_project_root()` / `image_native` 的冻结路径口径一致：先看
    PyInstaller 的解包目录 `sys._MEIPASS`，再看可执行文件所在目录；开发态用仓库根。
    """
    roots: List[Path] = []

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved not in roots:
            roots.append(resolved)

    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if isinstance(meipass, str) and meipass:
            add(Path(meipass))
        add(Path(sys.executable).parent)
    else:
        add(Path(__file__).resolve().parents[2])
    return roots


def _platform_relative(getter_name: str) -> Optional[str]:
    """按平台键返回仓库内相对路径；平台不支持时返回 None。"""
    try:
        key = native_platform.platform_key()
        value = getattr(native_platform, getter_name)(key)
    except (native_platform.PlatformKeyError, AttributeError):
        return None
    return None if value is None else str(value)


def find_agent_binary() -> Optional[Path]:
    """Locate `cubby-mesh-agent` across env override, packaged bin, and cargo target dirs."""
    env_override = os.environ.get('CUBBY_MESH_AGENT_BIN', '').strip()
    if env_override:
        candidate = Path(env_override)
        if candidate.is_file():
            return candidate
    relative = _platform_relative('mesh_agent_relative_path')
    if relative is None:
        return None
    exe_name = Path(relative).name
    candidates: List[Path] = [root / relative for root in _runtime_roots()]
    if not getattr(sys, 'frozen', False):
        repo_root = Path(__file__).resolve().parents[2]
        candidates.extend([
            repo_root / 'native' / 'net' / 'target' / 'release' / exe_name,
            repo_root / 'native' / 'net' / 'target' / 'debug' / exe_name,
        ])
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def find_netd_binary() -> Optional[Path]:
    """Locate `cubby-netd` across packaged bin, cargo target dirs, and installed service dir."""
    relative = _platform_relative('netd_relative_path')
    if relative is None:
        return None
    exe_name = Path(relative).name
    candidates: List[Path] = [root / relative for root in _runtime_roots()]
    if not getattr(sys, 'frozen', False):
        repo_root = Path(__file__).resolve().parents[2]
        candidates.extend([
            repo_root / 'native' / 'net' / 'target' / 'release' / exe_name,
            repo_root / 'native' / 'net' / 'target' / 'debug' / exe_name,
        ])
    if os.name == 'nt' and exe_name.lower().endswith('.exe'):
        candidates.append(Path(r'C:\Program Files\Cubby\net\cubby-netd.exe'))
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def find_wintun_dll(netd_path: Optional[Path] = None) -> Optional[Path]:
    """Locate `wintun.dll` for Windows service installation."""
    relative = _platform_relative('wintun_relative_path')
    if relative is None:
        return None
    candidates: List[Path] = []
    if netd_path is not None:
        candidates.append(netd_path.parent / 'wintun.dll')
    candidates.extend(root / relative for root in _runtime_roots())
    if os.name == 'nt':
        candidates.append(Path(r'C:\Program Files\Cubby\net\wintun.dll'))
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def encode_hybrid_frame(
    frame_type: int,
    flags: int,
    stream_id: int,
    header: Dict[str, Any],
    payload: bytes = b'',
) -> bytes:
    header_bytes = json.dumps(header, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(header_bytes) > MAX_HEADER_BYTES:
        raise MeshError('bad_request', f'frame header exceeds {MAX_HEADER_BYTES} bytes')
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise MeshError('bad_request', f'frame payload exceeds {MAX_PAYLOAD_BYTES} bytes')
    prefix = HEADER_STRUCT.pack(
        FRAME_MAGIC,
        FRAME_VERSION,
        frame_type,
        flags,
        stream_id & 0xFFFFFFFF,
        len(header_bytes),
        len(payload),
    )
    return prefix + header_bytes + payload


def _read_exact(stream: Any, length: int) -> Optional[bytes]:
    if length == 0:
        return b''
    chunks: List[bytes] = []
    remaining = length
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b''.join(chunks)


class _WaitSlot:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.header: Optional[Dict[str, Any]] = None
        self.payload: bytes = b''
        self.closed_error: Optional[str] = None


class AgentBridge:
    """Lifecycle and multiplexed binary hybrid RPC client for `cubby-mesh-agent`."""

    def __init__(
        self,
        data_root: Path,
        *,
        binary_path: Optional[Path] = None,
        netd_ipc_path: Optional[str] = None,
        inbound_handler: Optional[InboundHandler] = None,
        event_handler: Optional[EventHandler] = None,
    ) -> None:
        self._data_root = Path(data_root).resolve()
        self._binary_path = binary_path
        self._netd_ipc_path = netd_ipc_path
        self._inbound_handler = inbound_handler
        self._event_handler = event_handler

        self._proc_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._waiters_lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._waiters: Dict[int, _WaitSlot] = {}
        self._next_id = 1
        self._closed = False
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=16, thread_name_prefix='cubby-agent-rpc'
        )

    def set_handlers(
        self,
        inbound_handler: Optional[InboundHandler],
        event_handler: Optional[EventHandler],
    ) -> None:
        self._inbound_handler = inbound_handler
        self._event_handler = event_handler

    @property
    def available(self) -> bool:
        binary = self._binary_path or find_agent_binary()
        return binary is not None and binary.is_file()

    def ensure_started(self) -> None:
        with self._proc_lock:
            if self._closed:
                raise MeshError('internal', 'cubby-mesh-agent bridge is closed')
            if self._proc is not None and self._proc.poll() is None:
                return
            binary = self._binary_path or find_agent_binary()
            if binary is None or not binary.is_file():
                raise MeshError(
                    'not_found',
                    '未找到 cubby-mesh-agent 伴生进程，请先构建 native/net',
                )
            self._data_root.mkdir(parents=True, exist_ok=True)
            cmd = [str(binary), '--data-root', str(self._data_root)]
            if self._netd_ipc_path:
                cmd.extend(['--netd-ipc', self._netd_ipc_path])

            creationflags = 0
            if os.name == 'nt':
                creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                creationflags=creationflags,
            )
            self._proc = proc
            threading.Thread(
                target=self._reader_loop,
                args=(proc,),
                name='cubby-agent-stdout',
                daemon=True,
            ).start()
            threading.Thread(
                target=self._stderr_loop,
                args=(proc,),
                name='cubby-agent-stderr',
                daemon=True,
            ).start()

    def close(self) -> None:
        with self._proc_lock:
            self._closed = True
            proc = self._proc
            self._proc = None
        if proc is not None:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        self._fail_all_waiters('cubby-mesh-agent stopped')
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _fail_all_waiters(self, reason: str) -> None:
        with self._waiters_lock:
            slots = list(self._waiters.values())
            self._waiters.clear()
        for slot in slots:
            slot.closed_error = reason
            slot.event.set()

    def _stderr_loop(self, proc: subprocess.Popen[bytes]) -> None:
        err_stream = proc.stderr
        if err_stream is None:
            return
        try:
            for raw_line in iter(err_stream.readline, b''):
                text = raw_line.decode('utf-8', errors='replace').strip()
                if text:
                    log.debug('[cubby-mesh-agent] %s', text)
        except Exception:
            pass

    def _reader_loop(self, proc: subprocess.Popen[bytes]) -> None:
        out_stream = proc.stdout
        if out_stream is None:
            return
        try:
            while True:
                prefix = _read_exact(out_stream, HEADER_STRUCT.size)
                if prefix is None:
                    break
                magic, ver, _ftype, _flags, stream_id, hdr_len, pay_len = HEADER_STRUCT.unpack(prefix)
                if magic != FRAME_MAGIC or ver != FRAME_VERSION:
                    log.error('[cubby-mesh-agent] invalid pipe frame header: %x/%x', magic, ver)
                    break
                if hdr_len > MAX_HEADER_BYTES or pay_len > MAX_PAYLOAD_BYTES:
                    log.error('[cubby-mesh-agent] oversized pipe frame: %d/%d', hdr_len, pay_len)
                    break
                hdr_raw = _read_exact(out_stream, hdr_len)
                if hdr_raw is None:
                    break
                pay_raw = _read_exact(out_stream, pay_len)
                if pay_raw is None:
                    break
                header = json.loads(hdr_raw.decode('utf-8')) if hdr_len > 0 else {}
                if not isinstance(header, dict):
                    continue
                self._dispatch_incoming(proc, stream_id, header, pay_raw)
        except Exception as exc:
            log.warning('[cubby-mesh-agent] pipe reader exited: %s', exc)
        finally:
            self._fail_all_waiters('cubby-mesh-agent pipe closed')

    def _dispatch_incoming(
        self,
        proc: subprocess.Popen[bytes],
        stream_id: int,
        header: Dict[str, Any],
        payload: bytes,
    ) -> None:
        kind = header.get('kind')
        if kind == 'resp':
            req_id = header.get('id')
            if isinstance(req_id, int):
                with self._waiters_lock:
                    slot = self._waiters.pop(req_id, None)
                if slot is not None:
                    slot.header = header
                    slot.payload = payload
                    slot.event.set()
            return

        if kind == 'inbound_rpc':
            rpc_id = header.get('id')
            method = str(header.get('method') or '')
            body = header.get('body')
            body_dict = body if isinstance(body, dict) else {}
            if isinstance(rpc_id, int):
                try:
                    self._executor.submit(
                        self._handle_inbound_rpc, proc, stream_id, rpc_id, method, body_dict, payload
                    )
                except RuntimeError:
                    pass
            return

        if kind == 'event':
            event_name = str(header.get('method') or '')
            body = header.get('body')
            body_dict = body if isinstance(body, dict) else {}
            handler = self._event_handler
            if handler is not None:
                try:
                    self._executor.submit(handler, event_name, body_dict)
                except RuntimeError:
                    pass

    def _handle_inbound_rpc(
        self,
        proc: subprocess.Popen[bytes],
        stream_id: int,
        rpc_id: int,
        method: str,
        body: Dict[str, Any],
        payload: bytes,
    ) -> None:
        handler = self._inbound_handler
        resp_payload = b''
        if handler is None:
            resp_body: Dict[str, Any] = {
                'success': False,
                'code': 'unsupported',
                'error': 'inbound P2P handler not registered',
            }
        else:
            try:
                resp_body, resp_payload = handler(method, body, payload)
            except MeshError as err:
                resp_body = err.to_dict()
            except Exception as exc:
                log.warning('[group-mesh] inbound RPC %s error: %s', method, exc)
                resp_body = {
                    'success': False,
                    'code': 'internal',
                    'error': str(exc),
                }

        ftype = FRAME_TYPE_CONTROL if not resp_payload else FRAME_TYPE_DATA
        flags = FLAG_FIN | (FLAG_PRIO if not resp_payload else 0)
        wire = encode_hybrid_frame(
            ftype,
            flags,
            stream_id,
            {'id': rpc_id, 'kind': 'inbound_resp', 'body': resp_body},
            resp_payload,
        )
        self._write_raw(proc, wire)

    def _write_raw(self, proc: subprocess.Popen[bytes], frame_bytes: bytes) -> None:
        in_stream = proc.stdin
        if in_stream is None:
            raise MeshError('internal', 'cubby-mesh-agent stdin unavailable')
        with self._write_lock:
            try:
                in_stream.write(frame_bytes)
                in_stream.flush()
            except OSError as exc:
                raise MeshError('internal', f'write to cubby-mesh-agent failed: {exc}') from exc

    def call(
        self,
        method: str,
        body: Optional[Dict[str, Any]] = None,
        payload: bytes = b'',
        *,
        timeout: float = 30.0,
    ) -> Tuple[Dict[str, Any], bytes]:
        """Execute a typed request against `cubby-mesh-agent` and return `(result_dict, raw_bytes)`."""
        self.ensure_started()
        proc = self._proc
        if proc is None:
            raise MeshError('internal', 'cubby-mesh-agent is not running')

        slot = _WaitSlot()
        with self._waiters_lock:
            req_id = self._next_id
            self._next_id += 1
            self._waiters[req_id] = slot

        ftype = FRAME_TYPE_CONTROL if not payload else FRAME_TYPE_DATA
        flags = FLAG_FIN | (FLAG_PRIO if not payload else 0)
        wire = encode_hybrid_frame(
            ftype,
            flags,
            req_id & 0x7FFFFFFF,
            {
                'id': req_id,
                'kind': 'req',
                'method': method,
                'body': body if body is not None else {},
            },
            payload,
        )
        try:
            self._write_raw(proc, wire)
        except Exception:
            with self._waiters_lock:
                self._waiters.pop(req_id, None)
            raise

        if not slot.event.wait(timeout=max(0.5, timeout)):
            with self._waiters_lock:
                self._waiters.pop(req_id, None)
            raise MeshError('timeout', f'cubby-mesh-agent call {method} timed out')

        if slot.closed_error is not None or slot.header is None:
            raise MeshError('internal', slot.closed_error or 'empty agent response')

        if not slot.header.get('ok'):
            err = slot.header.get('error')
            if isinstance(err, dict):
                code = str(err.get('code') or 'internal')
                msg = str(err.get('message') or 'agent error')
            else:
                code = 'internal'
                msg = 'cubby-mesh-agent request failed'
            raise MeshError(code, msg)

        result = slot.header.get('result')
        return (result if isinstance(result, dict) else {}), slot.payload

    def call_json(
        self,
        method: str,
        body: Optional[Dict[str, Any]] = None,
        *,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        result, _ = self.call(method, body, b'', timeout=timeout)
        return result
