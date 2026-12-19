"""原生内核协议（v1）的测试替身：标准库实现，不含 Rust 产物，也不 import `shell.backend`。

为什么需要
----------
S3 的进程管理与 S4/S5 的解析、抽帧接入都要在不依赖真实内核二进制的前提下验证
协议字段、错误码、失败语义与并发收尾。本文件把 v1 契约（7 个请求方法 + `hello`
启动事件、12 个错误码、结果信封、能力表结构）做成可执行的替身，并用 `--selfcheck`
自己拉起子进程把每个方法、每个错误码、每个模式真的跑一遍——「分支存在」不等于
「分支跑过」。

运行约定
--------
- stdout 只写协议行：UTF-8 JSON、`\\n` 定界、二进制写、逐行 flush；人类日志走 stderr。
- 启动第一行是 `hello` 事件（不带 `id`）；`hello` 不进入 `methods`。
- 请求方法是 `capabilities`、`parse_audio`、`probe_video`、`extract_cover`、
`extract_frame`、`image_thumbnail`、`cancel`、`shutdown`；其他方法一律回 `unknown_method`。
- 假内核不读真实媒体内容：只校验参数形态、路径形态、文件类型与扩展名，然后返回
  固定的合成结果（取值见各 `_parse_audio` / `_probe_video` / `_extract_frame`）。
- `extract_cover` 在 `normal` 下回 `ok:true` 且 `result:null`；加 `--cover-data` 时回
  `{"data_b64", "mime"}`（短假 PNG），给 base64 解码与字段校验留可测路径。
- `extract_frame` 回完整结果信封（短假 JPEG 的 `data_b64`、`mime`、`width`、`height`、
  `seek`、`decoder`）；`max_width` 为 0 时用原始尺寸 1280×720，否则按它等比缩小。
- `image_thumbnail` 支持旧 `max_size` 方形包围盒与协议 1.2 的 `max_width`/`max_height`
  非方形包围盒（成对提供，覆盖 `max_size`），尺寸取整与 Pillow `thumbnail` 一致。
- `cancel` 与 `shutdown` 是控制方法，`bad_json` / `oversize` / `unknown_id` 只作用于
  工作方法，自检与测试可以干净收尾；`hang`（任何请求都不回）与 `crash`（收到任何
  请求就退出）是例外。
- 模式集合在 S1 冻结（`MODES`），S4/S5 不新增模式；能力表裁剪用 mock，不改这里。
- `--fail-method <method> <code>` 可重复（同一方法后写覆盖先写），错误码必须属于
  `ERROR_CODES`；它优先于工作方法的正常结果。
- 延迟：`--delay` 是每个工作请求的默认延迟，`--delay-method` 按方法覆盖；`delay`
  模式没给任何延迟参数时默认 0.35 秒。控制方法不受延迟影响。

用法：
    python -u tests/harness/fake_kernel.py [--mode <mode>] [--fail-method <method> <code>] ...
python -u tests/harness/fake_kernel.py --version        # 输出 `<semver> (protocol 1.2)`
    python -u tests/harness/fake_kernel.py --selfcheck      # 自检，退出码 0/1
    python -u tests/harness/fake_kernel.py --script <文件>  # 回放 JSON 行请求脚本
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import platform
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

PROTOCOL = 1
PROTOCOL_MINOR = 2
VERSION = '0.1.0'

#: 单行协议行的字节上限（2.4：单行 ≤ 24 MiB）。
SINGLE_LINE_LIMIT = 24 * 1024 * 1024

#: `--mode oversize` 写出的行长度（不含换行）比单行上限多 1 字节。
OVERSIZE_LINE_BYTES = SINGLE_LINE_LIMIT + 1

#: `--mode unknown_id` 回送的服务端 id 偏移（请求 id ≤ 8 位时不会撞上）。
UNKNOWN_ID_OFFSET = 100000

#: `delay` 模式在没给任何延迟参数时的默认每请求延迟。
DEFAULT_DELAY = 0.35

#: `reorder` 模式给第一个工作请求加的延迟：第二个立即回，响应顺序与请求顺序相反。
REORDER_DELAY = 0.3

#: `stderr_flood` 模式最多写出的 stderr 字节数（父进程不排空时会在管道缓冲区处阻塞）。
FLOOD_MAX_BYTES = 4 * 1024 * 1024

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
FEATURES = ['base64_payload_v1', 'cancel_v1']
ERROR_CODES = [
    'bad_request',
    'not_found',
    'not_a_file',
    'io',
    'unsupported_format',
    'parse_failed',
    'decoder_unavailable',
    'frame_unavailable',
    'too_large',
    'unknown_method',
    'cancelled',
    'internal',
]
MODES = [
    'normal',
    'hang',
    'crash',
    'delay',
    'reorder',
    'concurrent',
    'cancel_ok',
    'protocol_mismatch',
    'stderr_flood',
    'oversize',
    'bad_json',
    'unknown_id',
    'shutdown_inflight',
]

AUDIO_FIELDS = ['title', 'artist', 'album', 'album_artist', 'track', 'duration', 'has_cover']
VIDEO_FIELDS = ['duration', 'width', 'height', 'container', 'video_codec', 'has_embedded_cover']
AUDIO_EXTS = ['.mp3', '.flac', '.wav', '.aac', '.ogg', '.wma', '.m4a', '.opus', '.ape', '.wv']
VIDEO_EXTS = ['.mp4', '.mkv', '.webm', '.avi', '.mov', '.flv', '.wmv']
IMAGE_EXTS = ['.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp']
EMBEDDED_COVER_EXTS = ['.mp3', '.flac', '.m4a', '.mp4', '.aac']

#: 3.1 的格式短名（只用于诊断与差异记录）。
FORMATS = {
    '.mp3': 'mp3', '.flac': 'flac', '.wav': 'wav', '.aac': 'aac', '.ogg': 'ogg',
    '.wma': 'wma', '.m4a': 'm4a', '.opus': 'opus', '.ape': 'ape', '.wv': 'wv',
    '.mp4': 'mp4', '.mkv': 'mkv', '.webm': 'webm', '.avi': 'avi', '.mov': 'mov',
    '.flv': 'flv', '.wmv': 'wmv',
}

#: 视频容器的 (container, video_codec)：合成值，只保证形状与类型稳定。
VIDEO_META = {
    '.mp4': ('isobmff', 'h264'),
    '.mov': ('isobmff', 'h264'),
    '.mkv': ('ebml', 'vp9'),
    '.webm': ('ebml', 'vp9'),
    '.avi': ('riff', 'h264'),
    '.flv': ('flv', 'h264'),
    '.wmv': ('asf', 'wmv3'),
}

#: `parse_audio` 的合成字段值：`album_artist` 特意为 null，覆盖缺失标签的路径。
FAKE_ARTIST = 'Fake Artist'
FAKE_ALBUM = 'Fake Album'
FAKE_TRACK = 3
FAKE_AUDIO_DURATION = 123.45

#: `probe_video` 的合成时长与原始像素尺寸。
FAKE_VIDEO_DURATION = 42.5
ORIGINAL_FRAME_WIDTH = 1280
ORIGINAL_FRAME_HEIGHT = 720

#: 假封面与假帧的字节（magic 与真实格式一致，便于 Python 侧按内容识别）。
FAKE_COVER_BYTES = b'\x89PNG\r\n\x1a\nfake-cover'
FAKE_FRAME_BYTES = b'\xff\xd8\xff\xe0fake-frame\xff\xd9'
FAKE_COVER_MIME = 'image/png'
FAKE_FRAME_MIME = 'image/jpeg'
FAKE_DECODER = 'fake_frame'

#: `--version` 的输出格式（`<semver> (protocol 1.2)`）。
_VERSION_TEXT = re.compile(r'\d+\.\d+\.\d+ \(protocol \d+\.\d+\)')

_SELF_PATH = Path(__file__).resolve()


def _round_aspect(number: float, key: Callable[[float], float]) -> int:
    return max(min(math.floor(number), math.ceil(number), key=key), 1)


def fit_thumbnail_box(width: int, height: int,
                      max_width: int, max_height: int) -> tuple[int, int]:
    """与 Pillow `thumbnail((max_width, max_height))` 一致的等比缩放取整。"""
    if width <= max_width and height <= max_height:
        return width, height
    aspect = width / height
    if max_width / max_height >= aspect:
        def key_x(number: float) -> float:
            return abs(aspect - number / max_height)
        return _round_aspect(max_height * aspect, key_x), max_height

    def key_y(number: float) -> float:
        return 0.0 if number == 0 else abs(aspect - max_width / number)
    return max_width, _round_aspect(max_width / aspect, key_y)


def platform_key() -> str:
    """平台键：`windows-x86_64` / `linux-x86_64`；其他平台给出可辨识的宿主名。"""
    machine = platform.machine().lower()
    if sys.platform.startswith('win'):
        if machine in ('amd64', 'x86_64'):
            return 'windows-x86_64'
        return f'windows-{machine}'
    if sys.platform.startswith('linux'):
        if machine in ('x86_64', 'amd64'):
            return 'linux-x86_64'
        return f'linux-{machine}'
    return f'{sys.platform}-{machine}'


def build_capabilities(platform_name: str, protocol: int = PROTOCOL) -> dict:
    """能力表：与 `hello` 去掉 `event` 同构（2.4 / 3.1 冻结）。"""
    return {
        'protocol': protocol,
        'protocol_minor': PROTOCOL_MINOR,
        'version': VERSION,
        'platform': platform_name,
        'methods': list(METHODS),
        'features': list(FEATURES),
        'capabilities': {
            'parsers': {
                'audio': [{'ext': ext, 'fields': list(AUDIO_FIELDS)} for ext in AUDIO_EXTS],
                'video': [{'ext': ext, 'fields': list(VIDEO_FIELDS)} for ext in VIDEO_EXTS],
                'embedded_cover': list(EMBEDDED_COVER_EXTS),
            },
            'decoders': {'video_frame': []},
        },
    }


class _Worker:
    """一个在途工作请求：取消事件 + 「只回一次」的锁。"""

    __slots__ = ('cancel_event', 'lock', 'method', 'ordinal', 'params', 'req_id', 'responded')

    def __init__(self, req_id: int, method: str, params: dict) -> None:
        self.req_id = req_id
        self.method = method
        self.params = params
        self.ordinal = 0
        self.cancel_event = threading.Event()
        self.lock = threading.Lock()
        self.responded = False


class FakeKernel:
    """假内核服务端：读 stdin 的 JSON 行，按 `mode` / `fail-methods` 写出协议行。"""

    def __init__(self, options: argparse.Namespace) -> None:
        self.mode: str = options.mode
        self.protocol = 2 if self.mode == 'protocol_mismatch' else PROTOCOL
        self.platform = platform_key()
        self.fail_methods: dict[str, str] = {}
        for method, code in options.fail_method:
            self.fail_methods[method] = code
        self.delay_all: float | None = options.delay
        self.delay_methods = {method: float(seconds) for method, seconds in options.delay_method}
        if self.mode == 'delay' and self.delay_all is None and not self.delay_methods:
            self.delay_all = DEFAULT_DELAY
        self.cover_data: bool = options.cover_data
        self._script_path: Path | None = options.script
        self._threaded = self.mode in ('concurrent', 'cancel_ok', 'reorder', 'shutdown_inflight')
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._inflight: dict[int, _Worker] = {}
        self._closing = threading.Event()
        self._work_seq = 0

    # ------------------------------------------------------------------ 主循环

    def run(self) -> int:
        if self.mode == 'stderr_flood':
            threading.Thread(target=self._stderr_flood, daemon=True).start()
        self._log(f'start mode={self.mode} platform={self.platform}')
        self._write_json({'event': 'hello', **self._capabilities_result()})
        try:
            for raw in self._iter_request_lines():
                if not raw.strip():
                    continue
                if self.mode == 'crash':
                    self._log('crash mode: exit on request')
                    sys.stderr.flush()
                    os._exit(3)
                if self.mode == 'hang':
                    continue
                if not self._handle_raw_line(raw):
                    break
        except KeyboardInterrupt:
            return 130
        except BrokenPipeError:
            return 0
        return 0

    def _iter_request_lines(self) -> Iterator[bytes]:
        """先回放 `--script` 的行，再继续读 stdin（现场复现用）。"""
        if self._script_path is not None:
            try:
                with open(self._script_path, 'rb') as handle:
                    for line in handle:
                        yield line.rstrip(b'\r\n')
            except OSError as exc:
                self._log(f'failed to read script {self._script_path}: {exc}')
        for line in sys.stdin.buffer:
            yield line.rstrip(b'\r\n')

    def _handle_raw_line(self, raw: bytes) -> bool:
        """处理一行请求；返回 False 表示收到 `shutdown`，主循环随后退出。"""
        try:
            request = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._write_error(None, 'bad_request', 'invalid JSON request line')
            return True
        if not isinstance(request, dict):
            self._write_error(None, 'bad_request', 'request must be a JSON object')
            return True
        req_id = request.get('id')
        if isinstance(req_id, bool) or not isinstance(req_id, int) or req_id <= 0:
            self._write_error(None, 'bad_request', 'id must be a positive integer')
            return True
        method = request.get('method')
        if not isinstance(method, str) or not method:
            self._write_error(req_id, 'bad_request', 'method must be a non-empty string')
            return True
        params = request.get('params', {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            self._write_error(req_id, 'bad_request', 'params must be a JSON object')
            return True
        if method not in METHODS:
            self._write_error(req_id, 'unknown_method', f'method {method!r} is not in methods')
            return True
        if method == 'shutdown':
            self._handle_shutdown(req_id)
            return False
        if method == 'cancel':
            self._handle_cancel(req_id, params)
            return True
        if self._threaded:
            worker = _Worker(req_id, method, params)
            with self._state_lock:
                if self.mode == 'reorder':
                    self._work_seq += 1
                    worker.ordinal = self._work_seq
                self._inflight[req_id] = worker
            threading.Thread(target=self._run_worker, args=(worker,), daemon=True).start()
        else:
            delay = self._delay_for(method)
            if delay > 0:
                time.sleep(delay)
            self._respond_to_work(req_id, method, params)
        return True

    # ------------------------------------------------------------------ 工作请求

    def _run_worker(self, worker: _Worker) -> None:
        delay = self._delay_for(worker.method)
        if self.mode == 'reorder':
            delay = REORDER_DELAY if worker.ordinal % 2 == 1 else 0.0
        if delay > 0 and worker.cancel_event.wait(delay):
            self._remove_inflight(worker)
            return
        self._finish_worker(
            worker,
            partial(self._respond_to_work, worker.req_id, worker.method, worker.params),
        )
        self._remove_inflight(worker)

    def _finish_worker(self, worker: _Worker, responder: Callable[[], None]) -> None:
        with worker.lock:
            if worker.responded:
                return
            worker.responded = True
            responder()

    def _remove_inflight(self, worker: _Worker) -> None:
        with self._state_lock:
            if self._inflight.get(worker.req_id) is worker:
                del self._inflight[worker.req_id]

    def _delay_for(self, method: str) -> float:
        if method in self.delay_methods:
            return self.delay_methods[method]
        return self.delay_all or 0.0

    def _respond_to_work(self, req_id: int, method: str, params: dict) -> None:
        if self.mode == 'bad_json':
            self._emit_raw_line(b'{"id": ' + str(req_id).encode('ascii') + b', not json at all')
            return
        if self.mode == 'oversize':
            self._emit_raw_line(self._oversize_line(req_id))
            return
        response_id = req_id + UNKNOWN_ID_OFFSET if self.mode == 'unknown_id' else req_id
        self._write_json(self._build_work_payload(response_id, method, params))

    def _build_work_payload(self, req_id: int, method: str, params: dict) -> dict:
        if method in self.fail_methods:
            return self._error_payload(
                req_id, self.fail_methods[method], f'fake failure for {method}')
        if method == 'capabilities':
            return {'id': req_id, 'ok': True, 'result': self._capabilities_result()}
        builders = {
            'parse_audio': self._parse_audio,
            'probe_video': self._probe_video,
            'extract_cover': self._extract_cover,
            'extract_frame': self._extract_frame,
            'image_thumbnail': self._image_thumbnail,
        }
        builder = builders.get(method)
        if builder is None:
            return self._error_payload(req_id, 'unknown_method', f'method {method!r} is not in methods')
        result, error = builder(params)
        if error is not None:
            return self._error_payload(req_id, error[0], error[1])
        return {'id': req_id, 'ok': True, 'result': result}

    def _parse_audio(self, params: dict) -> tuple[dict | None, tuple[str, str] | None]:
        path, error = self._check_path(params)
        if error is not None:
            return None, error
        error = self._check_file(path)
        if error is not None:
            return None, error
        error = self._unsupported(path, AUDIO_EXTS, 'parsers.audio')
        if error is not None:
            return None, error
        ext = path.suffix.lower()
        return {
            'format': FORMATS[ext],
            'title': path.stem,
            'artist': FAKE_ARTIST,
            'album': FAKE_ALBUM,
            'album_artist': None,
            'track': FAKE_TRACK,
            'duration': FAKE_AUDIO_DURATION,
            'has_cover': ext in EMBEDDED_COVER_EXTS,
        }, None

    def _probe_video(self, params: dict) -> tuple[dict | None, tuple[str, str] | None]:
        path, error = self._check_path(params)
        if error is not None:
            return None, error
        error = self._check_file(path)
        if error is not None:
            return None, error
        error = self._unsupported(path, VIDEO_EXTS, 'parsers.video')
        if error is not None:
            return None, error
        ext = path.suffix.lower()
        container, video_codec = VIDEO_META[ext]
        return {
            'format': FORMATS[ext],
            'duration': FAKE_VIDEO_DURATION,
            'width': ORIGINAL_FRAME_WIDTH,
            'height': ORIGINAL_FRAME_HEIGHT,
            'container': container,
            'video_codec': video_codec,
            'has_embedded_cover': ext in EMBEDDED_COVER_EXTS,
        }, None

    def _extract_cover(self, params: dict) -> tuple[dict | None, tuple[str, str] | None]:
        path, error = self._check_path(params)
        if error is not None:
            return None, error
        error = self._check_file(path)
        if error is not None:
            return None, error
        error = self._unsupported(path, EMBEDDED_COVER_EXTS, 'parsers.embedded_cover')
        if error is not None:
            return None, error
        if self.cover_data:
            return {
                'data_b64': base64.b64encode(FAKE_COVER_BYTES).decode('ascii'),
                'mime': FAKE_COVER_MIME,
            }, None
        # normal：没有内嵌封面不是错误（`ok:true` + `result:null`）。
        return None, None

    def _extract_frame(self, params: dict) -> tuple[dict | None, tuple[str, str] | None]:
        path, error = self._check_path(params)
        if error is not None:
            return None, error
        seeks = params.get('seeks')
        if not isinstance(seeks, list) or not 1 <= len(seeks) <= 8:
            return None, ('bad_request', 'params.seeks must be a list of 1..8 finite non-negative numbers')
        for value in seeks:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None, ('bad_request', 'params.seeks entries must be finite non-negative numbers')
            if not math.isfinite(value) or value < 0:
                return None, ('bad_request', 'params.seeks entries must be finite non-negative numbers')
        max_width = params.get('max_width', 640)
        if isinstance(max_width, bool) or not isinstance(max_width, int) or not 0 <= max_width <= 4096:
            return None, ('bad_request', 'params.max_width must be an integer in 0..4096')
        quality = params.get('quality', 3)
        if isinstance(quality, bool) or not isinstance(quality, int) or not 1 <= quality <= 31:
            return None, ('bad_request', 'params.quality must be an integer in 1..31')
        error = self._check_file(path)
        if error is not None:
            return None, error
        error = self._unsupported(path, VIDEO_EXTS, 'parsers.video')
        if error is not None:
            return None, error
        width = ORIGINAL_FRAME_WIDTH if max_width == 0 else min(max_width, ORIGINAL_FRAME_WIDTH)
        height = max(1, width * ORIGINAL_FRAME_HEIGHT // ORIGINAL_FRAME_WIDTH)
        return {
            'data_b64': base64.b64encode(FAKE_FRAME_BYTES).decode('ascii'),
            'mime': FAKE_FRAME_MIME,
            'width': width,
            'height': height,
            'seek': float(seeks[0]),
            'decoder': FAKE_DECODER,
        }, None

    def _image_thumbnail(self, params: dict) -> tuple[dict | None, tuple[str, str] | None]:
        path, error = self._check_path(params)
        if error is not None:
            return None, error
        max_size = params.get('max_size', 600)
        if isinstance(max_size, bool) or not isinstance(max_size, int) or not 1 <= max_size <= 4096:
            return None, ('bad_request', 'params.max_size must be an integer in 1..4096')
        max_width = params.get('max_width')
        max_height = params.get('max_height')
        if max_width is None and max_height is None:
            box_width, box_height = max_size, max_size
        elif max_width is None or max_height is None:
            return None, (
                'bad_request',
                'params.max_width and params.max_height must be provided together',
            )
        else:
            for name, value in (('max_width', max_width), ('max_height', max_height)):
                if isinstance(value, bool) or not isinstance(value, int) \
                        or not 1 <= value <= 4096:
                    return None, (
                        'bad_request',
                        f'params.{name} must be an integer in 1..4096',
                    )
            box_width, box_height = max_width, max_height
        quality = params.get('quality', 85)
        if isinstance(quality, bool) or not isinstance(quality, int) or not 1 <= quality <= 100:
            return None, ('bad_request', 'params.quality must be an integer in 1..100')
        error = self._check_file(path)
        if error is not None:
            return None, error
        error = self._unsupported(path, IMAGE_EXTS, 'image_thumbnail')
        if error is not None:
            return None, error
        width, height = fit_thumbnail_box(
            ORIGINAL_FRAME_WIDTH, ORIGINAL_FRAME_HEIGHT, box_width, box_height)
        return {
            'data_b64': base64.b64encode(FAKE_FRAME_BYTES).decode('ascii'),
            'mime': FAKE_FRAME_MIME,
            'width': width,
            'height': height,
        }, None

    # ------------------------------------------------------------------ 参数与文件校验

    def _check_path(self, params: dict) -> tuple[Path, None] | tuple[None, tuple[str, str]]:
        path = params.get('path')
        if not isinstance(path, str) or not path:
            return None, ('bad_request', 'params.path must be a non-empty string')
        if '\x00' in path:
            return None, ('bad_request', 'params.path must not contain NUL')
        if not os.path.isabs(path):
            return None, ('bad_request', 'params.path must be absolute')
        if os.name == 'nt' and path.startswith(('\\\\.\\', '//./')):
            return None, ('bad_request', 'device namespace paths are not accepted')
        return Path(path), None

    def _check_file(self, path: Path) -> tuple[str, str] | None:
        try:
            exists = path.exists()
        except OSError:
            return ('io', 'failed to stat path')
        if not exists:
            return ('not_found', 'path does not exist')
        try:
            is_file = path.is_file()
        except OSError:
            return ('io', 'failed to stat path')
        if not is_file:
            return ('not_a_file', 'path is not a regular file')
        try:
            with open(path, 'rb'):
                pass
        except OSError as exc:
            return ('io', f'failed to open file: {exc}')
        return None

    def _unsupported(self, path: Path, allowed: list[str], scope: str) -> tuple[str, str] | None:
        ext = path.suffix.lower()
        if ext not in allowed:
            return ('unsupported_format', f'extension {ext or "<none>"} is not declared in {scope}')
        return None

    # ------------------------------------------------------------------ 控制方法

    def _handle_cancel(self, req_id: int, params: dict) -> None:
        target = params.get('id')
        if isinstance(target, bool) or not isinstance(target, int) or target <= 0:
            self._write_error(req_id, 'bad_request', 'cancel requires params.id as a positive integer')
            return
        with self._state_lock:
            worker = self._inflight.get(target)
        if worker is not None:
            with worker.lock:
                if not worker.responded:
                    worker.responded = True
                    self._write_error(target, 'cancelled', f'request {target} cancelled')
            worker.cancel_event.set()
        # 目标已完成、已被取消或 id 不存在：仍回 ok:true（3.1）。
        self._write_json({'id': req_id, 'ok': True, 'result': {}})

    def _handle_shutdown(self, req_id: int) -> None:
        # 先应答 shutdown，再把在途请求以 cancelled 收尾，最后退出 0（3.1）。
        self._write_json({'id': req_id, 'ok': True, 'result': {}})
        with self._state_lock:
            workers = list(self._inflight.values())
        for worker in workers:
            with worker.lock:
                if not worker.responded:
                    worker.responded = True
                    self._write_error(
                        worker.req_id, 'cancelled',
                        f'request {worker.req_id} cancelled by shutdown')
            worker.cancel_event.set()
        self._closing.set()
        self._log('shutdown')

    # ------------------------------------------------------------------ 写出

    def _capabilities_result(self) -> dict:
        return build_capabilities(self.platform, self.protocol)

    def _error_payload(self, req_id: int | None, code: str, message: str) -> dict:
        return {
            'id': req_id,
            'ok': False,
            'error': {'code': code, 'message': message, 'detail': {}},
        }

    def _write_error(self, req_id: int | None, code: str, message: str) -> None:
        self._write_json(self._error_payload(req_id, code, message))

    def _write_json(self, payload: dict) -> None:
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        self._emit_raw_line(text.encode('utf-8'))

    def _emit_raw_line(self, data: bytes) -> None:
        line = data if data.endswith(b'\n') else data + b'\n'
        with self._write_lock:
            try:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
            except (BrokenPipeError, OSError, ValueError):
                os._exit(0)

    def _oversize_line(self, req_id: int) -> bytes:
        prefix = (
            b'{"id": ' + str(req_id).encode('ascii')
            + b', "ok": true, "result": {"data_b64": "'
        )
        suffix = b'"}}'
        filler = b'A' * (OVERSIZE_LINE_BYTES - len(prefix) - len(suffix))
        line = prefix + filler + suffix
        assert len(line) == OVERSIZE_LINE_BYTES
        return line

    def _stderr_flood(self) -> None:
        chunk = b'fake-kernel: stderr flood ' + b'x' * 160 + b'\n'
        written = 0
        count = 0
        try:
            while not self._closing.is_set() and written < FLOOD_MAX_BYTES:
                sys.stderr.buffer.write(chunk)
                sys.stderr.buffer.flush()
                written += len(chunk)
                count += 1
                if count % 64 == 0:
                    time.sleep(0.002)
        except (BrokenPipeError, OSError, ValueError):
            pass

    def _log(self, message: str) -> None:
        try:
            sys.stderr.buffer.write(f'[fake-kernel] {message}\n'.encode('utf-8', 'replace'))
            sys.stderr.buffer.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass


# ====================================================================== 自检客户端


class _ChildSession:
    """自检用的子进程客户端：直接读 stdout 行并按需排空 stderr。"""

    def __init__(self, *args: str) -> None:
        self._process = subprocess.Popen(
            [sys.executable, '-u', str(_SELF_PATH), *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._send_lock = threading.Lock()
        self._stderr_lock = threading.Lock()
        self._stderr_total = 0
        self._stderr_head = b''
        self._stdin_closed = False
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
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

    def _read_stderr(self) -> None:
        assert self._process.stderr is not None
        while True:
            chunk = self._process.stderr.read(65536)
            if not chunk:
                return
            with self._stderr_lock:
                self._stderr_total += len(chunk)
                if len(self._stderr_head) < 4096:
                    self._stderr_head += chunk[:4096 - len(self._stderr_head)]

    def __enter__(self) -> _ChildSession:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close_stdin()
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

    @property
    def stderr_total(self) -> int:
        with self._stderr_lock:
            return self._stderr_total

    def send(self, request: dict) -> None:
        text = json.dumps(request, ensure_ascii=False, allow_nan=False)
        self.send_raw((text + '\n').encode('utf-8'))

    def send_raw(self, data: bytes) -> None:
        assert self._process.stdin is not None
        line = data if data.endswith(b'\n') else data + b'\n'
        with self._send_lock:
            self._process.stdin.write(line)
            self._process.stdin.flush()

    def request(self, req_id: int, method: str, params: dict | None = None) -> dict:
        self.send({'id': req_id, 'method': method, 'params': params or {}})
        return self.read_message()

    def _get_line(self, timeout: float) -> bytes | None:
        try:
            return self._lines.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError(f'no stdout line within {timeout}s') from exc

    def read_line(self, timeout: float = 10.0) -> bytes:
        line = self._get_line(timeout)
        if line is None:
            raise EOFError('stdout closed before a response line')
        return line

    def read_line_or_eof(self, timeout: float = 10.0) -> bytes | None:
        return self._get_line(timeout)

    def read_message(self, timeout: float = 10.0) -> dict:
        message = json.loads(self.read_line(timeout).decode('utf-8'))
        if not isinstance(message, dict):
            raise AssertionError(f'response is not a JSON object: {message!r}')
        return message

    def close_stdin(self) -> None:
        if self._stdin_closed:
            return
        self._stdin_closed = True
        if self._process.stdin is not None:
            try:
                self._process.stdin.close()
            except OSError:
                pass

    def wait_exit(self, timeout: float = 5.0) -> int | None:
        try:
            return self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def join_stderr(self, timeout: float = 3.0) -> None:
        self._stderr_thread.join(timeout=timeout)


# ====================================================================== 自检断言


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _read_hello(child: _ChildSession) -> dict:
    hello = child.read_message()
    _expect(hello.get('event') == 'hello', f'first line is not a hello event: {hello!r}')
    _expect('id' not in hello, 'hello event must not carry an id')
    return hello


def _expect_ok(response: dict, req_id: int) -> object:
    _expect(response.get('id') == req_id, f"response id {response.get('id')!r} != {req_id}")
    _expect(response.get('ok') is True, f'expected ok:true, got: {response!r}'[:300])
    _expect('result' in response, 'ok:true response is missing result')
    return response['result']


def _expect_error(response: dict, req_id: int | None, code: str) -> dict:
    _expect(response.get('id') == req_id, f"response id {response.get('id')!r} != {req_id}")
    _expect(response.get('ok') is False, f'expected ok:false, got: {response!r}'[:300])
    error = response.get('error')
    _expect(isinstance(error, dict), 'ok:false response is missing an error object')
    _expect(error.get('code') == code, f"error code {error.get('code')!r} != {code!r}")
    _expect(
        isinstance(error.get('message'), str) and bool(error.get('message')),
        'error response is missing a message',
    )
    _expect(isinstance(error.get('detail'), dict), 'error response is missing a detail object')
    return error


def _shutdown_and_expect_exit(child: _ChildSession, req_id: int = 900001) -> None:
    result = _expect_ok(child.request(req_id, 'shutdown', {}), req_id)
    _expect(result == {}, f'shutdown result should be {{}}, got {result!r}')
    code = child.wait_exit(timeout=5.0)
    _expect(code == 0, f'shutdown exit code {code!r} != 0')
    _expect(child.read_line_or_eof(timeout=5.0) is None, 'stdout still has data after shutdown')


# ====================================================================== 自检用例


def _check_version_flag(samples: dict[str, Path]) -> None:
    completed = subprocess.run(
        [sys.executable, str(_SELF_PATH), '--version'],
        capture_output=True, text=True, timeout=15, check=False,
    )
    _expect(completed.returncode == 0, f'--version exit code {completed.returncode}')
    text = completed.stdout.strip()
    _expect(_VERSION_TEXT.fullmatch(text) is not None, f'--version format mismatch: {text!r}')
    _expect(text == f'{VERSION} (protocol {PROTOCOL}.{PROTOCOL_MINOR})',
            f'--version output {text!r} does not match frozen constants')
    _expect(text.endswith('(protocol 1.2)'), f'--version does not report protocol 1.2: {text!r}')
    _expect(completed.stderr == '', f'--version must not write stderr: {completed.stderr!r}')


def _check_hello(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        hello = _read_hello(child)
        _expect(hello.get('protocol') == PROTOCOL, f"hello.protocol={hello.get('protocol')!r}")
        _expect(hello.get('protocol_minor') == PROTOCOL_MINOR,
                f"hello.protocol_minor={hello.get('protocol_minor')!r}")
        version = hello.get('version')
        _expect(isinstance(version, str) and re.fullmatch(r'\d+\.\d+\.\d+', version) is not None,
                f'hello.version={version!r} is not semver')
        _expect(hello.get('platform') == platform_key(),
                f"hello.platform={hello.get('platform')!r} != {platform_key()!r}")
        _expect(hello.get('methods') == METHODS, f"hello.methods={hello.get('methods')!r}")
        _expect('hello' not in hello.get('methods', []), 'hello must not be listed in methods')
        _expect(hello.get('features') == FEATURES, f"hello.features={hello.get('features')!r}")
        caps = hello.get('capabilities')
        _expect(isinstance(caps, dict), 'hello.capabilities is not an object')
        parsers = caps.get('parsers')
        decoders = caps.get('decoders')
        _expect(isinstance(parsers, dict) and isinstance(decoders, dict),
                'capabilities.parsers/decoders must be objects')
        audio = parsers.get('audio')
        video = parsers.get('video')
        _expect([entry.get('ext') for entry in audio] == AUDIO_EXTS,
                f"parsers.audio extensions={[entry.get('ext') for entry in audio]!r}")
        _expect(all(entry.get('fields') == AUDIO_FIELDS for entry in audio),
                'parsers.audio entries must declare the frozen audio fields')
        _expect([entry.get('ext') for entry in video] == VIDEO_EXTS,
                f"parsers.video extensions={[entry.get('ext') for entry in video]!r}")
        _expect(all(entry.get('fields') == VIDEO_FIELDS for entry in video),
                'parsers.video entries must declare the frozen video fields')
        _expect(parsers.get('embedded_cover') == EMBEDDED_COVER_EXTS,
                f"parsers.embedded_cover={parsers.get('embedded_cover')!r}")
        _expect(decoders.get('video_frame') == [],
                f"decoders.video_frame should be empty, got {decoders.get('video_frame')!r}")
        _shutdown_and_expect_exit(child)


def _check_capabilities_method(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        hello = _read_hello(child)
        result = _expect_ok(child.request(1, 'capabilities', {}), 1)
        expected = {key: value for key, value in hello.items() if key != 'event'}
        _expect(result == expected, 'capabilities result is not isomorphic to hello minus event')
        _expect('event' not in result, 'capabilities result must not carry event')
        _shutdown_and_expect_exit(child, 2)


def _check_parse_audio(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        result = _expect_ok(child.request(1, 'parse_audio', {'path': str(samples['audio'])}), 1)
        _expect(isinstance(result, dict), 'parse_audio result is not an object')
        _expect(set(result) == {'format', *AUDIO_FIELDS},
                f'parse_audio fields={sorted(result)!r}')
        _expect(result['format'] == 'mp3', f"parse_audio format={result['format']!r}")
        _expect(result['title'] == samples['audio'].stem,
                f"parse_audio title={result['title']!r} != stem")
        _expect(result['artist'] == FAKE_ARTIST, f"parse_audio artist={result['artist']!r}")
        _expect(result['album'] == FAKE_ALBUM, f"parse_audio album={result['album']!r}")
        _expect(result['album_artist'] is None,
                'parse_audio album_artist should be null to cover missing tags')
        _expect(result['track'] == FAKE_TRACK, f"parse_audio track={result['track']!r}")
        _expect(result['duration'] == FAKE_AUDIO_DURATION,
                f"parse_audio duration={result['duration']!r}")
        _expect(result['has_cover'] is True, 'parse_audio has_cover should be true for .mp3')
        wav_result = _expect_ok(
            child.request(2, 'parse_audio', {'path': str(samples['wav'])}), 2)
        _expect(wav_result['has_cover'] is False,
                'parse_audio has_cover should be false for .wav (not in parsers.embedded_cover)')
        _expect(wav_result['format'] == 'wav', f"parse_audio wav format={wav_result['format']!r}")
        _shutdown_and_expect_exit(child, 3)


def _check_probe_video(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        result = _expect_ok(child.request(1, 'probe_video', {'path': str(samples['video'])}), 1)
        _expect(isinstance(result, dict), 'probe_video result is not an object')
        _expect(set(result) == {'format', *VIDEO_FIELDS},
                f'probe_video fields={sorted(result)!r}')
        _expect(result['format'] == 'mp4', f"probe_video format={result['format']!r}")
        _expect(result['duration'] == FAKE_VIDEO_DURATION,
                f"probe_video duration={result['duration']!r}")
        _expect(result['width'] == ORIGINAL_FRAME_WIDTH,
                f"probe_video width={result['width']!r}")
        _expect(result['height'] == ORIGINAL_FRAME_HEIGHT,
                f"probe_video height={result['height']!r}")
        _expect(result['container'] == 'isobmff', f"probe_video container={result['container']!r}")
        _expect(result['video_codec'] == 'h264', f"probe_video codec={result['video_codec']!r}")
        _expect(result['has_embedded_cover'] is True,
                'probe_video has_embedded_cover should be true for .mp4')
        _shutdown_and_expect_exit(child, 2)


def _check_extract_cover_none(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect(_expect_ok(child.request(1, 'extract_cover', {'path': str(samples['audio'])}), 1) is None,
                'extract_cover in normal mode must return ok:true with result:null')
        _expect(_expect_ok(child.request(2, 'extract_cover', {'path': str(samples['video'])}), 2) is None,
                'extract_cover on .mp4 in normal mode must also return result:null')
        _shutdown_and_expect_exit(child, 3)


def _check_extract_cover_data(samples: dict[str, Path]) -> None:
    with _ChildSession('--cover-data') as child:
        _read_hello(child)
        result = _expect_ok(child.request(1, 'extract_cover', {'path': str(samples['audio'])}), 1)
        _expect(isinstance(result, dict), 'extract_cover --cover-data result is not an object')
        _expect(set(result) == {'data_b64', 'mime'}, f'extract_cover fields={sorted(result)!r}')
        _expect(base64.b64decode(result['data_b64']) == FAKE_COVER_BYTES,
                'extract_cover data_b64 does not decode to the fake cover bytes')
        _expect(result['mime'] == FAKE_COVER_MIME, f"extract_cover mime={result['mime']!r}")
        _shutdown_and_expect_exit(child, 2)


def _check_extract_frame(samples: dict[str, Path]) -> None:
    frame_fields = {'data_b64', 'mime', 'width', 'height', 'seek', 'decoder'}
    video = str(samples['video'])
    with _ChildSession() as child:
        _read_hello(child)
        result = _expect_ok(
            child.request(1, 'extract_frame', {'path': video, 'seeks': [2.5, 10.0]}), 1)
        _expect(isinstance(result, dict), 'extract_frame result is not an object')
        _expect(set(result) == frame_fields, f'extract_frame fields={sorted(result)!r}')
        _expect(base64.b64decode(result['data_b64']) == FAKE_FRAME_BYTES,
                'extract_frame data_b64 does not decode to the fake frame bytes')
        _expect(result['mime'] == FAKE_FRAME_MIME, f"extract_frame mime={result['mime']!r}")
        _expect(result['width'] == 640 and result['height'] == 360,
                f"extract_frame default size={result['width']}x{result['height']}")
        _expect(result['seek'] == 2.5, f"extract_frame seek={result['seek']!r}")
        _expect(result['decoder'] == FAKE_DECODER, f"extract_frame decoder={result['decoder']!r}")
        scaled = _expect_ok(
            child.request(2, 'extract_frame',
                          {'path': video, 'seeks': [1.0], 'max_width': 320, 'quality': 5}), 2)
        _expect(scaled['width'] == 320 and scaled['height'] == 180,
                f"extract_frame max_width=320 size={scaled['width']}x{scaled['height']}")
        original = _expect_ok(
            child.request(3, 'extract_frame',
                          {'path': video, 'seeks': [0, 7.5], 'max_width': 0}), 3)
        _expect(original['width'] == ORIGINAL_FRAME_WIDTH
                and original['height'] == ORIGINAL_FRAME_HEIGHT,
                f"extract_frame max_width=0 size={original['width']}x{original['height']}")
        _expect(original['seek'] == 0.0, f"extract_frame first seek={original['seek']!r}")
        _shutdown_and_expect_exit(child, 4)


def _check_image_thumbnail(samples: dict[str, Path]) -> None:
    image = str(samples['image'])
    with _ChildSession() as child:
        _read_hello(child)
        result = _expect_ok(
            child.request(1, 'image_thumbnail',
                          {'path': image, 'max_size': 320, 'quality': 85}), 1)
        _expect(isinstance(result, dict), 'image_thumbnail result is not an object')
        _expect(set(result) == {'data_b64', 'mime', 'width', 'height'},
                f'image_thumbnail fields={sorted(result)!r}')
        _expect(result['mime'] == FAKE_FRAME_MIME, f"image_thumbnail mime={result['mime']!r}")
        _expect((result['width'], result['height']) == (320, 180),
                f"image_thumbnail max_size=320 size={result['width']}x{result['height']}")
        boxed = _expect_ok(
            child.request(2, 'image_thumbnail',
                          {'path': image, 'max_width': 300, 'max_height': 200, 'quality': 85}), 2)
        _expect((boxed['width'], boxed['height']) == (300, 169),
                f"image_thumbnail box=300x200 size={boxed['width']}x{boxed['height']}")
        _shutdown_and_expect_exit(child, 3)


def _check_reject_image_params(samples: dict[str, Path]) -> None:
    image = str(samples['image'])
    cases = [
        ('max_size 0', {'path': image, 'max_size': 0}),
        ('max_size 4097', {'path': image, 'max_size': 4097}),
        ('only max_width', {'path': image, 'max_width': 300}),
        ('only max_height', {'path': image, 'max_height': 200}),
        ('max_width 0', {'path': image, 'max_width': 0, 'max_height': 200}),
        ('max_height 4097', {'path': image, 'max_width': 300, 'max_height': 4097}),
        ('max_width bool', {'path': image, 'max_width': True, 'max_height': 200}),
        ('quality 0', {'path': image, 'quality': 0}),
    ]
    with _ChildSession() as child:
        _read_hello(child)
        req_id = 0
        for label, params in cases:
            req_id += 1
            try:
                _expect_error(child.request(req_id, 'image_thumbnail', params), req_id, 'bad_request')
            except AssertionError as exc:
                raise AssertionError(f'{label}: {exc}') from exc
        _shutdown_and_expect_exit(child, req_id + 1)


def _check_cancel_unknown_target(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        result = _expect_ok(child.request(1, 'cancel', {'id': 424242}), 1)
        _expect(result == {}, f'cancel unknown target result={result!r}')
        _expect_ok(child.request(2, 'probe_video', {'path': str(samples['video'])}), 2)
        result = _expect_ok(child.request(3, 'cancel', {'id': 2}), 3)
        _expect(result == {}, f'cancel completed target result={result!r}')
        _shutdown_and_expect_exit(child, 4)


def _check_shutdown_and_eof(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        result = _expect_ok(child.request(7, 'shutdown', {}), 7)
        _expect(result == {}, f'shutdown result should be {{}}, got {result!r}')
        code = child.wait_exit(timeout=5.0)
        _expect(code == 0, f'shutdown exit code {code!r} != 0')
        _expect(child.read_line_or_eof(timeout=5.0) is None,
                'stdout still has data after shutdown/exit')


def _check_script_replay(samples: dict[str, Path]) -> None:
    with _ChildSession('--script', str(samples['script'])) as child:
        _read_hello(child)
        _expect_ok(child.read_message(), 1)
        _expect_ok(child.read_message(), 2)
        code = child.wait_exit(timeout=5.0)
        _expect(code == 0, f'--script exit code {code!r} != 0')
        _expect(child.read_line_or_eof(timeout=5.0) is None,
                'stdout still has data after --script shutdown')


def _check_fail_method(code: str, samples: dict[str, Path]) -> None:
    with _ChildSession('--fail-method', 'parse_audio', code) as child:
        _read_hello(child)
        response = child.request(1, 'parse_audio', {'path': str(samples['audio'])})
        _expect_error(response, 1, code)
        _shutdown_and_expect_exit(child, 2)


def _check_fail_method_multiple(samples: dict[str, Path]) -> None:
    with _ChildSession('--fail-method', 'parse_audio', 'io',
                       '--fail-method', 'probe_video', 'unsupported_format') as child:
        _read_hello(child)
        _expect_error(child.request(1, 'parse_audio', {'path': str(samples['audio'])}), 1, 'io')
        _expect_error(child.request(2, 'probe_video', {'path': str(samples['video'])}),
                      2, 'unsupported_format')
        _shutdown_and_expect_exit(child, 3)


def _check_reject_relative_path(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, 'parse_audio', {'path': 'relative/sample.mp3'}),
                      1, 'bad_request')
        _shutdown_and_expect_exit(child, 2)


def _check_reject_nul_path(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, 'parse_audio', {'path': str(samples['audio']) + '\x00'}),
                      1, 'bad_request')
        _shutdown_and_expect_exit(child, 2)


def _check_reject_frame_params(samples: dict[str, Path]) -> None:
    video = str(samples['video'])
    cases = [
        ('empty seeks', {'path': video, 'seeks': []}),
        ('negative seek', {'path': video, 'seeks': [-0.5]}),
        ('nine seeks', {'path': video, 'seeks': [1.0] * 9}),
        ('quality out of range', {'path': video, 'seeks': [1.0], 'quality': 32}),
        ('max_width out of range', {'path': video, 'seeks': [1.0], 'max_width': 4097}),
        ('seeks not a list', {'path': video, 'seeks': 1.0}),
    ]
    with _ChildSession() as child:
        _read_hello(child)
        req_id = 0
        for label, params in cases:
            req_id += 1
            try:
                _expect_error(child.request(req_id, 'extract_frame', params), req_id, 'bad_request')
            except AssertionError as exc:
                raise AssertionError(f'{label}: {exc}') from exc
        _shutdown_and_expect_exit(child, req_id + 1)


def _check_reject_non_finite_seek(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        path_json = json.dumps(str(samples['video']), ensure_ascii=False).encode('utf-8')
        child.send_raw(
            b'{"id": 1, "method": "extract_frame", "params": {"path": '
            + path_json + b', "seeks": [NaN]}}')
        _expect_error(child.read_message(), 1, 'bad_request')
        _shutdown_and_expect_exit(child, 2)


def _check_reject_malformed_json(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        child.send_raw(b'{not json')
        response = child.read_message()
        _expect_error(response, None, 'bad_request')
        _shutdown_and_expect_exit(child, 2)


def _check_error_not_found(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, 'parse_audio', {'path': str(samples['missing'])}),
                      1, 'not_found')
        _shutdown_and_expect_exit(child, 2)


def _check_error_not_a_file(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, 'extract_cover', {'path': str(samples['folder'])}),
                      1, 'not_a_file')
        _shutdown_and_expect_exit(child, 2)


def _check_unsupported_format(actual_method: str, param_key: str,
                              samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, actual_method, {param_key: str(samples['text'])}),
                      1, 'unsupported_format')
        _shutdown_and_expect_exit(child, 2)


def _check_unsupported_format_audio_as_video(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, 'probe_video', {'path': str(samples['audio'])}),
                      1, 'unsupported_format')
        _shutdown_and_expect_exit(child, 2)


def _check_unsupported_format_cover_wav(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, 'extract_cover', {'path': str(samples['wav'])}),
                      1, 'unsupported_format')
        _shutdown_and_expect_exit(child, 2)


def _check_unsupported_format_frame_audio(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, 'extract_frame',
                                    {'path': str(samples['audio']), 'seeks': [1.0]}),
                      1, 'unsupported_format')
        _shutdown_and_expect_exit(child, 2)


def _check_error_unknown_method(samples: dict[str, Path]) -> None:
    with _ChildSession() as child:
        _read_hello(child)
        _expect_error(child.request(1, 'ping', {}), 1, 'unknown_method')
        _expect_error(child.request(2, 'hello', {}), 2, 'unknown_method')
        _shutdown_and_expect_exit(child, 3)


def _check_mode_normal(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'normal') as child:
        _read_hello(child)
        _expect_ok(child.request(1, 'parse_audio', {'path': str(samples['audio'])}), 1)
        _shutdown_and_expect_exit(child, 2)


def _check_mode_hang(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'hang') as child:
        _read_hello(child)
        child.send({'id': 1, 'method': 'parse_audio', 'params': {'path': str(samples['audio'])}})
        child.send({'id': 2, 'method': 'shutdown', 'params': {}})
        try:
            line = child.read_line_or_eof(timeout=0.5)
        except TimeoutError:
            line = b'<timeout>'
        _expect(line == b'<timeout>', f'hang mode must not answer, got {line!r}'[:200])
        child.close_stdin()
        code = child.wait_exit(timeout=5.0)
        _expect(code == 0, f'hang exit code after stdin EOF {code!r} != 0')


def _check_mode_crash(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'crash') as child:
        _read_hello(child)
        child.send({'id': 1, 'method': 'parse_audio', 'params': {'path': str(samples['audio'])}})
        try:
            line = child.read_line_or_eof(timeout=5.0)
        except TimeoutError as exc:
            raise AssertionError('crash mode did not exit on request') from exc
        _expect(line is None, f'crash mode must not answer, got {line!r}'[:200])
        code = child.wait_exit(timeout=5.0)
        _expect(code is not None and code != 0, f'crash exit code {code!r} should be non-zero')


def _check_mode_delay(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'delay', '--delay', '0.5',
                       '--delay-method', 'parse_audio', '0.05') as child:
        _read_hello(child)
        started = time.monotonic()
        _expect_ok(child.request(1, 'parse_audio', {'path': str(samples['audio'])}), 1)
        fast = time.monotonic() - started
        _expect(fast < 0.25, f'--delay-method should override --delay, measured {fast:.3f}s')
        started = time.monotonic()
        _expect_ok(child.request(2, 'probe_video', {'path': str(samples['video'])}), 2)
        slow = time.monotonic() - started
        _expect(slow >= 0.35, f'--delay did not take effect, measured {slow:.3f}s')
        _shutdown_and_expect_exit(child, 3)


def _check_mode_delay_default(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'delay') as child:
        _read_hello(child)
        started = time.monotonic()
        _expect_ok(child.request(1, 'parse_audio', {'path': str(samples['audio'])}), 1)
        elapsed = time.monotonic() - started
        _expect(elapsed >= 0.2, f'delay mode default delay did not take effect, measured {elapsed:.3f}s')
        _shutdown_and_expect_exit(child, 2)


def _check_mode_reorder(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'reorder') as child:
        _read_hello(child)
        payload = {'path': str(samples['audio'])}
        child.send({'id': 1, 'method': 'parse_audio', 'params': payload})
        child.send({'id': 2, 'method': 'parse_audio', 'params': payload})
        first = child.read_message()
        second = child.read_message()
        order = [first.get('id'), second.get('id')]
        _expect(order == [2, 1], f'reorder response ids={order!r} != [2, 1]')
        _expect(first.get('ok') is True and second.get('ok') is True,
                'reorder responses should both be ok:true')
        _shutdown_and_expect_exit(child, 3)


def _check_mode_concurrent(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'concurrent',
                       '--delay-method', 'extract_frame', '0.6') as child:
        _read_hello(child)
        child.send({'id': 1, 'method': 'extract_frame',
                    'params': {'path': str(samples['video']), 'seeks': [1.0]}})
        child.send({'id': 2, 'method': 'parse_audio',
                    'params': {'path': str(samples['audio'])}})
        first = child.read_message()
        second = child.read_message()
        _expect(first.get('id') == 2, f'short request should not wait for frame: first id={first.get("id")!r}')
        _expect(second.get('id') == 1, f'extract_frame response id={second.get("id")!r} != 1')
        _expect(first.get('ok') is True and second.get('ok') is True,
                'concurrent responses should both be ok:true')
        _shutdown_and_expect_exit(child, 3)


def _check_mode_cancel_ok(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'cancel_ok',
                       '--delay-method', 'parse_audio', '1.5') as child:
        _read_hello(child)
        child.send({'id': 1, 'method': 'parse_audio', 'params': {'path': str(samples['audio'])}})
        time.sleep(0.15)
        child.send({'id': 2, 'method': 'cancel', 'params': {'id': 1}})
        messages: dict[object, dict] = {}
        for _ in range(2):
            message = child.read_message()
            messages[message.get('id')] = message
        _expect(set(messages) == {1, 2}, f'cancel session response ids={sorted(messages)} != [1, 2]')
        _expect_error(messages[1], 1, 'cancelled')
        _expect_ok(messages[2], 2)
        _expect_ok(child.request(3, 'cancel', {'id': 1}), 3)
        _expect_ok(child.request(4, 'probe_video', {'path': str(samples['video'])}), 4)
        _expect_ok(child.request(5, 'cancel', {'id': 4}), 5)
        _shutdown_and_expect_exit(child, 6)


def _check_mode_protocol_mismatch(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'protocol_mismatch') as child:
        hello = _read_hello(child)
        _expect(hello.get('protocol') == 2,
                f'protocol_mismatch hello.protocol={hello.get("protocol")!r} != 2')
        result = _expect_ok(child.request(1, 'capabilities', {}), 1)
        _expect(result.get('protocol') == 2, f'protocol_mismatch capabilities.protocol={result.get("protocol")!r}')
        _shutdown_and_expect_exit(child, 2)


def _check_mode_stderr_flood(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'stderr_flood') as child:
        _read_hello(child)
        _expect_ok(child.request(1, 'parse_audio', {'path': str(samples['audio'])}), 1)
        # 等 stderr 真的写够量再收尾：洪水是后台线程，不能只靠会话时长撞运气。
        deadline = time.monotonic() + 3.0
        while child.stderr_total < 32 * 1024 and time.monotonic() < deadline:
            time.sleep(0.01)
        total = child.stderr_total
        _expect(total >= 32 * 1024, f'stderr_flood wrote only {total} bytes; drain check is void')
        _expect_ok(child.request(2, 'shutdown', {}), 2)
        code = child.wait_exit(timeout=5.0)
        _expect(code == 0, f'stderr_flood exit code {code!r} != 0')
        child.join_stderr(timeout=3.0)
        _expect(child.stderr_total >= total, 'stderr byte counter went backwards')
        _expect(child.read_line_or_eof(timeout=5.0) is None, 'stdout still has data after shutdown')


def _check_mode_oversize(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'oversize') as child:
        _read_hello(child)
        child.send({'id': 1, 'method': 'parse_audio', 'params': {'path': str(samples['audio'])}})
        payload = child.read_line(timeout=30.0).rstrip(b'\r\n')
        _expect(len(payload) > SINGLE_LINE_LIMIT,
                f'oversize line is only {len(payload)} bytes, limit is {SINGLE_LINE_LIMIT}')
        _expect(payload.startswith(b'{"id": 1'),
                f'oversize line prefix {payload[:32]!r} is not a response envelope')
        _shutdown_and_expect_exit(child, 2)


def _check_mode_bad_json(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'bad_json') as child:
        _read_hello(child)
        child.send({'id': 1, 'method': 'parse_audio', 'params': {'path': str(samples['audio'])}})
        line = child.read_line(timeout=5.0)
        try:
            json.loads(line)
        except json.JSONDecodeError:
            pass
        else:
            raise AssertionError(f'bad_json line is still parseable: {line[:80]!r}')
        _shutdown_and_expect_exit(child, 2)


def _check_mode_unknown_id(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'unknown_id') as child:
        _read_hello(child)
        response = child.request(1, 'parse_audio', {'path': str(samples['audio'])})
        expected_id = 1 + UNKNOWN_ID_OFFSET
        _expect(response.get('id') == expected_id,
                f'unknown_id response id={response.get("id")!r} != {expected_id}')
        _expect(response.get('ok') is True, 'unknown_id response should still be a valid ok:true envelope')
        _shutdown_and_expect_exit(child, 2)


def _check_mode_shutdown_inflight(samples: dict[str, Path]) -> None:
    with _ChildSession('--mode', 'shutdown_inflight',
                       '--delay-method', 'parse_audio', '2.0') as child:
        _read_hello(child)
        child.send({'id': 1, 'method': 'parse_audio', 'params': {'path': str(samples['audio'])}})
        time.sleep(0.15)
        child.send({'id': 2, 'method': 'shutdown', 'params': {}})
        first = child.read_message()
        second = child.read_message()
        _expect(first.get('id') == 2, f'first response should be shutdown, got id={first.get("id")!r}')
        _expect_ok(first, 2)
        _expect(second.get('id') == 1, f'second response should be the in-flight request, got id={second.get("id")!r}')
        _expect_error(second, 1, 'cancelled')
        code = child.wait_exit(timeout=5.0)
        _expect(code == 0, f'shutdown_inflight exit code {code!r} != 0')
        _expect(child.read_line_or_eof(timeout=5.0) is None,
                'stdout still has data after shutdown_inflight exit')


_MODE_CHECKS: dict[str, Callable[[dict[str, Path]], None]] = {
    'normal': _check_mode_normal,
    'hang': _check_mode_hang,
    'crash': _check_mode_crash,
    'delay': _check_mode_delay,
    'reorder': _check_mode_reorder,
    'concurrent': _check_mode_concurrent,
    'cancel_ok': _check_mode_cancel_ok,
    'protocol_mismatch': _check_mode_protocol_mismatch,
    'stderr_flood': _check_mode_stderr_flood,
    'oversize': _check_mode_oversize,
    'bad_json': _check_mode_bad_json,
    'unknown_id': _check_mode_unknown_id,
    'shutdown_inflight': _check_mode_shutdown_inflight,
}


def _selfcheck_checks(samples: dict[str, Path],
                      mode_filter: str | None) -> list[tuple[str, Callable[[], None]]]:
    checks: list[tuple[str, Callable[[], None]]] = []

    def add(name: str, check: Callable[..., None], *extra: str) -> None:
        checks.append((name, partial(check, *extra, samples)))

    add('version_flag', _check_version_flag)
    add('hello', _check_hello)
    add('capabilities_method', _check_capabilities_method)
    add('parse_audio_roundtrip', _check_parse_audio)
    add('probe_video_roundtrip', _check_probe_video)
    add('extract_cover_none', _check_extract_cover_none)
    add('extract_cover_data', _check_extract_cover_data)
    add('extract_frame_roundtrip', _check_extract_frame)
    add('image_thumbnail_roundtrip', _check_image_thumbnail)
    add('cancel_unknown_target', _check_cancel_unknown_target)
    add('shutdown_and_eof', _check_shutdown_and_eof)
    add('script_replay', _check_script_replay)
    for code in ERROR_CODES:
        add(f'fail_method_{code}', _check_fail_method, code)
    add('fail_method_multiple', _check_fail_method_multiple)
    add('reject_relative_path', _check_reject_relative_path)
    add('reject_nul_path', _check_reject_nul_path)
    add('reject_frame_params', _check_reject_frame_params)
    add('reject_image_params', _check_reject_image_params)
    add('reject_non_finite_seek', _check_reject_non_finite_seek)
    add('reject_malformed_json', _check_reject_malformed_json)
    add('error_not_found', _check_error_not_found)
    add('error_not_a_file', _check_error_not_a_file)
    add('unsupported_format_parse_audio', _check_unsupported_format, 'parse_audio', 'path')
    add('unsupported_format_probe_video', _check_unsupported_format, 'probe_video', 'path')
    add('unsupported_format_audio_as_video', _check_unsupported_format_audio_as_video)
    add('unsupported_format_cover_wav', _check_unsupported_format_cover_wav)
    add('unsupported_format_frame_audio', _check_unsupported_format_frame_audio)
    add('error_unknown_method', _check_error_unknown_method)
    selected = MODES if mode_filter is None else [mode_filter]
    for mode in selected:
        add(f'mode_{mode}', _MODE_CHECKS[mode])
    if mode_filter == 'delay':
        add('mode_delay_default', _check_mode_delay_default)
    if mode_filter is None:
        checks.append(('mode_delay_default', partial(_check_mode_delay_default, samples)))
    return checks


def run_selfcheck(mode_filter: str | None) -> int:
    """自己拉起子进程跑固定会话：握手、每个方法、每个错误码、全部模式的关键行为。"""
    passed = 0
    failed = 0
    with tempfile.TemporaryDirectory(prefix='fake-kernel-selfcheck-') as tmp:
        root = Path(tmp).resolve()
        audio = root / 'sample.mp3'
        audio.write_bytes(b'fake audio')
        wav = root / 'sample.wav'
        wav.write_bytes(b'fake wav')
        video = root / 'sample.mp4'
        video.write_bytes(b'fake video')
        image = root / 'sample.png'
        image.write_bytes(b'fake image')
        text = root / 'notes.txt'
        text.write_text('not media', encoding='utf-8')
        folder = root / 'folder.mp3'
        folder.mkdir()
        script = root / 'session.jsonl'
        script.write_text(
            json.dumps({'id': 1, 'method': 'parse_audio', 'params': {'path': str(audio)}},
                       ensure_ascii=False) + '\n'
            + json.dumps({'id': 2, 'method': 'shutdown', 'params': {}}) + '\n',
            encoding='utf-8',
        )
        samples = {
            'root': root,
            'audio': audio,
            'wav': wav,
            'video': video,
            'image': image,
            'text': text,
            'folder': folder,
            'missing': root / 'missing.mp3',
            'script': script,
        }
        for name, check in _selfcheck_checks(samples, mode_filter):
            try:
                check()
            except Exception as exc:
                failed += 1
                print(f'FAIL {name}: {type(exc).__name__}: {exc}')
            else:
                passed += 1
                print(f'PASS {name}')
    print(f'selfcheck: {passed} passed, {failed} failed')
    return 0 if failed == 0 else 1


# ====================================================================== 命令行


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='原生内核协议 v1 的假内核（测试替身），stdout 只写协议行。')
    parser.add_argument('--mode', choices=MODES, default=None,
                        help='行为模式；服务端默认 normal，--selfcheck 缺省覆盖全部模式')
    parser.add_argument('--fail-method', nargs=2, action='append', default=[],
                        metavar=('METHOD', 'CODE'),
                        help='让指定方法回指定错误码，可重复')
    parser.add_argument('--delay', type=float, default=None,
                        help='每个工作请求的默认延迟秒数')
    parser.add_argument('--delay-method', nargs=2, action='append', default=[],
                        metavar=('METHOD', 'SECONDS'),
                        help='按方法覆盖延迟秒数，可重复')
    parser.add_argument('--cover-data', action='store_true',
                        help='extract_cover 回短假 PNG 的 data_b64（默认回 result:null）')
    parser.add_argument('--script', type=Path, default=None,
                        help='回放一份 JSON 行请求脚本，再继续读 stdin')
    parser.add_argument('--version', action='store_true',
                        help='输出 `<semver> (protocol 1.2)` 后退出')
    parser.add_argument('--selfcheck', action='store_true',
                        help='拉起子进程跑固定会话，逐条 PASS/FAIL，退出码 0/1')
    return parser


def _check_delay_value(parser: argparse.ArgumentParser, value: float, label: str) -> None:
    if not math.isfinite(value) or value < 0:
        parser.error(f'{label} must be a finite non-negative number: {value!r}')


def _parse_delay_text(parser: argparse.ArgumentParser, text: str, label: str) -> float:
    try:
        value = float(text)
    except ValueError:
        parser.error(f'{label} is not a number: {text!r}')
    _check_delay_value(parser, value, label)
    return value


def _validate_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    for method, code in args.fail_method:
        if method not in METHODS:
            parser.error(f'--fail-method method must be a v1 request method: {method}')
        if code not in ERROR_CODES:
            parser.error(f'--fail-method code is not in the v1 error code set: {code}')
    for method, seconds in args.delay_method:
        if method not in METHODS:
            parser.error(f'--delay-method method must be a v1 request method: {method}')
        _parse_delay_text(parser, seconds, '--delay-method')
    if args.delay is not None:
        _check_delay_value(parser, args.delay, '--delay')
    if args.script is not None and not args.script.is_file():
        parser.error(f'--script file does not exist: {args.script}')


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f'{VERSION} (protocol {PROTOCOL}.{PROTOCOL_MINOR})')
        return 0
    _validate_options(parser, args)
    if args.selfcheck:
        return run_selfcheck(args.mode)
    if args.mode is None:
        args.mode = 'normal'
    return FakeKernel(args).run()


if __name__ == '__main__':
    sys.exit(main())
