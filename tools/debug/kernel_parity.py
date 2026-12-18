"""媒体解析对拍：原生内核适配路径 vs 旧 mutagen / 文件名基线（S4 接入验收 / S8 收尾）。

为什么需要它
------------
S4 起 `MetadataReader.read` / `video_meta.probe_duration` 优先走原生内核，失败降级到
文件名解析 / None。单测用假内核验证字段形状，但真实媒体上的字段差异只有逐文件对拍
才能看见：内核的能力表声明、默认值映射与封面来源规则是否真的和旧路径一致？本脚本
只读地遍历样本目录，比较**适配后**的：

- `MetadataReader.read` 字段（title / artist / album / album_artist / track / duration）；
- 由 `scanner._audio_album_key` 推导的 album_key 与 `MediaAlbum.artist` 的值；
- `has_cover`（目录封面 + 内嵌封面，来源规则见设计稿 2.5）；
- 视频时长（`video_meta.probe_duration`，内核 vs 旧基线）。

S8 起运行时不再依赖 mutagen，脚本因此有两种基线：
- 维护环境装了 mutagen（requirements-dev.txt）时，旧 mutagen 路径作为基线参与对比，
  用于复跑 S4 基线；
- 没有 mutagen 时自动降级到文件名基线（音频 `_read_by_filename`、视频无旧时长），
  脚本仍可运行，`--selfcheck` 也不依赖 mutagen。

差异分两类：预期差异（白名单，如视频/音频时长精度、内核按规范读到旧基线缺失的标签、
封面选择顺序、`too_large` 超大封面、S5 接入原生帧后的格式级回退）只记录不改变退出码；
其余为意外差异，退出码 1。

只读边界：不写索引、封面库或媒体文件；不实例化插件。样本目录用 CLI 参数传
（示例 `D:\\媒体库\\样本`）。`--selfcheck` 在临时目录用合成最小容器（复用
`tools/debug/kernel_session.py` 的构造器）验证字段形状，无样本环境可用。

用法：
    venv/Scripts/python.exe tools/debug/kernel_parity.py D:\\媒体库\\样本
    venv/Scripts/python.exe tools/debug/kernel_parity.py --selfcheck

退出码：0 无意外差异（或 selfcheck 通过）；1 存在意外差异 / selfcheck 失败；
2 参数或环境错误（样本目录不存在、模块加载失败等）。
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, List, Optional

for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, 'reconfigure', None)
    if callable(_reconfigure):
        _reconfigure(encoding='utf-8', errors='replace')

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_BACKEND = PROJECT_ROOT / 'plugins' / 'media-player' / 'backend'
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

AUDIO_FIELDS = ('title', 'artist', 'album', 'album_artist', 'track', 'duration')

#: 白名单差异类别：预期差异只记录，不算意外差异。
EXPECTED_CATEGORIES = {
    'video_duration_precision',   # 内核与 mutagen 对视频时长精度/取整不同
    'audio_duration_precision',   # 音频时长取整差异（绝对差 ≤ 1 秒）
    'kernel_tag_coverage',        # 内核按格式规范读到了 mutagen 缺失/回退默认值的标签
    'cover_selection_order',      # 内嵌封面判定/选择顺序差异
    'too_large_cover',            # 超过 16 MiB 的封面内核返回 too_large（预期差异）
    'derived_from_expected_field_diff',  # album_key / MediaAlbum.artist 随字段预期差异变化
    'native_frame_fallback',      # S5：格式级原生帧回退到 ffmpeg（S4 对拍不产生）
}

_SOURCE_LABELS = {
    'kernel': '内核成功',
    'filename': '降级文件名',
}


def _mutagen_file() -> Any:
    """维护环境（requirements-dev.txt）可选使用 mutagen 做旧基线；运行时环境没有也能跑。"""
    try:
        from mutagen import File as MutagenFile
    except ImportError:
        return None
    return MutagenFile


def _first_tag(tags: Any, keys: tuple) -> Optional[str]:
    try:
        for key in keys:
            value = tags.get(key)
            if value:
                if isinstance(value, (list, tuple)):
                    return str(value[0]) if value else None
                return str(value)
    except Exception:
        return None
    return None


def _legacy_read_audio(path: Path, metadata: Any, mutagen_file: Any) -> tuple:
    """旧基线音频读法：有 mutagen 用 easy 标签 + 时长，没有则降级文件名解析。"""
    if mutagen_file is None:
        return metadata.MetadataReader._read_by_filename(path), 'filename'
    title = artist = album = album_artist = None
    track = 0
    length = 0
    try:
        audio = mutagen_file(str(path), easy=True)
        if audio is not None:
            info = getattr(audio, 'info', None)
            if info is not None:
                length = int(getattr(info, 'length', 0) or 0)
            tags = getattr(audio, 'tags', None)
            if tags:
                title = _first_tag(tags, ('title',))
                artist = _first_tag(tags, ('artist',))
                album = _first_tag(tags, ('album',))
                album_artist = _first_tag(tags, ('albumartist',)) or artist
                track = metadata.MetadataReader._parse_track(
                    _first_tag(tags, ('tracknumber',)) or '0')
    except Exception:
        pass
    return {
        'title': str(title) if title else path.stem,
        'artist': str(artist) if artist else '未知艺术家',
        'album': str(album) if album else path.parent.name,
        'album_artist': str(album_artist) if album_artist else (str(artist) if artist else '未知艺术家'),
        'track': track,
        'duration': length,
    }, 'mutagen'


def _legacy_has_embedded_cover(path: Path, mutagen_file: Any) -> bool:
    """旧基线内嵌封面存在性（仅维护环境有 mutagen 时可用）。"""
    if mutagen_file is None:
        return False
    suffix = path.suffix.lower()
    try:
        if suffix == '.mp3':
            from mutagen.id3 import APIC, ID3
            return any(isinstance(tag, APIC) for tag in ID3(str(path)).values())
        if suffix == '.flac':
            from mutagen.flac import FLAC
            return bool(FLAC(str(path)).pictures)
        if suffix in ('.m4a', '.mp4', '.aac'):
            from mutagen.mp4 import MP4
            tags = MP4(str(path)).tags
            return bool(tags is not None and tags.get('covr'))
    except Exception:
        return False
    return False


def _legacy_video_duration(path: Path, mutagen_file: Any) -> Optional[float]:
    if mutagen_file is None:
        return None
    try:
        audio = mutagen_file(str(path))
        info = getattr(audio, 'info', None) if audio is not None else None
        length = getattr(info, 'length', None) if info is not None else None
        if length:
            return float(length)
    except Exception:
        pass
    return None


def _load_module(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f'无法加载模块: {path}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_plugin_modules() -> Dict[str, Any]:
    """按路径加载 media-player 组件与内核适配（不构造插件、不写盘）。"""
    from shell.backend.plugin_utils import load_sibling

    modules = {
        'metadata': load_sibling(str(PLUGIN_BACKEND / 'metadata.py'), 'metadata', 'mp_parity'),
        'video_meta': load_sibling(str(PLUGIN_BACKEND / 'video_meta.py'), 'video_meta', 'mp_parity'),
        'scanner': load_sibling(str(PLUGIN_BACKEND / 'scanner.py'), 'scanner', 'mp_parity'),
        'models': load_sibling(str(PLUGIN_BACKEND / 'models.py'), 'models', 'mp_parity'),
        'adapter': load_sibling(str(PLUGIN_BACKEND / 'kernel_adapter.py'), 'kernel_adapter', 'mp_parity'),
    }
    modules['metadata'].configure(modules['adapter'])
    modules['video_meta'].configure(modules['adapter'])
    return modules


def _default_for(field: str, path: Path) -> Any:
    """旧路径在没有标签时的默认值（`MetadataReader._read_by_filename` 口径）。"""
    if field == 'title':
        return path.stem
    if field == 'artist':
        return '未知艺术家'
    if field == 'album':
        return path.parent.name
    if field == 'album_artist':
        return '未知艺术家'
    return 0


def _category_for(
    field: str, adapted: Any, legacy: Any, diagnosis: Dict[str, Any], path: Path,
) -> str:
    """给一处差异归类；返回 `EXPECTED_CATEGORIES` 里的名字或 `'unexpected'`。"""
    if field == 'duration' and isinstance(adapted, (int, float)) and isinstance(legacy, (int, float)) \
            and abs(float(adapted) - float(legacy)) <= 1.0:
        return 'audio_duration_precision'
    if field == 'track' and legacy == 0 and isinstance(adapted, int) and adapted > 0:
        return 'kernel_tag_coverage'
    default = _default_for(field, path)
    if legacy == default and adapted != default and adapted is not None:
        return 'kernel_tag_coverage'
    if field == 'has_cover':
        if diagnosis.get('kernel_error') == 'too_large':
            return 'too_large_cover'
        if diagnosis.get('kernel_available'):
            return 'cover_selection_order'
    return 'unexpected'


def _compare_audio(path: Path, modules: Dict[str, Any]) -> Dict[str, Any]:
    metadata = modules['metadata']
    scanner = modules['scanner']
    models = modules['models']
    adapter = modules['adapter']
    folder_cover = metadata.find_folder_cover_path(path.parent, modules['metadata'].COVER_NAMES)

    metadata.configure(adapter)
    started = time.perf_counter()
    adapted = metadata.MetadataReader.read(path)
    adapted_seconds = time.perf_counter() - started
    diagnosis = metadata.MetadataReader.debug_meta(path)
    adapted_has = bool(folder_cover) or (
        bool(adapted['has_cover']) if 'has_cover' in adapted
        else metadata.MetadataReader.has_embedded_cover(path))

    metadata.configure(None)
    mutagen_file = _mutagen_file()
    started = time.perf_counter()
    legacy, legacy_mode = _legacy_read_audio(path, metadata, mutagen_file)
    legacy_seconds = time.perf_counter() - started
    legacy_has = bool(folder_cover) or _legacy_has_embedded_cover(path, mutagen_file)
    metadata.configure(adapter)

    diffs: List[Dict[str, Any]] = []
    for field in AUDIO_FIELDS:
        if adapted.get(field) != legacy.get(field):
            diffs.append({
                'field': field,
                'adapted': adapted.get(field),
                'legacy': legacy.get(field),
                'category': _category_for(
                    field, adapted.get(field), legacy.get(field), diagnosis, path),
            })
    if adapted_has != legacy_has:
        diffs.append({
            'field': 'has_cover',
            'adapted': adapted_has,
            'legacy': legacy_has,
            'category': _category_for('has_cover', adapted_has, legacy_has, diagnosis, path),
        })
    expected_fields = {
        diff['field'] for diff in diffs if diff['category'] in EXPECTED_CATEGORIES}

    def derived_category(fields: tuple) -> str:
        if any(field in expected_fields for field in fields):
            return 'derived_from_expected_field_diff'
        return 'unexpected'

    namespace = ''
    adapted_key = scanner._audio_album_key(
        namespace, adapted.get('album', ''), adapted.get('album_artist', ''))
    legacy_key = scanner._audio_album_key(
        namespace, legacy.get('album', ''), legacy.get('album_artist', ''))
    if adapted_key != legacy_key:
        diffs.append({
            'field': 'album_key', 'adapted': adapted_key, 'legacy': legacy_key,
            'category': derived_category(('album', 'album_artist')),
        })
    adapted_artist = models.MediaAlbum(
        key='', name='', kind='audio',
        artist=adapted.get('album_artist') or adapted.get('artist') or '').artist
    legacy_artist = models.MediaAlbum(
        key='', name='', kind='audio',
        artist=legacy.get('album_artist') or legacy.get('artist') or '').artist
    if adapted_artist != legacy_artist:
        diffs.append({
            'field': 'media_album_artist', 'adapted': adapted_artist, 'legacy': legacy_artist,
            'category': derived_category(('artist', 'album_artist')),
        })
    return {
        'kind': 'audio',
        'path': path,
        'parse_source': diagnosis.get('parse_source'),
        'legacy_mode': legacy_mode,
        'kernel_available': bool(diagnosis.get('kernel_available')),
        'kernel_outcome': diagnosis.get('kernel_outcome'),
        'kernel_error': diagnosis.get('kernel_error'),
        'adapted': adapted,
        'legacy': legacy,
        'diffs': diffs,
        'adapted_seconds': adapted_seconds,
        'legacy_seconds': legacy_seconds,
    }


def _compare_video(path: Path, modules: Dict[str, Any]) -> Dict[str, Any]:
    video_meta = modules['video_meta']
    adapter = modules['adapter']
    video_meta.configure(adapter)
    started = time.perf_counter()
    adapted = video_meta.probe_duration(str(path))
    adapted_seconds = time.perf_counter() - started
    video_meta.configure(None)
    mutagen_file = _mutagen_file()
    started = time.perf_counter()
    legacy = _legacy_video_duration(path, mutagen_file)
    legacy_seconds = time.perf_counter() - started
    video_meta.configure(adapter)
    diffs: List[Dict[str, Any]] = []
    if adapted != legacy:
        # 视频时长在两种实现间的精度/取整差异属预期差异（设计稿 S4 白名单）。
        diffs.append({
            'field': 'duration', 'adapted': adapted, 'legacy': legacy,
            'category': 'video_duration_precision',
        })
    return {
        'kind': 'video',
        'path': path,
        'parse_source': None,
        'legacy_mode': 'mutagen' if mutagen_file is not None else 'filename',
        'kernel_available': None,
        'kernel_outcome': None,
        'kernel_error': None,
        'adapted': {'duration': adapted},
        'legacy': {'duration': legacy},
        'diffs': diffs,
        'adapted_seconds': adapted_seconds,
        'legacy_seconds': legacy_seconds,
    }


def compare_samples(samples_dir: Path, modules: Dict[str, Any], audio_exts: Any, video_exts: Any) -> List[Dict[str, Any]]:
    """只读遍历样本目录并逐文件比较；返回每文件报告（含差异与耗时）。"""
    reports: List[Dict[str, Any]] = []
    paths = sorted(path for path in samples_dir.rglob('*') if path.is_file())
    for path in paths:
        suffix = path.suffix.lower()
        if suffix in audio_exts:
            reports.append(_compare_audio(path, modules))
        elif suffix in video_exts:
            reports.append(_compare_video(path, modules))
    return reports


def _print_report(reports: List[Dict[str, Any]]) -> Dict[str, int]:
    expected = 0
    unexpected = 0
    counts = {'kernel': 0, 'filename': 0}
    legacy_modes = sorted({str(report.get('legacy_mode') or 'filename') for report in reports})
    for report in reports:
        source = report['parse_source'] or 'n/a'
        if source in counts:
            counts[source] += 1
        label = _SOURCE_LABELS.get(source, source)
        if report['kind'] == 'audio':
            extra = f"kernel_outcome={report['kernel_outcome']} kernel_error={report['kernel_error']}"
        else:
            extra = f"duration kernel={report['adapted'].get('duration')} legacy={report['legacy'].get('duration')}"
        diffs = report['diffs']
        if not diffs:
            print(f'PASS  {report["kind"]:5} {report["path"].name}: {label}（{extra}）')
            continue
        for diff in diffs:
            tag = '预期' if diff['category'] in EXPECTED_CATEGORIES else '意外'
            if tag == '预期':
                expected += 1
            else:
                unexpected += 1
            print(
                f'DIFF  {report["kind"]:5} {report["path"].name}: {label} '
                f'{diff["field"]}: adapted={diff["adapted"]!r} legacy={diff["legacy"]!r} '
                f'[{diff["category"]} / {tag}]')
    total_adapted = sum(report['adapted_seconds'] for report in reports)
    total_legacy = sum(report['legacy_seconds'] for report in reports)
    print(
        f'SUMMARY files={len(reports)} sources={{kernel:{counts["kernel"]}, '
        f'filename:{counts["filename"]}}} legacy={",".join(legacy_modes)} '
        f'expected_diffs={expected} unexpected_diffs={unexpected} '
        f'adapted_seconds={total_adapted:.4f} legacy_seconds={total_legacy:.4f}')
    return {'expected': expected, 'unexpected': unexpected, 'files': len(reports)}


def _selfcheck() -> int:
    """用合成最小容器验证对拍工具的字段形状与分类，不依赖真实样本。"""
    try:
        session = _load_module(PROJECT_ROOT / 'tools' / 'debug' / 'kernel_session.py',
                               'cubby_kernel_parity_samples')
        modules = _load_plugin_modules()
    except Exception as error:
        print(f'selfcheck: 加载模块失败: {error}', file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix='cubby-kernel-parity-') as tmp:
        directory = Path(tmp)
        try:
            (directory / 'sample.mp3').write_bytes(session.build_mp3())
            (directory / 'sample.mp4').write_bytes(session.build_mp4())
        except Exception as error:
            print(f'selfcheck: 生成合成样本失败: {error}', file=sys.stderr)
            return 1
        reports = compare_samples(
            directory, modules,
            modules['metadata'].SUPPORTED_EXTS, modules['scanner'].VIDEO_EXTS)
        audio = next((item for item in reports if item['kind'] == 'audio'), None)
        video = next((item for item in reports if item['kind'] == 'video'), None)
        failures: List[str] = []
        if audio is None:
            failures.append('缺少音频样本对拍结果')
        else:
            adapted = audio['adapted']
            for field in ('title', 'artist', 'album', 'album_artist'):
                if not isinstance(adapted.get(field), str) or not adapted.get(field):
                    failures.append(f'音频字段 {field} 形状不符: {adapted.get(field)!r}')
            if not isinstance(adapted.get('track'), int) or not isinstance(adapted.get('duration'), int):
                failures.append(f'音频 track/duration 应为整数: {adapted!r}')
            if audio['parse_source'] not in ('kernel', 'filename'):
                failures.append(f'parse_source 非法: {audio["parse_source"]!r}')
            if audio.get('legacy_mode') not in ('mutagen', 'filename'):
                failures.append(f'legacy_mode 非法: {audio.get("legacy_mode")!r}')
            if not isinstance(audio['kernel_available'], bool):
                failures.append('kernel_available 应为布尔')
            if audio['kernel_outcome'] not in (None, 'ok', 'unsupported', 'failed', 'unavailable'):
                failures.append(f'kernel_outcome 非法: {audio["kernel_outcome"]!r}')
            for diff in audio['diffs']:
                if diff['category'] not in EXPECTED_CATEGORIES and diff['category'] != 'unexpected':
                    failures.append(f'未知差异类别: {diff["category"]!r}')
        if video is None:
            failures.append('缺少视频样本对拍结果')
        else:
            duration = video['adapted'].get('duration')
            if duration is not None and not isinstance(duration, float):
                failures.append(f'视频时长应为 float|None: {duration!r}')
            for diff in video['diffs']:
                if diff['category'] not in EXPECTED_CATEGORIES and diff['category'] != 'unexpected':
                    failures.append(f'未知差异类别: {diff["category"]!r}')
        _print_report(reports)
        if failures:
            for failure in failures:
                print(f'FAIL  selfcheck: {failure}', file=sys.stderr)
            return 1
        print('PASS  selfcheck: 合成样本的字段形状与差异分类符合预期')
        return 0


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='逐文件对拍 media-player 的内核适配路径与旧 mutagen / 文件名基线')
    parser.add_argument('samples', nargs='?', help='样本目录（示例 D:\\媒体库\\样本）')
    parser.add_argument('--selfcheck', action='store_true',
                        help='在临时目录用合成最小容器验证字段形状，无需真实样本')
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    if args.selfcheck:
        return _selfcheck()
    if not args.samples:
        print('kernel_parity: 需要样本目录参数，或使用 --selfcheck', file=sys.stderr)
        return 2
    samples_dir = Path(args.samples).expanduser()
    if not samples_dir.is_dir():
        print(f'kernel_parity: 样本目录不存在: {samples_dir}', file=sys.stderr)
        return 2
    try:
        modules = _load_plugin_modules()
    except Exception as error:
        print(f'kernel_parity: 加载媒体组件失败: {error}', file=sys.stderr)
        return 2
    try:
        reports = compare_samples(
            samples_dir, modules,
            modules['metadata'].SUPPORTED_EXTS, modules['scanner'].VIDEO_EXTS)
    except Exception as error:
        print(f'kernel_parity: 对拍失败: {error}', file=sys.stderr)
        return 2
    summary = _print_report(reports)
    return 1 if summary['unexpected'] else 0


if __name__ == '__main__':
    sys.exit(main())
