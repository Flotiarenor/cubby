"""ThumbCache 的 generation / render_version 迁移与回退策略回归。

背景：
- `generation` 列承接插件侧解析来源 / 解码器切换造成的封面字节变化；默认 0 保持既有调用者
  （image-viewer 等）的行为，media-player 按 `COVER_GENERATION` 递增，旧 generation 行自动失效。
- 默认生成器的输出格式/尺寸/编码语义变化由独立的 `render_version` 列承接：旧行（无此列时
  按 0 处理）在升级后自动失效重建，不改变 `generation` 的既有语义。
- 默认生成器只在允许的内核失败（unavailable / unsupported / unknown_method 等）下回退
  Pillow；too_large / parse_failed / internal / timeout 等不回退，Pillow 回退路径也遵守内核
  同等的文件大小、单边、像素与输出字节上限；回退原因与次数写入日志和 `fallback_stats()`。

运行：
    python -m unittest tests.test_shell_thumb_cache -v
"""

import io
import sqlite3
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend import media_kernel
from shell.backend.thumb_cache import THUMBNAIL_RENDER_VERSION, ThumbCache


def _png_header_only(width: int, height: int) -> bytes:
    """构造只用于打开头部的合法 PNG（1-bit 灰度，全零扫描线），避免解码大图占内存。"""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xffffffff
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', crc)

    row_bytes = (width + 7) // 8
    raw = b''.join(b'\x00' + b'\x00' * row_bytes for _ in range(height))
    ihdr = struct.pack('>IIBBBBB', width, height, 1, 0, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr)
            + chunk(b'IDAT', zlib.compress(raw, level=1)) + chunk(b'IEND', b''))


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

    def _real_png(self, name: str = 'real.png', size: tuple[int, int] = (12, 8)) -> Path:
        from PIL import Image
        path = self.dir / name
        Image.new('RGB', size, (20, 120, 200)).save(path)
        return path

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

    def test_default_generator_prefers_kernel_thumbnail_with_bounding_box(self):
        cache = ThumbCache(self.db)
        outcome = media_kernel.KernelOutcome('ok', {
            'data': b'rust-jpeg', 'mime': 'image/jpeg', 'width': 300, 'height': 300,
        })
        with mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome) as spy, \
                mock.patch('PIL.Image.open', side_effect=AssertionError('Pillow 不应被调用')):
            data, mime = cache.get('a.png', self.src)
        self.assertEqual((data, mime), (b'rust-jpeg', 'image/jpeg'))
        spy.assert_called_once_with(self.src, quality=85, max_width=300, max_height=300)
        self.assertEqual(cache.fallback_stats()['kernel_ok'], 1)

    def test_non_square_cache_uses_rectangular_box_for_kernel_and_pillow(self):
        src = self._real_png('rect.png', size=(400, 300))
        cache = ThumbCache(self.db, size=(300, 200))
        outcome = media_kernel.KernelOutcome('ok', {
            'data': b'boxed', 'mime': 'image/png', 'width': 267, 'height': 200,
        })
        with mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome) as spy:
            data, mime = cache.get('rect.png', src)
        self.assertEqual((data, mime), (b'boxed', 'image/png'))
        spy.assert_called_once_with(src, quality=85, max_width=300, max_height=200)

        fallback_cache = ThumbCache(self.dir / 'fallback.db', size=(300, 200))
        unavailable = media_kernel.KernelOutcome('unavailable', None, 'disabled')
        with mock.patch.object(media_kernel, 'image_thumbnail', return_value=unavailable):
            result = fallback_cache.get('rect.png', src)
        self.assertIsNotNone(result)
        assert result is not None
        from PIL import Image
        with Image.open(io.BytesIO(result[0])) as decoded:
            self.assertEqual(decoded.size, (267, 200))
        self.assertEqual(result[1], 'image/png')

    def test_default_generator_falls_back_to_pillow_when_kernel_unavailable(self):
        src = self._real_png()
        cache = ThumbCache(self.db)
        outcome = media_kernel.KernelOutcome('unavailable', None, 'disabled')
        with mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome):
            data, mime = cache.get('real.png', src)
        self.assertEqual(mime, 'image/png')
        self.assertTrue(data.startswith(b'\x89PNG\r\n\x1a\n'))
        stats = cache.fallback_stats()
        self.assertEqual(stats['fallback_attempted'], {'unavailable:disabled': 1})
        self.assertEqual(stats['fallback_succeeded'], 1)
        self.assertEqual(stats['fallback_blocked'], {})

    def test_allowed_fallbacks_are_logged_and_counted_by_reason(self):
        src = self._real_png()
        cases = [
            (media_kernel.KernelOutcome('unsupported', None, 'unsupported_format'),
             'unsupported:unsupported_format'),
            (media_kernel.KernelOutcome('failed', None, 'unknown_method'),
             'failed:unknown_method'),
            (media_kernel.KernelOutcome('failed', None, 'crashed'),
             'failed:crashed'),
        ]
        for index, (outcome, reason) in enumerate(cases):
            cache = ThumbCache(self.dir / f'fallback-{index}.db')
            with self.assertLogs('shell.backend.thumb_cache', level='INFO') as logs, \
                    mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome):
                data, mime = cache.get('real.png', src)
            self.assertEqual(mime, 'image/png')
            self.assertTrue(data.startswith(b'\x89PNG\r\n\x1a\n'))
            joined = '\n'.join(logs.output)
            self.assertIn('event=attempt', joined)
            self.assertIn(f'reason={reason}', joined)
            stats = cache.fallback_stats()
            self.assertEqual(stats['fallback_attempted'], {reason: 1})
            self.assertEqual(stats['fallback_succeeded'], 1)

    def test_too_large_does_not_fall_back_to_pillow(self):
        src = self._real_png()
        cache = ThumbCache(self.db)
        outcome = media_kernel.KernelOutcome('failed', None, 'too_large')
        with self.assertLogs('shell.backend.thumb_cache', level='WARNING') as logs, \
                mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome), \
                mock.patch('PIL.Image.open', side_effect=AssertionError('Pillow 不应被调用')):
            result = cache.get('real.png', src)
        self.assertIsNone(result)
        self.assertTrue(any('event=blocked' in line and 'failed:too_large' in line
                            for line in logs.output))
        stats = cache.fallback_stats()
        self.assertEqual(stats['kernel_failed'], 1)
        self.assertEqual(stats['fallback_blocked'], {'failed:too_large': 1})
        self.assertEqual(stats['fallback_attempted'], {})
        self.assertFalse(cache.has('real.png', src))

    def test_oversized_png_cannot_bypass_limits_via_pillow_fallback(self):
        huge = self.dir / 'huge.png'
        huge.write_bytes(_png_header_only(32769, 100))
        cache = ThumbCache(self.db)
        outcome = media_kernel.KernelOutcome('unsupported', None, 'unsupported_format')
        with self.assertLogs('shell.backend.thumb_cache', level='WARNING') as logs, \
                mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome):
            result = cache.get('huge.png', huge)
        self.assertIsNone(result, '超单边 PNG 不应被 Pillow 回退绕过')
        self.assertTrue(any('pillow_reason=pillow_side_too_large' in line
                            for line in logs.output))
        stats = cache.fallback_stats()
        self.assertEqual(stats['fallback_failed'], {'pillow_side_too_large': 1})
        row = self._sql().execute('SELECT COUNT(*) FROM thumbs').fetchone()
        self.assertEqual(row, (0,), '被拒绝的回退不应写入缓存')

    def test_pillow_fallback_enforces_file_pixel_and_output_limits(self):
        src = self._real_png(size=(20, 8))
        outcome = media_kernel.KernelOutcome('unavailable', None, 'disabled')
        cases = [
            ('shell.backend.thumb_cache.MAX_IMAGE_FILE_BYTES', 4, 'pillow_file_too_large'),
            ('shell.backend.thumb_cache.MAX_DECODE_PIXELS', 100, 'pillow_pixels_too_large'),
            ('shell.backend.thumb_cache.MAX_IMAGE_SIDE', 10, 'pillow_side_too_large'),
            ('shell.backend.thumb_cache.MAX_THUMBNAIL_BYTES', 4, 'pillow_output_too_large'),
        ]
        for name, limit, expected in cases:
            cache = ThumbCache(self.dir / f'limit-{expected}.db')
            with self.assertLogs('shell.backend.thumb_cache', level='WARNING') as logs, \
                    mock.patch(name, limit), \
                    mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome):
                result = cache.get('real.png', src)
            self.assertIsNone(result, f'{expected} 应拒绝回退')
            self.assertTrue(any(expected in line for line in logs.output))
            self.assertEqual(cache.fallback_stats()['fallback_failed'], {expected: 1})

    def test_parse_failed_internal_timeout_and_exceptions_block_fallback(self):
        src = self._real_png()
        cases = [
            ('parse_failed', media_kernel.KernelOutcome('failed', None, 'parse_failed'),
             'failed:parse_failed'),
            ('timeout', media_kernel.KernelOutcome('failed', None, 'timeout'),
             'failed:timeout'),
            ('internal', media_kernel.KernelOutcome('failed', None, 'internal'),
             'failed:internal'),
        ]
        for index, (label, outcome, reason) in enumerate(cases):
            cache = ThumbCache(self.dir / f'blocked-{index}.db')
            with self.assertLogs('shell.backend.thumb_cache', level='WARNING') as logs, \
                    mock.patch.object(media_kernel, 'image_thumbnail', return_value=outcome), \
                    mock.patch('PIL.Image.open', side_effect=AssertionError('Pillow 不应被调用')):
                result = cache.get('real.png', src)
            self.assertIsNone(result, label)
            self.assertTrue(any('event=blocked' in line and reason in line
                                for line in logs.output))
            self.assertEqual(cache.fallback_stats()['fallback_blocked'], {reason: 1})

        cache = ThumbCache(self.dir / 'blocked-exception.db')
        with self.assertLogs('shell.backend.thumb_cache', level='WARNING') as logs, \
                mock.patch.object(media_kernel, 'image_thumbnail',
                                  side_effect=RuntimeError('boom')), \
                mock.patch('PIL.Image.open', side_effect=AssertionError('Pillow 不应被调用')):
            result = cache.get('real.png', src)
        self.assertIsNone(result)
        self.assertTrue(any('exception:RuntimeError' in line for line in logs.output))
        self.assertEqual(cache.fallback_stats()['fallback_blocked'],
                         {'exception:RuntimeError': 1})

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

    def test_previous_generator_rows_are_invalidated_on_render_version_bump(self):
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
                generation   INTEGER NOT NULL DEFAULT 0
            )
        ''')
        conn.execute(
            'INSERT INTO thumbs(path, source_mtime, source_size, mime, data, created_at, generation) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            ('a.png', stat.st_mtime, stat.st_size, 'image/jpeg', b'old-jpeg-png', 0, 0))
        conn.commit()

        generator, calls = self._generator('png')
        cache = ThumbCache(self.db, generator=generator, generation=0)
        self.assertFalse(cache.has('a.png', self.src), '旧生成器行不能按 mtime/size 命中')
        data, mime = cache.get('a.png', self.src)
        self.assertTrue(data.startswith(b'png-'))
        self.assertEqual(mime, 'image/jpeg')
        self.assertEqual(len(calls), 1)
        row = conn.execute(
            'SELECT generation, render_version FROM thumbs WHERE path = ?', ('a.png',)).fetchone()
        self.assertEqual(row, (0, THUMBNAIL_RENDER_VERSION))


if __name__ == '__main__':
    unittest.main()
