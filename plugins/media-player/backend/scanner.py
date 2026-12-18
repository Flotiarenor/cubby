"""媒体条目构造：音频 / 视频 → `MediaItem`（目录遍历已交给统一刷新基建）。

- 音频专辑按 ID3/Flac/MP4 标签中的「专辑 + 专辑艺术家」聚合；
  `has_cover` 只做检测，封面字节由 ThumbCache 懒生成（见 `cover_generator`）。
- 视频专辑按目录聚合；`has_cover` 恒为 True（目录封面图优先，否则由原生内核平台
  解码器抽取，失败则由前端 canvas 抽帧回写缓存）。
- **遍历与"哪些文件要重算"不在这里**：统一刷新基建（`shell/backend/freshness.py`）
  负责目录级短路、指纹比对、幽灵清理，只把新增/变化的文件交给本模块构造。

依赖全部由入口注入（`models` / `metadata` / `video_meta` 三个兄弟模块）：
插件后端不是包、目录不在 `sys.path` 上，组件之间不互相 import。
"""

import hashlib
from pathlib import Path
from typing import Any, FrozenSet, List, Optional

#: 索引结构与解析规则的版本。升级它 = 让统一刷新基建整体作废派生数据后重建。
#: S4 音频标签/时长/封面切到原生内核，由 5 递增到 6（索引文件格式不变）。
INDEX_VERSION = 6

#: 封面生成世代：独立于 `INDEX_VERSION`，递增它让旧 generation 的封面缓存行自动失效。
#: S4 音频内嵌封面切到内核（1）；S5 视频帧切到平台解码器（2）；
#: 移除产品侧外部解码器回退后视频帧来源只剩内核/前端兜底（3）；
#: 修复真实视频的 JPEG 频率下标与 Windows MF 时间线偏移后，封面字节变化，递增到 4。
COVER_GENERATION = 4

#: 视频抽帧 seek 位置常量：时长已知取 10% 钳 [0.5, 120] 秒；未知时依次尝试 10/3/1 秒。
SEEK_DEFAULT = 10.0
SEEK_MIN = 0.5
SEEK_MAX = 120.0


def seek_positions(duration: Optional[float]) -> List[float]:
    """内核抽帧的 seek 位置（秒）：时长已知取 10% 钳 [0.5, 120]；未知时 [10, 3, 1]。

    前端 `frame-extractor.js` 的 `[10, 30, 60]` 是独立的前端 canvas 兜底策略。
    """
    if duration and duration > 0:
        return [max(SEEK_MIN, min(duration * 0.1, SEEK_MAX))]
    return [SEEK_DEFAULT, 3.0, 1.0]

#: 视频扩展名（音频扩展名以 `metadata.SUPPORTED_EXTS` 为准，构造时取一次）。
VIDEO_EXTS: FrozenSet[str] = frozenset(
    {'.mp4', '.mkv', '.webm', '.avi', '.mov', '.flv', '.wmv'})

#: 目录封面图文件名与优先序的**唯一来源**在 `metadata.COVER_NAMES`：
#: 它同时决定 `has_cover`/`cover_mtime`（这里）与实际缩略图字节（metadata 读取），
#: 分两份维护时多封面目录会出现"版本号取自 A、字节取自 B"，且按无序集合迭代会让
#: 封面选择跨进程改变。实例上的 `cover_names` 在构造时从注入的 metadata 取一次。


def item_id(path: str) -> str:
    """条目 id：绝对路径的 md5 前 16 位（索引、缩略图库、前端都以此为键）。"""
    return hashlib.md5(path.encode('utf-8')).hexdigest()[:16]


def _text(value: str, fallback: str = '') -> str:
    value = (value or '').strip()
    return value or fallback


def _audio_album_key(namespace: str, album: str, album_artist: str) -> str:
    """音频按标签聚合专辑；无标签时回退到目录。"""
    album = _text(album, '__untagged__')
    album_artist = _text(album_artist, 'unknown')
    return f'{namespace}//album::{album}||{album_artist}'


def _video_album_key(namespace: str, rel_dir: str) -> str:
    if rel_dir:
        return f'{namespace}/{rel_dir}'
    return namespace or '__root__'


def _kernel_video_frame(src_path: Any, seeks: list) -> Optional[tuple]:
    """原生内核平台抽帧：成功返回 `(bytes, mime)`，其余情况返回 None（交由前端兜底）。

    import 写在函数内并包在 `try/except ImportError` 中；内核门面把
    `decoder_unavailable` / `frame_unavailable` / `unsupported` / `failed` /
    `unavailable` 都归为「本次未产出帧」。
    """
    try:
        from shell.backend.media_kernel import extract_frame
    except ImportError:
        return None
    try:
        outcome = extract_frame(Path(src_path), seeks=seeks, max_width=640)
    except Exception:
        return None
    if outcome.status != 'ok' or not isinstance(outcome.value, dict):
        return None
    data = outcome.value.get('data')
    mime = outcome.value.get('mime')
    if isinstance(data, bytes) and data and isinstance(mime, str) and mime:
        return data, mime
    return None


class MediaScanner:
    """把一个媒体文件构造成 `MediaItem`；也提供封面字节生成器。"""

    def __init__(self, models: Any, metadata: Any, video_meta: Any) -> None:
        self._models = models
        self._metadata = metadata
        self._video_meta = video_meta
        self.audio_exts: FrozenSet[str] = frozenset(metadata.SUPPORTED_EXTS)
        self.video_exts: FrozenSet[str] = VIDEO_EXTS
        self.cover_names = tuple(metadata.COVER_NAMES)
        self.media_exts: FrozenSet[str] = self.audio_exts | self.video_exts
        self.index_version: int = INDEX_VERSION

    # ===== 条目键与封面 =====

    @staticmethod
    def item_id(path: str) -> str:
        return item_id(path)

    def find_cover(self, directory: Path) -> Optional[Path]:
        """目录封面图：与缩略图字节走同一个判定函数（`metadata.find_folder_cover_path`）。

        同一目录里存在多个候选封面文件时，`has_cover`/`cover_mtime` 与实际取到的字节
        必须来自同一个文件；否则"替换封面"会让版本号和图片各指一个。
        """
        try:
            return self._metadata.find_folder_cover_path(directory, self.cover_names)
        except OSError:
            return None

    def cover_generator(self, src_path: Path) -> Optional[tuple]:
        """ThumbCache 自定义生成器：音频内嵌封面 / 视频封面（目录 → 内核）。

        返回 (bytes, mime) 或 None（失败不缓存）。线程池会并发调用，无共享可变状态。
        视频优先级：同目录封面图（零成本）→ 原生内核平台抽帧（Windows 的 Media
        Foundation / Shell 缩略图，Linux 的 GStreamer；`seeks` 由 `seek_positions`
        给出）→ 都没有则返回 None，由前端 canvas 抽帧兜底。内核成功时帧 MIME 用
        内核返回值。音频路径不变（仍走 `metadata.MetadataReader.extract_cover_bytes`）。
        """
        try:
            suffix = Path(src_path).suffix.lower()
            if suffix in self.audio_exts:
                data = self._metadata.MetadataReader.extract_cover_bytes(Path(src_path))
                return (data, self._metadata.detect_image_mime(data)) if data else None
            if suffix in self.video_exts:
                # 1. 目录封面图（与扫描期 has_cover 检测同一组文件名）
                data = self._metadata.MetadataReader._find_folder_cover(
                    Path(src_path).parent, self.cover_names)
                if data:
                    return (data, self._metadata.detect_image_mime(data))
                duration = self._video_meta.probe_duration(str(src_path))
                seeks = seek_positions(duration)
                # 2. 原生内核平台抽帧；失败/不可用则返回 None，由前端 canvas 兜底
                return _kernel_video_frame(src_path, seeks)
        except Exception:
            pass
        return None

    def has_embedded_cover(self, file_path: Path) -> bool:
        """该文件是否有内嵌封面（扫描期与封面失效重算共用，不落盘；与元数据同源）。"""
        return bool(self._metadata.MetadataReader.has_embedded_cover(file_path))

    @staticmethod
    def cover_mtime(folder_cover: Optional[Path], fallback: float) -> float:
        """封面字节的版本时刻：目录封面图自身的 mtime，没有目录封面时用 `fallback`。

        目录封面被同名替换时，媒体文件与所在目录的 mtime 都可能不变，只有封面文件
        自己的 mtime 会前进；版本号取自它才能在替换后拿到新图片。没有目录封面时，
        封面来自内嵌图或视频抽帧，跟着源文件走，因此用条目 mtime。
        """
        if folder_cover is not None:
            try:
                return folder_cover.stat().st_mtime
            except OSError:
                pass
        return float(fallback or 0.0)

    # ===== 构造条目 =====

    def build_item(self, full_path: Path, root: Path, namespace: str, rel_dir: str,
                   stat: Any, folder_cover: Optional[Path]) -> Optional[Any]:
        """把一个媒体文件构造成 `MediaItem`；不是媒体文件时返回 None。

        这是本插件唯一"昂贵"的操作（音频读标签、视频探测时长），因此调用点只有
        统一刷新基建的 `derive` 钩子 —— 它只对新增/指纹变化的文件调用。
        """
        suffix = full_path.suffix.lower()
        if suffix in self.audio_exts:
            kind = 'audio'
        elif suffix in self.video_exts:
            kind = 'video'
        else:
            return None

        iid = item_id(str(full_path))
        if kind == 'audio':
            meta = self._metadata.MetadataReader.read(full_path)
            directory = full_path.parent
            album = _text(meta.get('album'),
                          directory.name if directory != root else (namespace or '未分类'))
            album_artist = _text(meta.get('album_artist'), meta.get('artist') or '未知艺术家')
            # 封面检测：目录封面图优先；否则优先用内核路径给出的内部 has_cover
            # （内核已判定时不再重复检测），再退回内嵌封面检测（旧路径/未列入封面能力）。
            has_cover = bool(folder_cover)
            if not has_cover:
                if 'has_cover' in meta:
                    has_cover = bool(meta.get('has_cover'))
                else:
                    try:
                        has_cover = self._metadata.MetadataReader.has_embedded_cover(full_path)
                    except Exception:
                        has_cover = False
            return self._models.MediaItem(
                id=iid,
                path=str(full_path),
                kind=kind,
                title=_text(meta.get('title'), full_path.stem),
                artist=_text(meta.get('artist'), '未知艺术家'),
                album=album,
                album_key=_audio_album_key(namespace, album, album_artist),
                duration=float(meta.get('duration') or 0),
                size=stat.st_size,
                mtime=stat.st_mtime,
                cover_mtime=self.cover_mtime(folder_cover, stat.st_mtime),
                cover_path='',
                has_cover=has_cover,
                album_artist=album_artist,
                track=int(meta.get('track') or 0),
            )

        album_name = full_path.parent.name if full_path.parent != root else (namespace or '未分类')
        return self._models.MediaItem(
            id=iid,
            path=str(full_path),
            kind=kind,
            title=full_path.stem,
            artist=album_name,
            album=album_name,
            album_key=_video_album_key(namespace, rel_dir),
            duration=self._video_meta.probe_duration(str(full_path)) or 0.0,
            size=stat.st_size,
            mtime=stat.st_mtime,
            cover_mtime=self.cover_mtime(folder_cover, stat.st_mtime),
            cover_path='',
            # 视频始终可生成封面帧（目录封面图优先，否则按需抽帧）
            has_cover=True,
            album_artist=album_name,
            track=0,
        )
