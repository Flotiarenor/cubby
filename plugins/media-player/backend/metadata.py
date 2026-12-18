"""音频标签读取、诊断与内嵌 / 目录封面字节提取。

S8 起运行时不再依赖 mutagen：标签解析优先走原生内核（入口注入 `kernel_adapter`），
内核不可用、未声明格式或解析失败时降级到文件名解析（`_read_by_filename`）。内嵌封面
同理由内核提取；内核不可用、未覆盖的扩展名或提取失败时只接目录封面。维护工具在
独立进程里以可选依赖读取/写入标签（见 `plugins/media-player/tool/library_tool.py`），
不影响运行时路径。

`MetadataReader.debug_meta` 的 `parse_source` 只描述本次诊断调用的重新解析
（`kernel` / `filename`），不写入索引；`mutagen_available` 保留为恒 False 的兼容键，
已弃用（删除留给下一个 major 版本）。
"""

from pathlib import Path
from typing import Any, Optional

#: 内核适配组件：入口用 `load_sibling` 加载后注入；未注入时没有内核路径。
_kernel_adapter: Any = None


def configure(kernel_adapter: Any) -> None:
    """注入内核适配组件（由入口调用；测试可传模块或 None 还原无内核路径）。"""
    global _kernel_adapter
    _kernel_adapter = kernel_adapter


SUPPORTED_EXTS = {'.mp3', '.flac', '.wav', '.aac', '.ogg', '.wma', '.m4a', '.opus', '.ape', '.wv'}

#: 目录封面图的**唯一**候选名单与优先序（覆盖音频与视频两类常见命名）。
#: 为什么必须是同一个有序元组：「这个目录的封面是哪个文件」被三处用到 ——
#: `has_cover`/`cover_mtime` 的判定（scanner）、缩略图字节（本模块）、刷新指纹的
#: `include_names`。各自维护一份时，一个目录里同时存在 `folder.jpg` 与 `poster.jpg`
#: 就会出现"版本号来自 A、字节来自 B"，或跨进程随机换封面。
COVER_NAMES: tuple = ('cover.jpg', 'cover.png', 'folder.jpg', 'folder.png',
                      'album.jpg', 'album.png', 'front.jpg', 'front.png',
                      'poster.jpg', 'poster.png', 'fanart.jpg', 'fanart.png',
                      'thumb.jpg', 'thumb.png', 'backdrop.jpg', 'backdrop.png')


def find_folder_cover_path(dir_path: Path, names: Any = None) -> Optional[Path]:
    """目录里第一个存在的封面图（按 `COVER_NAMES` 的固定顺序）；没有时返回 None。

    封面"是谁"只能有一处判定：`scanner.find_cover`（版本号与 `has_cover`）与
    `_find_folder_cover`（实际字节）都调它，于是多封面目录里两者永远指向同一个文件。
    """
    for name in (names or COVER_NAMES):
        candidate = Path(dir_path) / name
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def detect_image_mime(data: bytes) -> str:
    """按魔数推断图片 MIME（内嵌封面无扩展名时使用）。"""
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if data[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if data[:4] == b'GIF8':
        return 'image/gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return 'image/jpeg'


class MetadataReader:

    @staticmethod
    def read(file_path: Path) -> dict:
        """读取音频字段：内核优先，失败/不可用降级到文件名解析。"""
        cover_rule = False
        adapter = _kernel_adapter
        if adapter is not None:
            kernel = adapter.audio_parse(file_path)
            if kernel['result'] is not None:
                return kernel['result']
            cover_rule = bool(kernel.get('cover_rule'))
        result = MetadataReader._read_by_filename(file_path)
        if cover_rule:
            # 内核可用且扩展名在 parsers.embedded_cover、parse_audio 失败：
            # 内嵌封面结论以内核为准，不再有任何其它来源。
            result = dict(result)
            result['has_cover'] = False
        return result

    @staticmethod
    def extract_cover_bytes(file_path: Path) -> Optional[bytes]:
        """返回封面图片字节（内核内嵌封面优先，其次同目录 cover/folder 图）；无则 None。

        供 ThumbCache 自定义生成器调用（线程池并发，需无共享可变状态）。内核覆盖的
        扩展名以内核为准；不可用、未覆盖或提取失败时只接目录封面，不再回退其它
        内嵌封面读取器。
        """
        adapter = _kernel_adapter
        if adapter is not None:
            data = adapter.extract_cover(file_path)
            if data:
                return data
        return MetadataReader._find_folder_cover(Path(file_path).parent)

    @staticmethod
    def has_embedded_cover(file_path: Path) -> bool:
        """是否存在内嵌封面：内核 `parse_audio.has_cover`；无内核/未覆盖/失败为 False。"""
        adapter = _kernel_adapter
        if adapter is None:
            return False
        return bool(adapter.has_embedded_cover(file_path))

    @staticmethod
    def debug_meta(file_path: Path) -> dict:
        """本次诊断重解析：内核成功给出内核字段，否则标记 filename；不含 `parsed`。"""
        adapter = _kernel_adapter
        kernel = adapter.audio_parse(file_path) if adapter is not None else None
        info = {
            'file': str(file_path),
            # 兼容键：S8 起运行时不再依赖 mutagen，值恒为 False；删除留给下一个 major。
            'mutagen_available': False,
            'kernel_available': bool(kernel['available']) if kernel is not None else False,
            'parse_source': 'filename',
            'kernel_outcome': kernel['outcome'] if kernel is not None else None,
            'kernel_error': kernel['error'] if kernel is not None else None,
        }
        if kernel is not None and kernel['raw'] is not None:
            info['parse_source'] = 'kernel'
            info.update(kernel['raw'])
        return info

    @staticmethod
    def _read_by_filename(file_path: Path) -> dict:
        stem = file_path.stem
        parts = stem.split(' - ', 2)
        if len(parts) >= 2:
            track_part = parts[0].strip()
            title_part = parts[-1].strip()
            artist_part = parts[1].strip() if len(parts) == 3 else '未知艺术家'
        else:
            title_part = stem
            artist_part = '未知艺术家'
            track_part = ''

        track = MetadataReader._parse_track(track_part) if track_part else 0
        title = title_part if not track else parts[-1].strip() if len(parts) >= 2 else title_part

        return {
            'title': title,
            'artist': artist_part,
            'album': file_path.parent.name,
            'album_artist': artist_part,
            'track': track,
            'duration': 0,
        }

    @staticmethod
    def _find_folder_cover(dir_path: Path, names: Any = None) -> Optional[bytes]:
        cover_file = find_folder_cover_path(dir_path, names)
        if cover_file is None:
            return None
        try:
            return cover_file.read_bytes()
        except Exception:
            return None

    @staticmethod
    def _parse_track(track_str: str) -> int:
        if not track_str:
            return 0
        track_str = str(track_str).split('/')[0].strip()
        try:
            return int(track_str)
        except ValueError:
            return 0
