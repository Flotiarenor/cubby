"""image-viewer 目录显示名映射与改名联动（离线、临时目录）。

锁住四件事：

1. 映射存在时相册树 / 相册列表 / 相册卡片显示作者当前名，映射缺失或只有旧路径时
   回退物理目录名；
2. 物理 `path`、相册 `name`、封面与缩略图键仍是真实相对路径，标签只是附加的
   `display_name`；
3. 目录改名时折叠 / 提升 / 展开 / 保留可见四份配置与标签键一起迁到新路径，旧路径不
   残留，不相关目录不动；物理文件不删不改；
4. 只有映射或配置真的变化才失效相册索引与列表缓存，映射落盘后新实例能读回。

运行：
    venv/Scripts/python.exe -m unittest tests.test_image_viewer_directory_labels -v
"""

import importlib.util
import json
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
    spec = importlib.util.spec_from_file_location(
        'image_viewer_directory_labels_test', str(main_path))
    assert spec is not None and spec.loader is not None, '无法装载 image-viewer 入口'
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_image(path: Path, w: int = 40, h: int = 30):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (w, h), (120, 160, 200)).save(path)


class DirectoryLabelsTestCase(unittest.TestCase):
    AUTHOR_DIR = 'pixiv/トプtopu'
    LABEL = 'トプ/topu'

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        _make_image(self.root / 'pixiv' / 'トプtopu' / '1001.png')
        _make_image(self.root / 'pixiv' / 'トプtopu' / 'sub' / '2001.png')
        _make_image(self.root / 'other' / 'keep.png')
        (self.root / 'pixiv' / '空作者').mkdir()
        (self.root / 'pixiv' / 'トプtopu' / '空子').mkdir()
        self.module = _load_plugin_module()
        self.plugin = self._new_plugin()

    def _new_plugin(self, **overrides):
        original = getattr(self.module.ImageViewerPlugin, '_resolved_config', None)
        resolved = {'root_dir': str(self.root)}
        resolved.update(overrides)
        self.module.ImageViewerPlugin._resolved_config = resolved
        try:
            plugin = self.module.ImageViewerPlugin(
                {'name': 'image-viewer'},
                {'directories': {'data_root': str(self.root)}},
            )
        finally:
            self.module.ImageViewerPlugin._resolved_config = original
        seed_dir_index(plugin)
        return plugin

    def _album(self, plugin, path: str) -> dict:
        albums = plugin.albums.list_albums()['albums']
        return next(album for album in albums if album['path'] == path)

    # ---------- 显示名与物理路径分离 ----------

    def test_label_applies_to_album_tree_and_list_without_changing_paths(self):
        before_items = self.plugin.listing.list_folder_items('pixiv', 1, 40)['items']
        before = next(item for item in before_items if item['path'] == self.AUTHOR_DIR)
        before_cover = self._album(self.plugin, self.AUTHOR_DIR)['cover']
        thumb_before = self.plugin.get_thumb_data(f'{self.AUTHOR_DIR}/1001.png')

        result = self.plugin.apply_directory_labels({
            self.AUTHOR_DIR: self.LABEL,
            'pixiv/空作者': '空作者展示',
            '': '我的图库',
        })

        self.assertTrue(result['success'])
        self.assertTrue(result['labels_changed'])
        self.assertEqual(self.plugin.get_directory_labels(), {
            self.AUTHOR_DIR: self.LABEL,
            'pixiv/空作者': '空作者展示',
            '': '我的图库',
        })

        album = self._album(self.plugin, self.AUTHOR_DIR)
        self.assertEqual(album['name'], 'トプtopu', '物理目录名保留在 name 里')
        self.assertEqual(album['display_name'], self.LABEL, '展示标签取映射')
        self.assertEqual(album['path'], self.AUTHOR_DIR, '路径不变')
        self.assertTrue(album['cover'].startswith(f'{self.AUTHOR_DIR}/'))
        self.assertEqual(album['cover'], before_cover, '封面路径不因标签变化')
        empty = self._album(self.plugin, 'pixiv/空作者')
        self.assertEqual(empty['display_name'], '空作者展示', '空目录也能有显示名')
        self.assertEqual(self._album(self.plugin, '')['display_name'], '我的图库',
                         '根层（空路径）也能映射')
        unrelated = self._album(self.plugin, 'other')
        self.assertEqual(unrelated['display_name'], 'other', '没有映射的目录回退目录名')

        items = self.plugin.listing.list_folder_items('pixiv', 1, 40)['items']
        item = next(entry for entry in items if entry['path'] == self.AUTHOR_DIR)
        self.assertEqual(item['name'], 'トプtopu')
        self.assertEqual(item['display_name'], self.LABEL)
        self.assertEqual(item['cover'], before['cover'], '封面/缩略图键不能跟着标签变')
        self.assertEqual(item['path'], before['path'])

        tiles = self.plugin.tiles.load_album_tiles([self.AUTHOR_DIR])['tiles']
        self.assertEqual(tiles[self.AUTHOR_DIR]['display_name'], self.LABEL)
        self.assertEqual(tiles[self.AUTHOR_DIR]['cover'], before['cover'])
        self.assertEqual(self.plugin.get_thumb_data(f'{self.AUTHOR_DIR}/1001.png'),
                         thumb_before, '缩略图仍按物理相对路径生成')
        self.assertIsNotNone(self.plugin.tiles.list_album_images('pixiv')['offset'].get(
            self.AUTHOR_DIR), '灯箱序列仍用物理路径做偏移键')

    def test_missing_or_stale_mapping_falls_back_to_directory_name(self):
        self.plugin.apply_directory_labels({f'{self.AUTHOR_DIR}/旧名字': '旧标签'})
        self.assertEqual(self._album(self.plugin, self.AUTHOR_DIR)['display_name'],
                         'トプtopu', '只有旧路径的映射不能套到当前目录')
        self.assertEqual(self._album(self.plugin, 'other')['display_name'], 'other')

        self.plugin.apply_directory_labels({self.AUTHOR_DIR: self.LABEL})
        self.assertEqual(self._album(self.plugin, self.AUTHOR_DIR)['display_name'],
                         self.LABEL)

        result = self.plugin.apply_directory_labels({})
        self.assertTrue(result['labels_changed'])
        self.assertEqual(self.plugin.get_directory_labels(), {})
        self.assertEqual(self._album(self.plugin, self.AUTHOR_DIR)['display_name'],
                         'トプtopu', '映射被清空后回退目录名')

    def test_apply_invalidates_caches_only_when_mapping_changes(self):
        self.plugin.albums.list_albums()
        self.plugin.listing.list_folder_items('pixiv', 1, 40)
        self.assertTrue(self.plugin.albums.albums_cached)
        self.assertGreater(self.plugin.listing.cache_entries, 0)

        self.plugin.apply_directory_labels({self.AUTHOR_DIR: self.LABEL})
        self.assertFalse(self.plugin.albums.albums_cached, '映射变化必须丢相册索引缓存')
        self.assertEqual(self.plugin.listing.cache_entries, 0, '列表缓存也要清，否则瓷砖还是旧名')

        self.plugin.albums.list_albums()
        self.plugin.listing.list_folder_items('pixiv', 1, 40)
        self.assertTrue(self.plugin.albums.albums_cached)
        again = self.plugin.apply_directory_labels({self.AUTHOR_DIR: self.LABEL})
        self.assertFalse(again['labels_changed'])
        self.assertTrue(self.plugin.albums.albums_cached, '映射没变不该二次失效')
        self.assertGreater(self.plugin.listing.cache_entries, 0)

    # ---------- 目录改名：配置与标签键一起迁移 ----------

    def test_rename_migrates_visibility_config_and_labels_but_not_other_paths(self):
        self.plugin.album_config.set_action(self.AUTHOR_DIR, 'collapse')
        self.plugin.album_config.set_action(self.AUTHOR_DIR, 'promote')
        self.plugin.album_config.set_action(f'{self.AUTHOR_DIR}/sub', 'expand')
        self.plugin.album_config.set_action('other', 'expand')
        self.plugin.album_config.replace_visible_marks([
            self.AUTHOR_DIR, f'{self.AUTHOR_DIR}/空子', 'other'])
        self.plugin.apply_directory_labels({self.AUTHOR_DIR: self.LABEL})

        old_dir = self.root / 'pixiv' / 'トプtopu'
        new_dir = self.root / 'pixiv' / '新作者'
        self.plugin.albums.list_albums()
        self.assertTrue(self.plugin.albums.albums_cached)
        old_dir.rename(new_dir)
        files_before = sorted(p.relative_to(new_dir).as_posix()
                              for p in new_dir.rglob('*') if p.is_file())

        result = self.plugin.apply_directory_labels(
            {'pixiv/新作者': '新/作者'}, {self.AUTHOR_DIR: 'pixiv/新作者'})

        self.assertTrue(result['labels_changed'])
        self.assertTrue(result['config_changed'])
        self.assertEqual(result['renames'], 1)
        config = self.plugin.album_config.data
        self.assertEqual(config['collapsed'], ['pixiv/新作者'])
        self.assertEqual(config['promoted'], ['pixiv/新作者'])
        self.assertEqual(config['expanded'], ['other', 'pixiv/新作者/sub'])
        self.assertEqual(config['visible_empty_dirs'],
                         ['other', 'pixiv/新作者', 'pixiv/新作者/空子'])
        old_token = json.dumps(self.AUTHOR_DIR, ensure_ascii=False)
        for values in config.values():
            self.assertFalse(any(self.AUTHOR_DIR in str(value) for value in values),
                             f'旧路径残留: {values}')
        self.assertEqual(self.plugin.get_directory_labels(), {'pixiv/新作者': '新/作者'})

        on_disk_config = (self.root / '.cache' / 'albums_config.json').read_text(
            encoding='utf-8')
        self.assertIn('pixiv/新作者', on_disk_config)
        self.assertNotIn(old_token, on_disk_config)
        on_disk_labels = (self.root / '.cache' / 'dir_labels.json').read_text(
            encoding='utf-8')
        self.assertIn('pixiv/新作者', on_disk_labels)
        self.assertNotIn(old_token, on_disk_labels)

        self.assertFalse(old_dir.exists(), '物理旧目录已随改名消失')
        self.assertEqual(sorted(p.relative_to(new_dir).as_posix()
                                for p in new_dir.rglob('*') if p.is_file()), files_before,
                         '迁移不能删除或改动图片')
        self.assertFalse(self.plugin.albums.albums_cached)
        self.assertTrue(self.plugin.dirs_snapshot.stale(), '目录改名要把目录事实标脏')

        seed_dir_index(self.plugin)
        albums = self.plugin.albums.list_albums()['albums']
        self.assertFalse(any(album['path'] == self.AUTHOR_DIR for album in albums))
        album = self._album(self.plugin, 'pixiv/新作者')
        self.assertEqual(album['display_name'], '新/作者')
        self.assertTrue(album['cover'].startswith('pixiv/新作者/'))

    def test_labels_persist_across_instances(self):
        self.plugin.apply_directory_labels({self.AUTHOR_DIR: self.LABEL})

        other = self._new_plugin()

        self.assertEqual(other.get_directory_labels(), {self.AUTHOR_DIR: self.LABEL})
        self.assertEqual(self._album(other, self.AUTHOR_DIR)['display_name'], self.LABEL)

    def test_host_contract_members_are_callable(self):
        for name in ('get_directory_labels', 'apply_directory_labels'):
            self.assertTrue(callable(getattr(self.plugin, name, None)),
                            f'附属插件按实例调用 {name}()，宿主入口没提供')


    # ---------- R39：坏入参拒绝、落盘失败返回失败标记 ----------

    def test_apply_rejects_non_dict_labels_without_changing_anything(self):
        self.plugin.apply_directory_labels({self.AUTHOR_DIR: self.LABEL})
        before = self.plugin.get_directory_labels()
        self.plugin.album_config.set_action(self.AUTHOR_DIR, 'collapse')
        config_before = json.loads(json.dumps(self.plugin.album_config.data))
        for bad in ('不是字典', ['pixiv/作者'], 3):
            result = self.plugin.apply_directory_labels(
                bad, {self.AUTHOR_DIR: 'pixiv/另一目录'})
            self.assertFalse(result['success'], f'{bad!r} 应被拒绝')
            self.assertIn('error', result)
            self.assertFalse(result['labels_changed'])
            self.assertFalse(result['config_changed'])
            self.assertEqual(self.plugin.get_directory_labels(), before,
                             '坏入参不能改动现有映射')
            self.assertEqual(self.plugin.album_config.data, config_before,
                             '坏入参连同一次调用里的改名对也不能迁移配置')

    def test_apply_reports_failure_when_mapping_write_fails(self):
        self.plugin.apply_directory_labels({self.AUTHOR_DIR: self.LABEL})
        labels_module = sys.modules[type(self.plugin.dir_labels).__module__]
        with mock.patch.object(labels_module, 'write_json', return_value=False):
            result = self.plugin.apply_directory_labels({self.AUTHOR_DIR: '写不进去'})
        self.assertFalse(result['success'])
        self.assertIn('error', result)
        self.assertFalse(result['labels_changed'])
        self.assertEqual(self.plugin.get_directory_labels(), {self.AUTHOR_DIR: self.LABEL},
                         '落盘失败不能把内存态改成磁盘上没有的映射')
        on_disk = json.loads(
            (self.root / '.cache' / 'dir_labels.json').read_text(encoding='utf-8'))
        self.assertEqual(on_disk, {self.AUTHOR_DIR: self.LABEL})

    # ---------- R38：目录事实未核实时不清理「保留可见」标记 ----------

    def test_prune_waits_until_directory_facts_are_verified(self):
        self.plugin.album_config.replace_visible_marks(['pixiv/空作者'])
        shutil.rmtree(self.root / 'pixiv' / '空作者')

        self.plugin.dirs_snapshot.mark_stale()
        self.plugin.albums.invalidate(keep_snapshot=True)
        self.plugin.albums.list_albums()
        self.assertIn('pixiv/空作者', self.plugin.album_config.visible_marks(),
                      '目录事实未核实时不能按磁盘现状清掉保留可见标记')

        seed_dir_index(self.plugin)
        self.plugin.albums.invalidate(keep_snapshot=True)
        self.plugin.albums.list_albums()
        self.assertNotIn('pixiv/空作者', self.plugin.album_config.visible_marks(),
                         '目录事实核实后确实消失的目录才清理标记')

    # ---------- R58：换根重读新根的相册配置 ----------

    def test_album_config_rebinds_on_root_change(self):
        new_root = self.root / 'second-root'
        (new_root / '.cache').mkdir(parents=True)
        (new_root / '.cache' / 'albums_config.json').write_text(json.dumps({
            'collapsed': ['pixiv/新作者'],
            'promoted': ['pixiv/新作者/sub'],
            'expanded': ['其他'],
            'visible_empty_dirs': ['pixiv/新作者/空子'],
        }, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(self.plugin.album_config.data['collapsed'], [])

        self.plugin._resolved_config = {'root_dir': str(new_root)}
        self.plugin.on_settings_changed({'root_dir'})

        self.assertEqual(self.plugin.paths.root, new_root.resolve())
        self.assertEqual(self.plugin.album_config.data['collapsed'], ['pixiv/新作者'])
        self.assertEqual(self.plugin.album_config.data['promoted'], ['pixiv/新作者/sub'])
        self.assertEqual(self.plugin.album_config.data['expanded'], ['其他'])
        self.assertEqual(self.plugin.album_config.data['visible_empty_dirs'],
                         ['pixiv/新作者/空子'])

    # ---------- R59：额外根 / 命名空间键、前缀边界、嵌套改名、目标碰撞 ----------

    def test_namespace_key_labels_on_extra_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            extra = Path(tmp)
            _make_image(extra / 'pixiv' / '作者B' / '3001.png')
            plugin = self._new_plugin(extra_roots=str(extra))
            namespace = plugin.paths.namespace_nodes()[0]
            key = f'{namespace}/pixiv/作者B'

            result = plugin.apply_directory_labels({key: '作者B显示名'})

            self.assertTrue(result['success'])
            album = self._album(plugin, key)
            self.assertEqual(album['display_name'], '作者B显示名')
            self.assertEqual(album['path'], key)
            self.assertEqual(album['name'], '作者B')
            self.assertEqual(self._album(plugin, self.AUTHOR_DIR)['display_name'],
                             'トプtopu', '额外根的标签不能串到第一根')

    def test_rename_prefix_boundary_and_longest_match(self):
        self.plugin.apply_directory_labels({
            'pixiv/a': '标签A',
            'pixiv/ab': '标签AB',
            'pixiv/a/c': '标签AC',
            'pixiv/a/c/x': '标签ACX',
        })
        self.plugin.album_config.set_action('pixiv/a', 'collapse')
        self.plugin.album_config.set_action('pixiv/a/c', 'promote')
        self.plugin.album_config.replace_visible_marks(
            ['pixiv/a', 'pixiv/ab', 'pixiv/a/c', 'pixiv/a/c/x'])

        result = self.plugin.apply_directory_labels(None, {
            'pixiv/a': 'pixiv/b',
            'pixiv/a/c': 'pixiv/d',
        })

        self.assertTrue(result['labels_changed'])
        self.assertEqual(self.plugin.get_directory_labels(), {
            'pixiv/ab': '标签AB',
            'pixiv/b': '标签A',
            'pixiv/d': '标签AC',
            'pixiv/d/x': '标签ACX',
        })
        config = self.plugin.album_config.data
        self.assertEqual(config['collapsed'], ['pixiv/b'], '较短的旧前缀只迁自己与未命中的下级')
        self.assertEqual(config['promoted'], ['pixiv/d'], '较长的旧前缀优先')
        self.assertEqual(config['visible_empty_dirs'],
                         ['pixiv/ab', 'pixiv/b', 'pixiv/d', 'pixiv/d/x'],
                         'a 不误伤 ab；a/c 走最长的 a/c → d')

    def test_rename_collision_keeps_existing_target_label(self):
        self.plugin.apply_directory_labels({'pixiv/旧A': '旧标签', 'pixiv/新名': '目标已有标签'})
        self.plugin.apply_directory_labels(None, {'pixiv/旧A': 'pixiv/新名'})
        self.assertEqual(self.plugin.get_directory_labels(), {'pixiv/新名': '目标已有标签'})

        # 反向的字典顺序也要得到同一结果（不能依赖插入顺序）
        self.plugin.apply_directory_labels({'pixiv/新名': '目标已有标签', 'pixiv/旧B': '旧标签'})
        self.plugin.apply_directory_labels(None, {'pixiv/旧B': 'pixiv/新名'})
        self.assertEqual(self.plugin.get_directory_labels(), {'pixiv/新名': '目标已有标签'})


if __name__ == '__main__':
    unittest.main()
