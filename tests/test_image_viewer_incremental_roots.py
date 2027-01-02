"""新增额外根时不丢已有目录缓存（image-viewer 相册索引 + 壳目录索引增量）。

回归背景：用户通过「网络位置」把 `D:\\network-demo` 加为额外根（只改 `extra_roots`）后，
插件 `on_settings_changed` 无条件 `albums.reset_index()` 删掉落盘相册索引并清空
所有目录条目缓存；壳 freshness 又把根集合变化当成整份重建。结果 `D:\\gallery\\.cache`
里的 `thumbs.db` 等文件看似还在，`albums_index.json` 与 `freshness.db` 却被重扫，
整个主图库需要完全重建。

这里用真实插件 + 真实壳目录索引验证：只追加额外根时保留相册索引/条目与引擎，
下一次同步只展开新根的目录（不调 `walk_full`），同时仍能看见新根里的相册。

运行：
    venv/Scripts/python -m unittest tests.test_image_viewer_incremental_roots -v
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend.settings_store import SettingsStore
from tests.harness.image_viewer import seed_dir_index


def _load_plugin_module():
    main_path = PROJECT_ROOT / 'plugins' / 'image-viewer' / 'backend' / 'main.py'
    spec = importlib.util.spec_from_file_location('image_viewer_incremental_roots_test', str(main_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_image(path: Path) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (12, 12), (90, 130, 60)).save(path)


class IncrementalExtraRootTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='cubby-iv-inc-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / '主图库'
        _make_image(self.root / '相册A' / '1.jpg')
        _make_image(self.root / '相册A' / '2.jpg')
        _make_image(self.root / '相册C' / '1.jpg')
        self.extra = self.tmp / '额外图库'
        _make_image(self.extra / '相册B' / '1.jpg')
        self.module = _load_plugin_module()
        self.settings_dir = self.tmp / 'config'
        self.settings_dir.mkdir()

    def _plugin(self, config: dict):
        module = self.module
        original = getattr(module.ImageViewerPlugin, '_resolved_config', None)
        module.ImageViewerPlugin._resolved_config = config
        try:
            plugin = module.ImageViewerPlugin(
                {'name': 'image-viewer'},
                {'directories': {'data_root': str(self.root)}},
            )
        finally:
            module.ImageViewerPlugin._resolved_config = original
        plugin._settings_store = SettingsStore(str(self.settings_dir))
        plugin._settings_store.update('image-viewer', {'root_dir': str(self.root)})
        seed_dir_index(plugin)
        return plugin

    def test_appending_extra_root_keeps_album_index_and_only_expands_new_root(self) -> None:
        plugin = self._plugin({'root_dir': str(self.root)})
        first = plugin.albums.list_albums()
        self.assertIn('相册A', [a['path'] for a in first['albums']])
        index_file = self.root / '.cache' / 'albums_index.json'
        self.assertTrue(index_file.exists(), '前置：首次构建应写出相册索引')
        before_mtime = index_file.stat().st_mtime_ns
        before_entries = dict(plugin.albums.dir_entries)
        engine = plugin._freshness_engine
        self.assertIsNotNone(engine)

        saved = plugin.save_settings({
            'root_dir': str(self.root),
            'extra_roots': str(self.extra),
        })
        self.assertTrue(saved.get('success'), saved)
        self.assertIs(plugin._freshness_engine, engine,
                      '只追加额外根且缓存目录未变，不应丢弃目录索引引擎')
        self.assertTrue(index_file.exists(),
                        '只追加额外根不应删除落盘相册索引 albums_index.json')
        self.assertEqual(index_file.stat().st_mtime_ns, before_mtime,
                         '保存设置本身不应改写/删除相册索引')
        self.assertEqual(set(plugin.albums.dir_entries), set(before_entries),
                         '已有目录条目缓存必须保留，等待新根增量补齐')

        with mock.patch.object(plugin._freshness_engine.dir_index, 'walk_full',
                               side_effect=AssertionError('新增额外根不应整份重建目录索引')):
            report = plugin.freshness.refresh()
        self.assertTrue(report.get('success'), report)
        self.assertTrue(report.get('new_dirs'), report)

        second = plugin.albums.list_albums()
        paths = [a['path'] for a in second['albums']]
        self.assertIn('相册A', paths, '主图库已有相册不应消失')
        self.assertIn(f'__{self.extra.name}/相册B', paths,
                      '额外根的新相册应在增量同步后可见')
        # 增量重建只应扫新增目录（额外根命名空间节点 + 相册B）；不应把主图库整棵重扫
        scans = int(plugin.albums.diagnostics().get('last_build_scans') or 0)
        self.assertLessEqual(scans, 2, f'新增根后重建重扫了 {scans} 个目录，退化成全量重扫')

        # 再次保存同样的根不应触发任何重建
        with mock.patch.object(plugin._freshness_engine.dir_index, 'walk_full',
                               side_effect=AssertionError('同值保存不应触发整份重建')):
            again = plugin.save_settings({
                'root_dir': str(self.root),
                'extra_roots': str(self.extra),
            })
            self.assertTrue(again.get('success'), again)
            self.assertEqual(plugin.freshness.refresh().get('new_dirs'), [])

    def test_replacing_extra_root_still_resets_album_index(self) -> None:
        plugin = self._plugin({
            'root_dir': str(self.root),
            'extra_roots': str(self.extra),
        })
        plugin.albums.list_albums()
        index_file = self.root / '.cache' / 'albums_index.json'
        self.assertTrue(index_file.exists())
        extra2 = self.tmp / '另一个图库'
        _make_image(extra2 / '相册D' / '1.jpg')

        saved = plugin.save_settings({
            'root_dir': str(self.root),
            'extra_roots': str(extra2),
        })
        self.assertTrue(saved.get('success'), saved)
        # 旧额外根的条目键仍不在新根集合里：保留旧索引会导致错误复用，必须重来
        self.assertFalse(index_file.exists(),
                         '替换/移除额外根时仍应删除旧相册索引')


if __name__ == '__main__':
    unittest.main()
