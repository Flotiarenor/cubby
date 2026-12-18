"""media-player 解析接入原生内核（S4）的适配层回归。

覆盖：
- 默认值映射（含 `album_artist` 链式回退）与 `album_key` / `MediaAlbum.artist` 不变；
- 路径形态检查先于任何内核调用；`off` / `missing` 时能力表不可用、不 spawn、不发线协议；
- 能力表缺字段回退且不调用对应内核方法；
- 每条音频只解析一次、`has_cover` 与封面字节同源；
- 封面来源规则：内核 `ok`+`None` / `failed` / `unsupported` 只接目录封面；无内核
  或扩展名未列入 `parsers.embedded_cover` 时不再有内嵌封面来源；
- 视频时长三分支与路径规则；`debug_meta` / `media_kernel_status` 诊断字段与 probe 归一化；
- 封面 generation 切换让旧行失效并由重建覆盖；
- 用假内核（真实协议）走通解析 / 封面 / 视频字段。

运行：
    venv/Scripts/python.exe -m unittest tests.test_media_player_metadata_kernel -v
"""

from __future__ import annotations

import ast
import contextlib
import copy
import os
import sqlite3
import sys
import tempfile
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
from shell.backend.freshness import engine_for
from shell.backend.media_kernel import KernelOutcome
from shell.backend.native_kernel import KernelProcess, KernelRequestError
from shell.backend.plugin_utils import load_sibling
from shell.backend.thumb_cache import ThumbCache
from tests.harness import fake_kernel, kernel_env

mp = load_sibling(str(PLUGIN_BACKEND / 'main.py'), 'main', 'media_player_metadata_kernel_test')
metadata = load_sibling(str(PLUGIN_BACKEND / 'metadata.py'), 'metadata', 'media_player')
video_meta = load_sibling(str(PLUGIN_BACKEND / 'video_meta.py'), 'video_meta', 'media_player')
scanner_module = load_sibling(str(PLUGIN_BACKEND / 'scanner.py'), 'scanner', 'media_player')
models_module = load_sibling(str(PLUGIN_BACKEND / 'models.py'), 'models', 'media_player')
diagnostics_path = PLUGIN_BACKEND / 'diagnostics.py'

_PREVIOUS_KERNEL_ENV = None


def setUpModule() -> None:
    global _PREVIOUS_KERNEL_ENV
    _PREVIOUS_KERNEL_ENV = kernel_env.set_kernel_off()


def tearDownModule() -> None:
    kernel_env.restore_kernel_env(_PREVIOUS_KERNEL_ENV)


def _caps() -> dict:
    return copy.deepcopy(fake_kernel.build_capabilities(fake_kernel.platform_key())['capabilities'])


def _caps_with_fields(kind: str, ext: str, fields: list) -> dict:
    caps = _caps()
    for entry in caps['parsers'][kind]:
        if entry['ext'] == ext:
            entry['fields'] = list(fields)
    return caps


@contextlib.contextmanager
def _kernel(**overrides):
    """替换 `shell.backend.media_kernel` 的门面函数；异常实例作为 side_effect 表示“不得调用”。"""
    stack = contextlib.ExitStack()
    mocks = {}
    try:
        for name, value in overrides.items():
            if isinstance(value, BaseException):
                patcher = mock.patch.object(media_kernel, name, side_effect=value)
            else:
                patcher = mock.patch.object(media_kernel, name, return_value=value)
            mocks[name] = stack.enter_context(patcher)
        yield mocks
    finally:
        stack.close()


@contextlib.contextmanager
def _chdir(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def _syncsafe(value: int) -> bytes:
    return bytes(((value >> 21) & 0x7F, (value >> 14) & 0x7F, (value >> 7) & 0x7F, value & 0x7F))


def _id3_frame(frame_id: bytes, payload: bytes) -> bytes:
    return frame_id + len(payload).to_bytes(4, 'big') + b'\x00\x00' + payload


def _id3_text(frame_id: bytes, text: str) -> bytes:
    return _id3_frame(frame_id, b'\x03' + text.encode('utf-8'))


TINY_PNG = b'\x89PNG\r\n\x1a\n' + b'tiny-cover'


def build_mp3(title: str = 'Song', artist: str = 'Singer', album: str = 'Disc',
              album_artist: str | None = None, track: str = '4',
              cover: bytes | None = None) -> bytes:
    frames = [
        _id3_text(b'TIT2', title),
        _id3_text(b'TPE1', artist),
        _id3_text(b'TALB', album),
        _id3_text(b'TRCK', track),
    ]
    if album_artist is not None:
        frames.append(_id3_text(b'TPE2', album_artist))
    if cover is not None:
        frames.append(_id3_frame(b'APIC', b'\x00' + b'image/png\x00' + b'\x03' + b'\x00' + cover))
    body = b''.join(frames)
    tag = b'ID3\x03\x00\x00' + _syncsafe(len(body)) + body
    audio = b''.join(b'\xff\xfb\x90\x00' + bytes(413) for _ in range(10))
    return tag + audio


class _MetadataKernelBase(unittest.TestCase):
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

    def _write_audio(self, name: str = 'a.mp3', **kwargs) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(build_mp3(**kwargs))
        return path

    def _write_video(self, name: str = 'v.mp4') -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'\x00' * 32)
        return path

    def _write_cover(self, directory: Path, data: bytes = b'FOLDER', name: str = 'cover.jpg') -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        path.write_bytes(data)
        return path

    def _sync(self, plugin) -> dict:
        engine = engine_for(plugin)
        self.assertIsNotNone(engine, 'media-player 必须声明 freshness_spec()')
        assert engine is not None
        engine.spec.min_sync_interval = 0.0
        return engine.sync('', force=True)


class MappingTests(_MetadataKernelBase):
    def test_default_mapping_from_kernel_raw(self) -> None:
        audio = self._write_audio('mapped.mp3')
        raw = {
            'format': 'mp3', 'title': None, 'artist': None, 'album': None,
            'album_artist': None, 'track': 3, 'duration': 42.7, 'has_cover': True,
        }
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('ok', raw)):
            meta = metadata.MetadataReader.read(audio)
        self.assertEqual(meta, {
            'title': 'mapped',
            'artist': '未知艺术家',
            'album': audio.parent.name,
            'album_artist': '未知艺术家',
            'track': 3,
            'duration': 42,
            'has_cover': True,
        })

        raw_chain = dict(raw, title='T', artist='Singer', album='Disc',
                         album_artist=None, track=None, duration=None, has_cover=False)
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('ok', raw_chain)):
            chained = metadata.MetadataReader.read(audio)
        self.assertEqual(chained['album_artist'], 'Singer')
        self.assertEqual(chained['track'], 0)
        self.assertEqual(chained['duration'], 0)
        self.assertIs(chained['has_cover'], False)

    def test_album_artist_chain_and_album_key_unchanged(self) -> None:
        audio = self._write_audio('chain.mp3', artist='Singer', album='Disc',
                                  album_artist=None, track='4')
        plugin = self._make_plugin()
        raw = {
            'format': 'mp3', 'title': 'Song', 'artist': 'Singer', 'album': 'Disc',
            'album_artist': None, 'track': 4, 'duration': 0, 'has_cover': False,
        }
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('ok', raw)):
            kernel_meta = metadata.MetadataReader.read(audio)
            kernel_item = plugin.scanner.build_item(
                audio, self.root, 'ns', 'd', audio.stat(), None)
        self.assertEqual(kernel_meta['album_artist'], 'Singer')
        expected_key = scanner_module._audio_album_key('ns', 'Disc', 'Singer')
        self.assertEqual(expected_key, 'ns//album::Disc||Singer')
        self.assertEqual(kernel_item.album_key, expected_key)
        kernel_model = models_module.MediaAlbum(
            key='k', name='n', kind='audio',
            artist=kernel_meta['album_artist'] or kernel_meta['artist'])
        self.assertEqual(kernel_model.artist, 'Singer')
        self.assertEqual(kernel_item.album_artist, 'Singer')

    def test_single_parse_and_has_cover_same_source(self) -> None:
        audio = self._write_audio('once.mp3', cover=None)
        plugin = self._make_plugin()
        raw = {
            'format': 'mp3', 'title': 'Song', 'artist': 'Singer', 'album': 'Disc',
            'album_artist': None, 'track': 4, 'duration': 0, 'has_cover': True,
        }
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('ok', raw),
                     extract_audio_cover=AssertionError('build_item 不应再取封面')) as mocks, \
                mock.patch.object(metadata.MetadataReader, 'has_embedded_cover',
                                  side_effect=AssertionError('有内部 has_cover 时不应再检测')):
            item = plugin.scanner.build_item(
                audio, self.root, 'ns', 'd', audio.stat(), None)
        self.assertEqual(mocks['parse_audio'].call_count, 1)
        self.assertIs(item.has_cover, True)

        covered = self._write_audio('once-cover.mp3', cover=TINY_PNG)
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('failed', None, 'parse_failed'),
                     extract_audio_cover=AssertionError('failed 不再回退内嵌封面')) as mocks, \
                mock.patch.object(metadata.MetadataReader, 'has_embedded_cover',
                                  side_effect=AssertionError('parse 失败时 has_cover 以内核为准')):
            failed_item = plugin.scanner.build_item(
                covered, self.root, 'ns', 'd', covered.stat(), None)
        self.assertEqual(mocks['parse_audio'].call_count, 1)
        self.assertIs(failed_item.has_cover, False)
        self.assertEqual(failed_item.title, 'once-cover', '失败时降级文件名解析')

    def test_trimmed_capability_falls_back_without_parse(self) -> None:
        audio = self._write_audio('trim.mp3')
        with mock.patch.object(metadata, '_kernel_adapter', None):
            legacy = metadata.MetadataReader.read(audio)
        caps = _caps_with_fields('audio', '.mp3', ['title', 'artist', 'album', 'album_artist',
                                                   'track', 'duration'])
        with _kernel(capabilities=KernelOutcome('ok', caps),
                     parse_audio=AssertionError('能力表缺字段时不得调用 parse_audio')) as mocks:
            meta = metadata.MetadataReader.read(audio)
        self.assertEqual(meta, legacy)
        self.assertEqual(mocks['capabilities'].call_count, 1)

    def test_debug_meta_fields(self) -> None:
        audio = self._write_audio('debug.mp3')
        raw = {
            'format': 'mp3', 'title': 'Kernel Title', 'artist': 'Singer', 'album': 'Disc',
            'album_artist': None, 'track': 4, 'duration': 1.5, 'has_cover': True,
        }
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('ok', raw)):
            info = metadata.MetadataReader.debug_meta(audio)
        self.assertEqual(info['parse_source'], 'kernel')
        self.assertIs(info['kernel_available'], True)
        self.assertEqual(info['kernel_outcome'], 'ok')
        self.assertIsNone(info['kernel_error'])
        self.assertEqual(info['title'], 'Kernel Title')
        self.assertNotIn('parsed', info)

        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('failed', None, 'parse_failed')):
            failed = metadata.MetadataReader.debug_meta(audio)
        self.assertEqual(failed['parse_source'], 'filename')
        self.assertEqual(failed['kernel_outcome'], 'failed')
        self.assertEqual(failed['kernel_error'], 'parse_failed')
        self.assertIs(failed['mutagen_available'], False)
        self.assertNotIn('parsed', failed)
        self.assertNotIn('easy_tags', failed)

        off = metadata.MetadataReader.debug_meta(audio)
        self.assertIs(off['kernel_available'], False)
        self.assertEqual(off['kernel_outcome'], 'unavailable')
        self.assertEqual(off['kernel_error'], 'disabled')
        self.assertEqual(off['parse_source'], 'filename')
        self.assertIs(off['mutagen_available'], False)
        self.assertNotIn('parsed', off)

        plugin = self._make_plugin()
        item = models_module.MediaItem(
            id='item1', path=str(audio), kind='audio', title='t',
            artist='a', album='al', album_key='k')
        plugin.index.publish({'item1': item})
        diag = plugin.diagnostics.debug_meta('item1')
        self.assertEqual(diag['parsed'], item.to_dict())
        self.assertEqual(diag['file'], str(audio))
        self.assertIn('parse_source', diag)
        self.assertIn('kernel_outcome', diag)
        self.assertIn('kernel_error', diag)


class CoverRuleTests(_MetadataKernelBase):
    def test_extract_cover_bytes_kernel_outcomes(self) -> None:
        audio = self._write_audio('cover.mp3', cover=b'EMBED')
        self._write_cover(audio.parent, b'FOLDER')
        caps = KernelOutcome('ok', _caps())
        cases = [
            (KernelOutcome('ok', {'data': b'KERNEL', 'mime': 'image/png'}), b'KERNEL'),
            (KernelOutcome('ok', None), b'FOLDER'),
            (KernelOutcome('failed', None, 'too_large'), b'FOLDER'),
            (KernelOutcome('unsupported', None, 'unsupported_format'), b'FOLDER'),
            (KernelOutcome('unavailable', None, 'cooldown'), b'FOLDER'),
        ]
        for cover_outcome, expected_data in cases:
            with self.subTest(status=cover_outcome.status, code=cover_outcome.error_code), \
                    _kernel(capabilities=caps, extract_audio_cover=cover_outcome):
                self.assertEqual(metadata.MetadataReader.extract_cover_bytes(audio), expected_data)

        with _kernel(capabilities=KernelOutcome('unavailable', None, 'disabled'),
                     extract_audio_cover=AssertionError('内核不可用时不应调用封面方法')):
            self.assertEqual(metadata.MetadataReader.extract_cover_bytes(audio), b'FOLDER')

        unlisted = _caps()
        unlisted['parsers']['embedded_cover'] = ['.flac', '.m4a', '.mp4', '.aac']
        with _kernel(capabilities=KernelOutcome('ok', unlisted),
                     extract_audio_cover=AssertionError('扩展名未列入时不应调用封面方法')):
            self.assertEqual(metadata.MetadataReader.extract_cover_bytes(audio), b'FOLDER')

    def test_extract_cover_without_folder_is_none_when_kernel_cannot_yield(self) -> None:
        audio = self._write_audio('nofolder.mp3', cover=b'EMBED')
        caps = KernelOutcome('ok', _caps())
        for cover_outcome in (
            KernelOutcome('ok', None),
            KernelOutcome('failed', None, 'too_large'),
            KernelOutcome('unsupported', None, 'unsupported_format'),
            KernelOutcome('unavailable', None, 'cooldown'),
        ):
            with self.subTest(status=cover_outcome.status, code=cover_outcome.error_code), \
                    _kernel(capabilities=caps, extract_audio_cover=cover_outcome):
                self.assertIsNone(metadata.MetadataReader.extract_cover_bytes(audio))

        with _kernel(capabilities=KernelOutcome('unavailable', None, 'disabled'),
                     extract_audio_cover=AssertionError('内核不可用时不应调用封面方法')):
            self.assertIsNone(metadata.MetadataReader.extract_cover_bytes(audio))

    def test_has_embedded_cover_uses_kernel_parse_audio_has_cover(self) -> None:
        audio = self._write_audio('presence.mp3', cover=b'EMBED')
        raw = {
            'format': 'mp3', 'title': 'Song', 'artist': 'Singer', 'album': 'Disc',
            'album_artist': None, 'track': 4, 'duration': 0, 'has_cover': True,
        }
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('ok', raw)):
            self.assertTrue(metadata.MetadataReader.has_embedded_cover(audio))

        no_cover = dict(raw, has_cover=False)
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('ok', no_cover)):
            self.assertFalse(metadata.MetadataReader.has_embedded_cover(audio))

        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('failed', None, 'parse_failed')):
            self.assertFalse(metadata.MetadataReader.has_embedded_cover(audio))

        with _kernel(capabilities=KernelOutcome('unavailable', None, 'disabled'),
                     parse_audio=AssertionError('内核不可用时不应调用 parse_audio')):
            self.assertFalse(metadata.MetadataReader.has_embedded_cover(audio))

        unlisted = _caps()
        unlisted['parsers']['embedded_cover'] = ['.flac', '.m4a', '.mp4', '.aac']
        with _kernel(capabilities=KernelOutcome('ok', unlisted),
                     parse_audio=AssertionError('扩展名未列入 embedded_cover 时不应调用 parse_audio')):
            self.assertFalse(metadata.MetadataReader.has_embedded_cover(audio))


class PathAndOffTests(_MetadataKernelBase):
    def test_off_and_missing_do_not_spawn_or_send_protocol_requests(self) -> None:
        self.addCleanup(kernel_env.set_kernel_off)
        audio = self._write_audio('off.mp3', cover=TINY_PNG)
        video = self._write_video('off.mp4')
        with mock.patch.object(native_kernel.subprocess, 'Popen') as popen:
            for expected_error in ('disabled', 'missing'):
                if expected_error == 'missing':
                    os.environ[native_kernel.ENV_VAR] = str(self.tmp / 'missing' / 'cubby-kernel.exe')
                    native_kernel.reset_kernel_for_tests()
                else:
                    kernel_env.set_kernel_off()
                    native_kernel.reset_kernel_for_tests()
                with self.subTest(expected_error=expected_error):
                    with mock.patch.object(media_kernel, 'parse_audio',
                                           side_effect=AssertionError('不得调用 parse_audio')), \
                            mock.patch.object(media_kernel, 'probe_video',
                                              side_effect=AssertionError('不得调用 probe_video')), \
                            mock.patch.object(media_kernel, 'extract_audio_cover',
                                              side_effect=AssertionError('不得调用 extract_audio_cover')), \
                            mock.patch.object(media_kernel, 'capabilities',
                                              wraps=media_kernel.capabilities) as caps_spy:
                        meta = metadata.MetadataReader.read(audio)
                        self.assertEqual(meta['title'], 'off', '无内核时降级文件名解析')
                        self.assertEqual(caps_spy.call_count, 1)
                        self.assertEqual(media_kernel.capabilities().error_code, expected_error)
                        caps_spy.reset_mock()
                        self.assertIsNone(video_meta.probe_duration(str(video)))
                        self.assertEqual(caps_spy.call_count, 1)
                        caps_spy.reset_mock()
                        self.assertIsNone(metadata.MetadataReader.extract_cover_bytes(audio))
                        self.assertEqual(caps_spy.call_count, 1)
                        caps_spy.reset_mock()
                        self.assertFalse(metadata.MetadataReader.has_embedded_cover(audio))
                        self.assertEqual(caps_spy.call_count, 1)
                        caps_spy.reset_mock()
                        diag = metadata.MetadataReader.debug_meta(audio)
                        self.assertEqual(diag['kernel_error'], expected_error)
                        self.assertIs(diag['mutagen_available'], False)
                        self.assertEqual(diag['parse_source'], 'filename')
                        self.assertEqual(caps_spy.call_count, 1)
                    popen.assert_not_called()
            kernel_env.set_kernel_off()
            native_kernel.reset_kernel_for_tests()

    def test_path_shape_rejected_before_kernel_calls(self) -> None:
        relative_audio = self._write_audio('rel.mp3')
        self._write_video('rel.mp4')
        with _chdir(self.root), _kernel(capabilities=AssertionError('路径不合法时不得调用内核'),
                     parse_audio=AssertionError('不得调用'),
                     probe_video=AssertionError('不得调用')):
            meta = metadata.MetadataReader.read(Path('rel.mp3'))
            self.assertEqual(meta['title'], 'rel')
            diag = metadata.MetadataReader.debug_meta(Path('rel.mp3'))
            self.assertEqual(diag['kernel_outcome'], 'failed')
            self.assertEqual(diag['kernel_error'], 'bad_request')
            self.assertIs(diag['kernel_available'], False)
            relative_video = Path('rel.mp4')
            self.assertTrue(relative_video.is_file())
            self.assertIsNone(video_meta.probe_duration('rel.mp4'))

        nul_path = Path(str(relative_audio) + '\x00suffix')
        with _kernel(capabilities=AssertionError('NUL 路径不得调用内核'),
                     parse_audio=AssertionError('不得调用')):
            self.assertEqual(metadata.MetadataReader.read(nul_path)['title'], 'rel')

        missing = self.tmp / 'missing.mp4'
        with _kernel(capabilities=AssertionError('不存在的路径不得调用内核'),
                     probe_video=AssertionError('不得调用')):
            self.assertIsNone(video_meta.probe_duration(str(missing)))


class VideoMetaTests(_MetadataKernelBase):
    def test_probe_duration_branches(self) -> None:
        video = self._write_video('v.mp4')
        caps = KernelOutcome('ok', _caps())

        with _kernel(capabilities=caps,
                     probe_video=KernelOutcome('ok', {'duration': 42.5})) as mocks:
            self.assertEqual(video_meta.probe_duration(str(video)), 42.5)
        self.assertEqual(mocks['probe_video'].call_count, 1)

        with _kernel(capabilities=caps,
                     probe_video=KernelOutcome('ok', {'duration': None})) as mocks:
            self.assertIsNone(video_meta.probe_duration(str(video)))
        self.assertEqual(mocks['probe_video'].call_count, 1)

        for outcome in (
            KernelOutcome('failed', None, 'parse_failed'),
            KernelOutcome('unsupported', None, 'unsupported_format'),
            KernelOutcome('unavailable', None, 'cooldown'),
        ):
            with self.subTest(status=outcome.status, code=outcome.error_code), \
                    _kernel(capabilities=caps, probe_video=outcome):
                self.assertIsNone(video_meta.probe_duration(str(video)))

        with _kernel(capabilities=KernelOutcome('unavailable', None, 'disabled'),
                     probe_video=AssertionError('内核不可用时不得调用 probe_video')):
            self.assertIsNone(video_meta.probe_duration(str(video)))

        trimmed = _caps_with_fields('video', '.mp4', ['width', 'height'])
        with _kernel(capabilities=KernelOutcome('ok', trimmed),
                     probe_video=AssertionError('未声明 duration 时不得调用 probe_video')):
            self.assertIsNone(video_meta.probe_duration(str(video)))

        with mock.patch.object(video_meta, '_kernel_adapter', None):
            self.assertIsNone(video_meta.probe_duration(str(video)))


class DiagnosticsAndGenerationTests(_MetadataKernelBase):
    def test_kernel_status_probe_normalization(self) -> None:
        plugin = self._make_plugin()
        sentinel = {'state': 'ready', 'available': True, 'reason': None}
        cases = [
            (True, True), (False, False), ('true', True), ('false', False),
            ('yes', False), ('TRUE', False), (1, False), (None, False),
        ]
        with mock.patch.object(media_kernel, 'status', return_value=sentinel) as status_spy:
            for raw, expected in cases:
                with self.subTest(raw=raw):
                    status_spy.reset_mock()
                    self.assertEqual(plugin.diagnostics.kernel_status(raw), sentinel)
                    self.assertEqual(status_spy.call_args, mock.call(expected))

    def test_kernel_status_probe_respects_cooldown(self) -> None:
        plugin = self._make_plugin()
        sample = self._write_audio('cooldown.mp3')
        now = [100.0]
        process = KernelProcess(
            argv=kernel_env.fake_kernel_argv('--mode', 'crash'),
            handshake_timeout=1.0,
            restart_window=60.0,
            max_restarts=1,
            cooldown=30.0,
            clock=lambda: now[0],
            sleep=lambda _seconds: None,
        )
        self.addCleanup(process.close)
        native_kernel.reset_kernel_for_tests()
        native_kernel._singleton = process
        self.addCleanup(native_kernel.reset_kernel_for_tests)

        first = plugin.diagnostics.kernel_status(probe=True)
        self.assertEqual(first['state'], 'ready')
        with self.assertRaises(KernelRequestError):
            process.request('parse_audio', {'path': str(sample)}, 1.0)
        restarted = plugin.diagnostics.kernel_status(probe=True)
        self.assertEqual(restarted['state'], 'ready')
        self.assertEqual(restarted['restarts'], 1)
        with self.assertRaises(KernelRequestError):
            process.request('parse_audio', {'path': str(sample)}, 1.0)
        cooled = plugin.diagnostics.kernel_status(probe=True)
        self.assertEqual(cooled['state'], 'unavailable')
        self.assertEqual(cooled['reason'], 'cooldown')
        self.assertEqual(cooled['restarts'], 1)
        self.assertFalse(process.alive)

    def test_diagnostics_does_not_import_native_kernel(self) -> None:
        tree = ast.parse(diagnostics_path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn('native_kernel', alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn('native_kernel', node.module)

    def test_cover_generation_invalidates_old_rows(self) -> None:
        self._write_audio('gen.mp3')
        self._write_cover(self.root, b'FOLDER-NEW')
        plugin = self._make_plugin()
        self._sync(plugin)
        [item] = list(plugin.index.items.values())
        self.assertIs(item.has_cover, True)

        old_cache = ThumbCache(plugin.paths.thumb_db, generation=0)
        self.assertTrue(old_cache.put(item.id, b'OLD', 'image/jpeg', Path(item.path)))
        self.assertTrue(old_cache.has(item.id, Path(item.path)))

        self.assertEqual(scanner_module.COVER_GENERATION, 2)
        self.assertEqual(plugin.covers.cache.generation, scanner_module.COVER_GENERATION)
        refreshed = plugin.covers.get_thumb_data(item.id)
        self.assertIsNotNone(refreshed)
        assert refreshed is not None
        self.assertEqual(refreshed[0], b'FOLDER-NEW', '旧 generation 行应被重算覆盖')
        self.assertFalse(old_cache.has(item.id, Path(item.path)))
        conn = sqlite3.connect(str(plugin.paths.thumb_db))
        try:
            row = conn.execute(
                'SELECT generation FROM thumbs WHERE path = ?', (item.id,)).fetchone()
        finally:
            conn.close()
        self.assertEqual(row, (scanner_module.COVER_GENERATION,))

        image_src = self.tmp / 'img.jpg'
        image_src.write_bytes(b'image')
        image_cache = ThumbCache(plugin.paths.thumb_db, generation=0)
        self.assertTrue(image_cache.put('img.jpg', b'IMG', 'image/jpeg', image_src))
        self.assertTrue(image_cache.has('img.jpg', image_src), '共享媒体根的 image-viewer 行保留')
        self.assertEqual(image_cache.get('img.jpg', image_src), (b'IMG', 'image/jpeg'))

        plugin.covers.rebind()
        self.assertEqual(plugin.covers.cache.generation, scanner_module.COVER_GENERATION)

        empty_root = self.tmp / 'empty-media'
        empty_root.mkdir(parents=True, exist_ok=True)
        empty_plugin = self._make_plugin([empty_root])
        self.assertIsNone(empty_plugin.covers.get_thumb_data('missing'))
        self.assertEqual(empty_plugin.covers.missing(['missing']), {'missing': []})
        self.assertEqual(empty_plugin.covers.cache.generation, scanner_module.COVER_GENERATION)

    def test_refresh_covers_uses_same_kernel_source_as_build_item(self) -> None:
        audio = self._write_audio('novel.mp3', cover=TINY_PNG)
        plugin = self._make_plugin()
        raw = {
            'format': 'mp3', 'title': 'Song', 'artist': 'Singer', 'album': 'Disc',
            'album_artist': None, 'track': 4, 'duration': 0, 'has_cover': False,
        }
        with _kernel(capabilities=KernelOutcome('ok', _caps()),
                     parse_audio=KernelOutcome('ok', raw),
                     extract_audio_cover=KernelOutcome('ok', None)):
            self._sync(plugin)
            [item] = list(plugin.index.items.values())
            self.assertIs(item.has_cover, False,
                          '目录无封面时以内核 has_cover 为准（不再读取内嵌封面）')

            cover = self._write_cover(audio.parent, b'FOLDER')
            os.utime(audio.parent, (1_700_009_100.0, 1_700_009_100.0))
            self._sync(plugin)
            [item] = list(plugin.index.items.values())
            self.assertIs(item.has_cover, True, '目录封面出现后 has_cover 为真')

            cover.unlink()
            os.utime(audio.parent, (1_700_009_200.0, 1_700_009_200.0))
            self._sync(plugin)
            [item] = list(plugin.index.items.values())
            self.assertIs(item.has_cover, False,
                          '_refresh_covers 与建索引同源：内核 ok+None 时只接目录封面')

    def test_fake_kernel_end_to_end(self) -> None:
        audio = self._write_audio('fake.mp3')
        video = self._write_video('fake.mp4')
        process = kernel_env.fake_kernel_process('--mode', 'normal', '--cover-data')
        self.addCleanup(process.close)
        native_kernel.reset_kernel_for_tests()
        native_kernel._singleton = process
        self.addCleanup(native_kernel.reset_kernel_for_tests)
        meta = metadata.MetadataReader.read(audio)
        self.assertEqual(meta, {
            'title': 'fake',
            'artist': 'Fake Artist',
            'album': 'Fake Album',
            'album_artist': 'Fake Artist',
            'track': 3,
            'duration': 123,
            'has_cover': True,
        })
        self.assertEqual(
            metadata.MetadataReader.extract_cover_bytes(audio),
            fake_kernel.FAKE_COVER_BYTES,
        )
        self.assertTrue(metadata.MetadataReader.has_embedded_cover(audio))
        info = metadata.MetadataReader.debug_meta(audio)
        self.assertEqual(info['parse_source'], 'kernel')
        self.assertEqual(info['kernel_outcome'], 'ok')
        self.assertIs(info['kernel_available'], True)
        self.assertEqual(video_meta.probe_duration(str(video)), 42.5)


if __name__ == '__main__':
    unittest.main()
