"""media-player 视频封面接入原生内核与后台预热（S5）回归。

覆盖：
- `video_ffmpeg.seek_positions` 的边界值与 `extract_frame` 对其的使用（前端 canvas 的
  `[10, 30, 60]` 独立保持，两者不统一）；
- `scanner.cover_generator` 视频顺序：目录封面 → 内核平台抽帧 → ffmpeg → None；
  内核成功时不调 ffmpeg、帧 MIME 取内核返回值；内核各种未出帧结果与异常继续回退；
- `CUBBY_NATIVE_KERNEL=off` 时保持既有 ffmpeg 回退且不拉起内核；
- `CoverStore.warm_missing`：对象筛选、limit、stop_event、顺序执行（并发 1）、
  内核不可用时跳过、失败不写缓存；
- `FreshnessProvider.pass_end` 只在权威结论后、后台触发一次预热；非权威不触发；
  `shutdown()`/`on_unload` 置停止事件并有界等待；
- 预热后 `/thumbs`（`CoverStore.get_thumb_data`）直接命中缓存且不经 `media_put_thumb`；
- `COVER_GENERATION` 2 与旧 generation 行失效；并发 `/thumbs` + 假内核无死锁/错配，
  大负载请求并发 ≤ 2；同键并发按 last-write-wins、不做事前 in-flight 合并。

运行：
    venv/Scripts/python.exe -m unittest tests.test_media_player_frame_kernel -v
"""

from __future__ import annotations

import copy
import re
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

PLUGIN_BACKEND = PROJECT_ROOT / 'plugins' / 'media-player' / 'backend'
if str(PLUGIN_BACKEND) not in sys.path:
    sys.path.insert(0, str(PLUGIN_BACKEND))

from shell.backend import media_kernel, native_kernel
from shell.backend.media_kernel import KernelOutcome
from shell.backend.plugin_utils import load_sibling
from shell.backend.thumb_cache import ThumbCache
from tests.harness import fake_kernel, kernel_env

mp = load_sibling(str(PLUGIN_BACKEND / 'main.py'), 'main', 'media_player_frame_kernel_test')
scanner_module = load_sibling(str(PLUGIN_BACKEND / 'scanner.py'), 'scanner', 'media_player')
video_meta_module = load_sibling(str(PLUGIN_BACKEND / 'video_meta.py'), 'video_meta', 'media_player')
ffmpeg_module = load_sibling(str(PLUGIN_BACKEND / 'video_ffmpeg.py'), 'video_ffmpeg', 'media_player')
freshness_module = load_sibling(str(PLUGIN_BACKEND / 'freshness.py'), 'freshness', 'media_player')
models_module = load_sibling(str(PLUGIN_BACKEND / 'models.py'), 'models', 'media_player')
metadata_module = load_sibling(str(PLUGIN_BACKEND / 'metadata.py'), 'metadata', 'media_player')

_PREVIOUS_KERNEL_ENV = None
_AUTHORITATIVE_REPORT = {
    'scoped': False, 'partial': False, 'errors': [], 'unreachable_roots': [],
}


def setUpModule() -> None:
    global _PREVIOUS_KERNEL_ENV
    _PREVIOUS_KERNEL_ENV = kernel_env.set_kernel_off()


def tearDownModule() -> None:
    kernel_env.restore_kernel_env(_PREVIOUS_KERNEL_ENV)


def _caps() -> dict:
    return copy.deepcopy(fake_kernel.build_capabilities(fake_kernel.platform_key())['capabilities'])


def _kernel_ready():
    return mock.patch.object(
        media_kernel, 'capabilities', return_value=KernelOutcome('ok', _caps()))


class _FrameKernelBase(unittest.TestCase):
    def setUp(self) -> None:
        native_kernel.reset_kernel_for_tests()
        self.addCleanup(native_kernel.reset_kernel_for_tests)
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / 'media'
        self.root.mkdir(parents=True, exist_ok=True)

    def _make_plugin(self, roots: list[Path] | None = None):
        configured = roots if roots is not None else [self.root]
        mp.MediaPlayerPlugin._resolved_config = {
            'media_roots': '\n'.join(str(root) for root in configured)}
        self.addCleanup(setattr, mp.MediaPlayerPlugin, '_resolved_config', {})
        plugin = mp.MediaPlayerPlugin(
            {'name': 'media-player'},
            {'directories': {'data_root': str(self.tmp / 'shell-data')}})
        self.addCleanup(plugin.on_unload)
        return plugin

    def _write_video(self, name: str = 'v.mp4', payload: bytes = b'\x00' * 64) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def _write_audio(self, name: str = 'a.mp3', payload: bytes = b'audio-data') -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def _item(self, key: str, path: Path, kind: str = 'video',
              has_cover: bool = True):
        return models_module.MediaItem(
            id=key, path=str(path), kind=kind, title=path.stem,
            artist='Artist', album='Album', album_key='k',
            duration=1.0, size=path.stat().st_size, mtime=path.stat().st_mtime,
            has_cover=has_cover)

    def _publish(self, plugin, *items) -> None:
        plugin.index.publish({item.id: item for item in items})

    def _warm_and_wait(self, plugin, timeout: float = 5.0) -> None:
        thread = plugin.freshness._warm_thread
        if thread is not None:
            thread.join(timeout=timeout)


class SeekPositionsTests(_FrameKernelBase):
    def test_seek_positions_boundaries(self) -> None:
        self.assertEqual(ffmpeg_module.seek_positions(None), [10.0, 3.0, 1.0])
        self.assertEqual(ffmpeg_module.seek_positions(0), [10.0, 3.0, 1.0])
        self.assertEqual(ffmpeg_module.seek_positions(-5), [10.0, 3.0, 1.0])
        self.assertEqual(ffmpeg_module.seek_positions(1.0), [0.5])
        self.assertEqual(ffmpeg_module.seek_positions(10.0), [1.0])
        self.assertEqual(ffmpeg_module.seek_positions(500.0), [50.0])
        self.assertEqual(ffmpeg_module.seek_positions(2000.0), [120.0])
        self.assertEqual(ffmpeg_module.FRAME_TIMEOUT, 30)

    def test_extract_frame_uses_seek_positions(self) -> None:
        calls: list[float] = []

        def fake_run(_ffmpeg: str, _path: str, seek: float):
            calls.append(seek)
            return b'jpeg' if len(calls) == 2 else None

        with mock.patch.object(ffmpeg_module, 'find_ffmpeg', return_value='ffmpeg'), \
                mock.patch.object(ffmpeg_module, '_run', side_effect=fake_run):
            self.assertEqual(ffmpeg_module.extract_frame('v.mp4'), b'jpeg')
        self.assertEqual(calls, [10.0, 3.0], '时长未知时按 seek_positions 的 10/3/1 依次尝试')

        calls.clear()
        with mock.patch.object(ffmpeg_module, 'find_ffmpeg', return_value='ffmpeg'), \
                mock.patch.object(ffmpeg_module, '_run', return_value=b'jpeg') as run_spy:
            self.assertEqual(ffmpeg_module.extract_frame('v.mp4', duration=500.0), b'jpeg')
        self.assertEqual(run_spy.call_args.args[2], 50.0)

    def test_frontend_seek_positions_stay_independent(self) -> None:
        source = (PROJECT_ROOT / 'plugins' / 'media-player' / 'frontend' / 'js'
                  / 'frame-extractor.js').read_text(encoding='utf-8')
        match = re.search(r'function pickSeekPositions\([^)]*\)\s*\{([^}]*)\}', source)
        self.assertIsNotNone(match, 'frame-extractor.js 应保留 pickSeekPositions')
        assert match is not None
        self.assertIn('[10, 30, 60]', match.group(1),
                      '前端 canvas 兜底保持 [10, 30, 60]，本轮不与后端 seek_positions 统一')


class CoverGeneratorTests(_FrameKernelBase):
    def _scanner(self, plugin):
        return plugin.scanner

    def test_directory_cover_wins_without_kernel_or_ffmpeg(self) -> None:
        plugin = self._make_plugin()
        video = self._write_video('folder.mp4')
        cover = video.parent / 'cover.jpg'
        cover.write_bytes(b'\xff\xd8\xfffolder')
        with mock.patch.object(media_kernel, 'extract_frame',
                               side_effect=AssertionError('目录封面存在时不应调内核')), \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  side_effect=AssertionError('目录封面存在时不应调 ffmpeg')), \
                mock.patch.object(video_meta_module, 'probe_duration',
                                  side_effect=AssertionError('目录封面存在时不应探时长')):
            self.assertEqual(self._scanner(plugin).cover_generator(video),
                             (b'\xff\xd8\xfffolder', 'image/jpeg'))

    def test_kernel_success_uses_kernel_mime_and_seeks(self) -> None:
        plugin = self._make_plugin()
        video = self._write_video('kernel.mp4')
        with mock.patch.object(video_meta_module, 'probe_duration', return_value=50.0), \
                mock.patch.object(ffmpeg_module, 'seek_positions',
                                  wraps=ffmpeg_module.seek_positions) as seek_spy, \
                mock.patch.object(media_kernel, 'extract_frame',
                                  return_value=KernelOutcome(
                                      'ok', {'data': b'KFRAME', 'mime': 'image/webp'})) as kernel_spy, \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  side_effect=AssertionError('内核成功时不应调 ffmpeg')):
            self.assertEqual(self._scanner(plugin).cover_generator(video),
                             (b'KFRAME', 'image/webp'))
        kernel_spy.assert_called_once_with(video, seeks=[5.0], max_width=640)
        seek_spy.assert_called_once_with(50.0)

        with mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  return_value=KernelOutcome(
                                      'ok', {'data': b'K2', 'mime': 'image/png'})) as kernel_spy, \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  side_effect=AssertionError('内核成功时不应调 ffmpeg')):
            self.assertEqual(self._scanner(plugin).cover_generator(video),
                             (b'K2', 'image/png'))
        kernel_spy.assert_called_once_with(video, seeks=[10.0, 3.0, 1.0], max_width=640)

    def test_kernel_failures_fall_back_to_ffmpeg(self) -> None:
        plugin = self._make_plugin()
        video = self._write_video('fallback.mp4')
        outcomes = [
            KernelOutcome('unsupported', None, 'decoder_unavailable'),
            KernelOutcome('ok', None, 'frame_unavailable'),
            KernelOutcome('failed', None, 'parse_failed'),
            KernelOutcome('unavailable', None, 'disabled'),
            KernelOutcome('ok', {'data': b'', 'mime': 'image/jpeg'}),
        ]
        for outcome in outcomes:
            with self.subTest(status=outcome.status, code=outcome.error_code), \
                    _kernel_ready(), \
                    mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                    mock.patch.object(media_kernel, 'extract_frame', return_value=outcome), \
                    mock.patch.object(ffmpeg_module, 'extract_frame',
                                      return_value=b'FFMPEG') as ff_spy:
                self.assertEqual(self._scanner(plugin).cover_generator(video),
                                 (b'FFMPEG', 'image/jpeg'))
                ff_spy.assert_called_once()

        with self.subTest(case='kernel exception'), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  side_effect=RuntimeError('boom')), \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  return_value=b'FFMPEG'):
            self.assertEqual(self._scanner(plugin).cover_generator(video),
                             (b'FFMPEG', 'image/jpeg'))

    def test_both_paths_failing_returns_none_and_writes_no_cache(self) -> None:
        plugin = self._make_plugin()
        video = self._write_video('none.mp4')
        item = self._item('none', video)
        self._publish(plugin, item)
        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  return_value=KernelOutcome('failed', None, 'frame_unavailable')), \
                mock.patch.object(ffmpeg_module, 'extract_frame', return_value=None):
            self.assertIsNone(self._scanner(plugin).cover_generator(video))
            self.assertIsNone(plugin.covers.get_thumb_data(item.id))
            self.assertFalse(plugin.covers.cache.has(item.id, video))

    def test_audio_path_unchanged(self) -> None:
        plugin = self._make_plugin()
        audio = self._write_audio('a.mp3')
        png = b'\x89PNG\r\n\x1a\naudio-cover'
        with mock.patch.object(metadata_module.MetadataReader, 'extract_cover_bytes',
                               return_value=png), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  side_effect=AssertionError('音频封面不应走视频抽帧')), \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  side_effect=AssertionError('音频封面不应走 ffmpeg')):
            self.assertEqual(self._scanner(plugin).cover_generator(audio),
                             (png, 'image/png'))

    def test_off_env_keeps_legacy_ffmpeg_behavior(self) -> None:
        kernel_env.set_kernel_off()
        native_kernel.reset_kernel_for_tests()
        plugin = self._make_plugin()
        video = self._write_video('off.mp4')
        with mock.patch.object(native_kernel.subprocess, 'Popen',
                               side_effect=AssertionError('内核关闭时不应 spawn')), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  return_value=b'OFF-FFMPEG') as ff_spy:
            self.assertEqual(self._scanner(plugin).cover_generator(video),
                             (b'OFF-FFMPEG', 'image/jpeg'))
            ff_spy.assert_called_once()


class WarmMissingTests(_FrameKernelBase):
    def test_filters_only_missing_video_items_with_cover(self) -> None:
        plugin = self._make_plugin()
        v1 = self._write_video('v1.mp4')
        v2 = self._write_video('v2.mp4')
        v3 = self._write_video('v3.mp4')
        a1 = self._write_audio('a1.mp3')
        item1 = self._item('v1', v1)
        item2 = self._item('v2', v2)
        item3 = self._item('v3', v3, has_cover=False)
        audio_item = self._item('a1', a1, kind='audio')
        self._publish(plugin, item1, item2, item3, audio_item)
        self.assertTrue(plugin.covers.cache.put(item2.id, b'CACHED', 'image/jpeg', v2))
        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  return_value=KernelOutcome(
                                      'ok', {'data': b'WARM', 'mime': 'image/jpeg'})) as k_spy, \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  side_effect=AssertionError('内核成功时不应调 ffmpeg')):
            summary = plugin.covers.warm_missing()
        self.assertEqual(summary, {
            'processed': 1, 'warmed': 1, 'failed': 0,
            'cancelled': False, 'skipped': False,
        })
        self.assertEqual(k_spy.call_count, 1)
        self.assertEqual(k_spy.call_args.args[0], v1)
        self.assertTrue(plugin.covers.cache.has(item1.id, v1))
        self.assertEqual(plugin.covers.cache.get(item2.id, v2), (b'CACHED', 'image/jpeg'))
        self.assertFalse(plugin.covers.cache.has(item3.id, v3))
        self.assertFalse(plugin.covers.cache.has(audio_item.id, a1))

    def test_limit_and_stop_event(self) -> None:
        plugin = self._make_plugin()
        items = []
        for index in range(3):
            video = self._write_video(f'lim{index}.mp4')
            items.append(self._item(f'lim{index}', video))
        self._publish(plugin, *items)
        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  return_value=KernelOutcome(
                                      'ok', {'data': b'L', 'mime': 'image/jpeg'})) as k_spy:
            first = plugin.covers.warm_missing(limit=2)
            self.assertEqual((first['processed'], first['warmed']), (2, 2))
            remaining = [
                item for item in items
                if not plugin.covers.cache.has(item.id, Path(item.path))]
            self.assertEqual(len(remaining), 1)
            second = plugin.covers.warm_missing(limit=2)
            self.assertEqual((second['processed'], second['warmed']), (1, 1))
            self.assertEqual(k_spy.call_count, 3)

        # stop_event：第一个条目开始后置位，循环在下一个条目开始前停止。
        plugin2 = self._make_plugin([self.tmp / 'stop-media'])
        (self.tmp / 'stop-media').mkdir(parents=True, exist_ok=True)
        stop_items = []
        for index in range(3):
            video = plugin2.paths.root_dir / f'stop{index}.mp4'
            video.write_bytes(b'\x00' * 32)
            stop_items.append(self._item(f'stop{index}', video))
        self._publish(plugin2, *stop_items)
        stop_event = threading.Event()
        calls = []

        def fake_extract(_path, seeks=None, max_width=640, quality=3):
            calls.append(_path)
            stop_event.set()
            return KernelOutcome('ok', {'data': b'S', 'mime': 'image/jpeg'})

        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame', side_effect=fake_extract):
            summary = plugin2.covers.warm_missing(stop_event=stop_event)
        self.assertEqual(summary['processed'], 1)
        self.assertIs(summary['cancelled'], True)
        self.assertEqual(len(calls), 1)

        preset = threading.Event()
        preset.set()
        with mock.patch.object(media_kernel, 'extract_frame',
                               side_effect=AssertionError('预置停止事件时不应生成')):
            skipped = plugin2.covers.warm_missing(stop_event=preset)
        self.assertEqual(skipped['processed'], 0)
        self.assertIs(skipped['cancelled'], True)

    def test_skips_when_kernel_unavailable(self) -> None:
        kernel_env.set_kernel_off()
        native_kernel.reset_kernel_for_tests()
        plugin = self._make_plugin()
        video = self._write_video('skip.mp4')
        item = self._item('skip', video)
        self._publish(plugin, item)
        with mock.patch.object(native_kernel.subprocess, 'Popen',
                               side_effect=AssertionError('内核关闭时不应 spawn')), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  side_effect=AssertionError('内核不可用时不应生成')), \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  side_effect=AssertionError('后台预热内核不可用时不退回 ffmpeg')):
            summary = plugin.covers.warm_missing()
        self.assertIs(summary['skipped'], True)
        self.assertEqual(summary['processed'], 0)
        self.assertFalse(plugin.covers.cache.has(item.id, video))

    def test_failure_does_not_write_cache(self) -> None:
        plugin = self._make_plugin()
        video = self._write_video('bad.mp4')
        item = self._item('bad', video)
        self._publish(plugin, item)
        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  return_value=KernelOutcome('unavailable', None, 'cooldown')), \
                mock.patch.object(ffmpeg_module, 'extract_frame', return_value=None):
            summary = plugin.covers.warm_missing()
        self.assertEqual((summary['processed'], summary['warmed'], summary['failed']),
                         (1, 0, 1))
        self.assertFalse(plugin.covers.cache.has(item.id, video))
        self.assertEqual(plugin.covers.cache.stats()['count'], 0)

    def test_runs_sequentially(self) -> None:
        plugin = self._make_plugin()
        items = []
        for index in range(3):
            video = self._write_video(f'seq{index}.mp4')
            items.append(self._item(f'seq{index}', video))
        self._publish(plugin, *items)
        guard = threading.Lock()
        active = {'now': 0, 'peak': 0}

        def fake_extract(_path, seeks=None, max_width=640, quality=3):
            with guard:
                active['now'] += 1
                active['peak'] = max(active['peak'], active['now'])
            time.sleep(0.02)
            with guard:
                active['now'] -= 1
            return KernelOutcome('ok', {'data': b'Q', 'mime': 'image/jpeg'})

        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame', side_effect=fake_extract):
            summary = plugin.covers.warm_missing()
        self.assertEqual(summary['warmed'], 3)
        self.assertEqual(active['peak'], 1, 'warm_missing 必须顺序执行（并发固定 1）')


class PassEndWarmTests(_FrameKernelBase):
    def test_non_authoritative_reports_do_not_trigger(self) -> None:
        plugin = self._make_plugin()
        reports = [
            {'scoped': True, 'partial': False, 'errors': [], 'unreachable_roots': []},
            {'scoped': False, 'partial': True, 'errors': [], 'unreachable_roots': []},
            {'scoped': False, 'partial': False, 'errors': ['boom'], 'unreachable_roots': []},
            {'scoped': False, 'partial': False, 'errors': [],
             'unreachable_roots': ['D:/unmounted']},
        ]
        with mock.patch.object(plugin.covers, 'warm_missing',
                               side_effect=AssertionError('非权威趟不得触发预热')) as warm_spy:
            for report in reports:
                with self.subTest(report=report):
                    plugin.freshness.pass_end(report, True)
                    self.assertIsNone(plugin.freshness._warm_thread)
            self.assertEqual(warm_spy.call_count, 0)

    def test_authoritative_report_triggers_background_single_flight(self) -> None:
        plugin = self._make_plugin()
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow_warm(stop_event=None, limit=None):
            calls.append(stop_event)
            entered.set()
            release.wait(3.0)
            return {'processed': 0, 'warmed': 0, 'failed': 0,
                    'cancelled': False, 'skipped': False}

        with mock.patch.object(plugin.covers, 'warm_missing', side_effect=slow_warm):
            started = time.monotonic()
            report = plugin.freshness.pass_end(dict(_AUTHORITATIVE_REPORT), True)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.5, 'pass_end 不得阻塞在预热上')
            self.assertIn('verified', report)
            self.assertTrue(entered.wait(2.0), '权威趟应在后台启动预热')
            self.assertEqual(len(calls), 1)
            self.assertIs(calls[0], plugin.freshness._warm_stop)
            self.assertTrue(plugin.freshness._warm_thread.is_alive())
            # 上一轮预热未结束时再次权威趟不启动第二个（并发固定 1）。
            plugin.freshness.pass_end(dict(_AUTHORITATIVE_REPORT), True)
            self.assertEqual(len(calls), 1)
            release.set()
            self._warm_and_wait(plugin)
            self.assertFalse(plugin.freshness._warm_thread.is_alive())
            # 上一轮结束后下一趟权威刷新可再次触发。
            plugin.freshness.pass_end(dict(_AUTHORITATIVE_REPORT), True)
            self.assertEqual(len(calls), 2)
            release.set()
            self._warm_and_wait(plugin)

    def test_authoritative_pass_warms_and_thumbs_hits_cache_without_put(self) -> None:
        plugin = self._make_plugin()
        video = self._write_video('prewarm.mp4')
        item = self._item('prewarm', video)
        self._publish(plugin, item)
        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=10.0), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  return_value=KernelOutcome(
                                      'ok', {'data': b'PREWARM', 'mime': 'image/jpeg'})) as k_spy, \
                mock.patch.object(plugin.covers, 'put',
                                  side_effect=AssertionError('不应有 media_put_thumb 回写')):
            plugin.freshness.pass_end(dict(_AUTHORITATIVE_REPORT), True)
            self._warm_and_wait(plugin)
            self.assertEqual(k_spy.call_count, 1)
            self.assertEqual(plugin.get_thumb_data(item.id), (b'PREWARM', 'image/jpeg'))
            self.assertEqual(k_spy.call_count, 1, '/thumbs 应直接命中预热缓存，不再生成')
            self.assertTrue(plugin.covers.cache.has(item.id, video))

    def test_shutdown_stops_warm_and_is_bounded(self) -> None:
        plugin = self._make_plugin()
        started = threading.Event()
        stop_seen = threading.Event()

        def cooperative_warm(stop_event=None, limit=None):
            started.set()
            if stop_event is not None:
                stop_seen.set() if stop_event.wait(3.0) else None
            return {'processed': 0, 'warmed': 0, 'failed': 0,
                    'cancelled': True, 'skipped': False}

        with mock.patch.object(plugin.covers, 'warm_missing', side_effect=cooperative_warm):
            plugin.freshness.pass_end(dict(_AUTHORITATIVE_REPORT), True)
            self.assertTrue(started.wait(2.0))
            before = time.monotonic()
            plugin.on_unload()
            elapsed = time.monotonic() - before
        self.assertTrue(plugin.freshness._warm_stop.is_set())
        self.assertTrue(stop_seen.is_set())
        self.assertLess(elapsed, freshness_module.WARM_STOP_WAIT + 0.8)
        self.assertFalse(plugin.freshness._warm_thread.is_alive())

        # 已关闭后的权威趟不再启动预热。
        with mock.patch.object(plugin.covers, 'warm_missing',
                               side_effect=AssertionError('关闭后不应重启预热')):
            plugin.freshness.pass_end(dict(_AUTHORITATIVE_REPORT), True)

        # 不配合停止事件的阻塞生成器：join 有界返回，不挂住退出；释放后线程自行结束。
        plugin2 = self._make_plugin([self.tmp / 'block-media'])
        (self.tmp / 'block-media').mkdir(parents=True, exist_ok=True)
        started2 = threading.Event()
        release = threading.Event()

        def blocking_warm(stop_event=None, limit=None):
            started2.set()
            release.wait(5.0)
            return {'processed': 0, 'warmed': 0, 'failed': 0,
                    'cancelled': False, 'skipped': False}

        with mock.patch.object(plugin2.covers, 'warm_missing', side_effect=blocking_warm):
            plugin2.freshness.pass_end(dict(_AUTHORITATIVE_REPORT), True)
            self.assertTrue(started2.wait(2.0))
            before = time.monotonic()
            plugin2.freshness.shutdown()
            elapsed = time.monotonic() - before
            self.assertLess(elapsed, freshness_module.WARM_STOP_WAIT + 0.8,
                             'shutdown 等待预热必须有界')
            self.assertTrue(plugin2.freshness._warm_thread.is_alive())
            release.set()
            plugin2.freshness._warm_thread.join(2.0)
            self.assertFalse(plugin2.freshness._warm_thread.is_alive())


class GenerationAndConcurrencyTests(_FrameKernelBase):
    def test_cover_generation_incremented_and_old_row_invalidated(self) -> None:
        self.assertEqual(scanner_module.INDEX_VERSION, 6)
        self.assertEqual(scanner_module.COVER_GENERATION, 2)
        plugin = self._make_plugin()
        video = self._write_video('gen.mp4')
        item = self._item('gen', video)
        self._publish(plugin, item)
        old_cache = ThumbCache(plugin.paths.thumb_db, generation=1)
        self.assertTrue(old_cache.put(item.id, b'OLD-GEN-1', 'image/jpeg', video))
        self.assertTrue(old_cache.has(item.id, video))
        self.assertEqual(plugin.covers.cache.generation, 2)
        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame',
                                  return_value=KernelOutcome(
                                      'ok', {'data': b'NEW-GEN-2', 'mime': 'image/jpeg'})), \
                mock.patch.object(ffmpeg_module, 'extract_frame',
                                  side_effect=AssertionError('内核成功时不应调 ffmpeg')):
            refreshed = plugin.covers.get_thumb_data(item.id)
        self.assertEqual(refreshed, (b'NEW-GEN-2', 'image/jpeg'))
        self.assertFalse(old_cache.has(item.id, video), '旧 generation 行应自动失效')
        self.assertTrue(plugin.covers.cache.has(item.id, video))

    def test_concurrent_thumbs_with_fake_kernel(self) -> None:
        process = kernel_env.fake_kernel_process(
            '--mode', 'concurrent', '--delay-method', 'extract_frame', '0.2')
        self.addCleanup(process.close)
        native_kernel.reset_kernel_for_tests()
        native_kernel._singleton = process
        self.addCleanup(native_kernel.reset_kernel_for_tests)
        plugin = self._make_plugin()
        items = []
        for index in range(8):
            video = self._write_video(f'c{index}.mp4', b'\x00' * 64)
            item = self._item(f'c{index}', video)
            items.append(item)
        self._publish(plugin, *items)
        results: dict[str, object] = {}
        errors: list[BaseException] = []
        barrier = threading.Barrier(8)

        def worker(item) -> None:
            try:
                barrier.wait(timeout=5.0)
                results[item.id] = plugin.covers.get_thumb_data(item.id)
            except BaseException as exc:
                errors.append(exc)

        with mock.patch.object(video_meta_module, 'probe_duration', return_value=42.5):
            threads = [threading.Thread(target=worker, args=(item,)) for item in items]
            for thread in threads:
                thread.start()
            peak = 0
            deadline = time.monotonic() + 15.0
            while any(thread.is_alive() for thread in threads) and time.monotonic() < deadline:
                peak = max(peak, len(process._pending))
                time.sleep(0.01)
            for thread in threads:
                thread.join(timeout=15.0)
        self.assertFalse(errors, f'并发 /thumbs 失败: {errors!r}')
        self.assertEqual(len(results), 8)
        for result in results.values():
            self.assertEqual(result, (fake_kernel.FAKE_FRAME_BYTES, fake_kernel.FAKE_FRAME_MIME))
        self.assertLessEqual(peak, 2, '含二进制负载的请求并发不得超过 2')

    def test_same_key_concurrent_requests_last_write_wins(self) -> None:
        plugin = self._make_plugin()
        video = self._write_video('same.mp4')
        item = self._item('same', video)
        self._publish(plugin, item)
        barrier = threading.Barrier(2)
        payloads = [b'FIRST', b'SECOND']
        counter = {'value': 0}
        guard = threading.Lock()

        def fake_extract(_path, seeks=None, max_width=640, quality=3):
            with guard:
                index = counter['value']
                counter['value'] += 1
            barrier.wait(timeout=5.0)
            return KernelOutcome('ok', {'data': payloads[index], 'mime': 'image/jpeg'})

        results: list[object] = []

        def worker() -> None:
            results.append(plugin.covers.get_thumb_data(item.id))

        with _kernel_ready(), \
                mock.patch.object(video_meta_module, 'probe_duration', return_value=None), \
                mock.patch.object(media_kernel, 'extract_frame', side_effect=fake_extract):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10.0)
            self.assertEqual(counter['value'], 2, '同键并发不做 in-flight 合并，各自生成')
            cached = plugin.covers.get_thumb_data(item.id)
        self.assertEqual(sorted(result[0] for result in results), [b'FIRST', b'SECOND'])
        self.assertIn(cached[0], (b'FIRST', b'SECOND'), '缓存按 last-write-wins 保留一版')
        self.assertEqual(counter['value'], 2, '命中缓存后不再调用生成器')


if __name__ == '__main__':
    unittest.main()
