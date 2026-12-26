"""原生内核的领域门面：把线协议结果映射为 ``KernelOutcome`` 四态。

为什么需要这一层
----------------
插件与壳诊断只应看到领域结果，不直接持有内核进程。``native_kernel`` 负责进程与协议，
本模块只做三件事：路径形态的本地预检、把内核响应/客户端错误映射成 ``ok`` /
``unsupported`` / ``failed`` / ``unavailable`` 四态、把 ``data_b64`` 解码成 ``bytes``。
它不含旧路径回退（回退顺序由插件适配层决定），也不缓存解析来源。

约定
----
- 只捕获 ``KernelError`` 层级的预期异常；``TypeError``、``AssertionError`` 等编程错误
  原样抛出，不吞成 ``None``。
- ``capabilities()`` 首次调用在路径可用时懒启动内核并缓存能力映射（``parsers`` /
  ``decoders`` 两层）；内核不可用（``off``、``missing``、冷却、``closing``）时不 spawn、
  不发出线协议请求，返回 ``unavailable`` 与对应原因。
- 空路径、相对路径、含 NUL 的路径与无法无损编码为 UTF-8 的路径在本地返回
  ``failed`` / ``bad_request``，不写入内核 stdin；``path`` 由调用方传绝对路径，门面不替
  调用方 ``resolve()``。
- 封面解码后上限 16 MiB、抽帧解码后上限 2 MiB；先按 base64 编码长度预检，解码后再复核
  字节数（2.4）。
"""

from __future__ import annotations

import base64
import binascii
import copy
import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, Literal, Sequence, TypeVar

from shell.backend import native_kernel
from shell.backend.native_kernel import (
    KernelError,
    KernelProtocolError,
    KernelRequestError,
    KernelTimeout,
    KernelUnavailableError,
)

log = logging.getLogger(__name__)

T = TypeVar('T')
Status = Literal['ok', 'unsupported', 'failed', 'unavailable']

#: 请求超时预算（2.3）：解析与探测 10 秒、能力表 10 秒、封面 15 秒、抽帧与图像缩略图 30 秒。
PARSE_TIMEOUT = 10.0
CAPABILITIES_TIMEOUT = 10.0
COVER_TIMEOUT = 15.0
FRAME_TIMEOUT = 30.0
IMAGE_THUMBNAIL_TIMEOUT = 30.0

#: 解码后的负载上限（2.4）。
MAX_COVER_BYTES = 16 * 1024 * 1024
MAX_FRAME_BYTES = 2 * 1024 * 1024
MAX_THUMBNAIL_BYTES = 8 * 1024 * 1024
_COVER_B64_LIMIT = 4 * ((MAX_COVER_BYTES + 2) // 3)
_FRAME_B64_LIMIT = 4 * ((MAX_FRAME_BYTES + 2) // 3)
_THUMBNAIL_B64_LIMIT = 4 * ((MAX_THUMBNAIL_BYTES + 2) // 3)

_FRAME_RESULT_FIELDS = ('data_b64', 'mime', 'width', 'height', 'seek', 'decoder')

#: 首次成功的能力映射缓存（``parsers`` / ``decoders``）；单例复位/关闭时清空。
_capabilities_cache: dict[str, Any] | None = None


@dataclass(frozen=True)
class KernelOutcome(Generic[T]):
    """内核路径的结果：``status`` 四态，``value`` 为结果，``error_code`` 供诊断。"""

    status: Status
    value: T | None = None
    error_code: str | None = None


def _ok(value: Any) -> KernelOutcome[Any]:
    return KernelOutcome('ok', value, None)


def _failed(code: str) -> KernelOutcome[Any]:
    return KernelOutcome('failed', None, code)


def _unsupported(code: str) -> KernelOutcome[Any]:
    return KernelOutcome('unsupported', None, code)


def _unavailable(reason: str) -> KernelOutcome[Any]:
    return KernelOutcome('unavailable', None, reason)


def _reason_from_status(status: dict[str, Any]) -> str:
    reason = status.get('reason')
    if isinstance(reason, str) and reason:
        return reason
    state = status.get('state')
    if isinstance(state, str) and state:
        return state
    return 'unavailable'


def _clear_capabilities_cache() -> None:
    global _capabilities_cache
    _capabilities_cache = None


native_kernel._register_reset_hook(_clear_capabilities_cache)


def status(probe: bool = False) -> dict[str, Any]:
    """转发 ``native_kernel.kernel_status``；``probe`` 只接受布尔真值才尝试启动。"""
    flag = probe if isinstance(probe, bool) else False
    return native_kernel.kernel_status(flag)


def capabilities() -> KernelOutcome[dict[str, Any]]:
    """首次调用懒启动内核并缓存 ``hello`` 的能力映射（``parsers`` / ``decoders``）。"""
    global _capabilities_cache
    cached = _capabilities_cache
    if cached is not None:
        current = native_kernel.kernel_status(probe=False)
        state = current.get('state')
        if state in ('disabled', 'missing', 'unavailable'):
            return _unavailable(_reason_from_status(current))
        if state == 'stopped' and current.get('reason') == 'closing':
            return _unavailable('closing')
        return _ok(copy.deepcopy(cached))
    kernel = native_kernel.get_kernel()
    if kernel is None:
        return _unavailable(_reason_from_status(native_kernel.kernel_status(probe=False)))
    outcome = _request_with_kernel(kernel, 'capabilities', {}, CAPABILITIES_TIMEOUT)
    if outcome.status != 'ok':
        return outcome
    result = outcome.value
    if not isinstance(result, dict):
        return _failed('protocol_error')
    caps = result.get('capabilities')
    if (
        not isinstance(caps, dict)
        or not isinstance(caps.get('parsers'), dict)
        or not isinstance(caps.get('decoders'), dict)
    ):
        return _failed('protocol_error')
    _capabilities_cache = copy.deepcopy(caps)
    return _ok(copy.deepcopy(_capabilities_cache))


def parse_audio(path: Path) -> KernelOutcome[dict[str, Any]]:
    """解析音频标签与时长；``ok`` 时 ``value`` 为内核结果字典（缺失标签为 ``null``）。"""
    text, failure = _prepare_path(path)
    if failure is not None:
        return failure
    outcome = _request('parse_audio', {'path': text}, PARSE_TIMEOUT)
    if outcome.status == 'ok' and not isinstance(outcome.value, dict):
        return _failed('protocol_error')
    return outcome


def probe_video(path: Path) -> KernelOutcome[dict[str, Any]]:
    """探测视频时长与容器信息；``ok`` 时 ``value`` 为内核结果字典。"""
    text, failure = _prepare_path(path)
    if failure is not None:
        return failure
    outcome = _request('probe_video', {'path': text}, PARSE_TIMEOUT)
    if outcome.status == 'ok' and not isinstance(outcome.value, dict):
        return _failed('protocol_error')
    return outcome


def extract_audio_cover(path: Path) -> KernelOutcome[dict[str, Any]]:
    """取音频内嵌封面；没有内嵌封面时 ``ok``、``value=None``，有则 ``{"data", "mime"}``。"""
    text, failure = _prepare_path(path)
    if failure is not None:
        return failure
    outcome = _request('extract_cover', {'path': text}, COVER_TIMEOUT)
    if outcome.status != 'ok':
        return outcome
    if outcome.value is None:
        return KernelOutcome('ok', None, outcome.error_code)
    if not isinstance(outcome.value, dict):
        return _failed('protocol_error')
    data_b64 = outcome.value.get('data_b64')
    mime = outcome.value.get('mime')
    if not isinstance(data_b64, str) or not isinstance(mime, str):
        return _failed('protocol_error')
    data, error = _decode_payload(data_b64, _COVER_B64_LIMIT, MAX_COVER_BYTES)
    if error is not None:
        return error
    return _ok({'data': data, 'mime': mime})


def extract_frame(
    path: Path,
    seeks: Sequence[float],
    max_width: int = 640,
    quality: int = 3,
) -> KernelOutcome[dict[str, Any]]:
    """抽取视频帧；取不到帧时 ``ok``、``value=None``、``error_code=frame_unavailable``。"""
    text, failure = _prepare_path(path)
    if failure is not None:
        return failure
    params: dict[str, Any] = {
        'path': text,
        'seeks': list(seeks),
        'max_width': max_width,
        'quality': quality,
    }
    outcome = _request('extract_frame', params, FRAME_TIMEOUT)
    if outcome.status != 'ok':
        return outcome
    if outcome.value is None:
        return KernelOutcome('ok', None, outcome.error_code)
    if not isinstance(outcome.value, dict):
        return _failed('protocol_error')
    result = outcome.value
    if any(field not in result for field in _FRAME_RESULT_FIELDS):
        return _failed('protocol_error')
    data_b64 = result.get('data_b64')
    mime = result.get('mime')
    width = result.get('width')
    height = result.get('height')
    seek = result.get('seek')
    decoder = result.get('decoder')
    if not isinstance(data_b64, str) or not isinstance(mime, str) or not mime:
        return _failed('protocol_error')
    if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
        return _failed('protocol_error')
    if isinstance(height, bool) or not isinstance(height, int) or height <= 0:
        return _failed('protocol_error')
    if isinstance(seek, bool) or not isinstance(seek, (int, float)) or not math.isfinite(seek):
        return _failed('protocol_error')
    if not isinstance(decoder, str) or not decoder:
        return _failed('protocol_error')
    data, error = _decode_payload(data_b64, _FRAME_B64_LIMIT, MAX_FRAME_BYTES)
    if error is not None:
        return error
    return _ok({
        'data': data,
        'mime': mime,
        'width': width,
        'height': height,
        'seek': float(seek),
        'decoder': decoder,
    })


def image_thumbnail(
    path: Path,
    max_size: int = 600,
    quality: int = 85,
    *,
    max_width: int | None = None,
    max_height: int | None = None,
) -> KernelOutcome[dict[str, Any]]:
    """生成缩略图（按源格式编码）；``ok`` 时 ``value`` 为 ``{data, mime, width, height}``。

    默认用方形 ``max_size`` 包围盒；显式给出 ``max_width``/``max_height`` 时改用该矩形
    包围盒（必须成对，协议 1.2），此时忽略 ``max_size``。
    """
    text, failure = _prepare_path(path)
    if failure is not None:
        return failure
    params: dict[str, Any] = {'path': text, 'quality': quality}
    if max_width is None and max_height is None:
        params['max_size'] = max_size
    else:
        if max_width is not None:
            params['max_width'] = max_width
        if max_height is not None:
            params['max_height'] = max_height
    outcome = _request(
        'image_thumbnail',
        params,
        IMAGE_THUMBNAIL_TIMEOUT,
    )
    if outcome.status != 'ok':
        return outcome
    if not isinstance(outcome.value, dict):
        return _failed('protocol_error')
    result = outcome.value
    data_b64 = result.get('data_b64')
    mime = result.get('mime')
    width = result.get('width')
    height = result.get('height')
    if not isinstance(data_b64, str) or not isinstance(mime, str) or not mime:
        return _failed('protocol_error')
    if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
        return _failed('protocol_error')
    if isinstance(height, bool) or not isinstance(height, int) or height <= 0:
        return _failed('protocol_error')
    data, error = _decode_payload(data_b64, _THUMBNAIL_B64_LIMIT, MAX_THUMBNAIL_BYTES)
    if error is not None:
        return error
    return _ok({'data': data, 'mime': mime, 'width': width, 'height': height})


def _prepare_path(path: Any) -> tuple[str | None, KernelOutcome[Any] | None]:
    """路径形态本地预检；失败返回 ``failed`` / ``bad_request``，不进入 stdin。"""
    text = os.fspath(path)
    if not isinstance(text, str):
        raise TypeError('path 必须是 str 或 PathLike[str]')
    if not text or '\x00' in text or not os.path.isabs(text):
        return None, _failed('bad_request')
    try:
        text.encode('utf-8')
    except UnicodeEncodeError:
        return None, _failed('bad_request')
    return text, None


def _decode_payload(
    data_b64: str, encoded_limit: int, decoded_limit: int,
) -> tuple[bytes | None, KernelOutcome[Any] | None]:
    """先按编码长度预检、再解码并复核字节数（2.4）。"""
    if len(data_b64) > encoded_limit:
        return None, _failed('too_large')
    try:
        data = base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError):
        return None, _failed('protocol_error')
    if len(data) > decoded_limit:
        return None, _failed('too_large')
    return data, None


def _request(method: str, params: dict[str, Any], timeout: float) -> KernelOutcome[Any]:
    kernel = native_kernel.get_kernel()
    if kernel is None:
        return _unavailable(_reason_from_status(native_kernel.kernel_status(probe=False)))
    return _request_with_kernel(kernel, method, params, timeout)


def _request_with_kernel(
    kernel: Any, method: str, params: dict[str, Any], timeout: float,
) -> KernelOutcome[Any]:
    try:
        result = kernel.request(method, params, timeout)
    except KernelUnavailableError as exc:
        return _unavailable(exc.code or 'unavailable')
    except KernelTimeout:
        return _failed('timeout')
    except KernelProtocolError:
        return _failed('protocol_error')
    except KernelRequestError as exc:
        code = exc.code or 'failed'
        if code == 'frame_unavailable':
            return KernelOutcome('ok', None, 'frame_unavailable')
        if code in ('unsupported_format', 'decoder_unavailable'):
            return _unsupported(code)
        return _failed(code)
    except KernelError as exc:
        return _failed(exc.code or 'failed')
    if result is not None and not isinstance(result, dict):
        return _failed('protocol_error')
    return _ok(result)


__all__ = [
    'CAPABILITIES_TIMEOUT',
    'COVER_TIMEOUT',
    'FRAME_TIMEOUT',
    'IMAGE_THUMBNAIL_TIMEOUT',
    'MAX_COVER_BYTES',
    'MAX_FRAME_BYTES',
    'MAX_THUMBNAIL_BYTES',
    'PARSE_TIMEOUT',
    'KernelOutcome',
    'capabilities',
    'extract_audio_cover',
    'extract_frame',
    'image_thumbnail',
    'parse_audio',
    'probe_video',
    'status',
]
