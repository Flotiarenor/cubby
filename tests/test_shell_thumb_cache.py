"""ThumbCache 的 generation 列与旧库迁移回归。

背景：封面缓存原来只按媒体文件的 mtime/size 失效。媒体解析来源或解码器切换后，
封面字节可能变化而源文件没变（`folder.jpg` 同名替换同理），旧行会被当成有效行继续
返回旧图。`ThumbCache` 增加 `generation` 列承接这类变化：默认 0 保持既有调用者
（image-viewer 等）的行为；插件按解析/解码器切换递增，旧 generation 行自动失效并由
重建覆盖；既有 DB 自动补列、缺列旧行按 0 处理。

运行：
    python -m unittest tests.test_shell_thumb_cache -v
"""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend.thumb_cache import ThumbCache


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

    def test_default_generation_is_zero_and_rows_are_readable(self):
        cache = ThumbCache(self.db, generator=self._generator('old')[0])
        self.assertEqual(cache.generation, 0)
        data, mime = cache.get('a.jpg', self.src)
        self.assertEqual(mime, 'image/jpeg')
        self.assertTrue(data.startswith(b'old-'))
        self.assertTrue(cache.has('a.jpg', self.src))
        self.assertEqual(cache.has_many([('a.jpg', self.src)]), [])
        row = self._sql().execute(
            'SELECT generation FROM thumbs WHERE path = ?', ('a.jpg',)).fetchone()
        self.assertEqual(row, (0,))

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

        cache0 = ThumbCache(self.db, generation=0)
        self.assertTrue(cache0.has('legacy.jpg', self.src), '旧行按 generation 0 处理')
        data, _ = cache0.get('legacy.jpg', self.src)
        self.assertEqual(data, b'legacy')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(thumbs)').fetchall()}
        row = conn.execute(
            'SELECT generation FROM thumbs WHERE path = ?', ('legacy.jpg',)).fetchone()
        self.assertIn('generation', columns)
        self.assertEqual(row, (0,))

        cache1 = ThumbCache(self.db, generator=self._generator('gen1')[0], generation=1)
        self.assertFalse(cache1.has('legacy.jpg', self.src), '旧行不满足新 generation')
        data, _ = cache1.get('legacy.jpg', self.src)
        self.assertTrue(data.startswith(b'gen1-'))


if __name__ == '__main__':
    unittest.main()
