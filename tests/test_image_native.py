"""进程内 Rust 图像库 ctypes 适配层单元测试（不需要真实动态库或 Pillow）。"""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import image_native


class _FakeFunction:
    def __init__(self, func):
        self.func = func
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.func(*args)


class _FakeNative:
    """模拟 cubby_image_ffi ABI v1 的 ctypes 调用面，记录缓冲/句柄生命周期。"""

    def __init__(self, code=0, payload=b'NATIVE', mime=b'image/png',
                 width=30, height=20, frames=1, fmt=2):
        self.path = 'fake-cubby-image'
        self.abi_version = 1
        self.code = code
        self.payload = payload
        self.mime = mime
        self.width = width
        self.height = height
        self.frames = frames
        self.format = fmt
        self.calls = []
        self.free_calls = []
        self.allocated = []
        self.trigger_calls = []
        self.cancel_free_calls = []
        self.cancel_handles = []
        self.next_cancel_handle = 0x1000
        self.buffer_free_decoy_calls = 0
        self.default_max_decode_pixels = 100_000_000
        self.default_max_animation_output_bytes = 64 * 1024 * 1024
        self.cdll = SimpleNamespace()
        self._install()

    def _install(self):
        c = self.cdll
        c.cubby_image_abi_version = _FakeFunction(lambda: self.abi_version)
        c.cubby_image_default_limits = _FakeFunction(self._default_limits)
        c.cubby_image_cancel_create = _FakeFunction(self._cancel_create)
        c.cubby_image_cancel_trigger = _FakeFunction(self._cancel_trigger)
        c.cubby_image_cancel_free = _FakeFunction(self._cancel_free)
        c.cubby_image_buffer_free = _FakeFunction(self._buffer_free)
        c.cubby_image_thumbnail = _FakeFunction(self._thumbnail)
        c.cubby_image_dimensions = _FakeFunction(self._dimensions)
        c.cubby_image_dhash = _FakeFunction(self._dhash)
        c.cubby_image_gif_to_webp = _FakeFunction(self._gif)
        c.cubby_image_ugoira_to_webp = _FakeFunction(self._ugoira)
        c.cubby_image_reorder_strips = _FakeFunction(self._strips)

    def _fill(self, out_ptr, payload, mime, width, height, frames, fmt):
        buf = ctypes.cast(out_ptr, ctypes.POINTER(image_native.CubbyImageBuffer)).contents
        array = (ctypes.c_uint8 * len(payload)).from_buffer_copy(payload)
        self.allocated.append(array)
        buf.data = ctypes.cast(array, ctypes.POINTER(ctypes.c_uint8))
        buf.len = len(payload)
        buf.width = width
        buf.height = height
        buf.frames = frames
        buf.format = fmt
        buf.mime = mime

    def _return_buffer(self, out_ptr, operation):
        if self.code != 0:
            return self.code
        self._fill(out_ptr, self.payload, self.mime, self.width, self.height,
                   self.frames, self.format)
        return 0

    def _default_limits(self, out_ptr):
        if out_ptr is None:
            return 7
        limits = ctypes.cast(out_ptr, ctypes.POINTER(image_native.CubbyImageLimits)).contents
        limits.max_side = 32768
        limits.max_animation_frames = 2000
        limits.max_decode_pixels = self.default_max_decode_pixels
        limits.max_file_bytes = 512 * 1024 * 1024
        limits.max_thumbnail_output_bytes = 8 * 1024 * 1024
        limits.max_strip_output_bytes = 8 * 1024 * 1024
        limits.max_animation_total_pixels = 400_000_000
        limits.max_animation_output_bytes = self.default_max_animation_output_bytes
        limits.max_animation_frame_bytes = 64 * 1024 * 1024
        return 0

    def _buffer_free(self, buf_ptr):
        buf = buf_ptr._obj
        self.free_calls.append(ctypes.addressof(buf))
        buf.data = None
        buf.len = 0
        buf.width = buf.height = buf.frames = buf.format = 0
        buf.mime = None

    def _cancel_create(self):
        handle = self.next_cancel_handle
        self.next_cancel_handle += 1
        self.cancel_handles.append(handle)
        return handle

    def _cancel_trigger(self, handle):
        self.trigger_calls.append(handle)

    def _cancel_free(self, handle):
        self.cancel_free_calls.append(handle)
        if handle in self.cancel_handles:
            self.cancel_handles.remove(handle)

    def _thumbnail(self, path, max_width, max_height, quality, limits, cancel, out_ptr):
        limits_value = None
        if limits:
            limits_value = ctypes.cast(
                limits, ctypes.POINTER(image_native.CubbyImageLimits)
            ).contents
            limits_value = {name: getattr(limits_value, name)
                            for name, _ in image_native.CubbyImageLimits._fields_}
        self.calls.append(('thumbnail', path, max_width, max_height, quality,
                           limits_value, cancel))
        return self._return_buffer(out_ptr, 'thumbnail')

    def _dimensions(self, path, out_width, out_height, limits):
        self.calls.append(('dimensions', path, limits))
        if self.code != 0:
            return self.code
        ctypes.cast(out_width, ctypes.POINTER(ctypes.c_uint32)).contents.value = self.width
        ctypes.cast(out_height, ctypes.POINTER(ctypes.c_uint32)).contents.value = self.height
        return 0

    def _dhash(self, path, out_hash, limits, cancel):
        self.calls.append(('dhash', path, limits, cancel))
        if self.code != 0:
            return self.code
        ctypes.cast(out_hash, ctypes.POINTER(ctypes.c_uint64)).contents.value = 0x1122334455667788
        return 0

    def _gif(self, path, limits, cancel, out_ptr):
        self.calls.append(('gif_to_webp', path, limits, cancel))
        return self._return_buffer(out_ptr, 'gif_to_webp')

    def _ugoira(self, frame_paths, count, delays, quality, loop_count, limits, cancel, out_ptr):
        paths = [ctypes.cast(frame_paths[i], ctypes.c_char_p).value for i in range(count)]
        delay_values = [delays[i] for i in range(count)]
        self.calls.append(('ugoira_to_webp', paths, delay_values, quality, loop_count,
                           limits, cancel))
        return self._return_buffer(out_ptr, 'ugoira_to_webp')

    def _strips(self, data, length, segments, quality, limits, cancel, out_ptr):
        raw = ctypes.string_at(data, length) if data and length else b''
        self.calls.append(('reorder_strips', raw, segments, quality, limits, cancel))
        return self._return_buffer(out_ptr, 'reorder_strips')


class ImageNativeAdapterTests(unittest.TestCase):
    def setUp(self):
        self._saved = (
            image_native._library, image_native._load_error, image_native._loaded,
            os.environ.get('CUBBY_IMAGE_LIBRARY'), os.environ.get('CUBBY_IMAGE_LIB'),
        )
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._restore)
        self.fake = _FakeNative()
        self._use(self.fake)

    def _restore(self):
        library, error, loaded, env_a, env_b = self._saved
        image_native._library = library
        image_native._load_error = error
        image_native._loaded = loaded
        for name, value in (('CUBBY_IMAGE_LIBRARY', env_a), ('CUBBY_IMAGE_LIB', env_b)):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _use(self, fake):
        image_native._library = fake
        image_native._loaded = True
        image_native._load_error = None

    def _block_real_loading(self):
        patcher = mock.patch.object(image_native, '_default_library_candidates', return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _png(self, name='a.png'):
        path = Path(self.tmp.name) / name
        path.write_bytes(b'fixture')
        return path

    def test_constants_and_ctypes_layout_match_header(self):
        self.assertEqual(image_native.ABI_VERSION, 1)
        self.assertEqual(image_native.OK, 0)
        self.assertEqual(image_native.CUBBY_IMAGE_MAX_PATH_BYTES, 32768)
        self.assertEqual(image_native.GALLERY_MAX_DECODE_PIXELS, 64_000_000)
        self.assertEqual([image_native.ERR_NAMES[i] for i in range(8)], [
            'ok', 'unsupported', 'invalid_image', 'too_large', 'io', 'cancelled',
            'internal', 'invalid_argument',
        ])
        limits = image_native.CubbyImageLimits
        self.assertEqual(ctypes.sizeof(limits), 64)
        expected_offsets = {
            'max_side': 0, 'max_animation_frames': 4, 'max_decode_pixels': 8,
            'max_file_bytes': 16, 'max_thumbnail_output_bytes': 24,
            'max_strip_output_bytes': 32, 'max_animation_total_pixels': 40,
            'max_animation_output_bytes': 48, 'max_animation_frame_bytes': 56,
        }
        for name, offset in expected_offsets.items():
            self.assertEqual(getattr(limits, name).offset, offset, name)
        buf = image_native.CubbyImageBuffer
        self.assertEqual(ctypes.sizeof(buf), 40)
        for name, offset in {
            'data': 0, 'len': 8, 'width': 16, 'height': 20, 'frames': 24,
            'format': 28, 'mime': 32,
        }.items():
            self.assertEqual(getattr(buf, name).offset, offset, name)

    def test_bind_sets_signatures_for_all_twelve_exports(self):
        library = object.__new__(image_native._Library)
        functions = {
            name: _FakeFunction(lambda *a: 0) for name in (
                'cubby_image_abi_version', 'cubby_image_default_limits',
                'cubby_image_cancel_create', 'cubby_image_cancel_trigger',
                'cubby_image_cancel_free', 'cubby_image_buffer_free',
                'cubby_image_thumbnail', 'cubby_image_dimensions', 'cubby_image_dhash',
                'cubby_image_gif_to_webp', 'cubby_image_ugoira_to_webp',
                'cubby_image_reorder_strips',
            )
        }
        for function in functions.values():
            function.restype = 'unset'
        library.cdll = SimpleNamespace(**functions)
        library._bind()
        for name in vars(library.cdll):
            function = getattr(library.cdll, name)
            self.assertIsNotNone(function.argtypes, name)
            self.assertNotEqual(function.restype, 'unset', name)
        self.assertIs(library.cdll.cubby_image_abi_version.restype, ctypes.c_uint32)
        self.assertEqual(library.cdll.cubby_image_thumbnail.argtypes[5], ctypes.c_void_p)
        self.assertEqual(library.cdll.cubby_image_cancel_free.argtypes, [ctypes.c_void_p])

    def test_thumbnail_success_copies_bytes_and_frees_buffer_once(self):
        result = image_native.thumbnail(self._png(), 300, 200, 85)
        self.assertEqual(result.data, b'NATIVE')
        self.assertEqual(result.mime, 'image/png')
        self.assertEqual((result.width, result.height, result.frames, result.format),
                         (30, 20, 1, 2))
        self.assertEqual(result.status, 'ok')
        self.assertEqual(len(self.fake.free_calls), 1)
        op, path, width, height, quality, limits, cancel = self.fake.calls[0]
        self.assertEqual((op, width, height, quality, limits, cancel),
                         ('thumbnail', 300, 200, 85, None, None))
        self.assertTrue(os.path.isabs(path.rstrip(b'\x00').decode('utf-8')))
        self.assertTrue(path.endswith(b'\x00'))

    def test_thumbnail_gallery_budget_takes_larger_of_default_and_requested(self):
        # 桌面默认 100M 不被相册的 64M 下限压低
        result = image_native.thumbnail(self._png(), 100, 100, max_decode_pixels=64_000_000)
        self.assertEqual(result.data, b'NATIVE')
        limits = self.fake.calls[-1][5]
        self.assertEqual(limits['max_decode_pixels'], 100_000_000)
        self.assertEqual(limits['max_side'], 32768)
        self.assertEqual(limits['max_animation_output_bytes'], 64 * 1024 * 1024)
        # Android 移动端默认 40M 被提升到 64M
        self.fake.default_max_decode_pixels = 40_000_000
        image_native.thumbnail(self._png(), 100, 100, max_decode_pixels=64_000_000)
        self.assertEqual(self.fake.calls[-1][5]['max_decode_pixels'], 64_000_000)
        self.assertEqual(self.fake.calls[-1][5]['max_side'], 32768)
        # 显式请求高于默认时取请求值
        image_native.thumbnail(self._png(), 100, 100, max_decode_pixels=120_000_000)
        self.assertEqual(self.fake.calls[-1][5]['max_decode_pixels'], 120_000_000)
        with self.assertRaises(image_native.NativeImageError) as caught:
            image_native.thumbnail(self._png(), 100, 100, max_decode_pixels=0)
        self.assertEqual(caught.exception.code, 7)

    def test_dimensions_dhash_gif_and_strip_success(self):
        self.assertEqual(image_native.dimensions(self._png()), (30, 20))
        self.assertEqual(image_native.dhash(self._png()), 0x1122334455667788)
        gif = image_native.gif_to_webp(self._png('a.gif'))
        self.assertEqual((gif.data, gif.mime), (b'NATIVE', 'image/png'))
        source = b'raw-compressed-bytes'
        strips = image_native.reorder_strips(source, 4, 75)
        self.assertEqual(strips.data, b'NATIVE')
        self.assertEqual(self.fake.calls[-1][1:4], (source, 4, 75))
        self.assertEqual(len(self.fake.free_calls), 2)

    def test_error_codes_raise_clear_exceptions_and_free_output(self):
        for code in range(1, 8):
            self.fake.code = code
            with self.assertRaises(image_native.NativeImageError) as caught:
                image_native.thumbnail(self._png(), 10, 10)
            error = caught.exception
            self.assertEqual((error.code, error.status, error.operation),
                             (code, image_native.ERR_NAMES[code], 'thumbnail'))
            self.assertIn(str(code), str(error))
        self.assertEqual(len(self.fake.free_calls), 7, '每个错误路径也调用 buffer_free 兜底')

        self.fake.code = 99
        with self.assertRaises(image_native.NativeImageError) as caught:
            image_native.gif_to_webp(self._png('x.gif'))
        self.assertEqual((caught.exception.code, caught.exception.status),
                         (99, 'unknown_99'))

        self.fake.code = 2
        with self.assertRaises(image_native.NativeImageError) as caught:
            image_native.dimensions(self._png())
        self.assertEqual((caught.exception.operation, caught.exception.status),
                         ('dimensions', 'invalid_image'))
        with self.assertRaises(image_native.NativeImageError) as caught:
            image_native.dhash(self._png())
        self.assertEqual(caught.exception.status, 'invalid_image')

    def test_buffer_free_exception_path_is_single_free(self):
        self.fake.payload = b''
        self.fake.mime = b'image/jpeg'
        self.assertEqual(image_native.gif_to_webp(self._png('empty.gif')).data, b'')
        self.assertEqual(len(self.fake.free_calls), 1)
        self.fake.code = 3
        with self.assertRaises(image_native.NativeImageError):
            image_native.gif_to_webp(self._png('big.gif'))
        self.assertEqual(len(self.fake.free_calls), 2)

    def test_path_normalization_and_rejections(self):
        old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, old_cwd)
        image_native.dhash('rel.png')
        sent = self.fake.calls[-1][1]
        self.assertEqual(sent.rstrip(b'\x00'), str(Path(self.tmp.name) / 'rel.png').encode('utf-8'))

        bad_paths = [b'bytes.png', '', 'bad\x00name.png', 'x' * 32769]
        if os.name != 'nt':
            bad_paths.append('bad\udcff.png')
        for bad in bad_paths:
            with self.subTest(path=bad):
                with self.assertRaises(image_native.NativeImageError) as caught:
                    image_native.dhash(bad)
                self.assertEqual((caught.exception.operation, caught.exception.code),
                                 ('path', 7))

    def test_ugoira_paths_delays_quality_and_loop(self):
        first = self._png('1.png')
        second = self._png('2.jpg')
        result = image_native.ugoira_to_webp([first, second], [80, 120], quality=90.0,
                                              loop_count=3)
        self.assertEqual((result.data, result.frames), (b'NATIVE', 1))
        op, paths, delays, quality, loop_count, limits, cancel = self.fake.calls[-1]
        self.assertEqual(op, 'ugoira_to_webp')
        self.assertEqual(paths, [os.path.abspath(first).encode('utf-8'),
                                 os.path.abspath(second).encode('utf-8')])
        self.assertEqual(delays, [80, 120])
        self.assertAlmostEqual(quality, 90.0, places=4)
        self.assertEqual((loop_count, limits, cancel), (3, None, None))
        self.assertEqual(len(self.fake.free_calls), 1)
        with self.assertRaises(ValueError):
            image_native.ugoira_to_webp([first], [80, 120])
        with self.assertRaises(ValueError):
            image_native.ugoira_to_webp([], [])
        with self.assertRaises(image_native.NativeImageError) as caught:
            image_native.ugoira_to_webp([first, '\udcff.jpg'], [80, 80])
        self.assertEqual(caught.exception.code, 7)

    def test_cancel_handle_trigger_close_and_not_freed_early(self):
        self.fake.cdll.cubby_image_dhash = _FakeFunction(self.fake._dhash)
        handle = image_native.Cancel()
        self.assertFalse(handle.closed)
        self.assertEqual(self.fake.cancel_handles, [0x1000])
        value = image_native.dhash(self._png(), cancel=handle)
        self.assertEqual(value, 0x1122334455667788)
        self.assertEqual(self.fake.calls[-1][3], 0x1000)
        self.assertEqual(self.fake.cancel_free_calls, [],
                         '适配层不得在调用返回前释放调用方句柄')
        handle.trigger()
        self.assertEqual(self.fake.trigger_calls, [0x1000])
        handle.close()
        handle.close()
        self.assertTrue(handle.closed)
        self.assertEqual(self.fake.cancel_free_calls, [0x1000], '重复 close 不得二次 free')
        handle.trigger()
        self.assertEqual(self.fake.trigger_calls, [0x1000], '释放后 trigger 不再访问句柄')

        with self.assertRaises(image_native.NativeImageError) as caught:
            image_native.dhash(self._png(), cancel=handle)
        self.assertEqual((caught.exception.operation, caught.exception.code), ('cancel', 7))

    def test_cancel_can_be_triggered_from_another_thread_while_call_runs(self):
        handle = image_native.Cancel()
        entered = threading.Event()
        release = threading.Event()
        original = self.fake._dhash

        def slow_dhash(path, out_hash, limits, cancel):
            entered.set()
            self.assertTrue(release.wait(5))
            self.assertEqual(cancel, 0x1000)
            self.assertEqual(self.fake.trigger_calls, [0x1000])
            return original(path, out_hash, limits, cancel)

        self.fake.cdll.cubby_image_dhash = _FakeFunction(slow_dhash)
        result = {}
        worker = threading.Thread(
            target=lambda: result.setdefault('value', image_native.dhash(self._png(), cancel=handle)),
        )
        worker.start()
        self.assertTrue(entered.wait(5))
        handle.trigger()
        release.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result['value'], 0x1122334455667788)
        self.assertEqual(self.fake.cancel_free_calls, [])
        handle.close()
        self.assertEqual(self.fake.cancel_free_calls, [0x1000])

    def test_cancel_concurrent_close_and_trigger_frees_once_and_del_cleans_up(self):
        handle = image_native.Cancel()
        barrier = threading.Barrier(8)
        errors: list[BaseException] = []

        def worker(index: int) -> None:
            try:
                barrier.wait(timeout=5)
                if index % 2 == 0:
                    handle.trigger()
                else:
                    handle.close()
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertTrue(handle.closed)
        self.assertEqual(self.fake.cancel_free_calls, [0x1000])

        leaked = image_native.Cancel()
        leaked_id = self.fake.cancel_handles[-1]
        del leaked
        self.assertIn(leaked_id, self.fake.cancel_free_calls)

    def test_integer_bounds_validation_rejects_out_of_range_before_ctypes(self):
        png = self._png()
        for kwargs in (
            {'max_width': 0, 'max_height': 100},
            {'max_width': 4097, 'max_height': 100},
            {'max_width': (1 << 32) + 10, 'max_height': 100},
            {'max_width': 100, 'max_height': 0},
            {'max_width': 100, 'max_height': 4097},
            {'max_width': 100, 'max_height': 100, 'quality': 0},
            {'max_width': 100, 'max_height': 100, 'quality': 101},
            {'max_width': 100, 'max_height': 100, 'quality': 257},
        ):
            with self.subTest(op='thumbnail', kwargs=kwargs):
                with self.assertRaises(image_native.NativeImageError) as caught:
                    image_native.thumbnail(png, **kwargs)
                self.assertEqual((caught.exception.operation, caught.exception.code),
                                 ('thumbnail', 7))
        for segments, quality in ((-1, 75), (257, 75), (4, 0), (4, 101), (4, 257)):
            with self.subTest(op='reorder_strips', segments=segments, quality=quality):
                with self.assertRaises(image_native.NativeImageError) as caught:
                    image_native.reorder_strips(b'raw', segments, quality)
                self.assertEqual((caught.exception.operation, caught.exception.code),
                                 ('reorder_strips', 7))
        for quality, loop_count in ((-0.1, 0), (100.1, 0), (float('nan'), 0), (80.0, -1), (80.0, 65536)):
            with self.subTest(op='ugoira_to_webp', quality=quality, loop_count=loop_count):
                with self.assertRaises(image_native.NativeImageError) as caught:
                    image_native.ugoira_to_webp([png], [80], quality=quality, loop_count=loop_count)
                self.assertEqual((caught.exception.operation, caught.exception.code),
                                 ('ugoira_to_webp', 7))
        self.assertEqual(self.fake.calls, [], '越界参数应在进入 ctypes 之前被拒绝')

    def test_concurrent_calls_use_independent_buffers(self):
        def fake_thumbnail(path, max_width, max_height, quality, limits, cancel, out_ptr):
            payload = Path(path.rstrip(b'\x00').decode('utf-8')).stem.encode('ascii')
            self.fake._fill(out_ptr, payload, b'image/png', 10, 10, 1, 2)
            return 0

        with mock.patch.object(self.fake.cdll, 'cubby_image_thumbnail',
                               _FakeFunction(fake_thumbnail)), ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda index: image_native.thumbnail(self._png(f'{index}.png'), 10, 10).data,
                range(16),
            ))
        self.assertEqual(sorted(results), sorted(str(i).encode('ascii') for i in range(16)))
        self.assertEqual(len(self.fake.free_calls), 16)

    def test_missing_override_and_off_fail_gracefully(self):
        self._block_real_loading()
        os.environ['CUBBY_IMAGE_LIBRARY'] = 'off'
        os.environ.pop('CUBBY_IMAGE_LIB', None)
        self.assertFalse(image_native.reload())
        self.assertFalse(image_native.available())
        self.assertEqual(image_native.status(), {'available': False, 'error': 'disabled'})
        with self.assertRaises(image_native.NativeImageUnavailable):
            image_native.dimensions(self._png())
        with self.assertRaises(image_native.NativeImageUnavailable):
            image_native.Cancel()

        os.environ['CUBBY_IMAGE_LIBRARY'] = 'relative/libcubby_image.so'
        self.assertFalse(image_native.reload())
        self.assertIn('必须是完整库文件路径', image_native.status()['error'])

        missing = Path(self.tmp.name) / 'missing.dll'
        os.environ.pop('CUBBY_IMAGE_LIBRARY', None)
        os.environ['CUBBY_IMAGE_LIB'] = str(missing)
        self.assertFalse(image_native.reload())
        status = image_native.status()
        self.assertFalse(status['available'])
        self.assertIn(str(missing), status['error'])

    def test_configured_library_aliases(self):
        os.environ.pop('CUBBY_IMAGE_LIBRARY', None)
        os.environ['CUBBY_IMAGE_LIB'] = 'off'
        self.assertEqual(image_native._configured_library(), ('off', 'CUBBY_IMAGE_LIB'))
        os.environ['CUBBY_IMAGE_LIBRARY'] = str(Path(self.tmp.name) / 'lib.so')
        self.assertEqual(image_native._configured_library(),
                         (str(Path(self.tmp.name) / 'lib.so'), 'CUBBY_IMAGE_LIBRARY'))

    def test_android_native_library_dir_candidate(self):
        android_dir = Path(self.tmp.name) / 'lib' / 'arm64'
        android_dir.mkdir(parents=True)
        library = android_dir / 'libcubby_image.so'
        library.write_bytes(b'fake')
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in ('CUBBY_IMAGE_LIBRARY', 'CUBBY_IMAGE_LIB'):
                os.environ.pop(key, None)
            os.environ['ANDROID_NATIVE_LIBRARY_DIR'] = str(android_dir)
            with mock.patch.object(image_native, '_is_android', return_value=True):
                candidates = image_native._default_library_candidates()
        self.assertIn(str(library), candidates)

    def test_default_candidates_include_dev_and_frozen_native_dirs(self):
        names = image_native._library_names()
        self.assertTrue(names)
        lib_name = names[0]
        repo_rel = image_native._platform_relative_names()
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in ('CUBBY_IMAGE_LIBRARY', 'CUBBY_IMAGE_LIB', 'ANDROID_NATIVE_LIBRARY_DIR',
                        'NATIVE_LIBRARY_DIR'):
                os.environ.pop(key, None)
            candidates = image_native._default_library_candidates()
        if repo_rel:
            expected = str(PROJECT_ROOT / repo_rel[0])
            if (PROJECT_ROOT / repo_rel[0]).is_file():
                self.assertIn(expected, candidates)
        self.assertTrue(any(Path(c).name == lib_name or c == lib_name for c in candidates))
        frozen_dir = Path(self.tmp.name) / 'frozen'
        lib_dir = frozen_dir / Path(repo_rel[0]).parent if repo_rel else None
        if lib_dir is None:
            return
        lib_dir.mkdir(parents=True)
        frozen_lib = lib_dir / Path(repo_rel[0]).name
        frozen_lib.write_bytes(b'fake')
        with mock.patch.object(image_native.sys, 'frozen', True, create=True), \
                mock.patch.object(image_native.sys, '_MEIPASS', str(frozen_dir), create=True), \
                mock.patch.dict(os.environ, {}, clear=False):
            for key in ('CUBBY_IMAGE_LIBRARY', 'CUBBY_IMAGE_LIB', 'ANDROID_NATIVE_LIBRARY_DIR',
                        'NATIVE_LIBRARY_DIR'):
                os.environ.pop(key, None)
            frozen_candidates = image_native._default_library_candidates()
        self.assertIn(str(frozen_lib), frozen_candidates)
        target_release = str(PROJECT_ROOT / 'native' / 'target' / 'release')
        self.assertFalse(
            any(c.startswith(target_release) for c in frozen_candidates),
            '冻结态不应扫描仓库 native/target/release',
        )


@unittest.skipUnless(image_native.available(),
                     '宿主 cubby_image 动态库不可用（开发态先运行 tools/build_native.py）')
class RealNativeAdapterTests(unittest.TestCase):
    """有宿主动态库时验证真实 ctypes 调用；CI 未构建原生库时跳过（假库用例始终运行）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_real_library_smoke_dimensions_thumbnail_dhash_strips_and_cancel(self):
        from PIL import Image

        image_native.ensure_loadable()
        status = image_native.status()
        self.assertTrue(status['available'])
        self.assertEqual(status['abi_version'], 1)
        default_limits = image_native.default_limits()
        self.assertEqual(default_limits['max_side'], 32768)
        self.assertEqual(default_limits['max_animation_output_bytes'], 64 * 1024 * 1024)
        source = self.dir / 'sample.png'
        Image.new('RGB', (64, 48), (20, 80, 160)).save(source)
        self.assertEqual(image_native.dimensions(source), (64, 48))
        self.assertIsInstance(image_native.dhash(source), int)
        thumb = image_native.thumbnail(source, 32, 32, 85)
        self.assertEqual(thumb.mime, 'image/png')
        self.assertLessEqual(max(thumb.width, thumb.height), 32)
        strips = image_native.reorder_strips(source.read_bytes(), 4, 75)
        self.assertEqual((strips.mime, strips.width, strips.height),
                         ('image/jpeg', 64, 48))
        with image_native.Cancel() as cancel:
            cancel.trigger()
            with self.assertRaises(image_native.NativeImageError) as caught:
                image_native.thumbnail(source, 32, 32, 85, cancel=cancel)
            self.assertEqual((caught.exception.status, caught.exception.code),
                             ('cancelled', 5))
            with self.assertRaises(image_native.NativeImageError):
                image_native.thumbnail(source, 0, 32, 85)
        self.assertTrue(cancel.closed)

    def test_desktop_8500x8000_thumbnail_and_thumbcache_stay_at_100m_budget(self):
        from PIL import Image

        from shell.backend.thumb_cache import ThumbCache

        big = self.dir / 'big-8500x8000.png'
        Image.new('L', (8500, 8000), 7).save(big)
        direct = image_native.thumbnail(big, 64, 64, 85)
        self.assertEqual((direct.width, direct.height), (64, 60))
        self.assertGreater(len(direct.data), 0)
        # 相册的 64M 下限必须与桌面默认 100M 取较大者，不能把 8500×8000(68M) 拒掉。
        cache = ThumbCache(self.dir / 'thumbs.db', size=(128, 128))
        result = cache.get('big-8500x8000.png', big)
        self.assertIsNotNone(result)
        assert result is not None
        data, mime = result
        self.assertTrue(data.startswith(b'\x89PNG'))
        self.assertEqual(mime, 'image/png')
        self.assertTrue(cache.has('big-8500x8000.png', big))


if __name__ == '__main__':
    unittest.main()
