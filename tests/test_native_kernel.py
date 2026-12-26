"""原生内核协议与进程管理用例：S1 冻结契约 + S3 壳侧进程管理与门面。

S1 用直接子进程 + JSON 行驱动假内核，冻结 v1 契约（7 个请求方法 + `hello` 启动事件、
12 个错误码、结果信封与能力表结构）。S3 起协议级用例改用
`KernelProcess(argv=kernel_env.fake_kernel_argv(...))` 显式注入假内核，覆盖握手、乱序、
并发、超时先取消再终止、崩溃重启单飞、重启上限与冷却、未知 id、非法 JSON、超长行、
stderr 洪泛、关闭时在途失败、状态机（disabled / missing / stopped / unavailable）、
`closing` 后不再拉起、父进程硬退出无残留、能力表懒启动与缓存、路径本地拒绝、平台键
一致性，以及 `media_kernel` 的 `KernelOutcome` 四态映射。

假内核是标准库实现的测试替身（`tests/harness/fake_kernel.py`），不依赖 Rust 产物；
模块级把 `CUBBY_NATIVE_KERNEL` 置为 `off`，每个用例用 `addCleanup` 调
`reset_kernel_for_tests()` 并恢复环境变量。

运行：
    venv/Scripts/python.exe -m unittest tests.test_native_kernel -v
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import media_kernel, native_kernel, native_platform
from shell.backend import paths as paths_module
from shell.backend.native_kernel import (
    KernelProcess,
    KernelProtocolError,
    KernelRequestError,
    KernelTimeout,
    KernelUnavailableError,
)
from tests.harness import fake_kernel, kernel_env

#: 协议 v1.2 的 8 个请求方法；`hello` 是启动事件，不进入 `methods`。
METHODS = [
    'capabilities',
    'parse_audio',
    'probe_video',
    'extract_cover',
    'extract_frame',
    'image_thumbnail',
    'cancel',
    'shutdown',
]
AUDIO_FIELDS = ['title', 'artist', 'album', 'album_artist', 'track', 'duration', 'has_cover']
VIDEO_FIELDS = ['duration', 'width', 'height', 'container', 'video_codec', 'has_embedded_cover']
EMBEDDED_COVER_EXTS = {'.mp3', '.flac', '.m4a', '.mp4', '.aac'}

_PREVIOUS_KERNEL_ENV: str | None = None


def setUpModule() -> None:
    global _PREVIOUS_KERNEL_ENV
    _PREVIOUS_KERNEL_ENV = kernel_env.set_kernel_off()


def tearDownModule() -> None:
    kernel_env.restore_kernel_env(_PREVIOUS_KERNEL_ENV)


class FakeKernelSession:
    """直接子进程驱动假内核：写入 JSON 行、按行读响应，stderr 由独立线程排空。

    这是 S1 的夹具；S3 的 `KernelProcess` 落地后，协议级测试改用
    `KernelProcess(argv=kernel_env.fake_kernel_argv(...))` 的显式注入。
    """

    def __init__(self, *args: str) -> None:
        self._process = subprocess.Popen(
            kernel_env.fake_kernel_argv(*args),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._stderr_chunks: list[bytes] = []
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        assert self._process.stdout is not None
        while True:
            line = self._process.stdout.readline()
            if not line:
                self._lines.put(None)
                return
            self._lines.put(line)

    def _drain_stderr(self) -> None:
        assert self._process.stderr is not None
        while True:
            chunk = self._process.stderr.read(65536)
            if not chunk:
                return
            self._stderr_chunks.append(chunk)

    def stderr_bytes(self) -> bytes:
        return b''.join(self._stderr_chunks)

    def send(self, request: dict) -> None:
        assert self._process.stdin is not None
        line = json.dumps(request, ensure_ascii=False) + '\n'
        self._process.stdin.write(line.encode('utf-8'))
        self._process.stdin.flush()

    def read_line_or_eof(self, timeout: float = 10.0) -> bytes | None:
        try:
            return self._lines.get(timeout=timeout)
        except queue.Empty as exc:
            raise AssertionError(f'等待假内核响应超时（{timeout}s）') from exc

    def read_line(self, timeout: float = 10.0) -> bytes:
        line = self.read_line_or_eof(timeout)
        if line is None:
            raise AssertionError('假内核在响应前就关闭了 stdout')
        return line

    def read_message(self, timeout: float = 10.0) -> dict:
        message = json.loads(self.read_line(timeout).decode('utf-8'))
        if not isinstance(message, dict):
            raise AssertionError(f'假内核响应不是 JSON 对象：{message!r}')
        return message

    def request(self, req_id: int, method: str, params: dict | None = None) -> dict:
        self.send({'id': req_id, 'method': method, 'params': params or {}})
        return self.read_message()

    def wait_exit(self, timeout: float = 5.0) -> int | None:
        try:
            return self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def close(self) -> None:
        if self._process.stdin is not None:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        if self._process.poll() is None:
            self._process.kill()
        try:
            self._process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        self._stdout_thread.join(timeout=2)
        self._stderr_thread.join(timeout=2)
        for stream in (self._process.stdout, self._process.stderr):
            if stream is not None:
                stream.close()


class NativeKernelProtocolTests(unittest.TestCase):
    """S1 骨架：只验证冻结的 v1 契约能被真实子进程往返。"""

    def _session(self, *args: str) -> FakeKernelSession:
        session = FakeKernelSession(*args)
        self.addCleanup(session.close)
        return session

    def _temp_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix='native-kernel-test-')
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name).resolve()

    def _sample(self, root: Path, name: str, payload: bytes = b'fake media') -> Path:
        path = root / name
        path.write_bytes(payload)
        return path

    def test_hello_is_first_line_and_lists_frozen_contract(self) -> None:
        session = self._session()
        hello = session.read_message()
        self.assertNotIn('id', hello)
        self.assertEqual(hello['event'], 'hello')
        self.assertEqual(hello['protocol'], 1)
        self.assertEqual(hello['protocol_minor'], 2)
        self.assertRegex(hello['version'], r'^\d+\.\d+\.\d+$')
        self.assertIsInstance(hello['platform'], str)
        self.assertTrue(hello['platform'])
        self.assertEqual(hello['methods'], METHODS)
        self.assertNotIn('hello', hello['methods'])
        self.assertLessEqual({'base64_payload_v1', 'cancel_v1'}, set(hello['features']))
        caps = hello['capabilities']
        self.assertEqual(set(caps), {'parsers', 'decoders'})
        parsers = caps['parsers']
        self.assertEqual(set(parsers), {'audio', 'video', 'embedded_cover'})
        audio_exts = [entry['ext'] for entry in parsers['audio']]
        self.assertEqual(set(audio_exts), {'.mp3', '.flac', '.wav', '.aac', '.ogg', '.wma', '.m4a', '.opus', '.ape', '.wv'})
        self.assertEqual(len(audio_exts), 10)
        for entry in parsers['audio']:
            self.assertEqual(entry['fields'], AUDIO_FIELDS)
        video_exts = [entry['ext'] for entry in parsers['video']]
        self.assertEqual(set(video_exts), {'.mp4', '.mkv', '.webm', '.avi', '.mov', '.flv', '.wmv'})
        self.assertEqual(len(video_exts), 7)
        for entry in parsers['video']:
            self.assertEqual(entry['fields'], VIDEO_FIELDS)
        self.assertEqual(set(parsers['embedded_cover']), EMBEDDED_COVER_EXTS)
        self.assertEqual(len(parsers['embedded_cover']), 5)
        self.assertEqual(caps['decoders'], {'video_frame': []})

    def test_capabilities_method_matches_hello_without_event(self) -> None:
        session = self._session()
        hello = session.read_message()
        response = session.request(1, 'capabilities', {})
        self.assertEqual(response['id'], 1)
        self.assertIs(response['ok'], True)
        result = response['result']
        self.assertNotIn('event', result)
        self.assertEqual(result, {key: value for key, value in hello.items() if key != 'event'})

    def test_parse_audio_roundtrip(self) -> None:
        session = self._session()
        session.read_message()
        sample = self._sample(self._temp_dir(), '样本.mp3')
        response = session.request(1, 'parse_audio', {'path': str(sample)})
        self.assertEqual(response['id'], 1)
        self.assertIs(response['ok'], True)
        result = response['result']
        self.assertEqual(set(result), {'format', *AUDIO_FIELDS})
        self.assertEqual(result['format'], 'mp3')
        self.assertEqual(result['title'], '样本')
        self.assertIsInstance(result['artist'], str)
        self.assertIsInstance(result['track'], int)
        self.assertIsInstance(result['duration'], float)
        self.assertIs(result['has_cover'], True)
        self.assertIsNone(result['album_artist'])

    def test_extract_frame_returns_full_envelope(self) -> None:
        session = self._session()
        session.read_message()
        video = self._sample(self._temp_dir(), 'clip.mp4')
        response = session.request(
            2, 'extract_frame',
            {'path': str(video), 'seeks': [2.5, 10.0], 'max_width': 320, 'quality': 3})
        self.assertIs(response['ok'], True)
        result = response['result']
        self.assertEqual(set(result), {'data_b64', 'mime', 'width', 'height', 'seek', 'decoder'})
        self.assertGreaterEqual(len(base64.b64decode(result['data_b64'])), 4)
        self.assertTrue(result['mime'].startswith('image/'))
        self.assertEqual(result['width'], 320)
        self.assertGreater(result['height'], 0)
        self.assertEqual(result['seek'], 2.5)
        self.assertIsInstance(result['decoder'], str)
        self.assertTrue(result['decoder'])

    def test_error_envelope_freezes_codes(self) -> None:
        session = self._session()
        session.read_message()
        root = self._temp_dir()
        cases = [
            (1, 'ping', {}, 'unknown_method'),
            (2, 'parse_audio', {'path': 'relative/a.mp3'}, 'bad_request'),
            (3, 'parse_audio', {'path': str(root / 'missing.mp3')}, 'not_found'),
        ]
        for req_id, method, params, code in cases:
            with self.subTest(code=code):
                response = session.request(req_id, method, params)
                self.assertEqual(response['id'], req_id)
                self.assertIs(response['ok'], False)
                self.assertNotIn('result', response)
                error = response['error']
                self.assertEqual(set(error), {'code', 'message', 'detail'})
                self.assertEqual(error['code'], code)
                self.assertIsInstance(error['message'], str)
                self.assertTrue(error['message'])
                self.assertIsInstance(error['detail'], dict)

    def test_shutdown_replies_then_exits_with_eof(self) -> None:
        session = self._session()
        session.read_message()
        response = session.request(7, 'shutdown', {})
        self.assertEqual(response['id'], 7)
        self.assertIs(response['ok'], True)
        self.assertEqual(response['result'], {})
        self.assertEqual(session.wait_exit(timeout=5.0), 0)
        self.assertIsNone(session.read_line_or_eof(timeout=5.0))


class _RaisingKernel:
    """让 ``request`` 直接抛指定异常的门面替身，用来验证 ``KernelOutcome`` 映射。"""

    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.calls: list[tuple[str, dict, float]] = []

    def request(self, method: str, params: dict, timeout: float) -> object:
        self.calls.append((method, params, timeout))
        raise self._error


def _pid_alive(pid: int) -> bool:
    """进程是否仍存在（Linux 上把僵尸视为已退出，避免忽略回收延迟）。"""
    if os.name == 'nt':
        import ctypes

        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    if os.path.isdir('/proc'):
        try:
            stat = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8', errors='replace')
        except OSError:
            return False
        rparen = stat.rfind(')')
        if rparen == -1:
            return True
        return stat[rparen + 2:rparen + 3] != 'Z'
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


_HARD_EXIT_SCRIPT = """
import os
import sys

sys.path.insert(0, sys.argv[1])
from shell.backend.native_kernel import KernelProcess
from tests.harness.kernel_env import fake_kernel_argv

process = KernelProcess(argv=fake_kernel_argv())
process.start()
print(process._process.pid, flush=True)
os._exit(0)
"""


class _NativeKernelTestBase(unittest.TestCase):
    """注入假内核的公共夹具：默认 off、每个用例后复位单例并恢复环境。"""

    def setUp(self) -> None:
        native_kernel.reset_kernel_for_tests()
        self.addCleanup(native_kernel.reset_kernel_for_tests)

    def _temp_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix='native-kernel-test-')
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name).resolve()

    def _sample(self, root: Path, name: str, payload: bytes = b'fake media') -> Path:
        path = root / name
        path.write_bytes(payload)
        return path

    def _process(self, *args: str, **kwargs: object) -> KernelProcess:
        process = KernelProcess(argv=kernel_env.fake_kernel_argv(*args), **kwargs)
        self.addCleanup(process.close)
        return process

    def _set_kernel_env(self, value: str | None) -> None:
        previous = os.environ.get(native_kernel.ENV_VAR)

        def restore() -> None:
            if previous is None:
                os.environ.pop(native_kernel.ENV_VAR, None)
            else:
                os.environ[native_kernel.ENV_VAR] = previous

        if value is None:
            os.environ.pop(native_kernel.ENV_VAR, None)
        else:
            os.environ[native_kernel.ENV_VAR] = value
        self.addCleanup(restore)
        native_kernel.reset_kernel_for_tests()

    def _temp_binary_file(self, name: str = 'cubby-kernel-fake') -> Path:
        path = self._temp_dir() / name
        path.write_bytes(b'not-a-real-binary')
        try:
            path.chmod(0o755)
        except OSError:
            pass
        return path

    def _install_singleton(self, process: KernelProcess) -> None:
        native_kernel.reset_kernel_for_tests()
        native_kernel._singleton = process
        self.addCleanup(native_kernel.reset_kernel_for_tests)

    @contextlib.contextmanager
    def _patched_kernel(self, *args: str):
        process = self._process(*args)
        with mock.patch.object(native_kernel, 'get_kernel', return_value=process):
            yield process


class KernelProcessTests(_NativeKernelTestBase):
    """S3：KernelProcess 的启动、协议读写、超时取消、重启、状态与关闭。"""

    def test_hello_and_normal_request(self) -> None:
        process = self._process()
        before = process.status()
        self.assertEqual(before['state'], 'stopped')
        self.assertIsNone(before['reason'])
        self.assertTrue(before['available'])
        self.assertFalse(process.alive)
        process.start()
        status = process.status()
        self.assertEqual(status['state'], 'ready')
        self.assertTrue(status['available'])
        self.assertIsNone(status['reason'])
        self.assertEqual(status['version'], '0.1.0')
        self.assertEqual(status['protocol'], 1)
        self.assertEqual(status['protocol_minor'], 2)
        self.assertEqual(status['platform'], fake_kernel.platform_key())
        self.assertEqual(status['methods'], METHODS)
        self.assertLessEqual({'base64_payload_v1', 'cancel_v1'}, set(status['features']))
        self.assertEqual(
            status['capabilities'],
            fake_kernel.build_capabilities(fake_kernel.platform_key())['capabilities'],
        )
        self.assertEqual(status['restarts'], 0)
        self.assertIsNone(status['last_error'])
        self.assertTrue(process.alive)
        sample = self._sample(self._temp_dir(), 'sample.mp3')
        result = process.request('parse_audio', {'path': str(sample)}, 5.0)
        self.assertEqual(result['title'], 'sample')
        self.assertEqual(result['format'], 'mp3')
        self.assertEqual(result['has_cover'], True)

    def test_out_of_order_responses_match_ids(self) -> None:
        process = self._process('--mode', 'reorder')
        process.start()
        root = self._temp_dir()
        paths = {'a': self._sample(root, 'a.mp3'), 'b': self._sample(root, 'b.mp3')}
        barrier = threading.Barrier(2)
        results: dict[str, dict] = {}
        errors: list[BaseException] = []

        def worker(name: str) -> None:
            try:
                barrier.wait(timeout=5.0)
                results[name] = process.request('parse_audio', {'path': str(paths[name])}, 5.0)
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(name,)) for name in ('a', 'b')]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10.0)
        self.assertFalse(errors, f'乱序响应线程失败: {errors!r}')
        self.assertEqual(results['a']['title'], 'a')
        self.assertEqual(results['b']['title'], 'b')

    def test_concurrent_short_request_not_blocked_by_frame(self) -> None:
        process = self._process('--mode', 'concurrent', '--delay-method', 'extract_frame', '0.5')
        process.start()
        root = self._temp_dir()
        video = self._sample(root, 'clip.mp4')
        audio = self._sample(root, 'a.mp3')
        frame_result: list[dict] = []
        frame_error: list[BaseException] = []

        def frame_worker() -> None:
            try:
                frame_result.append(process.request(
                    'extract_frame', {'path': str(video), 'seeks': [1.0]}, 5.0))
            except BaseException as exc:
                frame_error.append(exc)

        frame_thread = threading.Thread(target=frame_worker)
        frame_thread.start()
        time.sleep(0.15)
        started = time.monotonic()
        audio_result = process.request('parse_audio', {'path': str(audio)}, 5.0)
        elapsed = time.monotonic() - started
        frame_thread.join(timeout=10.0)
        self.assertFalse(frame_error, f'抽帧线程失败: {frame_error!r}')
        self.assertEqual(audio_result['title'], 'a')
        self.assertEqual(frame_result[0]['decoder'], fake_kernel.FAKE_DECODER)
        self.assertLess(elapsed, 0.35, f'短请求被抽帧阻塞了 {elapsed:.3f}s')

    def test_timeout_sends_cancel_and_keeps_responsive_process(self) -> None:
        process = self._process('--mode', 'cancel_ok', '--delay-method', 'parse_audio', '1.0')
        process.start()
        sample = self._sample(self._temp_dir(), 'slow.mp3')
        with self.assertRaises(KernelTimeout):
            process.request('parse_audio', {'path': str(sample)}, 0.2)
        status = process.status()
        self.assertEqual(status['state'], 'ready')
        self.assertTrue(process.alive)
        self.assertEqual(status['restarts'], 0)
        result = process.request('capabilities', {}, 2.0)
        self.assertEqual(result['protocol'], 1)

    def test_timeout_terminates_unresponsive_process(self) -> None:
        process = self._process('--mode', 'hang')
        process.start()
        sample = self._sample(self._temp_dir(), 'slow.mp3')
        started = time.monotonic()
        with self.assertRaises(KernelTimeout):
            process.request('parse_audio', {'path': str(sample)}, 0.2)
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 2.0, '取消请求应有独立 2 秒超时')
        self.assertLess(elapsed, 8.0)
        status = process.status()
        self.assertEqual(status['state'], 'stopped')
        self.assertEqual(status['reason'], 'crashed')
        self.assertTrue(status['available'])
        self.assertFalse(process.alive)
        self.assertIn('cancel', status['last_error'] or '')

    def test_protocol_mismatch_is_unavailable(self) -> None:
        process = self._process('--mode', 'protocol_mismatch')
        with self.assertRaises(KernelUnavailableError) as ctx:
            process.start()
        self.assertEqual(ctx.exception.code, 'protocol_mismatch')
        status = process.status()
        self.assertEqual(status['state'], 'unavailable')
        self.assertEqual(status['reason'], 'protocol_mismatch')
        self.assertFalse(status['available'])
        self.assertFalse(process.alive)
        self.assertIsNotNone(status['last_error'])

    def test_handshake_timeout_is_unavailable(self) -> None:
        process = KernelProcess(
            argv=[sys.executable, '-u', '-c', 'import time; time.sleep(10)'],
            handshake_timeout=0.2,
        )
        self.addCleanup(process.close)
        started = time.monotonic()
        with self.assertRaises(KernelUnavailableError) as ctx:
            process.start()
        elapsed = time.monotonic() - started
        self.assertEqual(ctx.exception.code, 'handshake_failed')
        self.assertGreaterEqual(elapsed, 0.15)
        self.assertLess(elapsed, 5.0)
        status = process.status()
        self.assertEqual(status['state'], 'unavailable')
        self.assertEqual(status['reason'], 'handshake_failed')
        self.assertFalse(status['available'])
        self.assertFalse(process.alive)
        self.assertIn('握手超时', status['last_error'] or '')
        started = time.monotonic()
        process.close()
        self.assertLess(time.monotonic() - started, 5.0)

    def test_crash_fails_inflight_request(self) -> None:
        process = self._process('--mode', 'crash')
        process.start()
        sample = self._sample(self._temp_dir(), 'a.mp3')
        with self.assertRaises(KernelRequestError) as ctx:
            process.request('parse_audio', {'path': str(sample)}, 2.0)
        self.assertEqual(ctx.exception.code, 'crashed')
        status = process.status()
        self.assertEqual(status['state'], 'stopped')
        self.assertEqual(status['reason'], 'crashed')
        self.assertTrue(status['available'])
        self.assertFalse(process.alive)
        self.assertEqual(status['restarts'], 0)
        self.assertIsNotNone(status['last_error'])

    def test_restart_is_single_flight(self) -> None:
        process = self._process('--mode', 'crash')
        process.start()
        sample = self._sample(self._temp_dir(), 'a.mp3')
        with self.assertRaises(KernelRequestError):
            process.request('parse_audio', {'path': str(sample)}, 2.0)
        self.assertEqual(process.status()['state'], 'stopped')
        barrier = threading.Barrier(4)
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                barrier.wait(timeout=5.0)
                process.start()
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10.0)
        self.assertFalse(errors, f'并发重启线程失败: {errors!r}')
        status = process.status()
        self.assertEqual(status['state'], 'ready')
        self.assertEqual(status['restarts'], 1)
        self.assertTrue(process.alive)

    def test_restart_limit_cooldown_and_probe(self) -> None:
        now = [100.0]
        process = self._process(
            '--mode', 'crash',
            handshake_timeout=1.0,
            restart_window=60.0,
            max_restarts=2,
            cooldown=30.0,
            clock=lambda: now[0],
            sleep=lambda _seconds: None,
        )
        self._install_singleton(process)
        sample = self._sample(self._temp_dir(), 'a.mp3')
        status = native_kernel.kernel_status(probe=True)
        self.assertEqual(status['state'], 'ready')
        self.assertEqual(status['restarts'], 0)

        def crash() -> None:
            with self.assertRaises(KernelRequestError):
                process.request('parse_audio', {'path': str(sample)}, 1.0)

        crash()
        process.start()
        crash()
        process.start()
        crash()
        self.assertEqual(process.status()['restarts'], 2)

        status = native_kernel.kernel_status(probe=True)
        self.assertEqual(status['state'], 'unavailable')
        self.assertEqual(status['reason'], 'cooldown')
        self.assertFalse(status['available'])
        self.assertEqual(status['restarts'], 2)
        self.assertFalse(process.alive)
        with self.assertRaises(KernelUnavailableError) as ctx:
            process.start()
        self.assertEqual(ctx.exception.code, 'cooldown')

        now[0] += 29.0
        status = native_kernel.kernel_status(probe=True)
        self.assertEqual(status['state'], 'unavailable')
        self.assertEqual(status['reason'], 'cooldown')
        self.assertEqual(status['restarts'], 2)
        self.assertFalse(process.alive)

        now[0] += 2.0
        status = native_kernel.kernel_status(probe=True)
        self.assertEqual(status['state'], 'ready')
        self.assertEqual(status['restarts'], 3)
        self.assertTrue(process.alive)

        crash()
        status = native_kernel.kernel_status(probe=True)
        self.assertEqual(status['state'], 'unavailable')
        self.assertEqual(status['reason'], 'cooldown')
        self.assertEqual(status['restarts'], 3)
        self.assertFalse(process.alive)

    def test_unknown_id_response_is_discarded(self) -> None:
        process = self._process('--mode', 'unknown_id')
        process.start()
        sample = self._sample(self._temp_dir(), 'a.mp3')
        with self.assertRaises(KernelTimeout):
            process.request('parse_audio', {'path': str(sample)}, 0.2)
        status = process.status()
        self.assertEqual(status['state'], 'stopped')
        self.assertEqual(status['reason'], 'crashed')
        self.assertIsNotNone(status['last_error'])
        self.assertFalse(process.alive)

    def test_bad_json_is_protocol_violation(self) -> None:
        process = self._process('--mode', 'bad_json')
        process.start()
        sample = self._sample(self._temp_dir(), 'a.mp3')
        with self.assertRaises(KernelProtocolError) as ctx:
            process.request('parse_audio', {'path': str(sample)}, 5.0)
        self.assertEqual(ctx.exception.code, 'protocol_error')
        status = process.status()
        self.assertEqual(status['state'], 'stopped')
        self.assertEqual(status['reason'], 'crashed')
        self.assertTrue(status['available'])
        self.assertFalse(process.alive)
        self.assertIn('协议违规', status['last_error'] or '')

    def test_oversize_line_is_protocol_violation(self) -> None:
        process = self._process('--mode', 'oversize')
        process.start()
        sample = self._sample(self._temp_dir(), 'a.mp3')
        with self.assertRaises(KernelProtocolError):
            process.request('parse_audio', {'path': str(sample)}, 20.0)
        status = process.status()
        self.assertEqual(status['state'], 'stopped')
        self.assertEqual(status['reason'], 'crashed')
        self.assertFalse(process.alive)
        self.assertIn('协议违规', status['last_error'] or '')

    def test_big_payload_concurrency_is_limited_to_two(self) -> None:
        process = self._process(
            '--mode', 'concurrent',
            '--delay-method', 'extract_cover', '0.4',
            '--cover-data',
        )
        process.start()
        sample = self._sample(self._temp_dir(), 'cover.mp3')
        barrier = threading.Barrier(4)
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                barrier.wait(timeout=5.0)
                process.request('extract_cover', {'path': str(sample)}, 8.0)
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(process._pending) < 2:
            time.sleep(0.01)
        self.assertEqual(len(process._pending), 2, '应有两个大负载请求在途')
        time.sleep(0.2)
        self.assertEqual(len(process._pending), 2, '大负载在途请求数超过 2')
        for thread in threads:
            thread.join(timeout=10.0)
        self.assertFalse(errors, f'大负载并发线程失败: {errors!r}')

    def test_thumbnail_burst_leaves_room_for_extract_frame(self) -> None:
        process = self._process(
            '--mode', 'concurrent',
            '--delay-method', 'image_thumbnail', '0.8',
            '--delay-method', 'extract_frame', '0.05',
        )
        process.start()
        root = self._temp_dir()
        image = self._sample(root, 'photo.png')
        video = self._sample(root, 'clip.mp4')
        barrier = threading.Barrier(9)
        errors: list[BaseException] = []

        def thumbnail_worker() -> None:
            try:
                barrier.wait(timeout=5.0)
                process.request(
                    'image_thumbnail', {'path': str(image), 'max_size': 300}, 5.0)
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=thumbnail_worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=5.0)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(process._pending) < 6:
            time.sleep(0.01)
        self.assertEqual(len(process._pending), 6, '默认 8 槽下后台缩略图应只占 6 槽')
        time.sleep(0.1)
        self.assertEqual(len(process._pending), 6, '后台缩略图超过预留后的上限')
        started = time.monotonic()
        frame = process.request(
            'extract_frame', {'path': str(video), 'seeks': [1.0]}, 3.0)
        elapsed = time.monotonic() - started
        self.assertEqual(frame['decoder'], fake_kernel.FAKE_DECODER)
        self.assertLess(elapsed, 0.4, f'extract_frame 被缩略图阻塞了 {elapsed:.3f}s')
        for thread in threads:
            thread.join(timeout=10.0)
        self.assertFalse(errors, f'缩略图并发线程失败: {errors!r}')

    def test_stderr_flood_is_drained(self) -> None:
        process = self._process('--mode', 'stderr_flood')
        process.start()
        sample = self._sample(self._temp_dir(), 'a.mp3')
        result = process.request('parse_audio', {'path': str(sample)}, 10.0)
        self.assertEqual(result['title'], 'a')
        time.sleep(0.3)
        self.assertEqual(process.request('capabilities', {}, 5.0)['protocol'], 1)
        started = time.monotonic()
        process.close()
        self.assertLess(time.monotonic() - started, 6.0)
        self.assertFalse(process.alive)

    def test_close_fails_inflight_request_and_stops_process(self) -> None:
        process = self._process(
            '--mode', 'shutdown_inflight', '--delay-method', 'parse_audio', '5.0')
        process.start()
        sample = self._sample(self._temp_dir(), 'slow.mp3')
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                process.request('parse_audio', {'path': str(sample)}, 10.0)
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        time.sleep(0.2)
        started = time.monotonic()
        process.close()
        thread.join(timeout=6.0)
        self.assertFalse(thread.is_alive(), '关闭后仍有在途请求悬挂')
        self.assertLess(time.monotonic() - started, 6.0)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], (KernelRequestError, KernelUnavailableError))
        process.close()
        status = process.status()
        self.assertEqual(status['state'], 'stopped')
        self.assertEqual(status['reason'], 'closing')
        self.assertFalse(status['available'])
        self.assertFalse(process.alive)

    def test_closing_prevents_later_spawn(self) -> None:
        process = self._process()
        process.start()
        process.close()
        process.close()
        status = process.status()
        self.assertEqual(status['state'], 'stopped')
        self.assertEqual(status['reason'], 'closing')
        self.assertFalse(status['available'])
        self.assertFalse(process.alive)
        with mock.patch.object(native_kernel.subprocess, 'Popen') as popen:
            with self.assertRaises(KernelUnavailableError) as ctx:
                process.start()
            self.assertEqual(ctx.exception.code, 'closing')
            popen.assert_not_called()

    def test_parent_hard_exit_leaves_no_child(self) -> None:
        completed = subprocess.run(
            [sys.executable, '-c', _HARD_EXIT_SCRIPT, str(PROJECT_ROOT)],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=60,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        pid_text = completed.stdout.strip().splitlines()[-1]
        child_pid = int(pid_text)
        deadline = time.monotonic() + 8.0
        while _pid_alive(child_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(_pid_alive(child_pid), f'父进程硬退出后内核 PID {child_pid} 仍存活')

    def test_pre_hello_exit_reaps_process_and_closes_pipes(self) -> None:
        process = KernelProcess(
            argv=[sys.executable, '-c', 'import sys; sys.exit(1)'],
            handshake_timeout=2.0,
        )
        self.addCleanup(process.close)
        with self.assertRaises(KernelUnavailableError) as ctx:
            process.start()
        self.assertEqual(ctx.exception.code, 'handshake_failed')
        reader = process._reader_thread
        if reader is not None:
            reader.join(timeout=2.0)
        status = process.status()
        self.assertEqual(status['state'], 'unavailable')
        self.assertEqual(status['reason'], 'handshake_failed')
        self.assertFalse(process.alive)

    def test_timeout_bound_to_original_process_does_not_kill_restarted_process(self) -> None:
        process = self._process()
        process.start()
        new_proc = process._process
        self.assertIsNotNone(new_proc)
        stale_proc = mock.MagicMock(spec=subprocess.Popen)
        pending = native_kernel._Pending(False)
        with mock.patch.object(process, '_handle_process_failure') as fail_mock:
            process._handle_request_timeout(stale_proc, 999, pending, 'parse_audio')
            fail_mock.assert_not_called()
        self.assertIs(process._process, new_proc)
        self.assertTrue(process.alive)

        # 即便 cancel 在发送期间进程被替换，失败处理也只传原 proc，不误杀新进程
        process._process = stale_proc
        with mock.patch.object(process, '_send_control_request', side_effect=lambda *a, **k: (
            setattr(process, '_process', new_proc) or False
        )):
            process._handle_request_timeout(stale_proc, 1000, pending, 'parse_audio')
        self.assertIs(process._process, new_proc)
        self.assertTrue(process.alive)
        self.assertEqual(process.request('capabilities', {}, 2.0)['protocol'], 1)


class KernelStateAndMediaTests(_NativeKernelTestBase):
    """S3：单例状态机、开关、路径本地拒绝、能力表缓存与 media_kernel 映射。"""

    def test_off_is_disabled_and_does_not_spawn(self) -> None:
        self._set_kernel_env('off')
        sample = self._sample(self._temp_dir(), 'a.mp3')
        with mock.patch.object(native_kernel.subprocess, 'Popen') as popen:
            status = native_kernel.kernel_status(probe=True)
            self.assertEqual(status['state'], 'disabled')
            self.assertEqual(status['reason'], 'disabled')
            self.assertFalse(status['available'])
            self.assertIsNone(native_kernel.get_kernel())
            self.assertEqual(media_kernel.status(probe=True)['state'], 'disabled')
            caps = media_kernel.capabilities()
            self.assertEqual(caps.status, 'unavailable')
            self.assertIsNone(caps.value)
            self.assertEqual(caps.error_code, 'disabled')
            parsed = media_kernel.parse_audio(sample)
            self.assertEqual(parsed.status, 'unavailable')
            self.assertEqual(parsed.error_code, 'disabled')
            popen.assert_not_called()

    def test_missing_binary_is_missing_and_does_not_spawn(self) -> None:
        missing = str(self._temp_dir() / 'does-not-exist' / 'cubby-kernel.exe')
        self._set_kernel_env(missing)
        sample = self._sample(self._temp_dir(), 'a.mp3')
        with mock.patch.object(native_kernel.subprocess, 'Popen') as popen:
            status = native_kernel.kernel_status(probe=True)
            self.assertEqual(status['state'], 'missing')
            self.assertEqual(status['reason'], 'missing')
            self.assertFalse(status['available'])
            self.assertIsNone(status['binary'])
            self.assertIsNone(native_kernel.get_kernel())
            caps = media_kernel.capabilities()
            self.assertEqual(caps.status, 'unavailable')
            self.assertEqual(caps.error_code, 'missing')
            self.assertEqual(media_kernel.parse_audio(sample).status, 'unavailable')
            popen.assert_not_called()

    def test_stopped_binary_reports_available_without_spawning(self) -> None:
        binary = self._temp_binary_file()
        self._set_kernel_env(str(binary))
        with mock.patch.object(native_kernel.subprocess, 'Popen') as popen:
            status = native_kernel.kernel_status(probe=False)
            self.assertEqual(status['state'], 'stopped')
            self.assertIsNone(status['reason'])
            self.assertTrue(status['available'])
            self.assertEqual(status['binary'], str(binary))
            self.assertIsNone(status['capabilities'])
            self.assertEqual(media_kernel.status(probe=False)['state'], 'stopped')
            popen.assert_not_called()

    def test_kernel_status_probe_starts_and_shutdown_blocks_later_spawn(self) -> None:
        process = self._process()
        self._install_singleton(process)
        status = native_kernel.kernel_status(probe=False)
        self.assertEqual(status['state'], 'stopped')
        self.assertIsNone(status['reason'])
        self.assertTrue(status['available'])
        self.assertFalse(process.alive)
        status = native_kernel.kernel_status(probe=True)
        self.assertEqual(status['state'], 'ready')
        self.assertTrue(status['available'])
        self.assertTrue(process.alive)
        self.assertEqual(status['restarts'], 0)

        binary = self._temp_binary_file('shutdown-kernel-fake')
        self._set_kernel_env(str(binary))
        with mock.patch.object(native_kernel.subprocess, 'Popen') as popen:
            native_kernel.shutdown_kernel()
            self.assertIsNone(native_kernel.get_kernel())
            status = native_kernel.kernel_status(probe=True)
            self.assertEqual(status['state'], 'stopped')
            self.assertEqual(status['reason'], 'closing')
            self.assertFalse(status['available'])
            popen.assert_not_called()

    def test_paths_rejected_locally_without_kernel_call(self) -> None:
        root = self._temp_dir()
        bad_paths = [
            Path('relative/a.mp3'),
            Path(''),
            Path(str(root / 'a.mp3') + '\x00suffix'),
            Path(str(root) + os.sep + 'bad\ud800.mp3'),
        ]
        calls = [
            ('parse_audio', lambda path: media_kernel.parse_audio(path)),
            ('probe_video', lambda path: media_kernel.probe_video(path)),
            ('extract_audio_cover', lambda path: media_kernel.extract_audio_cover(path)),
            ('extract_frame', lambda path: media_kernel.extract_frame(path, [1.0])),
            ('image_thumbnail', lambda path: media_kernel.image_thumbnail(path)),
        ]
        with mock.patch.object(native_kernel, 'get_kernel', side_effect=AssertionError('不应调用内核')):
            for method, call in calls:
                for path in bad_paths:
                    with self.subTest(method=method, path=repr(str(path))):
                        outcome = call(path)
                        self.assertEqual(outcome.status, 'failed')
                        self.assertIsNone(outcome.value)
                        self.assertEqual(outcome.error_code, 'bad_request')
        with self.assertRaises(TypeError):
            media_kernel.parse_audio(123)  # type: ignore[arg-type]

    def test_capabilities_starts_lazily_and_is_cached(self) -> None:
        binary = self._temp_binary_file()
        self._set_kernel_env(str(binary))
        process = self._process()
        with mock.patch.object(native_kernel, 'get_kernel', return_value=process) as get_spy, \
             mock.patch.object(process, 'request', wraps=process.request) as request_spy:
            first = media_kernel.capabilities()
            second = media_kernel.capabilities()
        self.assertEqual(first.status, 'ok')
        self.assertEqual(second.status, 'ok')
        self.assertEqual(first.value, second.value)
        self.assertEqual(first.error_code, None)
        self.assertEqual(set(first.value or {}), {'parsers', 'decoders'})
        expected = fake_kernel.build_capabilities(fake_kernel.platform_key())['capabilities']
        self.assertEqual(first.value, expected)
        self.assertEqual(get_spy.call_count, 1)
        self.assertEqual(request_spy.call_count, 1)
        self.assertEqual(request_spy.call_args.args[0], 'capabilities')
        self.assertEqual(process.status()['state'], 'ready')
        self.assertEqual(process.status()['restarts'], 0)

    def test_media_success_shapes(self) -> None:
        root = self._temp_dir()
        audio = self._sample(root, 'a.mp3')
        video = self._sample(root, 'v.mp4')
        image_path = self._sample(root, 'a.png')
        with self._patched_kernel('--mode', 'normal', '--cover-data'):
            parsed = media_kernel.parse_audio(audio)
            self.assertEqual(parsed.status, 'ok')
            self.assertEqual(parsed.error_code, None)
            self.assertEqual(parsed.value['title'], 'a')
            self.assertEqual(parsed.value['format'], 'mp3')
            self.assertEqual(parsed.value['has_cover'], True)
            probe = media_kernel.probe_video(video)
            self.assertEqual(probe.status, 'ok')
            self.assertEqual(probe.value['duration'], fake_kernel.FAKE_VIDEO_DURATION)
            self.assertEqual(probe.value['container'], 'isobmff')
            cover = media_kernel.extract_audio_cover(audio)
            self.assertEqual(cover.status, 'ok')
            self.assertEqual(cover.value, {
                'data': fake_kernel.FAKE_COVER_BYTES, 'mime': fake_kernel.FAKE_COVER_MIME})
            frame = media_kernel.extract_frame(video, [2.5], max_width=320, quality=3)
            self.assertEqual(frame.status, 'ok')
            self.assertEqual(frame.value, {
                'data': fake_kernel.FAKE_FRAME_BYTES,
                'mime': fake_kernel.FAKE_FRAME_MIME,
                'width': 320,
                'height': 180,
                'seek': 2.5,
                'decoder': fake_kernel.FAKE_DECODER,
            })
            thumb = media_kernel.image_thumbnail(image_path, max_size=320, quality=85)
            self.assertEqual(thumb.status, 'ok')
            self.assertEqual(thumb.value, {
                'data': fake_kernel.FAKE_FRAME_BYTES,
                'mime': fake_kernel.FAKE_FRAME_MIME,
                'width': 320,
                'height': 180,
            })
            thumb_box = media_kernel.image_thumbnail(
                image_path, max_width=300, max_height=200, quality=85)
            self.assertEqual(thumb_box.status, 'ok')
            self.assertEqual(thumb_box.value, {
                'data': fake_kernel.FAKE_FRAME_BYTES,
                'mime': fake_kernel.FAKE_FRAME_MIME,
                'width': 300,
                'height': 169,
            })

    def test_media_error_code_mapping(self) -> None:
        root = self._temp_dir()
        audio = self._sample(root, 'a.mp3')
        video = self._sample(root, 'v.mp4')
        with self._patched_kernel('--mode', 'normal'):
            cover = media_kernel.extract_audio_cover(audio)
            self.assertEqual(cover.status, 'ok')
            self.assertIsNone(cover.value)
            self.assertIsNone(cover.error_code)
        with self._patched_kernel('--fail-method', 'extract_frame', 'frame_unavailable'):
            frame = media_kernel.extract_frame(video, [1.0])
            self.assertEqual(frame.status, 'ok')
            self.assertIsNone(frame.value)
            self.assertEqual(frame.error_code, 'frame_unavailable')
        with self._patched_kernel('--fail-method', 'parse_audio', 'unsupported_format'):
            parsed = media_kernel.parse_audio(audio)
            self.assertEqual(parsed.status, 'unsupported')
            self.assertEqual(parsed.error_code, 'unsupported_format')
        with self._patched_kernel('--fail-method', 'parse_audio', 'decoder_unavailable'):
            parsed = media_kernel.parse_audio(audio)
            self.assertEqual(parsed.status, 'unsupported')
            self.assertEqual(parsed.error_code, 'decoder_unavailable')
        with self._patched_kernel('--fail-method', 'probe_video', 'parse_failed'):
            probe = media_kernel.probe_video(video)
            self.assertEqual(probe.status, 'failed')
            self.assertEqual(probe.error_code, 'parse_failed')

    def test_media_client_error_mapping_and_programming_errors(self) -> None:
        path = Path(tempfile.gettempdir()) / 'native-kernel-mapping.mp3'
        cases = [
            (KernelTimeout('timeout', 'x'), 'failed', 'timeout'),
            (KernelProtocolError('protocol_error', 'x'), 'failed', 'protocol_error'),
            (KernelRequestError('crashed', 'x'), 'failed', 'crashed'),
            (KernelRequestError('bad_request', 'x'), 'failed', 'bad_request'),
            (KernelRequestError('too_large', 'x'), 'failed', 'too_large'),
            (KernelUnavailableError('handshake_failed', 'x'), 'unavailable', 'handshake_failed'),
            (KernelUnavailableError('cooldown', 'x'), 'unavailable', 'cooldown'),
        ]
        for error, status, code in cases:
            with self.subTest(code=code, status=status):
                fake = _RaisingKernel(error)
                with mock.patch.object(native_kernel, 'get_kernel', return_value=fake):
                    outcome = media_kernel.parse_audio(path)
                self.assertEqual(outcome.status, status)
                self.assertIsNone(outcome.value)
                self.assertEqual(outcome.error_code, code)
        fake = _RaisingKernel(TypeError('编程错误'))
        with mock.patch.object(native_kernel, 'get_kernel', return_value=fake), self.assertRaises(TypeError):
            media_kernel.parse_audio(path)

    def test_platform_key_matches_build_native_and_resolution(self) -> None:
        key = native_platform.platform_key()
        relative = native_platform.kernel_relative_path(key)
        suffix = '.exe' if os.name == 'nt' else ''
        self.assertEqual(relative, f'native/bin/{key}/cubby-kernel{suffix}')
        image_relative = native_platform.image_library_relative_path(key)
        image_suffix = '.dll' if os.name == 'nt' else '.so'
        image_name = 'cubby_image_ffi.dll' if os.name == 'nt' else 'libcubby_image_ffi.so'
        self.assertEqual(image_relative, f'native/bin/{key}/{image_name}')
        self.assertTrue(image_relative.endswith(image_suffix))
        self.assertEqual(Path(image_relative).parent, Path(relative).parent)
        from tools import build_native
        self.assertEqual(build_native._resolve_target(), (key, relative, image_relative))

        root = self._temp_dir()
        self._set_kernel_env(None)
        fake_relative = 'native/bin/fake-key/cubby-kernel'
        binary = root / fake_relative
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b'x')
        try:
            binary.chmod(0o755)
        except OSError:
            pass
        with mock.patch.object(native_platform, 'platform_key', return_value='fake-key'), \
             mock.patch.object(native_platform, 'kernel_relative_path', return_value=fake_relative), \
             mock.patch.object(paths_module, 'get_project_root', return_value=root), \
             mock.patch.object(paths_module, 'is_frozen', return_value=False):
            status = KernelProcess().status()
            self.assertEqual(status['state'], 'stopped')
            self.assertEqual(status['binary'], str(binary))

            binary.unlink()
            release = root / 'native' / 'target' / 'release' / 'cubby-kernel'
            release.parent.mkdir(parents=True, exist_ok=True)
            release.write_bytes(b'x')
            try:
                release.chmod(0o755)
            except OSError:
                pass
            status = KernelProcess().status()
            self.assertEqual(status['state'], 'stopped')
            self.assertEqual(status['binary'], str(release))

            release.unlink()
            status = KernelProcess().status()
            self.assertEqual(status['state'], 'missing')
            self.assertEqual(status['reason'], 'missing')
            self.assertIsNone(status['binary'])

            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_bytes(b'x')
            try:
                binary.chmod(0o755)
            except OSError:
                pass
            with mock.patch.object(paths_module, 'is_frozen', return_value=True):
                status = KernelProcess().status()
            self.assertEqual(status['state'], 'stopped')
            self.assertEqual(status['binary'], str(binary))


if __name__ == '__main__':
    unittest.main()
