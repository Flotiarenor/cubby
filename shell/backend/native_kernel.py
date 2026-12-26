"""原生内核 sidecar 的进程管理与协议客户端。

为什么只有这里持有内核进程
------------------------
内核是壳进程共享的 sidecar（``native/`` 下的 cubby-kernel），所有媒体解析与抽帧都经
它完成。进程只有一份：启动、握手、协议读写、超时取消、崩溃重启、冷却与退出清理
必须收在一个模块里，否则两处各写一套清理路径，退出时就会留下孤儿进程。约定是
只有本模块能启动、持有、停止内核并读写它的 stdin/stdout/stderr；``media_kernel``
只把内核结果映射成领域结果，插件只调用 ``media_kernel``。这是约定而非安全边界，
同进程内的受信代码仍可调用这里的函数。

状态机（2.3）
------------
``disabled``（``CUBBY_NATIVE_KERNEL=off``）、``missing``（定位不到可执行文件）、
``starting``（已 spawn，等待 ``hello``）、``ready``（``hello`` 通过）、``stopped``
（正常关闭、崩溃后尚未重启，或可定位但尚未首次启动）、``unavailable``（握手失败、
协议不匹配、超过重启上限或冷却中）、``closing``（正在关闭）。``reason`` 取
``disabled`` / ``missing`` / ``handshake_failed`` / ``protocol_mismatch`` /
``cooldown`` / ``crashed`` / ``closing``；可定位但尚未首次启动时
``state=stopped``、``reason=None``、``available=True``。关闭完成后回到
``stopped`` 且 ``reason=closing``，此后不再 spawn。

进程清理
--------
``close()`` 与 ``shutdown_kernel()`` 幂等、线程安全。先发 ``shutdown`` 等进程退出，
再按平台强制回收：Windows 把子进程放进 Job Object（``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``），
必要时 ``taskkill /PID <pid> /T /F`` 兜底；Linux 用独立会话与进程组
（``start_new_session`` + ``killpg``），内核本身也靠 stdin EOF 退出。``main.py`` 的
``os._exit`` 路径不跑 ``atexit`` 与 ``finally``，清理依赖 Job Object 关闭与 stdin EOF；
``atexit`` 兜底只有 ``main.py`` 注册的那一个 ``shutdown_kernel``，本模块不重复注册。
"""

from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from shell.backend import native_platform, paths

log = logging.getLogger(__name__)

#: 协议主版本；与内核 ``hello`` / ``capabilities`` 的 ``protocol`` 一致。
PROTOCOL_MAJOR = 1

#: 单行协议行的字节上限（2.4：单行 ≤ 24 MiB）。
MAX_LINE_BYTES = 24 * 1024 * 1024
#: 控制请求行的字节上限（2.4：控制行 ≤ 1 MiB）；超限在编码前本地拒绝。
MAX_REQUEST_LINE_BYTES = 1 * 1024 * 1024
#: 含二进制负载的响应并发上限（2.4）。
MAX_PAYLOAD_INFLIGHT = 2
#: 带二进制负载响应的方法（``extract_cover`` / ``extract_frame``）。
BIG_PAYLOAD_METHODS = frozenset({'extract_cover', 'extract_frame'})
#: 后台批量方法：只占用通用并发槽的一部分，给抽帧/解析等交互请求预留容量。
BACKGROUND_METHODS = frozenset({'image_thumbnail'})
#: 为交互请求预留的通用并发槽数量（``max_inflight`` 较小时按至少 1 个后台槽收紧）。
RESERVED_INFLIGHT_SLOTS = 2

#: 环境变量名：完整可执行文件路径，或 ``off``（3.4）。
ENV_VAR = 'CUBBY_NATIVE_KERNEL'

#: 取消请求自身的超时与取消后的宽限（2.3 超时处置）。
CANCEL_TIMEOUT = 2.0
CANCEL_GRACE = 2.0
#: 退出时等待 ``shutdown`` 应答与进程退出的总预算（2.3 正常关闭）。
SHUTDOWN_TIMEOUT = 5.0
#: 强制回收后的有界等待。
FORCE_WAIT_SECONDS = 5.0

_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_KILL_ON_JOB_CLOSE = 0x2000

_STDERR_LINE_BYTES = 64 * 1024
_STDERR_LINES_PER_SECOND = 200

_STATE_AVAILABLE = frozenset({'starting', 'ready', 'stopped'})


class KernelError(Exception):
    """内核错误的基类：``code`` 取协议错误码或本地原因，``message`` 是人类可读描述。"""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail if detail is not None else {}


class KernelRequestError(KernelError):
    """内核返回 ``ok:false``，或客户端本地判定本次请求失败。"""


class KernelTimeout(KernelError):
    """客户端等待超时（含信号量等待与取消宽限）。"""


class KernelUnavailableError(KernelError):
    """内核未启动、缺失、禁用、冷却中或已关闭。"""


class KernelProtocolError(KernelError):
    """非法行、超长行或字段形状错误。"""


class _Pending:
    """一次在途请求的完成状态；读线程与请求线程只允许其中一个完成它。"""

    __slots__ = ('big', 'error', 'event', 'lock', 'result', 'settled')

    def __init__(self, big: bool) -> None:
        self.big = big
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.result: Any = None
        self.error: KernelError | None = None
        self.settled = False

    def settle(self, result: Any, error: KernelError | None) -> bool:
        with self.lock:
            if self.settled:
                return False
            self.settled = True
            self.result = result
            self.error = error
            self.event.set()
            return True


class _StderrPump:
    """把内核 stderr 按行转到 logging：单行截断、频率封顶，避免洪泛阻塞协议读取。"""

    def __init__(self) -> None:
        self._window_started = time.monotonic()
        self._lines = 0
        self._suppressed = 0

    def feed(self, raw: bytes) -> None:
        text = raw.decode('utf-8', errors='replace').rstrip('\r')
        now = time.monotonic()
        if now - self._window_started >= 1.0:
            self._window_started = now
            self._lines = 0
            if self._suppressed:
                log.info('[native-kernel] 已抑制 %d 行 stderr 日志', self._suppressed)
                self._suppressed = 0
        if self._lines >= _STDERR_LINES_PER_SECOND:
            self._suppressed += 1
            return
        self._lines += 1
        log.info('[native-kernel] %s', text)

    def drain(self, stream: Any) -> None:
        buffer = bytearray()
        skipping = False
        while True:
            try:
                chunk = stream.read1(65536)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            buffer.extend(chunk)
            while True:
                newline = buffer.find(b'\n')
                if newline < 0:
                    if len(buffer) > _STDERR_LINE_BYTES:
                        self.feed(bytes(buffer[:_STDERR_LINE_BYTES]) + b' ...(truncated)')
                        buffer.clear()
                        skipping = True
                    break
                line = bytes(buffer[:newline])
                del buffer[:newline + 1]
                if skipping:
                    skipping = False
                    continue
                if len(line) > _STDERR_LINE_BYTES:
                    line = line[:_STDERR_LINE_BYTES] + b' ...(truncated)'
                self.feed(line)
        if buffer and not skipping:
            self.feed(bytes(buffer[:_STDERR_LINE_BYTES]))
        if self._suppressed:
            log.info('[native-kernel] 已抑制 %d 行 stderr 日志', self._suppressed)
            self._suppressed = 0


def _is_executable_file(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def _resolve_kernel_binary() -> tuple[Path | None, str, str | None]:
    """按 2.3 的定位顺序返回（二进制路径, 状态, 原因）。"""
    raw_env = os.environ.get(ENV_VAR)
    if raw_env is not None:
        value = raw_env.strip()
        if value.lower() == 'off':
            return None, 'disabled', 'disabled'
        if not value:
            return None, 'missing', 'missing'
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        try:
            candidate = candidate.resolve()
        except OSError:
            pass
        if _is_executable_file(candidate):
            return candidate, 'stopped', None
        return None, 'missing', 'missing'
    try:
        key = native_platform.platform_key()
        relative = native_platform.kernel_relative_path(key)
    except native_platform.PlatformKeyError:
        return None, 'missing', 'missing'
    root = paths.get_project_root()
    name = Path(relative).name
    candidates = [root / relative]
    if not paths.is_frozen():
        candidates.append(root / 'native' / 'target' / 'release' / name)
    for candidate in candidates:
        if _is_executable_file(candidate):
            return candidate, 'stopped', None
    return None, 'missing', 'missing'


def _close_job(job: int | None) -> None:
    if job is None or sys.platform != 'win32':
        return
    try:
        import ctypes
    except Exception:
        return
    win_dll = getattr(ctypes, 'WinDLL', None)
    if win_dll is None:
        return
    try:
        kernel32 = win_dll('kernel32', use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(int(job))
    except Exception:
        log.debug('[native-kernel] 关闭 Job Object 失败', exc_info=True)


def _create_job_for_process(process: subprocess.Popen[bytes]) -> int | None:
    """Windows：把子进程放进 Job Object 并设 ``KILL_ON_JOB_CLOSE``；失败返回 None。"""
    if sys.platform != 'win32':
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None
    win_dll = getattr(ctypes, 'WinDLL', None)
    if win_dll is None:
        return None
    handle = int(getattr(process, '_handle', 0) or 0)
    if not handle:
        return None

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ('ReadOperationCount', ctypes.c_ulonglong),
            ('WriteOperationCount', ctypes.c_ulonglong),
            ('OtherOperationCount', ctypes.c_ulonglong),
            ('ReadTransferCount', ctypes.c_ulonglong),
            ('WriteTransferCount', ctypes.c_ulonglong),
            ('OtherTransferCount', ctypes.c_ulonglong),
        ]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', ctypes.c_longlong),
            ('PerJobUserTimeLimit', ctypes.c_longlong),
            ('LimitFlags', wintypes.DWORD),
            ('MinimumWorkingSetSize', ctypes.c_size_t),
            ('MaximumWorkingSetSize', ctypes.c_size_t),
            ('ActiveProcessLimit', wintypes.DWORD),
            ('Affinity', ctypes.c_size_t),
            ('PriorityClass', wintypes.DWORD),
            ('SchedulingClass', wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ('BasicLimitInformation', _BasicLimits),
            ('IoInfo', _IoCounters),
            ('ProcessMemoryLimit', ctypes.c_size_t),
            ('JobMemoryLimit', ctypes.c_size_t),
            ('PeakProcessMemoryUsed', ctypes.c_size_t),
            ('PeakJobMemoryUsed', ctypes.c_size_t),
        ]

    try:
        kernel32 = win_dll('kernel32', use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
        ]
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            kernel32.CloseHandle(job)
            return None
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        if not kernel32.AssignProcessToJobObject(job, handle):
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        log.debug('[native-kernel] 创建 Job Object 失败', exc_info=True)
        return None


def _signal_group(pid: int, sig: int) -> None:
    killpg = getattr(os, 'killpg', None)
    if killpg is None:
        return
    try:
        killpg(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _run_taskkill(pid: int) -> None:
    taskkill = shutil.which('taskkill') or 'taskkill'
    try:
        subprocess.run(
            [taskkill, '/PID', str(pid), '/T', '/F'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _close_pipes(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is None:
            continue
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def _kill_process(proc: subprocess.Popen[bytes] | None, job: int | None) -> None:
    """强制回收内核进程树：先关 Job Object（Windows），再按平台杀进程组。"""
    _close_job(job)
    if proc is None:
        return
    if proc.poll() is None:
        if sys.platform == 'win32':
            _run_taskkill(proc.pid)
        else:
            _signal_group(proc.pid, getattr(signal, 'SIGKILL', signal.SIGTERM))
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=FORCE_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    _close_pipes(proc)


class KernelProcess:
    """一个内核 sidecar 进程及其协议会话。

    ``argv`` 与 ``binary`` 二选一注入（测试用 ``argv=[sys.executable, '-u', <假内核>]``）；
    都不给时按 2.3 的定位顺序自行解析。``handshake_timeout``、``restart_window``、
    ``max_restarts``、``cooldown``、``clock``、``sleep``、``max_inflight`` 都是测试
    注入点：测试使用 0.1–0.5 秒级参数，不真的等冷却。
    """

    def __init__(
        self,
        argv: list[str] | None = None,
        binary: Path | None = None,
        *,
        handshake_timeout: float = 10.0,
        restart_window: float = 60.0,
        max_restarts: int = 3,
        cooldown: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        max_inflight: int = 8,
    ) -> None:
        if max_inflight < 1:
            raise ValueError(f'max_inflight 必须 ≥ 1: {max_inflight!r}')
        self._argv: list[str] | None = None
        self._binary: Path | None = None
        if argv is not None:
            if not argv:
                raise ValueError('argv 不能为空')
            self._argv = [str(part) for part in argv]
            state, reason = 'stopped', None
        elif binary is not None:
            candidate = Path(binary)
            if not candidate.is_absolute():
                candidate = Path.cwd() / candidate
            try:
                candidate = candidate.resolve()
            except OSError:
                pass
            self._binary = candidate
            if _is_executable_file(candidate):
                state, reason = 'stopped', None
            else:
                state, reason = 'missing', 'missing'
        else:
            resolved, state, reason = _resolve_kernel_binary()
            self._binary = resolved

        self._handshake_timeout = float(handshake_timeout)
        self._restart_window = float(restart_window)
        self._max_restarts = int(max_restarts)
        self._cooldown = float(cooldown)
        self._clock = clock
        self._sleep = sleep

        self._state = state
        self._reason = reason
        self._last_error: str | None = None
        self._restarts: list[float] = []
        self._spawned_once = False
        self._cooldown_until: float | None = None
        self._cooldown_allowance = False

        self._version: str | None = None
        self._protocol: int | None = None
        self._protocol_minor: int | None = None
        self._platform: str | None = None
        self._methods: list[str] | None = None
        self._features: list[str] | None = None
        self._capabilities: dict[str, Any] | None = None

        self._process: subprocess.Popen[bytes] | None = None
        self._job: int | None = None
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._pending: dict[int, _Pending] = {}
        self._next_id = 0
        self._hello_event = threading.Event()
        self._hello_payload: dict[str, Any] | None = None
        self._hello_error: str | None = None
        self._hello_reason: str | None = None
        self._hello_succeeded = False
        self._spawn_argv: list[str] = []

        self._closing = False
        self._closed = False

        self._start_serial = 0
        self._last_start_failure: tuple[str, str] | None = None

        self._lock = threading.RLock()
        self._start_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._inflight = threading.BoundedSemaphore(max_inflight)
        self._background_inflight = threading.BoundedSemaphore(
            max(1, max_inflight - RESERVED_INFLIGHT_SLOTS))
        self._payload_inflight = threading.BoundedSemaphore(MAX_PAYLOAD_INFLIGHT)

    # ------------------------------------------------------------------ 公共接口

    def start(self) -> None:
        """确保内核已启动并完成握手；失败抛 :class:`KernelUnavailableError`。"""
        with self._lock:
            self._normalize_state_locked()
            if self._state == 'ready' and self._process_alive_locked():
                return
            serial_before = self._start_serial
        with self._start_lock:
            with self._lock:
                self._normalize_state_locked()
                if self._state == 'ready' and self._process_alive_locked():
                    return
                if self._start_serial != serial_before:
                    # 等待期间另一次启动已完成：接受它的结果，不重复 spawn。
                    if self._state == 'ready' and self._process_alive_locked():
                        return
                    failure = self._last_start_failure
                    if failure is not None:
                        raise KernelUnavailableError(failure[0], failure[1])
                    if self._closing or self._closed:
                        raise KernelUnavailableError('closing', '原生内核正在关闭')
                    if self._state in ('disabled', 'missing'):
                        raise KernelUnavailableError(
                            self._reason or self._state, self._unavailable_message_locked())
                    return
                self._prepare_spawn_locked()
            self._spawn_and_wait_handshake()

    def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        """发一个请求并等待响应；失败按 3.2 抛 :class:`KernelError` 子类。"""
        if not isinstance(method, str) or not method:
            raise KernelRequestError('bad_request', '方法名必须是非空字符串')
        if not isinstance(params, dict):
            raise KernelRequestError('bad_request', 'params 必须是 JSON 对象')
        self.start()
        deadline = self._clock() + max(0.0, float(timeout))
        background = method in BACKGROUND_METHODS
        if background and not self._acquire_deadline(self._background_inflight, deadline):
            self._note_request_timeout(method)
            raise KernelTimeout('timeout', f'请求 {method} 等待并发槽超时')
        try:
            if not self._acquire_deadline(self._inflight, deadline):
                self._note_request_timeout(method)
                raise KernelTimeout('timeout', f'请求 {method} 等待并发槽超时')
            big = method in BIG_PAYLOAD_METHODS
            try:
                if big and not self._acquire_deadline(self._payload_inflight, deadline):
                    self._note_request_timeout(method)
                    raise KernelTimeout('timeout', f'请求 {method} 等待大负载并发槽超时')
                try:
                    return self._request_inflight(method, params, deadline, big)
                finally:
                    if big:
                        self._payload_inflight.release()
            finally:
                self._inflight.release()
        finally:
            if background:
                self._background_inflight.release()

    def close(self) -> None:
        """优雅关闭内核并强制回收；幂等、线程安全，``closing`` 后不再 spawn。"""
        with self._close_lock:
            with self._lock:
                if self._closed:
                    return
                self._closing = True
                self._reason = 'closing'
                proc = self._process
                was_ready = (
                    proc is not None
                    and proc.poll() is None
                    and self._state in ('ready', 'closing')
                )
                if proc is not None and self._state in ('ready', 'starting'):
                    self._state = 'closing'
                self._state = 'closing' if proc is not None else self._state
            grace_deadline = self._clock() + (SHUTDOWN_TIMEOUT if was_ready else 0.0)
            if proc is not None:
                if was_ready:
                    remaining = max(0.0, grace_deadline - self._clock())
                    self._send_control_request('shutdown', {}, remaining)
                stdin = proc.stdin
                if stdin is not None:
                    try:
                        stdin.close()
                    except (OSError, ValueError):
                        pass
                remaining = max(0.0, grace_deadline - self._clock())
                self._wait_for_exit(proc, remaining)
            with self._lock:
                job = self._job
                self._job = None
                if self._process is proc:
                    self._process = None
                pendings = list(self._pending.values())
                self._pending.clear()
                self._state = 'stopped'
                self._reason = 'closing'
                self._closed = True
                self._clear_hello_locked()
                if not self._hello_succeeded:
                    self._hello_error = self._hello_error or '原生内核正在关闭'
                    self._hello_reason = 'closing'
                    self._hello_event.set()
                reader = self._reader_thread
                stderr_thread = self._stderr_thread
            if proc is not None:
                _kill_process(proc, job)
            for pending in pendings:
                pending.settle(None, KernelUnavailableError('closing', '原生内核正在关闭'))
            for thread in (reader, stderr_thread):
                if thread is not None and thread is not threading.current_thread():
                    thread.join(timeout=2.0)

    @property
    def alive(self) -> bool:
        with self._lock:
            return (
                self._process is not None
                and self._state in ('starting', 'ready')
                and self._process.poll() is None
            )

    def status(self) -> dict[str, Any]:
        """当前状态快照；不启动进程、不抛异常（3.2 字段集）。"""
        with self._lock:
            self._normalize_state_locked()
            return {
                'state': self._state,
                'available': self._available_locked(),
                'reason': self._reason,
                'binary': str(self._binary) if self._binary is not None else None,
                'version': self._version,
                'protocol': self._protocol,
                'protocol_minor': self._protocol_minor,
                'platform': self._platform,
                'methods': list(self._methods) if self._methods is not None else None,
                'features': list(self._features) if self._features is not None else None,
                'capabilities': copy.deepcopy(self._capabilities),
                'restarts': self._restart_count_locked(),
                'last_error': self._last_error,
            }

    # ------------------------------------------------------------------ 状态与重启

    def _available_locked(self) -> bool:
        return self._state in _STATE_AVAILABLE and self._reason != 'closing'

    def _process_alive_locked(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _clear_hello_locked(self) -> None:
        self._hello_payload = None
        self._version = None
        self._protocol = None
        self._protocol_minor = None
        self._platform = None
        self._methods = None
        self._features = None
        self._capabilities = None

    def _prune_restarts_locked(self, now: float) -> None:
        horizon = now - self._restart_window
        self._restarts = [stamp for stamp in self._restarts if stamp > horizon]

    def _restart_count_locked(self) -> int:
        self._prune_restarts_locked(self._clock())
        return len(self._restarts)

    def _normalize_state_locked(self) -> None:
        # 冷却到期后允许再试一次：冷却不复位窗口计数，但发一次尝试的资格。
        if (
            self._state == 'unavailable'
            and self._reason == 'cooldown'
            and self._cooldown_until is not None
            and self._clock() >= self._cooldown_until
        ):
            self._cooldown_until = None
            self._cooldown_allowance = True
            self._state = 'stopped'
            self._reason = None

    def _unavailable_message_locked(self) -> str:
        return {
            'disabled': f'{ENV_VAR}=off，内核已禁用（永不启动）',
            'missing': '定位不到原生内核可执行文件',
            'handshake_failed': '原生内核握手失败',
            'protocol_mismatch': '原生内核协议主版本不匹配',
            'cooldown': '原生内核处于重启冷却中',
            'closing': '原生内核正在关闭',
        }.get(self._reason or '', '原生内核不可用')

    def _prepare_spawn_locked(self) -> None:
        if self._closing or self._closed:
            raise KernelUnavailableError('closing', '原生内核正在关闭')
        if self._state in ('disabled', 'missing'):
            raise KernelUnavailableError(self._reason or self._state, self._unavailable_message_locked())
        now = self._clock()
        if self._cooldown_until is not None and now < self._cooldown_until:
            self._state = 'unavailable'
            self._reason = 'cooldown'
            raise KernelUnavailableError('cooldown', self._unavailable_message_locked())
        if self._cooldown_until is not None:
            self._cooldown_until = None
            self._cooldown_allowance = True
        self._prune_restarts_locked(now)
        if (
            self._spawned_once
            and not self._cooldown_allowance
            and len(self._restarts) >= self._max_restarts
        ):
            self._cooldown_until = now + self._cooldown
            self._state = 'unavailable'
            self._reason = 'cooldown'
            self._last_error = (
                f'重启超过上限（{self._max_restarts} 次 / {self._restart_window:g} 秒窗口），'
                f'冷却 {self._cooldown:g} 秒'
            )
            raise KernelUnavailableError('cooldown', self._last_error)
        argv = (
            list(self._argv)
            if self._argv is not None
            else ([str(self._binary)] if self._binary is not None else [])
        )
        if not argv:
            self._state = 'missing'
            self._reason = 'missing'
            raise KernelUnavailableError('missing', self._unavailable_message_locked())
        self._cooldown_allowance = False
        self._state = 'starting'
        self._reason = None
        self._hello_event.clear()
        self._hello_payload = None
        self._hello_error = None
        self._hello_reason = None
        self._hello_succeeded = False
        self._clear_hello_locked()
        self._spawn_argv = argv

    def _spawn_and_wait_handshake(self) -> None:
        argv = list(self._spawn_argv)
        try:
            proc = self._spawn_process(argv)
        except FileNotFoundError as exc:
            message = f'启动原生内核失败: {exc}'
            with self._lock:
                self._state = 'missing'
                self._reason = 'missing'
                self._last_error = message
                self._start_serial += 1
                self._last_start_failure = ('missing', message)
            raise KernelUnavailableError('missing', message) from exc
        except OSError as exc:
            message = f'启动原生内核失败: {exc}'
            with self._lock:
                self._state = 'unavailable'
                self._reason = 'handshake_failed'
                self._last_error = message
                self._start_serial += 1
                self._last_start_failure = ('handshake_failed', message)
            raise KernelUnavailableError('handshake_failed', message) from exc
        job = _create_job_for_process(proc)
        abort = False
        with self._lock:
            if self._closing or self._closed:
                abort = True
            else:
                self._process = proc
                self._job = job
                if self._spawned_once:
                    self._restarts.append(self._clock())
                else:
                    self._spawned_once = True
                self._reader_thread = threading.Thread(
                    target=self._read_loop, args=(proc,), name='native-kernel-reader', daemon=True)
                self._stderr_thread = threading.Thread(
                    target=self._drain_stderr, args=(proc,), name='native-kernel-stderr', daemon=True)
                self._reader_thread.start()
                self._stderr_thread.start()
        if abort:
            _kill_process(proc, job)
            raise KernelUnavailableError('closing', '原生内核正在关闭')
        if not self._hello_event.wait(self._handshake_timeout):
            self._fail_handshake(
                proc, f'握手超时（{self._handshake_timeout:g} 秒）', 'handshake_failed')
        detached = False
        job_handle: int | None = None
        with self._lock:
            error = self._hello_error
            succeeded = self._hello_succeeded
            reason = self._hello_reason or 'handshake_failed'
            failure_message = error or '握手失败'
            self._start_serial += 1
            if not succeeded:
                self._last_start_failure = (reason, failure_message)
                self._clear_hello_locked()
                if self._process is proc:
                    self._process = None
                    detached = True
                    job_handle = self._job
                    self._job = None
            else:
                self._last_start_failure = None
            closing = self._closing or self._closed
        if not succeeded:
            if detached:
                _kill_process(proc, job_handle)
            if closing:
                raise KernelUnavailableError('closing', '原生内核正在关闭')
            raise KernelUnavailableError(reason, failure_message)

    def _spawn_process(self, argv: list[str]) -> subprocess.Popen[bytes]:
        cwd = tempfile.gettempdir()
        if os.name == 'nt':
            return subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                close_fds=True,
                creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
            )
        return subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            close_fds=True,
            start_new_session=True,
        )

    def _fail_handshake(self, proc: subprocess.Popen[bytes], message: str, reason: str) -> None:
        """握手失败（超时或非法 hello）：转 unavailable、唤醒等待者、终止进程。"""
        with self._lock:
            if self._process is not proc:
                return
            self._state = 'unavailable'
            self._reason = reason
            self._last_error = message
            self._hello_error = message
            self._hello_reason = reason
            self._clear_hello_locked()
            self._hello_event.set()
        _kill_process(proc, None)

    # ------------------------------------------------------------------ 协议读循环

    def _drain_stderr(self, proc: subprocess.Popen[bytes]) -> None:
        stream = proc.stderr
        if stream is None:
            return
        _StderrPump().drain(stream)

    def _wait_for_exit(self, proc: subprocess.Popen[bytes], timeout: float) -> bool:
        """有界等待进程退出；clock/sleep 可注入，另用真实时间设兜底上限防死循环。"""
        if timeout <= 0:
            return proc.poll() is not None
        deadline = self._clock() + timeout
        real_deadline = time.monotonic() + timeout + 1.0
        while proc.poll() is None:
            if self._clock() >= deadline or time.monotonic() >= real_deadline:
                return False
            self._sleep(0.02)
        return True

    def _read_loop(self, proc: subprocess.Popen[bytes]) -> None:
        stream: Any = proc.stdout
        if stream is None:
            self._protocol_violation(proc, '内核 stdout 管道不可用')
            return
        buffer = bytearray()
        fatal = False
        while not fatal:
            try:
                chunk = stream.read1(65536)
            except (OSError, ValueError):
                self._on_stdout_eof(proc)
                return
            if not chunk:
                break
            buffer.extend(chunk)
            while True:
                newline = buffer.find(b'\n')
                if newline < 0:
                    if len(buffer) > MAX_LINE_BYTES:
                        self._protocol_violation(
                            proc, f'内核输出行超过单行上限 {MAX_LINE_BYTES} 字节')
                        fatal = True
                    break
                if newline > MAX_LINE_BYTES:
                    self._protocol_violation(proc, f'内核输出行超过单行上限 {MAX_LINE_BYTES} 字节')
                    fatal = True
                    break
                line = bytes(buffer[:newline])
                del buffer[:newline + 1]
                if not self._handle_line(proc, line):
                    fatal = True
                    break
        if not fatal:
            self._on_stdout_eof(proc)

    def _handle_line(self, proc: subprocess.Popen[bytes], raw: bytes) -> bool:
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError as exc:
            return self._protocol_violation(proc, f'内核输出不是合法 UTF-8: {exc}')
        try:
            message = json.loads(text)
        except json.JSONDecodeError as exc:
            return self._protocol_violation(proc, f'内核输出不是合法 JSON: {exc.msg}')
        if not isinstance(message, dict):
            return self._protocol_violation(proc, '内核输出不是 JSON 对象')
        if 'event' in message:
            event = message.get('event')
            if event == 'hello':
                self._on_hello(proc, message)
                return True
            log.debug('[native-kernel] 忽略未知事件: %r', event)
            return True
        if 'id' not in message:
            return self._protocol_violation(proc, '内核输出既没有 id 也没有 event')
        if self._hello_payload is None and not self._closing and not self._closed:
            self._fail_hello(proc, '首个事件必须是 hello', 'handshake_failed')
            return False
        self._deliver_response(proc, message)
        return True

    def _fail_hello(self, proc: subprocess.Popen[bytes], message: str, reason: str) -> None:
        with self._lock:
            if self._process is not proc or self._hello_payload is not None:
                return
            if self._closing or self._closed:
                return
            self._state = 'unavailable'
            self._reason = reason
            self._last_error = message
            self._hello_error = message
            self._hello_reason = reason
            self._clear_hello_locked()
            self._hello_event.set()

    def _on_hello(self, proc: subprocess.Popen[bytes], payload: dict[str, Any]) -> None:
        with self._lock:
            if self._process is not proc:
                return
            if self._hello_payload is not None:
                log.debug('[native-kernel] 忽略握手完成后的 hello 事件')
                return
            protocol = payload.get('protocol')
            if isinstance(protocol, bool) or not isinstance(protocol, int) or protocol != PROTOCOL_MAJOR:
                self._fail_hello(
                    proc,
                    f'内核协议主版本不匹配: {protocol!r}（期望 {PROTOCOL_MAJOR}）',
                    'protocol_mismatch',
                )
                return
            version = payload.get('version')
            protocol_minor = payload.get('protocol_minor')
            platform_name = payload.get('platform')
            methods = payload.get('methods')
            features = payload.get('features')
            capabilities = payload.get('capabilities')
            valid = (
                isinstance(version, str) and version
                and isinstance(protocol_minor, int) and not isinstance(protocol_minor, bool)
                and protocol_minor >= 0
                and isinstance(platform_name, str) and platform_name
                and isinstance(methods, list) and all(isinstance(item, str) for item in methods)
                and isinstance(features, list) and all(isinstance(item, str) for item in features)
                and isinstance(capabilities, dict)
                and isinstance(capabilities.get('parsers'), dict)
                and isinstance(capabilities.get('decoders'), dict)
            )
            if not valid:
                self._fail_hello(proc, 'hello 字段形状不符合协议 v1', 'handshake_failed')
                return
            if self._closing or self._closed:
                return
            assert isinstance(protocol_minor, int)
            assert isinstance(version, str)
            assert isinstance(platform_name, str)
            assert isinstance(methods, list)
            assert isinstance(features, list)
            self._hello_payload = payload
            self._version = version
            self._protocol = protocol
            self._protocol_minor = protocol_minor
            self._platform = platform_name
            self._methods = [str(item) for item in methods]
            self._features = [str(item) for item in features]
            self._capabilities = copy.deepcopy(capabilities)
            self._hello_succeeded = True
            self._state = 'ready'
            self._reason = None
            self._last_error = None
            self._hello_event.set()

    def _deliver_response(self, proc: subprocess.Popen[bytes], message: dict[str, Any]) -> None:
        req_id = message.get('id')
        if isinstance(req_id, bool) or not isinstance(req_id, int) or req_id <= 0:
            self._protocol_violation(proc, '内核响应 id 不是正整数')
            return
        ok = message.get('ok')
        if not isinstance(ok, bool):
            self._protocol_violation(proc, '内核响应缺少布尔 ok')
            return
        with self._lock:
            if self._process is not proc:
                return
            pending = self._pending.pop(req_id, None)
        if pending is None:
            log.debug('[native-kernel] 丢弃未知 id 的响应: id=%r', req_id)
            return
        if ok:
            if 'result' not in message:
                self._protocol_violation(proc, 'ok:true 响应缺少 result')
                return
            result = message.get('result')
            if result is not None and not isinstance(result, dict):
                self._protocol_violation(proc, 'ok:true 响应的 result 不是对象或 null')
                return
            pending.settle(result, None)
            return
        error = message.get('error')
        if not isinstance(error, dict):
            self._protocol_violation(proc, 'ok:false 响应缺少 error 对象')
            return
        code = error.get('code')
        error_message = error.get('message')
        detail = error.get('detail')
        if (
            not isinstance(code, str) or not code
            or not isinstance(error_message, str)
            or not isinstance(detail, dict)
        ):
            self._protocol_violation(proc, 'error 字段形状不符合协议 v1')
            return
        pending.settle(None, KernelRequestError(code, error_message, detail))

    def _on_stdout_eof(self, proc: subprocess.Popen[bytes]) -> None:
        job: int | None = None
        pendings: list[_Pending] = []
        failure: KernelError | None = None
        pre_hello = False
        with self._lock:
            if self._process is not proc:
                return
            self._process = None
            job = self._job
            self._job = None
            if not self._hello_succeeded:
                message = self._hello_error or '内核在握手完成前退出'
                reason = self._hello_reason or 'handshake_failed'
                self._hello_error = message
                self._hello_reason = reason
                if not (self._closing or self._closed) and not self._hello_event.is_set():
                    self._state = 'unavailable'
                    self._reason = reason
                    self._last_error = message
                self._clear_hello_locked()
                self._hello_event.set()
                pre_hello = True
            else:
                self._clear_hello_locked()
                if self._closing or self._closed:
                    if not self._closed:
                        self._state = 'closing'
                        self._reason = 'closing'
                    pendings = list(self._pending.values())
                    self._pending.clear()
                    failure = KernelUnavailableError('closing', '原生内核正在关闭')
                else:
                    self._state = 'stopped'
                    self._reason = 'crashed'
                    pendings = list(self._pending.values())
                    self._pending.clear()
        if pre_hello:
            _close_job(job)
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                _kill_process(proc, None)
            else:
                _close_pipes(proc)
            return
        try:
            exit_code = proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            exit_code = proc.poll()
        if failure is None:
            with self._lock:
                self._last_error = f'内核进程已退出（退出码 {exit_code}）'
            failure = KernelRequestError('crashed', '内核进程已退出')
        for pending in pendings:
            pending.settle(None, failure)
        _close_job(job)
        _close_pipes(proc)

    def _protocol_violation(self, proc: subprocess.Popen[bytes], message: str) -> bool:
        failure: KernelError
        with self._lock:
            if self._process is not proc:
                return False
            if not self._hello_succeeded:
                handshake = True
                self._process = None
                job = self._job
                self._job = None
                self._state = 'unavailable'
                self._reason = 'handshake_failed'
                self._last_error = f'协议违规: {message}'
                self._hello_error = f'协议违规: {message}'
                self._hello_reason = 'handshake_failed'
                self._clear_hello_locked()
                self._hello_event.set()
                failure = KernelProtocolError('protocol_error', f'协议违规: {message}')
                pendings: list[_Pending] = []
            else:
                handshake = False
                self._process = None
                job = self._job
                self._job = None
                self._state = 'stopped'
                self._reason = 'crashed'
                self._last_error = f'协议违规: {message}'
                self._clear_hello_locked()
                pendings = list(self._pending.values())
                self._pending.clear()
                failure = KernelProtocolError('protocol_error', f'协议违规: {message}')
        for pending in pendings:
            pending.settle(None, failure)
        if handshake:
            self._hello_event.set()
        _kill_process(proc, job)
        return False

    # ------------------------------------------------------------------ 请求发送与超时

    def _next_request_id(self) -> int:
        with self._lock:
            self._next_id += 1
            return self._next_id

    def _acquire_deadline(self, semaphore: threading.BoundedSemaphore, deadline: float) -> bool:
        remaining = deadline - self._clock()
        if remaining <= 0:
            return semaphore.acquire(blocking=False)
        return semaphore.acquire(timeout=remaining)

    def _note_request_timeout(self, method: str) -> None:
        with self._lock:
            self._last_error = f'请求 {method} 超时'
        log.debug('[native-kernel] 请求 %s 超时', method)

    def _encode_request(self, req_id: int, method: str, params: dict[str, Any]) -> bytes:
        payload = {'id': req_id, 'method': method, 'params': params}
        try:
            text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
            encoded = text.encode('utf-8') + b'\n'
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise KernelRequestError('bad_request', f'请求无法编码为 UTF-8 JSON: {exc}') from exc
        if len(encoded) - 1 > MAX_REQUEST_LINE_BYTES:
            raise KernelRequestError(
                'too_large', f'请求行超过上限 {MAX_REQUEST_LINE_BYTES} 字节')
        return encoded

    def _request_inflight(
        self, method: str, params: dict[str, Any], deadline: float, big: bool,
    ) -> Any:
        req_id = self._next_request_id()
        pending = _Pending(big)
        encoded = self._encode_request(req_id, method, params)
        with self._lock:
            if self._state != 'ready' or self._process is None or self._process.poll() is not None:
                raise KernelRequestError('crashed', '内核进程不可用')
            proc = self._process
            self._pending[req_id] = pending
        try:
            with self._write_lock:
                stdin = proc.stdin
                if stdin is None:
                    raise BrokenPipeError('内核 stdin 不可用')
                stdin.write(encoded)
                stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            message = f'写入内核 stdin 失败: {exc}'
            self._handle_process_failure(proc, message, None)
            raise KernelRequestError('crashed', message) from exc
        remaining = deadline - self._clock()
        if remaining <= 0 or not pending.event.wait(remaining):
            self._handle_request_timeout(proc, req_id, pending, method)
            raise KernelTimeout('timeout', f'请求 {method} 超时')
        with self._lock:
            self._pending.pop(req_id, None)
        if pending.error is not None:
            raise pending.error
        return pending.result

    def _send_control_request(
        self, method: str, params: dict[str, Any], timeout: float,
    ) -> bool:
        """发送不经信号量的控制请求（``cancel`` / ``shutdown``）；返回值表示是否收到应答。"""
        req_id = self._next_request_id()
        pending = _Pending(False)
        try:
            encoded = self._encode_request(req_id, method, params)
        except KernelRequestError:
            return False
        with self._lock:
            proc = self._process
            if proc is None or self._state not in ('ready', 'closing'):
                return False
            if proc.poll() is not None:
                return False
            self._pending[req_id] = pending
        try:
            with self._write_lock:
                stdin = proc.stdin
                if stdin is None:
                    raise BrokenPipeError('内核 stdin 不可用')
                stdin.write(encoded)
                stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            with self._lock:
                self._pending.pop(req_id, None)
            return False
        if not pending.event.wait(max(0.0, timeout)):
            with self._lock:
                self._pending.pop(req_id, None)
            return False
        with self._lock:
            self._pending.pop(req_id, None)
        return True

    def _handle_request_timeout(
        self, proc: subprocess.Popen[bytes], req_id: int, pending: _Pending, method: str,
    ) -> None:
        self._note_request_timeout(method)
        if pending.event.is_set():
            with self._lock:
                self._pending.pop(req_id, None)
            return
        with self._lock:
            if self._process is not proc:
                self._pending.pop(req_id, None)
                return
        # 先发 cancel（独立 2 秒超时），等目标 cancelled 或宽限 2 秒；绑定原始进程避免误杀重启后的新进程。
        cancel_ok = self._send_control_request('cancel', {'id': req_id}, CANCEL_TIMEOUT)
        if not cancel_ok:
            with self._lock:
                self._pending.pop(req_id, None)
            self._handle_process_failure(
                proc, f'请求 {method} 超时且 cancel 无响应', None)
            return
        grace_deadline = self._clock() + CANCEL_GRACE
        remaining = grace_deadline - self._clock()
        responded = pending.event.is_set() or pending.event.wait(max(0.0, remaining))
        with self._lock:
            self._pending.pop(req_id, None)
        if not responded:
            self._handle_process_failure(
                proc, f'请求 {method} 超时且取消宽限内无响应', None)

    def _current_process(self) -> subprocess.Popen[bytes] | None:
        with self._lock:
            return self._process

    def _handle_process_failure(
        self, proc: subprocess.Popen[bytes] | None, message: str, failing: _Pending | None,
    ) -> None:
        """协议不可响应、写失败或 EOF 的崩溃语义：失败全部在途、转 stopped/crashed。"""
        if proc is None:
            return
        with self._lock:
            if self._process is not proc:
                return
            self._process = None
            job = self._job
            self._job = None
            if not (self._closing or self._closed):
                self._state = 'stopped'
                self._reason = 'crashed'
            self._last_error = message
            self._clear_hello_locked()
            pendings = list(self._pending.values())
            self._pending.clear()
        if failing is not None:
            failing.settle(None, KernelRequestError('crashed', message))
        for pending in pendings:
            if pending is failing:
                continue
            pending.settle(None, KernelRequestError('crashed', message))
        _kill_process(proc, job)


# ---------------------------------------------------------------------- 单例与开关

_singleton_lock = threading.Lock()
_singleton: KernelProcess | None = None
_singleton_closed = False
_reset_hooks: list[Callable[[], None]] = []


def _register_reset_hook(hook: Callable[[], None]) -> None:
    """登记单例复位/关闭时的清理回调（``media_kernel`` 用它清能力表缓存）。"""
    with _singleton_lock:
        if hook not in _reset_hooks:
            _reset_hooks.append(hook)


def _notify_reset_hooks() -> None:
    with _singleton_lock:
        hooks = list(_reset_hooks)
    for hook in hooks:
        try:
            hook()
        except Exception:
            log.debug('[native-kernel] 复位回调失败', exc_info=True)


def _get_or_create_singleton() -> KernelProcess:
    global _singleton
    with _singleton_lock:
        if _singleton is None:
            _singleton = KernelProcess()
        return _singleton


def get_kernel() -> KernelProcess | None:
    """取共享内核的单例并按需懒启动；禁用、缺失、冷却、关闭后返回 ``None``。"""
    with _singleton_lock:
        if _singleton_closed:
            return None
    process = _get_or_create_singleton()
    status = process.status()
    if status['state'] in ('disabled', 'missing', 'unavailable'):
        return None
    if status['state'] == 'stopped' and status['reason'] == 'closing':
        return None
    if status['state'] == 'closing':
        return None
    try:
        process.start()
    except KernelError:
        return None
    return process


def shutdown_kernel() -> None:
    """壳退出路径调用：关闭共享内核；幂等、线程安全，内部不注册第二个 ``atexit``。"""
    global _singleton_closed
    with _singleton_lock:
        _singleton_closed = True
        process = _singleton
    if process is not None:
        process.close()
    _notify_reset_hooks()


def reset_kernel_for_tests() -> None:
    """复位共享内核单例并重新读取环境变量；关闭旧进程，避免测试间泄漏。"""
    global _singleton, _singleton_closed
    with _singleton_lock:
        process = _singleton
        _singleton = None
        _singleton_closed = False
    if process is not None:
        try:
            process.close()
        except Exception:
            log.debug('[native-kernel] 复位时关闭旧内核失败', exc_info=True)
    _notify_reset_hooks()


def kernel_status(probe: bool = False) -> dict[str, Any]:
    """壳内部诊断用的状态快照；不抛异常，``probe=True`` 才尝试启动。"""
    try:
        with _singleton_lock:
            closed = _singleton_closed
            process = _singleton
        if process is None and not closed:
            process = _get_or_create_singleton()
        if process is None:
            return _closed_status()
        if probe and not closed:
            try:
                process.start()
            except KernelError:
                pass
        return process.status()
    except Exception as exc:  # 诊断入口永不抛异常
        log.debug('[native-kernel] 读取内核状态失败', exc_info=True)
        return {
            'state': 'unavailable',
            'available': False,
            'reason': 'handshake_failed',
            'binary': None,
            'version': None,
            'protocol': None,
            'protocol_minor': None,
            'platform': None,
            'methods': None,
            'features': None,
            'capabilities': None,
            'restarts': 0,
            'last_error': f'读取内核状态失败: {exc}',
        }


def _closed_status() -> dict[str, Any]:
    template = KernelProcess()
    status = template.status()
    status['state'] = 'stopped'
    status['reason'] = 'closing'
    status['available'] = False
    return status


__all__ = [
    'BACKGROUND_METHODS',
    'CANCEL_GRACE',
    'CANCEL_TIMEOUT',
    'ENV_VAR',
    'MAX_LINE_BYTES',
    'MAX_REQUEST_LINE_BYTES',
    'PROTOCOL_MAJOR',
    'RESERVED_INFLIGHT_SLOTS',
    'KernelError',
    'KernelProcess',
    'KernelProtocolError',
    'KernelRequestError',
    'KernelTimeout',
    'KernelUnavailableError',
    'get_kernel',
    'kernel_status',
    'reset_kernel_for_tests',
    'shutdown_kernel',
]
