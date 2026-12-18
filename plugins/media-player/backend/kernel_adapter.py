"""原生内核适配：路径形态检查、能力表判定、结果映射与回退信号。

为什么单独一个组件：`metadata.py` 接入内核分支后会越过单文件 400 行上限；按设计把
「内核结果适配与默认值映射」拆成非入口组件，由入口 `load_sibling` 注入到 `metadata`
与 `video_meta`（组件之间不互相 import）。未注入时两者按旧路径回退，因此
`plugins/media-player/tool/library_tool.py` 在不带 `shell/` 的环境里仍能加载 `metadata.py`。

所有对 `shell.backend.media_kernel` 的 import 都是函数内完整点分路径并包在
`try/except ImportError` 中；导入失败按内核不可用处理。本模块不写盘，也不缓存解析来源。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple

#: 音频标签操作要求能力表声明的 7 个字段（见设计稿 2.6）。
AUDIO_FIELDS = ('title', 'artist', 'album', 'album_artist', 'track', 'duration', 'has_cover')
#: 视频时长操作只要求能力表声明 `duration`。
VIDEO_DURATION_FIELD = 'duration'


def prepare_path(file_path: Any) -> Optional[Path]:
    """路径形态检查；通过时返回 `resolve()` 后的绝对路径，否则返回 None。

    非绝对路径、空、含 NUL、无法无损编码为 UTF-8 或文件不存在都不进入内核（先于任何
    `media_kernel` 调用），由调用方直接走旧回退。
    """
    try:
        text = str(file_path)
    except Exception:
        return None
    if not text or '\x00' in text:
        return None
    path = Path(text)
    if not path.is_absolute():
        return None
    try:
        text.encode('utf-8')
    except UnicodeEncodeError:
        return None
    try:
        if not path.is_file():
            return None
        return path.resolve()
    except OSError:
        return None


def _capabilities() -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """返回（能力映射, 状态, 错误码）；不可用时映射为 None。"""
    try:
        from shell.backend.media_kernel import capabilities
    except ImportError:
        return None, 'unavailable', 'import_error'
    try:
        outcome = capabilities()
    except Exception:
        return None, 'failed', 'internal'
    if outcome.status == 'ok' and isinstance(outcome.value, dict):
        return outcome.value, 'ok', None
    return None, outcome.status, outcome.error_code


def _declares(caps: Dict[str, Any], kind: str, suffix: str, fields: Tuple[str, ...]) -> bool:
    parsers = caps.get('parsers')
    entries = parsers.get(kind) if isinstance(parsers, dict) else None
    if not isinstance(entries, list):
        return False
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if str(entry.get('ext', '')).lower() != suffix:
            continue
        declared = entry.get('fields')
        return isinstance(declared, list) and all(name in declared for name in fields)
    return False


def _cover_listed(caps: Dict[str, Any], suffix: str) -> bool:
    parsers = caps.get('parsers')
    exts = parsers.get('embedded_cover') if isinstance(parsers, dict) else None
    if not isinstance(exts, list):
        return False
    return any(str(ext).lower() == suffix for ext in exts)


def _text(value: Any, fallback: str) -> str:
    return str(value) if value else fallback


def _map_audio(raw: Dict[str, Any], file_path: Path) -> Dict[str, Any]:
    """按设计稿 2.5 补默认值并保持现有读标签结果形状（附内部键 `has_cover`）。"""
    artist = _text(raw.get('artist'), '未知艺术家')
    album_artist = _text(raw.get('album_artist'), _text(raw.get('artist'), '未知艺术家'))
    track = raw.get('track')
    try:
        duration = int(raw.get('duration') or 0)
    except (TypeError, ValueError):
        duration = 0
    return {
        'title': _text(raw.get('title'), file_path.stem),
        'artist': artist,
        'album': _text(raw.get('album'), file_path.parent.name),
        'album_artist': album_artist,
        'track': track if isinstance(track, int) and not isinstance(track, bool) else 0,
        'duration': duration,
        'has_cover': bool(raw.get('has_cover')),
    }


def audio_parse(file_path: Any) -> Dict[str, Any]:
    """尝试内核音频解析；返回结果、原始字段、诊断与回退所需信号。

    `result` 非 None 表示内核成功并已补默认值；`raw` 是内核原始结果（诊断用）；
    `outcome` / `error` 是本次内核路径的状态与错误码；`cover_rule` 表示内嵌封面结论
    以内核为准（parse_audio 已调用但失败，且扩展名在 `parsers.embedded_cover` 中）。
    """
    info: Dict[str, Any] = {
        'result': None,
        'raw': None,
        'available': False,
        'outcome': None,
        'error': None,
        'cover_rule': False,
    }
    kernel_path = prepare_path(file_path)
    if kernel_path is None:
        info['outcome'] = 'failed'
        info['error'] = 'bad_request'
        return info
    caps, outcome_status, error_code = _capabilities()
    info['outcome'] = outcome_status
    info['error'] = error_code
    if caps is None:
        return info
    info['available'] = True
    suffix = kernel_path.suffix.lower()
    listed = _cover_listed(caps, suffix)
    if not _declares(caps, 'audio', suffix, AUDIO_FIELDS):
        info['outcome'] = 'unsupported'
        info['error'] = 'unsupported_format'
        return info
    try:
        from shell.backend.media_kernel import parse_audio
    except ImportError:
        info['available'] = False
        info['outcome'] = 'unavailable'
        info['error'] = 'import_error'
        return info
    try:
        outcome = parse_audio(kernel_path)
    except Exception:
        info['outcome'] = 'failed'
        info['error'] = 'internal'
        return info
    info['outcome'] = outcome.status
    info['error'] = outcome.error_code
    if outcome.status == 'ok' and isinstance(outcome.value, dict):
        info['raw'] = outcome.value
        info['result'] = _map_audio(outcome.value, kernel_path)
        return info
    if listed and outcome.status in ('failed', 'unsupported'):
        # 内核可用、扩展名在 parsers.embedded_cover：内嵌封面以内核为准，不再回退 mutagen。
        info['cover_rule'] = True
    return info


def cover_info(file_path: Any) -> Dict[str, Any]:
    """内嵌封面来源判定：`mode=kernel` 时 `data` 为字节或 None（无内嵌封面）。"""
    info: Dict[str, Any] = {'mode': 'fallback', 'data': None}
    kernel_path = prepare_path(file_path)
    if kernel_path is None:
        return info
    caps, _, _ = _capabilities()
    if caps is None or not _cover_listed(caps, kernel_path.suffix.lower()):
        return info
    try:
        from shell.backend.media_kernel import extract_audio_cover
    except ImportError:
        return info
    try:
        outcome = extract_audio_cover(kernel_path)
    except Exception:
        return info
    if outcome.status == 'ok':
        value = outcome.value if isinstance(outcome.value, dict) else None
        data = value.get('data') if value else None
        info['mode'] = 'kernel'
        info['data'] = data if isinstance(data, bytes) else None
        return info
    if outcome.status in ('failed', 'unsupported'):
        info['mode'] = 'kernel'
    return info


def video_probe(file_path: Any) -> Dict[str, Any]:
    """视频时长探测：`mode=reject` 表示路径不合法（直接 None，不回退 mutagen）。"""
    info: Dict[str, Any] = {'mode': 'reject', 'duration': None}
    kernel_path = prepare_path(file_path)
    if kernel_path is None:
        return info
    info['mode'] = 'fallback'
    caps, _, _ = _capabilities()
    if caps is None or not _declares(
            caps, 'video', kernel_path.suffix.lower(), (VIDEO_DURATION_FIELD,)):
        return info
    try:
        from shell.backend.media_kernel import probe_video
    except ImportError:
        return info
    try:
        outcome = probe_video(kernel_path)
    except Exception:
        return info
    if outcome.status == 'ok':
        value = outcome.value if isinstance(outcome.value, dict) else None
        duration = value.get('duration') if value else None
        info['mode'] = 'kernel'
        if isinstance(duration, (int, float)) and not isinstance(duration, bool):
            info['duration'] = float(duration)
        return info
    return info
