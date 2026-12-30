"""虚拟网卡守护进程（`cubby-netd`）的本地 IPC 客户端。

传输为单行 UTF-8 JSON（NDJSON）：Windows 走 Named Pipe，其他平台走 Unix
Domain Socket。客户端只发送结构化控制命令，不记日志，也不把请求里的私钥或
预共享密钥放进异常消息。
"""

from __future__ import annotations

import itertools
import json
import os
import socket
from typing import Any, Dict, Optional, Set

DEFAULT_PIPE_PATH = r'\\.\pipe\cubby-netd'
DEFAULT_SOCKET_PATH = '/tmp/cubby-netd.sock'
DEFAULT_TIMEOUT = 5.0
MAX_LINE_BYTES = 1024 * 1024

_REQUEST_IDS = itertools.count(1)


class NetDaemonError(Exception):
    """服务端返回 `ok: false`，或响应不符合 IPC 协议。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f'{code}: {message}')


class NetDaemonUnavailableError(Exception):
    """IPC 管道/套接字不存在、未启动或无法连接。"""

    def __init__(self, message: str) -> None:
        self.code = 'not_running'
        self.message = message
        super().__init__(message)


def _collect_secrets(value: Any, out: Set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ('private_key', 'preshared_key') and isinstance(item, str) and item:
                out.add(item)
            else:
                _collect_secrets(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_secrets(item, out)


def _redact(text: str, secrets: Set[str]) -> str:
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            text = text.replace(secret, '<redacted>')
    return text


def _is_pipe_address(address: str) -> bool:
    return address.startswith(('\\\\.\\pipe\\', '\\\\?\\pipe\\'))


def _named_pipe_exchange(address: str, payload: bytes, timeout: float) -> bytes:
    if os.name != 'nt':
        raise NetDaemonUnavailableError(f'当前平台不支持 Windows 命名管道 IPC: {address}')
    import ctypes

    loader: Any = getattr(ctypes, 'WinDLL', ctypes.CDLL)
    kernel32 = loader('kernel32', use_last_error=True)
    create_file = kernel32['CreateFileW']
    create_file.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                            ctypes.c_void_p]
    create_file.restype = ctypes.c_void_p
    read_file = kernel32['ReadFile']
    read_file.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                          ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    read_file.restype = ctypes.c_int
    write_file = kernel32['WriteFile']
    write_file.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                           ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    write_file.restype = ctypes.c_int
    close_handle = kernel32['CloseHandle']
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_int

    generic_read = 0x80000000
    generic_write = 0x40000000
    open_existing = 3
    invalid_handle = ctypes.c_void_p(-1).value
    handle = create_file(address, generic_read | generic_write, 0, None,
                         open_existing, 0, None)
    error = 0
    if handle is None or handle == invalid_handle:
        error = ctypes.get_last_error()
        if error == 231:
            wait_named_pipe = kernel32['WaitNamedPipeW']
            wait_named_pipe.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
            wait_named_pipe.restype = ctypes.c_int
            if wait_named_pipe(address, int(timeout * 1000)):
                handle = create_file(address, generic_read | generic_write, 0, None,
                                     open_existing, 0, None)
                if handle is None or handle == invalid_handle:
                    error = ctypes.get_last_error()
            else:
                error = ctypes.get_last_error() or 231
    if handle is None or handle == invalid_handle:
        if error in (2, 3, 5, 231):
            raise NetDaemonUnavailableError(f'无法连接 IPC 服务 {address}（WinError {error}）')
        raise NetDaemonError('internal', f'无法打开 IPC 管道（WinError {error}）')
    try:
        offset = 0
        while offset < len(payload):
            chunk = payload[offset:]
            chunk_buffer = ctypes.create_string_buffer(chunk, len(chunk))
            written = ctypes.c_uint32(0)
            ok = write_file(handle, ctypes.cast(chunk_buffer, ctypes.c_void_p),
                            len(chunk), ctypes.byref(written), None)
            if not ok:
                error = ctypes.get_last_error()
                raise NetDaemonError('internal', f'写入 IPC 管道失败（WinError {error}）')
            if written.value == 0:
                raise NetDaemonError('internal', '写入 IPC 管道没有进展')
            offset += written.value

        data = bytearray()
        read_buffer = ctypes.create_string_buffer(4096)
        while b'\n' not in data:
            received = ctypes.c_uint32(0)
            ok = read_file(handle, ctypes.cast(read_buffer, ctypes.c_void_p),
                           len(read_buffer), ctypes.byref(received), None)
            if not ok:
                error = ctypes.get_last_error()
                if error == 109 and data:
                    break
                raise NetDaemonError('internal', f'读取 IPC 管道失败（WinError {error}）')
            if received.value == 0:
                break
            data.extend(read_buffer.raw[:received.value])
            if len(data) > MAX_LINE_BYTES + 1:
                raise NetDaemonError('internal', 'IPC 响应超过 1 MiB 上限')
        if not data:
            raise NetDaemonError('internal', 'IPC 服务关闭了连接且没有返回响应')
        return bytes(data)
    finally:
        close_handle(handle)


def _unix_socket_exchange(address: str, payload: bytes, timeout: float) -> bytes:
    af_unix = getattr(socket, 'AF_UNIX', None)
    if af_unix is None:
        raise NetDaemonUnavailableError(f'当前平台不支持 Unix Domain Socket IPC: {address}')
    sock = socket.socket(af_unix, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        try:
            sock.connect(address)
        except OSError as e:
            raise NetDaemonUnavailableError(f'无法连接 IPC 服务 {address}: {e}') from e
        try:
            sock.sendall(payload)
        except OSError as e:
            raise NetDaemonError('internal', f'发送 IPC 请求失败: {e}') from e
        data = bytearray()
        while b'\n' not in data:
            try:
                chunk = sock.recv(4096)
            except socket.timeout as e:
                raise NetDaemonError('internal', '等待 IPC 响应超时') from e
            except OSError as e:
                raise NetDaemonError('internal', f'读取 IPC 响应失败: {e}') from e
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_LINE_BYTES + 1:
                raise NetDaemonError('internal', 'IPC 响应超过 1 MiB 上限')
        if not data:
            raise NetDaemonError('internal', 'IPC 服务关闭了连接且没有返回响应')
        return bytes(data)
    finally:
        sock.close()


def _decode_response(raw: bytes, request_id: str, secrets: Set[str]) -> Dict[str, Any]:
    if len(raw) > MAX_LINE_BYTES:
        raise NetDaemonError('internal', 'IPC 响应超过 1 MiB 上限')
    line = raw.split(b'\n', 1)[0].strip()
    try:
        response = json.loads(line.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as e:
        raise NetDaemonError('internal', 'IPC 服务返回了无法解析的响应') from e
    if not isinstance(response, dict):
        raise NetDaemonError('internal', 'IPC 响应必须是 JSON 对象')
    if response.get('id') != request_id:
        raise NetDaemonError('internal', 'IPC 响应 id 与请求不匹配')
    ok = response.get('ok')
    if not isinstance(ok, bool):
        raise NetDaemonError('internal', 'IPC 响应缺少布尔 ok 字段')
    if not ok:
        raw_error = response.get('error')
        code = 'internal'
        message = 'IPC 服务返回错误'
        if isinstance(raw_error, dict):
            raw_code = raw_error.get('code')
            if isinstance(raw_code, str) and raw_code:
                code = raw_code
            raw_message = raw_error.get('message')
            if isinstance(raw_message, str) and raw_message:
                message = raw_message
        message = _redact(message, secrets)
        raise NetDaemonError(code, message)
    result = response.get('result')
    if result is None:
        return {}
    if not isinstance(result, dict):
        raise NetDaemonError('internal', 'IPC 响应 result 必须是对象')
    decoded: Dict[str, Any] = {}
    for key, value in result.items():
        decoded[str(key)] = value
    return decoded


class NetDaemonClient:
    """`cubby-netd` 的跨平台 IPC 客户端。"""

    DEFAULT_PIPE_PATH = DEFAULT_PIPE_PATH
    DEFAULT_SOCKET_PATH = DEFAULT_SOCKET_PATH

    def __init__(self, address: Optional[str] = None, *, timeout: float = DEFAULT_TIMEOUT,
                 path: Optional[str] = None, pipe_path: Optional[str] = None,
                 socket_path: Optional[str] = None) -> None:
        chosen = address
        for candidate in (path, pipe_path, socket_path):
            if chosen is None and candidate is not None:
                chosen = candidate
        self.address = chosen if chosen is not None else self.default_address()
        self.timeout = timeout

    @staticmethod
    def default_address() -> str:
        if os.name == 'nt':
            return DEFAULT_PIPE_PATH
        return DEFAULT_SOCKET_PATH

    def _exchange_bytes(self, payload: bytes) -> bytes:
        if _is_pipe_address(self.address):
            return _named_pipe_exchange(self.address, payload, self.timeout)
        return _unix_socket_exchange(self.address, payload, self.timeout)

    def _call(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        request_id = f'req-{next(_REQUEST_IDS)}'
        request = {'id': request_id, 'method': method, 'params': params}
        try:
            encoded = json.dumps(request, ensure_ascii=False,
                                 separators=(',', ':')).encode('utf-8')
        except (TypeError, ValueError) as e:
            raise NetDaemonError('bad_request', 'IPC 请求无法序列化为 JSON') from e
        payload = encoded + b'\n'
        if len(payload) > MAX_LINE_BYTES:
            raise NetDaemonError('bad_request', 'IPC 请求超过 1 MiB 上限')
        secrets: Set[str] = set()
        _collect_secrets(params, secrets)
        raw = self._exchange_bytes(payload)
        return _decode_response(raw, request_id, secrets)

    def ping(self) -> Dict[str, Any]:
        return self._call('ping', {})

    def apply_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(config, dict):
            raise NetDaemonError('bad_request', 'apply_config 配置必须是字典')
        return self._call('apply_config', config)

    def get_status(self) -> Dict[str, Any]:
        return self._call('get_status', {})

    def stop_tunnel(self) -> Dict[str, Any]:
        return self._call('stop_tunnel', {})

    def safe_status(self) -> Dict[str, Any]:
        """读取状态；服务未运行时返回可展示的降级状态而不抛异常。"""
        try:
            result = self.get_status()
        except NetDaemonUnavailableError as e:
            return {'available': False, 'running': False, 'error': str(e)}
        except NetDaemonError as e:
            return {'available': True, 'running': False, 'error': str(e)}
        except Exception as e:
            return {'available': False, 'running': False, 'error': f'读取 IPC 状态失败: {e}'}
        status = dict(result)
        status['available'] = True
        status.setdefault('running', False)
        return status
