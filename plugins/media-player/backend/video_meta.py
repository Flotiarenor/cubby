"""视频时长探测：原生内核优先，mutagen 回退。

无法解析的格式（如 mkv）返回 None，索引时长记为 0；播放时前端 <video> 的
loadedmetadata 提供真实时长（UI 进度条即用），扫描流程不受影响。

路径形态检查先于任何内核调用：非绝对路径、不存在或无法无损编码为 UTF-8 时直接
返回 None（不触发 mutagen 回退）。内核成功取 `duration`（`null` 记 None）；`unsupported`
/ `failed` / `unavailable` 或能力表未声明 `duration` 时回退现有 mutagen 实现。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

#: 内核适配组件：入口 `load_sibling` 注入；未注入时走旧 mutagen 路径。
_kernel_adapter: Any = None


def configure(kernel_adapter: Any) -> None:
    """注入内核适配组件（由入口调用）。"""
    global _kernel_adapter
    _kernel_adapter = kernel_adapter


def _valid_path(file_path: str) -> Optional[Path]:
    text = str(file_path)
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
        return path
    except OSError:
        return None


def _legacy_duration(path: str) -> Optional[float]:
    try:
        from mutagen import File as MutagenFile
        meta = MutagenFile(path)
        if meta is not None:
            info = getattr(meta, 'info', None)
            length = getattr(info, 'length', None) if info else None
            if length:
                return float(length)
    except Exception:
        pass
    return None


def probe_duration(file_path: str) -> Optional[float]:
    """返回视频时长（秒）；无法解析时返回 None（播放时前端补真实时长）。"""
    adapter = _kernel_adapter
    if adapter is not None:
        result = adapter.video_probe(file_path)
        if result['mode'] == 'kernel':
            return result['duration']
        if result['mode'] == 'reject':
            return None
        return _legacy_duration(str(file_path))
    if _valid_path(file_path) is None:
        return None
    return _legacy_duration(str(file_path))
