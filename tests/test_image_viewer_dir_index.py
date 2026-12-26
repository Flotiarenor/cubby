"""image-viewer 的目录事实接入：四态、staleness 与"请求线程不再枚举目录树"。

背景：插件原先自己落盘 `dirs_index.json` 并靠 TTL 判断能不能复用，一次过期就在 HTTP
请求线程里跑全树 `os.walk`（本机 10278 个目录、11.7-12.1 s，冷盘到分钟级）。目录集合现在
由壳的 `DirIndex` 持有（`freshness.db`），插件只读它、或退回到自己的条目集合。

这组用例钉住四件事：

1. `list_albums` 的四种状态（契约 §4.2）：引擎索引可用 / 索引被标脏 / 只有条目 /
   什么都没有（warming）；
2. 四种状态下都**不做任何目录树枚举**（`os.walk` 零调用、不写 `dirs_index.json`）；
3. "只有条目"这条兜底路径不需要重新扫描目录：条目自带 `path` 与 `mtime`；
4. 换根 / 标脏只影响"是否已核对"这个标记，不影响集合本身。

运行：
    venv/Scripts/python.exe -m unittest tests.test_image_viewer_dir_index -v
"""

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PIL import Image

from tests.harness.image_viewer import seed_dir_index


def _load_plugin_module():
    main_path = PROJECT_ROOT / 'plugins' / 'image-viewer' / 'backend' / 'main.py'
    spec = importlib.util.spec_from_file_location('image_viewer_dir_index_test',
                                                  str(main_path))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _make_image(path: Path, w: int = 120, h: int = 90):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (w, h), (200, 120, 40)).save(path)


class DirIndexStateTestCase(unittest.TestCase):
    """`list_albums` 的四种状态，以及它们共同的"零目录枚举"约束。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        _make_image(self.root / 'albumA' / '001_p0.png')
        _make_image(self.root / 'albumA' / '001_p1.png')
        _make_image(self.root / 'albumB' / '222_p0.png')
        self.module = _load_plugin_module()
        self.module.ImageViewerPlugin._resolved_config = {'root_dir': str(self.root)}
        self.plugin = self.module.ImageViewerPlugin(
            {'name': 'image-viewer'},
            {'directories': {'data_root': str(self.root)}},
        )
        self.engine = self.plugin.freshness.engine()
        self.assertIsNotNone(self.engine, 'image-viewer 必须声明 freshness_spec()')
        self.engine.spec.min_sync_interval = 0.0
        self._walk_calls = 0

    # ===== 工具 =====

    def _sync(self):
        return self.engine.sync('', force=True)

    def _build_and_settle(self):
        """建立索引并跑到"已核对"状态（与各用例共用的夹具同一份实现）。"""
        seed_dir_index(self.plugin)

    def _count_walks(self):
        """给 `os.walk` 打桩：本模块的断言是"零次全树枚举"。"""
        real_walk = os.walk

        def counting_walk(*args, **kwargs):
            self._walk_calls += 1
            return real_walk(*args, **kwargs)

        return mock.patch('os.walk', side_effect=counting_walk)

    def _album_paths(self, result):
        return {album['path'] for album in result['albums']}

    def _drop_engine_index(self):
        """把引擎的目录事实清空（模拟版本升级 / 换根 / 新库），保留插件的落盘条目。"""
        conn = self.engine.store.connect()
        try:
            conn.execute('DELETE FROM dir_children')
            conn.execute('DELETE FROM dirs')
            conn.execute("DELETE FROM meta WHERE key IN ('walked_at', 'verify_cursor')")
            conn.commit()
        finally:
            conn.close()
        self.engine.dir_index.forget()

    # ===== 状态 1：引擎索引可用 =====

    def test_engine_view_serves_albums_without_walking(self):
        self._build_and_settle()
        with self._count_walks():
            result = self.plugin.albums.list_albums()
        self.assertEqual(self._walk_calls, 0, '请求线程里不许出现目录树枚举')
        self.assertFalse(result['stale'], '核对过的索引要报 fresh')
        self.assertFalse(result['warming'])
        self.assertIn('albumA', self._album_paths(result))
        self.assertIn('albumB', self._album_paths(result))
        self.assertFalse((self.root / '.cache' / 'dirs_index.json').exists(),
                         '插件不该再写目录快照文件')

    def test_stale_flag_follows_the_engine_stamp(self):
        self._build_and_settle()
        self.assertFalse(self.plugin.dirs_snapshot.stale())

        self.plugin.dirs_snapshot.mark_stale()

        self.assertTrue(self.plugin.dirs_snapshot.stale())
        self.assertIsNotNone(self.plugin.dirs_snapshot.view(), '标脏不丢集合')
        result = self.plugin.albums.list_albums()
        self.assertTrue(result['stale'])
        self.assertIn('albumA', self._album_paths(result), '标脏后照常出图')

    def test_first_sync_already_stamps_the_index(self):
        """首趟建立索引后即可信：全树枚举那一趟会自己盖章。

        早先 `on_dirs_changed` 会把"整个集合都是新增"当成"目录集合未核实"从而标脏，
        首帧因此报 `stale=True`；现在那个钩子只丢相册索引、不再宣称未核实（调用点刚
        核对过），所以首趟之后就是 fresh。
        """
        self._sync()
        self.assertFalse(self.plugin.dirs_snapshot.stale(),
                         '首趟全树枚举会盖章，不该留一个"未核实"')
        self.assertIsNotNone(self.plugin.dirs_snapshot.view())
        self.assertFalse(self.plugin.albums.list_albums()['stale'])

    # ===== 状态 2 / 3 / 4 =====

    def test_entries_fallback_when_the_dir_index_is_gone(self):
        """状态 3：引擎没有目录事实、但有落盘条目 → 用条目合成目录集合，直接出图。"""
        self.plugin.albums.list_albums()
        self._build_and_settle()
        first = self.plugin.albums.list_albums()
        self.assertTrue((self.root / '.cache' / 'albums_index.json').exists())

        self._drop_engine_index()
        self.assertIsNone(self.plugin.dirs_snapshot.view(), '前提：引擎里已无目录事实')
        # 丢掉 TTL 里那份相册树，强制走一次真正的重建（条目保留）
        self.plugin.albums.invalidate(keep_snapshot=True)

        with self._count_walks():
            result = self.plugin.albums.list_albums()
        self.assertEqual(self._walk_calls, 0, '兜底路径也不许枚举目录树')
        self.assertTrue(result['warming'] is False, '有条目就不是首次安装，不该出现加载态')
        self.assertTrue(result['stale'], '用条目合成的集合尚未被核对，必须报 stale')
        self.assertEqual(self._album_paths(result), self._album_paths(first),
                         '条目集合就是目录集合：相册树应当完全一致')
        self.assertEqual(self.plugin.albums.diagnostics()['last_build_scans'], 0,
                         '条目自带 mtime，兜底重建不该重扫任何目录')

    def test_warming_when_there_is_nothing_at_all(self):
        """状态 4：真·首次安装 → 空列表 + warming，不建文件、不走盘。"""
        with self._count_walks():
            result = self.plugin.albums.list_albums()
        self.assertEqual(self._walk_calls, 0)
        self.assertTrue(result['warming'])
        self.assertTrue(result['stale'])
        self.assertEqual(result['albums'], [])
        self.assertFalse((self.root / '.cache' / 'dirs_index.json').exists())
        self.assertFalse((self.root / '.cache' / 'albums_index.json').exists())
        self.assertTrue(self.plugin.dirs_snapshot.diagnostics()['dirs_snapshot_absent'])

    def test_warming_disappears_once_the_index_is_built(self):
        self.assertTrue(self.plugin.albums.list_albums()['warming'])
        self._build_and_settle()
        result = self.plugin.albums.list_albums()
        self.assertFalse(result['warming'])
        self.assertIn('albumA', self._album_paths(result))

    # ===== 换根 / 目录集合信号 =====

    def test_root_change_marks_stale_without_walking(self):
        """换根只重绑 + 标脏：不触发任何目录枚举，下一次读由新索引决定。"""
        self._build_and_settle()
        old_root = self.plugin.paths.root
        new_root = self.root.parent / (self.root.name + '-new')
        new_root.mkdir()
        _make_image(new_root / 'albumC' / '1.png')
        self.addCleanup(lambda: shutil.rmtree(new_root, ignore_errors=True))

        self.plugin._resolved_config = {'root_dir': str(new_root)}
        with self._count_walks():
            self.plugin.on_settings_changed({'root_dir'})
            result = self.plugin.albums.list_albums()

        self.assertEqual(self._walk_calls, 0, '换根不许在请求线程里枚举目录树')
        self.assertNotEqual(self.plugin.paths.root, old_root)
        self.assertTrue(result['stale'] or result['warming'],
                        '换根之后要么标脏、要么等新索引建立，不能报 fresh')

    def test_root_change_rebinds_the_freshness_store(self):
        """换根必须连目录索引的落点一起换。

        引擎在创建时按 `get_cache_dir()` 算定 `freshness.db` 的路径，而 `engine_for` 把
        引擎缓存在插件实例上。只重绑 `paths` 的话，整个会话仍在写旧盘的那份库 —— 换到
        一块新盘上（甚至旧盘被拔掉）就会写入失败，直到重启才恢复。
        """
        self._build_and_settle()
        old_engine = self.engine
        new_root = self.root.parent / (self.root.name + '-rebind')
        new_root.mkdir()
        _make_image(new_root / 'albumC' / '1.png')
        self.addCleanup(lambda: shutil.rmtree(new_root, ignore_errors=True))

        self.plugin._resolved_config = {'root_dir': str(new_root)}
        with self._count_walks():
            self.plugin.on_settings_changed({'root_dir'})
        self.assertEqual(self._walk_calls, 0, '换根不许在请求线程里枚举目录树')

        engine = self.plugin.freshness.engine()
        self.assertIsNotNone(engine)
        self.assertIsNot(engine, old_engine, '换根后必须按新根新建引擎')
        cache_dir = Path(self.plugin.get_cache_dir())
        self.assertEqual(cache_dir, new_root.resolve() / '.cache',
                         '缓存目录要跟着新根走（image-viewer 重写了 get_cache_dir）')
        self.assertEqual(Path(engine.store.db_path), cache_dir / 'freshness.db',
                         '目录索引的落点要跟着新根走，不能继续写旧盘')

    def test_dirs_changed_signal_keeps_facts_fresh(self):
        self._build_and_settle()
        hook = self.plugin.freshness_spec()['on_dirs_changed']
        self.assertFalse(self.plugin.dirs_snapshot.stale())

        hook({'new_dirs': ['albumC'], 'vanished_dirs': []})

        self.assertFalse(self.plugin.dirs_snapshot.stale(),
                         '调用点刚核对过目录集合，不该再宣称未核实')
        self.assertIsNotNone(self.plugin.dirs_snapshot.view())


if __name__ == '__main__':
    unittest.main()
