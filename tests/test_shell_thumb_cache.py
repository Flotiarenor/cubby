"""ThumbCache 的 generation / render_version 迁移与无 Pillow 回退策略回归。

背景：
- `generation` 列承接插件侧解析来源 / 解码器切换造成的封面字节变化；默认 0 保持既有调用者
  （image-viewer 等）的行为，media-player 按 `COVER_GENERATION` 递增，旧 generation 行自动失效。
- 默认生成器的输出格式/尺寸/编码语义变化由独立的 `render_version` 列承接：旧行（无此列时
  按 0 处理）在升级后自动失效重建，不改变 `generation` 的既有语义。
- 默认生成器只走 Rust 能力：进程内 `image_native` 可用时优先，其次桌面 sidecar 的
  `media_kernel.image_thumbnail`；失败写结构化日志与计数并返回 None，不写缓存，不回退 Pillow。

运行：
    python -m unittest tests.test_shell_thumb_cache -v
"""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import image_native, media_kernel, thumb_cache
from shell.backend.thumb_cache import THUMBNAIL_RENDER_VERSION, ThumbCache


class ThumbCacheGenerationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.db = self.dir / '.cache' / 'thumbs.db'
        self.src = self.dir / 'source.jpg'
        self.src.write_bytes(b'x' * 32)

    def _sql(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db))
        self.addCleanup(conn.close)
        return conn

    def _generator(self, prefix: str):
        calls = []

        def generate(src_path: Path):
            calls.append(src_path)
            return f'{prefix}-{len(calls)}'.encode('ascii'), 'image/jpeg'

        return generate, calls

    def _sidecar_only(self):
        return mock.patch.object(image_native, 'available', return_value=False)

    def test_render_version_bumped_for_pillow_fallback_removal(self):
        self.assertGreaterEqual(THUMBNAIL_RENDER_VERSION, 2)

    def test_deleted_pillow_fallback_symbols_are_gone(self):
        for name in ('_pillow_generate', '_pillow_generate_attempt', '_FALLBACK_KERNEL_CODES'):
            self.assertFalse(hasattr(ThumbCache, name), name)
            self.assertFalse(hasattr(thumb_cache, name), name)
        for name in ('MAX_IMAGE_FILE_BYTES', 'MAX_IMAGE_SIDE', 'MAX_DECODE_PIXELS',
                     'MAX_THUMBNAIL_BYTES'):
            self.assertFalse(hasattr(thumb_cache, name), name)

    def test_default_generation_is_zero_and_rows_are_readable(self):
        cache = ThumbCache(self.db, generator=self._generator('old')[0])
        self.assertEqual(cache.generation, 0)
        data, mime = cache.get('a.jpg', self.src)
        self.assertEqual(mime, 'image/jpeg')
        self.assertTrue(data.startswith(b'old-'))
        self.assertTrue(cache.has('a.jpg', self.src))
        self.assertEqual(cache.has_many([('a.jpg', self.src)]), [])
        row = self._sql().execute(
            'SELECT generation, render_version FROM thumbs WHERE path = ?', ('a.jpg',)).fetchone()
        self.assertEqual(row, (0, THUMBNAIL_RENDER_VERSION))

    def test_generation_change_invalidates_and_overwrites_old_row(self):
        generator0, calls0 = self._generator('gen0')
        cache0 = ThumbCache(self.db, generator=generator0, generation=0)
        first, _ = cache0.get('a.jpg', self.src)
        self.assertEqual(len(calls0), 1)

        generator1, calls1 = self._generator('gen1')
        cache1 = ThumbCache(self.db, generator=generator1, generation=1)
        second, _ = cache1.get('a.jpg', self.src)
        self.assertNotEqual(first, second)
        self.assertTrue(second.startswith(b'gen1-'))
        self.assertEqual(len(calls1), 1)
        self.assertTrue(cache1.has('a.jpg', self.src))
        self.assertFalse(cache0.has('a.jpg', self.src), '旧 generation 行应自动失效')
        self.assertEqual(cache0.has_many([('a.jpg', self.src)]), ['a.jpg'])
        rows = self._sql().execute('SELECT path, generation FROM thumbs').fetchall()
        self.assertEqual(rows, [('a.jpg', 1)], '重建应覆盖旧行而不是留下两行')

    def test_put_writes_current_generation_and_has_many_honors_it(self):
        cache1 = ThumbCache(self.db, generator=self._generator('gen1')[0], generation=1)
        self.assertTrue(cache1.put('put.jpg', b'explicit', 'image/png', self.src))
        self.assertTrue(cache1.has('put.jpg', self.src))
        cache0 = ThumbCache(self.db, generation=0)
        self.assertFalse(cache0.has('put.jpg', self.src))
        self.assertEqual(cache0.has_many([('put.jpg', self.src)]), ['put.jpg'])

    def test_generate_bulk_skips_only_current_generation(self):
        generator0, _ = self._generator('gen0')
        cache0 = ThumbCache(self.db, generator=generator0, generation=0)
        cache0.put('a.jpg', b'old', 'image/jpeg', self.src)

        generator1, calls1 = self._generator('gen1')
        cache1 = ThumbCache(self.db, generator=generator1, generation=1)
        result = cache1.generate_bulk([('a.jpg', self.src)])
        self.assertEqual(result['processed'], 1)
        self.assertEqual(result['errors'], [])
        self.assertEqual(len(calls1), 1, '旧 generation 行不能被批量生成当成有效缓存跳过')
        data, _ = cache1.get('a.jpg', self.src)
        self.assertTrue(data.startswith(b'gen1-'))
        self.assertFalse(cache0.has('a.jpg', self.src))

    def test_default_generator_prefers_inprocess_native_with_gallery_budget(self):
        cache = ThumbCache(self.db, size=(300, 200))
        image = image_native.NativeImage(
            data=b'rust-native', mime='image/jpeg', width=267, height=200, frames=1, format=1,
        )
        with mock.patch.object(image_native, 'available', return_value=True), \
                mock.patch.object(image_native, 'thumbnail', return_value=image) as native_spy, \
                mock.patch.object(media_kernel, 'image_thumbnail',
                                  side_effect=AssertionError('进程内库可用时不应走 sidecar')):
            data, mime = cache.get('a.jpg', self.src)
        self.assertEqual((data, mime), (b'rust-native', 'image/jpeg'))
        native_spy.assert_called_once_with(
            self.src, 300, 200, 85,
            max_decode_pixels=image_native.GALLERY_MAX_DECODE_PIXELS,
        )
        self.assertEqual(cache.fallback_stats()['kernel_ok'], 1)

    def test_default_generator_uses_sidecar_when_inprocess_unavailable(self):
        cache = ThumbCache(self.db, size=(300, 200))
        outcome = media_kernel.KernelOutcome('ok', {
            'data': b'rust-jpeg', 'mime': 'image/jpeg', 'width': 300, 'height': 200,
        })
        with self._sidecar_only(), \
                mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome) as spy:
            data, mime = cache.get('a.png', self.src)
        self.assertEqual((data, mime), (b'rust-jpeg', 'image/jpeg'))
        spy.assert_called_once_with(self.src, quality=85, max_width=300, max_height=200)
        self.assertEqual(cache.fallback_stats()['kernel_ok'], 1)

    def test_inprocess_error_is_logged_counted_and_not_retried_on_sidecar(self):
        cache = ThumbCache(self.db)
        error = image_native.NativeImageError('thumbnail', 3)
        with self.assertLogs('shell.backend.thumb_cache', level='WARNING') as logs, \
                mock.patch.object(image_native, 'available', return_value=True), \
                mock.patch.object(image_native, 'thumbnail', side_effect=error), \
                mock.patch.object(media_kernel, 'image_thumbnail',
                                  side_effect=AssertionError('进程内库失败不应回落 sidecar')):
            result = cache.get('a.png', self.src)
        self.assertIsNone(result)
        self.assertTrue(any('generate event=failed reason=too_large:thumbnail' in line
                            for line in logs.output), logs.output)
        stats = cache.fallback_stats()
        self.assertEqual(stats['kernel_ok'], 0)
        self.assertEqual(stats['kernel_failed'], 1)
        self.assertEqual(stats['fallback_attempted'], {})
        self.assertEqual(stats['fallback_succeeded'], 0)
        self.assertEqual(stats['fallback_failed'], {})
        self.assertFalse(cache.has('a.png', self.src))
        self.assertEqual(self._sql().execute('SELECT COUNT(*) FROM thumbs').fetchone(), (0,))

    def test_sidecar_failures_never_fall_back_and_never_cache(self):
        cases = [
            ('unavailable', media_kernel.KernelOutcome('unavailable', None, 'disabled'),
             'unavailable:disabled'),
            ('unsupported', media_kernel.KernelOutcome('unsupported', None, 'unsupported_format'),
             'unsupported:unsupported_format'),
            ('failed', media_kernel.KernelOutcome('failed', None, 'too_large'), 'failed:too_large'),
            ('crashed', media_kernel.KernelOutcome('failed', None, 'crashed'), 'failed:crashed'),
        ]
        for index, (label, outcome, reason) in enumerate(cases):
            cache = ThumbCache(self.dir / f'failed-{index}.db')
            with self.assertLogs('shell.backend.thumb_cache', level='WARNING') as logs, \
                    self._sidecar_only(), \
                    mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome):
                result = cache.get('real.png', self.src)
            self.assertIsNone(result, label)
            self.assertTrue(any('generate event=failed' in line and reason in line
                                for line in logs.output), logs.output)
            stats = cache.fallback_stats()
            self.assertEqual(stats['kernel_failed'], 1)
            self.assertEqual(stats['kernel_ok'], 0)
            self.assertEqual(stats['fallback_attempted'], {})
            self.assertEqual(stats['fallback_succeeded'], 0)
            self.assertEqual(stats['fallback_failed'], {})
            self.assertFalse(cache.has('real.png', self.src))
            conn = sqlite3.connect(str(self.dir / f'failed-{index}.db'))
            self.addCleanup(conn.close)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM thumbs').fetchone(), (0,))

    def test_sidecar_exception_is_logged_and_not_cached(self):
        cache = ThumbCache(self.db)
        with self.assertLogs('shell.backend.thumb_cache', level='WARNING') as logs, \
                self._sidecar_only(), \
                mock.patch.object(media_kernel, 'image_thumbnail', side_effect=RuntimeError('boom')):
            result = cache.get('real.png', self.src)
        self.assertIsNone(result)
        self.assertTrue(any('reason=exception:RuntimeError' in line for line in logs.output))
        self.assertEqual(cache.fallback_stats()['kernel_failed'], 1)
        self.assertFalse(cache.has('real.png', self.src))

    def test_old_database_without_generation_column_is_migrated(self):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        stat = self.src.stat()
        conn = self._sql()
        conn.execute('''
            CREATE TABLE thumbs (
                path         TEXT PRIMARY KEY,
                source_mtime REAL NOT NULL DEFAULT 0,
                source_size  INTEGER NOT NULL DEFAULT 0,
                mime         TEXT NOT NULL DEFAULT 'image/jpeg',
                data         BLOB NOT NULL,
                created_at   REAL NOT NULL DEFAULT 0
            )
        ''')
        conn.execute(
            'INSERT INTO thumbs(path, source_mtime, source_size, mime, data, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            ('legacy.jpg', stat.st_mtime, stat.st_size, 'image/jpeg', b'legacy', 0))
        conn.commit()

        generator0, calls0 = self._generator('gen0')
        cache0 = ThumbCache(self.db, generator=generator0, generation=0)
        self.assertFalse(cache0.has('legacy.jpg', self.src), '迁移前旧渲染版本的行应自动失效')
        data, _ = cache0.get('legacy.jpg', self.src)
        self.assertTrue(data.startswith(b'gen0-'))
        self.assertEqual(len(calls0), 1)
        columns = {row[1] for row in conn.execute('PRAGMA table_info(thumbs)').fetchall()}
        self.assertIn('generation', columns)
        self.assertIn('render_version', columns)
        row = conn.execute(
            'SELECT generation, render_version FROM thumbs WHERE path = ?',
            ('legacy.jpg',)).fetchone()
        self.assertEqual(row, (0, THUMBNAIL_RENDER_VERSION))

        generator1, calls1 = self._generator('gen1')
        cache1 = ThumbCache(self.db, generator=generator1, generation=1)
        self.assertFalse(cache1.has('legacy.jpg', self.src), '旧行不满足新 generation')
        data, _ = cache1.get('legacy.jpg', self.src)
        self.assertTrue(data.startswith(b'gen1-'))
        self.assertEqual(len(calls1), 1)
        self.assertTrue(cache1.has('legacy.jpg', self.src))

    def test_previous_render_version_rows_are_invalidated(self):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        stat = self.src.stat()
        conn = self._sql()
        conn.execute('''
            CREATE TABLE thumbs (
                path         TEXT PRIMARY KEY,
                source_mtime REAL NOT NULL DEFAULT 0,
                source_size  INTEGER NOT NULL DEFAULT 0,
                mime         TEXT NOT NULL DEFAULT 'image/jpeg',
                data         BLOB NOT NULL,
                created_at   REAL NOT NULL DEFAULT 0,
                generation   INTEGER NOT NULL DEFAULT 0,
                render_version INTEGER NOT NULL DEFAULT 0
            )
        ''')
        conn.execute(
            'INSERT INTO thumbs(path, source_mtime, source_size, mime, data, created_at, '
            'generation, render_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            ('a.png', stat.st_mtime, stat.st_size, 'image/jpeg', b'pillow-fallback-output',
             0, 0, 1))
        conn.commit()

        generator, calls = self._generator('rust')
        cache = ThumbCache(self.db, generator=generator, generation=0)
        self.assertFalse(cache.has('a.png', self.src), 'render_version=1 的 Pillow 回退行应失效')
        data, mime = cache.get('a.png', self.src)
        self.assertTrue(data.startswith(b'rust-'))
        self.assertEqual(mime, 'image/jpeg')
        self.assertEqual(len(calls), 1)
        row = conn.execute(
            'SELECT generation, render_version FROM thumbs WHERE path = ?', ('a.png',)).fetchone()
        self.assertEqual(row, (0, THUMBNAIL_RENDER_VERSION))


if __name__ == '__main__':
    unittest.main()
