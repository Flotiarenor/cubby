"""原生内核解析 / 抽帧基准（S8，构建与验收工具）。

用法：
    venv/Scripts/python.exe tools/debug/kernel_bench.py <样本目录>
    venv/Scripts/python.exe tools/debug/kernel_bench.py <样本目录> --json
    venv/Scripts/python.exe tools/debug/kernel_bench.py <样本目录> --kernel-bin <内核> --ffmpeg-bin <ffmpeg>

样本由调用方准备（例如用 ffmpeg 生成真实媒体）；目录不存在或没有插件支持的媒体
文件时以退出码 2 失败，不生成样本、不写媒体文件、不写索引或缓存。输出包含：
- 样本规模与格式分布；
- 每个音频文件的解析耗时（内核适配路径 vs 文件名降级基线）与解析来源；
- 每个视频文件的时长、内核抽帧耗时/成功率/解码器、ffmpeg 通道耗时/成功率与
  `scanner.cover_generator` 回退链耗时；
- 内核进程冷启动耗时、启动后基线内存与负载后内存（WorkingSet / PeakWorkingSet；
  Windows 经 PowerShell 读取，Linux 读 /proc/<pid>/status；平台读不到时为空）。

退出码：0 完成；2 参数/环境问题（样本目录为空、内核缺失、模块加载失败）。ffmpeg 不可用时
不失败，只在输出里标注 ffmpeg 通道不可用。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, 'reconfigure', None)
    if callable(_reconfigure):
        _reconfigure(encoding='utf-8', errors='replace')

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _resolve_kernel(explicit: Optional[str]) -> Optional[Path]:
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get('CUBBY_NATIVE_KERNEL', '').strip()
    if env and not env.startswith('|') and env.lower() not in ('off', 'on'):
        candidates.append(Path(env).expanduser())
    try:
        from shell.backend.native_platform import kernel_relative_path, platform_key
        candidates.append(PROJECT_ROOT / kernel_relative_path(platform_key()))
    except Exception:
        pass
    for candidate in candidates:
        path = candidate if candidate.is_absolute() else PROJECT_ROOT / candidate
        if path.is_file():
            return path.resolve()
    return None


def _load_plugin_modules() -> Dict[str, Any]:
    from shell.backend.plugin_utils import load_sibling

    backend = PROJECT_ROOT / 'plugins' / 'media-player' / 'backend'
    modules = {
        'metadata': load_sibling(str(backend / 'metadata.py'), 'metadata', 'mp_bench'),
        'video_meta': load_sibling(str(backend / 'video_meta.py'), 'video_meta', 'mp_bench'),
        'scanner': load_sibling(str(backend / 'scanner.py'), 'scanner', 'mp_bench'),
        'models': load_sibling(str(backend / 'models.py'), 'models', 'mp_bench'),
        'adapter': load_sibling(str(backend / 'kernel_adapter.py'), 'kernel_adapter', 'mp_bench'),
        'video_ffmpeg': load_sibling(str(backend / 'video_ffmpeg.py'), 'video_ffmpeg', 'mp_bench'),
    }
    modules['metadata'].configure(modules['adapter'])
    modules['video_meta'].configure(modules['adapter'])
    return modules


def _pid_of(process: Any) -> Optional[int]:
    proc = getattr(process, '_process', None)
    pid = getattr(proc, 'pid', None)
    return int(pid) if isinstance(pid, int) else None


def _process_memory(pid: Optional[int]) -> Optional[Dict[str, int]]:
    """读取进程内存：Windows WorkingSet64/PeakWorkingSet64；Linux VmRSS/VmHWM。"""
    if pid is None:
        return None
    if os.name == 'nt':
        script = (
            f'Get-Process -Id {pid} | '
            'Select-Object WorkingSet64,PeakWorkingSet64 | ConvertTo-Json'
        )
        try:
            done = subprocess.run(
                ['powershell', '-NoProfile', '-Command', script],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=15, check=False)
            if done.returncode != 0 or not done.stdout.strip():
                return None
            data = json.loads(done.stdout)
            if not isinstance(data, dict):
                return None
            return {
                'working_set_bytes': int(data.get('WorkingSet64') or 0),
                'peak_working_set_bytes': int(data.get('PeakWorkingSet64') or 0),
            }
        except Exception:
            return None
    if sys.platform.startswith('linux'):
        try:
            text = Path(f'/proc/{pid}/status').read_text(encoding='utf-8')
        except OSError:
            return None
        values: Dict[str, int] = {}
        for line in text.splitlines():
            if line.startswith('VmRSS:'):
                values['working_set_bytes'] = int(line.split()[1]) * 1024
            elif line.startswith('VmHWM:'):
                values['peak_working_set_bytes'] = int(line.split()[1]) * 1024
        return values or None
    return None


def _measure_ms(func: Callable[[], Any], rounds: int) -> Tuple[float, Any]:
    samples: List[float] = []
    result: Any = None
    for _ in range(rounds):
        started = time.perf_counter()
        result = func()
        samples.append((time.perf_counter() - started) * 1000.0)
    return statistics.median(samples), result


def _cold_start_ms(kernel: Path) -> Tuple[Optional[float], Optional[Dict[str, int]]]:
    from shell.backend.native_kernel import KernelProcess

    process: Any = None
    try:
        process = KernelProcess(binary=kernel)
        started = time.perf_counter()
        process.start()
        elapsed = (time.perf_counter() - started) * 1000.0
        return elapsed, _process_memory(_pid_of(process))
    except Exception:
        return None, None
    finally:
        if process is not None:
            try:
                process.close()
            except Exception:
                pass


def _bench_audio(path: Path, modules: Dict[str, Any], rounds: int) -> Dict[str, Any]:
    metadata = modules['metadata']
    adapted_ms, adapted = _measure_ms(lambda: metadata.MetadataReader.read(path), rounds)
    fallback_ms, fallback = _measure_ms(
        lambda: metadata.MetadataReader._read_by_filename(path), rounds)
    diagnosis = metadata.MetadataReader.debug_meta(path)
    differing = [field for field in ('title', 'artist', 'album', 'album_artist', 'track', 'duration')
                 if adapted.get(field) != fallback.get(field)]
    return {
        'file': path.name,
        'format': path.suffix.lower(),
        'parse_source': diagnosis.get('parse_source'),
        'kernel_available': diagnosis.get('kernel_available'),
        'kernel_outcome': diagnosis.get('kernel_outcome'),
        'kernel_error': diagnosis.get('kernel_error'),
        'adapted_ms': round(adapted_ms, 3),
        'fallback_ms': round(fallback_ms, 3),
        'has_cover': adapted.get('has_cover'),
        'differing_fields': differing,
    }


def _bench_video(path: Path, modules: Dict[str, Any], rounds: int,
                 ffmpeg_available: bool) -> Dict[str, Any]:
    from shell.backend import media_kernel

    metadata = modules['metadata']
    video_meta = modules['video_meta']
    scanner = modules['scanner']
    video_ffmpeg = modules['video_ffmpeg']
    models = modules['models']

    duration_ms, duration = _measure_ms(lambda: video_meta.probe_duration(str(path)), rounds)
    seeks = video_ffmpeg.seek_positions(duration)

    def kernel_frame() -> Any:
        return media_kernel.extract_frame(path, seeks=seeks, max_width=640)

    kernel_ms, outcome = _measure_ms(kernel_frame, rounds)
    frame = outcome.value if outcome is not None and outcome.status == 'ok' and isinstance(outcome.value, dict) else None
    kernel_ok = bool(frame and isinstance(frame.get('data'), bytes) and frame.get('data'))

    ffmpeg_row: Dict[str, Any] = {'available': bool(ffmpeg_available)}
    if ffmpeg_available:
        ffmpeg_ms, ffmpeg_data = _measure_ms(
            lambda: video_ffmpeg.extract_frame(str(path), duration=duration), rounds)
        ffmpeg_row.update({
            'ok': bool(ffmpeg_data),
            'ms': round(ffmpeg_ms, 3),
            'bytes': len(ffmpeg_data) if ffmpeg_data else 0,
        })
    else:
        ffmpeg_row.update({'ok': False, 'ms': None, 'bytes': 0})

    scanner_obj = scanner.MediaScanner(
        models, metadata, video_meta, video_ffmpeg)
    cover_ms, cover = _measure_ms(lambda: scanner_obj.cover_generator(path), 1)
    return {
        'file': path.name,
        'format': path.suffix.lower(),
        'duration_ms': round(duration_ms, 3),
        'duration': duration,
        'seeks': seeks,
        'kernel_frame': {
            'ok': kernel_ok,
            'ms': round(kernel_ms, 3),
            'status': getattr(outcome, 'status', None),
            'error': getattr(outcome, 'error_code', None),
            'decoder': frame.get('decoder') if frame else None,
            'bytes': len(frame.get('data', b'')) if frame else 0,
        },
        'ffmpeg_frame': ffmpeg_row,
        'cover_generator': {
            'ok': cover is not None,
            'ms': round(cover_ms, 3),
            'mime': cover[1] if cover else None,
            'bytes': len(cover[0]) if cover else 0,
        },
    }


def _run_bench(samples: Path, kernel: Path, ffmpeg_bin: Optional[str],
               rounds: int) -> Dict[str, Any]:
    from shell.backend import native_kernel

    os.environ[native_kernel.ENV_VAR] = str(kernel)
    native_kernel.reset_kernel_for_tests()
    cold_ms, cold_memory = _cold_start_ms(kernel)
    first_ms: Optional[float] = None
    workload_memory: Optional[Dict[str, int]] = None
    try:
        from shell.backend import media_kernel
        modules = _load_plugin_modules()
        if ffmpeg_bin:
            modules['video_ffmpeg'].configure(ffmpeg_bin)
        metadata = modules['metadata']
        scanner = modules['scanner']
        audio_exts = set(metadata.SUPPORTED_EXTS)
        video_exts = set(scanner.VIDEO_EXTS)
        media = sorted(
            path for path in samples.rglob('*')
            if path.is_file() and path.suffix.lower() in (audio_exts | video_exts)
        )
        if not media:
            raise EnvironmentError('样本目录里没有插件支持的媒体文件')

        started = time.perf_counter()
        capabilities = media_kernel.capabilities()
        first_ms = (time.perf_counter() - started) * 1000.0

        audio_rows: List[Dict[str, Any]] = []
        video_rows: List[Dict[str, Any]] = []
        ffmpeg_available = bool(modules['video_ffmpeg'].find_ffmpeg())
        for path in media:
            if path.suffix.lower() in audio_exts:
                audio_rows.append(_bench_audio(path, modules, rounds))
            else:
                video_rows.append(_bench_video(path, modules, rounds, ffmpeg_available))

        process = native_kernel.get_kernel()
        workload_memory = _process_memory(_pid_of(process))
        formats: Dict[str, int] = {}
        for path in media:
            formats[path.suffix.lower()] = formats.get(path.suffix.lower(), 0) + 1
        return {
            'samples': {'dir': str(samples), 'count': len(media), 'formats': formats},
            'kernel': {
                'binary': str(kernel),
                'cold_start_ms': round(cold_ms, 3) if cold_ms is not None else None,
                'first_capabilities_ms': round(first_ms, 3) if first_ms is not None else None,
                'baseline_memory': cold_memory,
                'workload_memory': workload_memory,
                'capabilities_status': capabilities.status,
                'decoders': ((capabilities.value or {}).get('decoders')
                             if capabilities.status == 'ok' and isinstance(capabilities.value, dict)
                             else None),
            },
            'audio': audio_rows,
            'video': video_rows,
            'ffmpeg_available': ffmpeg_available,
        }
    finally:
        native_kernel.reset_kernel_for_tests()


def _mb(value: Any) -> str:
    if not isinstance(value, int):
        return '-'
    return f'{value / (1024 * 1024):.1f} MiB'


def _format_markdown(report: Dict[str, Any]) -> str:
    samples = report['samples']
    kernel = report['kernel']
    lines = [
        '### kernel_bench 输出',
        '',
        f"- 样本：{samples['count']} 个，格式 {samples['formats']}（目录 `{samples['dir']}`）",
        f"- 内核：`{kernel['binary']}`；冷启动 {kernel['cold_start_ms']} ms；"
        f"首次 capabilities {kernel['first_capabilities_ms']} ms",
        f"- 内存：启动后 {_mb((kernel['baseline_memory'] or {}).get('working_set_bytes'))}"
        f" / 峰值 {_mb((kernel['baseline_memory'] or {}).get('peak_working_set_bytes'))}；"
        f"负载后 {_mb((kernel['workload_memory'] or {}).get('working_set_bytes'))}"
        f" / 峰值 {_mb((kernel['workload_memory'] or {}).get('peak_working_set_bytes'))}",
        f"- 能力表：{kernel['capabilities_status']}；解码器 {kernel['decoders']}",
        '',
        '| 音频文件 | 来源 | 内核结果 | 内核耗时 ms | 文件名基线 ms | 字段差异 |',
        '| --- | --- | --- | --- | --- | --- |',
    ]
    for row in report['audio']:
        lines.append(
            f"| {row['file']} | {row['parse_source']} | {row['kernel_outcome']}"
            f" | {row['adapted_ms']} | {row['fallback_ms']} | {row['differing_fields']} |")
    lines.extend([
        '',
        '| 视频文件 | 时长 s | 内核抽帧 | 内核 ms | 解码器 | ffmpeg 成功 / ms | 回退链成功 / ms |',
        '| --- | --- | --- | --- | --- | --- | --- |',
    ])
    for row in report['video']:
        ffmpeg = row['ffmpeg_frame']
        cover = row['cover_generator']
        lines.append(
            f"| {row['file']} | {row['duration']} | {row['kernel_frame']['ok']}"
            f" | {row['kernel_frame']['ms']} | {row['kernel_frame']['decoder']}"
            f" | {ffmpeg['ok']} / {ffmpeg['ms']} | {cover['ok']} / {cover['ms']} |")
    return '\n'.join(lines)


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='原生内核解析与抽帧基准（样本由调用方准备；只读）')
    parser.add_argument('samples', help='样本目录（含真实音频 / 视频；不存在或没有支持的文件时报错）')
    parser.add_argument('--json', action='store_true', help='输出 JSON 而不是 Markdown')
    parser.add_argument('--kernel-bin', help='内核二进制路径；缺省读 CUBBY_NATIVE_KERNEL 或平台默认路径')
    parser.add_argument('--ffmpeg-bin', help='ffmpeg 可执行文件路径；缺省从 PATH 探测')
    parser.add_argument('--rounds', type=int, default=3, help='每个计时项重复次数（中位数；默认 3）')
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    if args.rounds < 1:
        print('kernel_bench: --rounds 必须 >= 1', file=sys.stderr)
        return 2
    samples = Path(args.samples).expanduser()
    if not samples.is_dir():
        print(f'kernel_bench: 样本目录不存在: {samples}', file=sys.stderr)
        return 2
    kernel = _resolve_kernel(args.kernel_bin)
    if kernel is None:
        print('kernel_bench: 未找到 cubby-kernel；用 --kernel-bin 指定，或先运行 tools/build_native.py',
              file=sys.stderr)
        return 2
    try:
        report = _run_bench(samples.resolve(), kernel, args.ffmpeg_bin, args.rounds)
    except EnvironmentError as error:
        print(f'kernel_bench: {error}', file=sys.stderr)
        return 2
    except Exception as error:
        print(f'kernel_bench: 基准失败: {error}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_markdown(report))
    return 0


if __name__ == '__main__':
    sys.exit(main())
