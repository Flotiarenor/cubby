"""pixiv-sync 目录显示名映射与宿主联动（离线、临时目录 + 合成 DB/文件）。

覆盖：

1. 映射来源：`artists.json` 的 uid → 目录名，配 `authors.name`（优先）/`works.user_name`
   （回退）；作者改名后映射自动更新，目录名与显示名相同时不写条目（旧映射被清掉）；
2. 宿主未加载 / 旧宿主缺少标签 API / 宿主根不在图库根内时不报错也不清空映射；
3. 重校验校正画师目录后：宿主的相册折叠 / 提升 / 展开 / 保留可见配置随改名迁移，旧
   路径不残留，显示名映射更新，物理文件保留；
4. 单张下载触发目录改名时同样把改名对与映射交给宿主；
5. 作者改名只改显示名：物理目录、封面 / 缩略图路径不变。

运行：
    venv/Scripts/python.exe -m unittest tests.test_pixiv_sync_directory_labels -v
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIXIV_BACKEND = PROJECT_ROOT / 'plugins' / 'pixiv-sync' / 'backend'
VIEWER_BACKEND = PROJECT_ROOT / 'plugins' / 'image-viewer' / 'backend'
for _p in (str(PROJECT_ROOT), str(PIXIV_BACKEND), str(PIXIV_BACKEND / 'libs')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pixiv_mini import PixivError
from pixiv_sync import artist as artist_mod
from pixiv_sync import recheck_folders

from shell.backend.tasks import BackgroundTask
from tests.harness.image_viewer import seed_dir_index


def _load_class(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    assert spec is not None and spec.loader is not None, f'无法装载 {path}'
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeHost:
    """替身宿主：最小根列表 + 标签读写；可选隐藏标签 API 模拟旧宿主。"""

    def __init__(self, root: Path, *, with_labels: bool = True,
                 extra: Path | None = None, extra_token: str = '额外图库'):
        self.root = root
        self.extra = extra
        self.extra_token = extra_token
        self.labels = {}
        self.calls = []
        if with_labels:
            self.get_directory_labels = self._get_labels
            self.apply_directory_labels = self._apply

    def list_roots(self):
        roots = [{
            'path': str(self.root), 'label': self.root.name or 'root',
            'is_primary': True, 'exists': True, 'namespace': '', 'prefix': '',
        }]
        if self.extra is not None:
            roots.append({
                'path': str(self.extra), 'label': self.extra.name or 'extra',
                'is_primary': False, 'exists': True,
                'namespace': self.extra_token, 'prefix': f'__{self.extra_token}',
            })
        return roots

    def _get_labels(self):
        return dict(self.labels)

    def _apply(self, labels=None, renames=None):
        self.calls.append((dict(labels or {}), dict(renames or {})))
        self.labels = dict(labels or {})
        return {'success': True}


class _StaticLimiter:
    def wait(self, stop_event=None):
        pass


class FakeClient:
    def __init__(self):
        self.details = {}
        self.payloads = {}
        self.downloads = []

    def illust_detail(self, iid):
        detail = self.details.get(int(iid))
        if detail is None:
            raise PixivError(f'GET /v1/illust/detail HTTP 404: {iid}')
        return {'illust': detail}

    def download(self, url, path='.', name=None, replace=False, verify_image=True):
        self.downloads.append((url, name, replace))
        target = Path(path) / str(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.payloads.get(url, b'new-bytes'))
        return True


def _detail(iid: int, *, user_id: int, user_name: str, urls=None):
    return {
        'id': iid, 'type': 'illust', 'title': f'w{iid}', 'page_count': 1,
        'create_date': '2026-01-01T00:00:00+00:00',
        'user': {'id': user_id, 'name': user_name},
        'tags': [],
        'urls': urls if urls is not None else [f'https://img/{iid}.jpg'],
    }


class PixivSyncPluginCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pixiv_module = _load_class(PIXIV_BACKEND / 'main.py',
                                       'pixiv_sync_directory_labels_test')
        cls.viewer_module = _load_class(VIEWER_BACKEND / 'main.py',
                                        'image_viewer_directory_labels_plugin_test')
        cls.pixiv_class = cls.pixiv_module.PixivSyncPlugin
        cls.viewer_class = cls.viewer_module.ImageViewerPlugin

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / 'pixiv').mkdir(parents=True, exist_ok=True)
        self.plugins = []
        self._viewers = []

    def tearDown(self):
        for plugin in self.plugins:
            try:
                plugin.on_unload()
            except Exception:
                pass
        for cls in (self.pixiv_class, self.viewer_class):
            if hasattr(cls, '_resolved_config'):
                cls._resolved_config = None

    def _pixiv(self, *, download_dir: Path | None = None):
        cache = self.root / '.cache' / 'pixiv-sync'
        cache.mkdir(parents=True, exist_ok=True)
        for name in ('downloaded_ids.json', 'failed_ids.json'):
            target = cache / name
            if not target.exists():
                target.write_text(json.dumps({'ids': []}), encoding='utf-8')
        self.pixiv_class._resolved_config = {
            'download_dir': str(download_dir or self.root),
        }
        plugin = self.pixiv_class({'name': 'pixiv-sync'}, {'directories': {}})
        self.plugins.append(plugin)
        plugin.session.authenticate = lambda: None
        plugin.session.limiter = _StaticLimiter()
        return plugin

    def _viewer(self):
        self.viewer_class._resolved_config = {'root_dir': str(self.root)}
        plugin = self.viewer_class(
            {'name': 'image-viewer'},
            {'directories': {'data_root': str(self.root)}},
        )
        self._viewers.append(plugin)
        seed_dir_index(plugin)
        return plugin

    def _write(self, rel: str, data: bytes = b'img') -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class MappingSourceTests(PixivSyncPluginCase):
    def _artists(self, plugin, mapping):
        artist_mod.save_cache(plugin.paths.artists_file(), mapping)

    def test_authors_name_wins_and_works_user_name_is_fallback(self):
        plugin = self._pixiv()
        host = FakeHost(self.root)
        plugin._host = host
        self._write('pixiv/作者目录/1.png')
        self._artists(plugin, {'11': '作者目录', '12': '旧目录'})
        store = plugin.recheck._store
        store.set_author(11, '作者/新名')
        store.upsert_work('manual', {
            'id': 501, 'type': 'illust', 'title': '', 'page_count': 1,
            'user': {'id': 12, 'name': '作品里的作者名'},
            'urls': ['https://img/501.jpg'], 'tags': [], 'done': True,
        }, 'available')

        result = plugin.labels.sync()

        self.assertTrue(result['applied'])
        self.assertEqual(host.labels, {
            'pixiv/作者目录': '作者/新名',
            'pixiv/旧目录': '作品里的作者名',
        })
        self.assertEqual(host.calls[0][1], {})
        self.assertTrue((self.root / 'pixiv' / '作者目录' / '1.png').exists(),
                        '映射不改物理目录名')

    def test_author_rename_updates_mapping_and_equals_name_clears_it(self):
        plugin = self._pixiv()
        host = FakeHost(self.root)
        plugin._host = host
        self._artists(plugin, {'42': '物理目录'})
        store = plugin.recheck._store
        store.set_author(42, '旧显示名')

        plugin.labels.sync()
        self.assertEqual(host.labels, {'pixiv/物理目录': '旧显示名'})
        calls = len(host.calls)
        again = plugin.labels.sync()
        self.assertFalse(again['applied'], '映射没变不重复写宿主')
        self.assertEqual(len(host.calls), calls)

        store.set_author(42, '新显示名')
        plugin.labels.sync()
        self.assertEqual(host.labels, {'pixiv/物理目录': '新显示名'})

        store.set_author(42, '物理目录')
        plugin.labels.sync()
        self.assertEqual(host.labels, {}, '显示名与目录名相同时回退目录名并清掉旧映射')

    def test_rename_pairs_are_forwarded_with_new_mapping(self):
        plugin = self._pixiv()
        host = FakeHost(self.root)
        plugin._host = host
        self._artists(plugin, {'42': '新目录'})
        plugin.recheck._store.set_author(42, '新/名字')

        plugin.labels.sync([('物理目录', '新目录')])

        self.assertEqual(host.labels, {'pixiv/新目录': '新/名字'})
        self.assertEqual(host.calls[0][1],
                         {'pixiv/物理目录': 'pixiv/新目录'})

    def test_host_missing_or_old_or_outside_root_is_tolerated(self):
        plugin = self._pixiv()
        self._artists(plugin, {'42': '物理目录'})
        plugin.recheck._store.set_author(42, '显示名')

        plugin._host = None
        self.assertIsNone(plugin.labels.sync())

        old_host = FakeHost(self.root, with_labels=False)
        plugin._host = old_host
        self.assertIsNone(plugin.labels.sync())

        outside = FakeHost(self.root / 'unrelated-root')
        plugin._host = outside
        self.assertIsNone(plugin.labels.sync())

        host = FakeHost(self.root)
        host.labels = {'pixiv/旧键': '旧值'}
        plugin._host = host
        original = plugin.labels._author_names
        plugin.labels._author_names = lambda: None
        try:
            self.assertIsNone(plugin.labels.sync())
        finally:
            plugin.labels._author_names = original
        self.assertEqual(host.labels, {'pixiv/旧键': '旧值'},
                         '读不到作者名或根时不能清空已有映射')

    def test_on_load_pushes_initial_mapping(self):
        plugin = self._pixiv()
        host = FakeHost(self.root)
        plugin._host = host
        self._artists(plugin, {'42': '物理目录'})
        plugin.recheck._store.set_author(42, '作者名')

        plugin.on_load()

        self.assertEqual(host.labels, {'pixiv/物理目录': '作者名'})


    def test_extra_root_keys_use_host_prefix(self):
        extra_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(extra_tmp.cleanup)
        extra = Path(extra_tmp.name)
        (extra / 'pixiv').mkdir(parents=True)
        plugin = self._pixiv(download_dir=extra)
        host = FakeHost(self.root, extra=extra)
        plugin._host = host
        artist_mod.save_cache(plugin.paths.artists_file(), {'42': '物理目录'})
        plugin.recheck._store.set_author(42, '作者显示名')

        result = plugin.labels.sync([('旧目录', '新目录')])

        self.assertTrue(result['applied'])
        self.assertEqual(host.labels, {'__额外图库/pixiv/物理目录': '作者显示名'})
        self.assertEqual(host.calls[0][1],
                         {'__额外图库/pixiv/旧目录': '__额外图库/pixiv/新目录'},
                         '改名对也要带额外根的虚拟前缀')


class AlbumLinkageTests(PixivSyncPluginCase):
    def test_recheck_rename_migrates_viewer_config_and_display_label(self):
        (self.root / 'pixiv' / 'OldName' / '子').mkdir(parents=True)
        self._write('pixiv/OldName/3001.png')
        viewer = self._viewer()
        viewer.album_config.set_action('pixiv/OldName', 'collapse')
        viewer.album_config.set_action('pixiv/OldName', 'promote')
        viewer.album_config.set_action('pixiv/OldName/子', 'expand')
        viewer.album_config.replace_visible_marks(
            ['pixiv/OldName', 'pixiv/OldName/子'])
        viewer.albums.list_albums()
        self.assertTrue(viewer.albums.albums_cached)

        plugin = self._pixiv()
        plugin._host = viewer
        client = FakeClient()
        client.details[3001] = _detail(3001, user_id=33, user_name='New/Name')
        plugin._pixiv_client = client
        plugin.recheck._interval = 0

        plugin.recheck._run(BackgroundTask(kind='test'))

        old_dir = self.root / 'pixiv' / 'OldName'
        new_dir = self.root / 'pixiv' / 'NewName'
        self.assertFalse(old_dir.exists())
        self.assertTrue((new_dir / '3001.png').is_file())
        self.assertTrue((new_dir / '子').is_dir())
        config = viewer.album_config.data
        self.assertEqual(config['collapsed'], ['pixiv/NewName'])
        self.assertEqual(config['promoted'], ['pixiv/NewName'])
        self.assertEqual(config['expanded'], ['pixiv/NewName/子'])
        self.assertEqual(config['visible_empty_dirs'],
                         ['pixiv/NewName', 'pixiv/NewName/子'])
        for values in config.values():
            self.assertFalse(any('OldName' in str(value) for value in values),
                             f'旧配置路径残留: {values}')
        self.assertEqual(viewer.get_directory_labels(),
                         {'pixiv/NewName': 'New/Name'})
        on_disk = (self.root / '.cache' / 'albums_config.json').read_text(encoding='utf-8')
        self.assertNotIn('OldName', on_disk)
        self.assertFalse(viewer.albums.albums_cached)
        self.assertTrue(viewer.dirs_snapshot.stale())

        seed_dir_index(viewer)
        albums = viewer.albums.list_albums()['albums']
        self.assertFalse(any(album['path'] == 'pixiv/OldName' for album in albums))
        album = next(a for a in albums if a['path'] == 'pixiv/NewName')
        self.assertEqual(album['display_name'], 'New/Name')
        self.assertEqual(album['name'], 'NewName')
        self.assertTrue(album['cover'].startswith('pixiv/NewName/'))

    def test_author_rename_keeps_physical_path_and_thumbnail_cover(self):
        self._write('pixiv/トプtopu/1001.png')
        viewer = self._viewer()
        before = next(a for a in viewer.albums.list_albums()['albums']
                      if a['path'] == 'pixiv/トプtopu')
        self.assertEqual(before['display_name'], 'トプtopu')

        plugin = self._pixiv()
        plugin._host = viewer
        artist_mod.save_cache(plugin.paths.artists_file(), {'5850450': 'トプtopu'})
        plugin.recheck._store.set_author(5850450, 'トプ/topu')

        plugin.labels.sync()

        self.assertEqual(viewer.get_directory_labels(),
                         {'pixiv/トプtopu': 'トプ/topu'})
        self.assertFalse(viewer.albums.albums_cached)
        album = next(a for a in viewer.albums.list_albums()['albums']
                     if a['path'] == 'pixiv/トプtopu')
        self.assertEqual(album['display_name'], 'トプ/topu')
        self.assertEqual(album['name'], 'トプtopu')
        self.assertEqual(album['path'], 'pixiv/トプtopu')
        self.assertEqual(album['cover'], before['cover'])
        self.assertTrue((self.root / 'pixiv' / 'トプtopu' / '1001.png').is_file(),
                        '作者改名只影响展示标签，物理目录与文件保持原样')

        plugin.recheck._store.set_author(5850450, 'トプ/再改名')
        plugin.labels.sync()
        album = next(a for a in viewer.albums.list_albums()['albums']
                     if a['path'] == 'pixiv/トプtopu')
        self.assertEqual(album['display_name'], 'トプ/再改名')
        self.assertEqual(album['cover'], before['cover'])
        self.assertTrue((self.root / 'pixiv' / 'トプtopu' / '1001.png').is_file())

    def test_single_download_forwards_rename_and_mapping(self):
        self._write('pixiv/OldName/3001.jpg', b'old')
        self._write('pixiv/OldName/keep.png', b'keep')
        plugin = self._pixiv()
        host = FakeHost(self.root)
        plugin._host = host
        artist_mod.save_cache(plugin.paths.artists_file(), {'7': 'OldName'})
        client = FakeClient()
        client.details[3001] = _detail(3001, user_id=7, user_name='New/Name')
        client.payloads['https://img/3001.jpg'] = b'new'
        plugin._pixiv_client = client

        result = plugin.single.download_work('3001')

        self.assertTrue(result['ok'], result)
        self.assertFalse((self.root / 'pixiv' / 'OldName').exists())
        self.assertTrue((self.root / 'pixiv' / 'NewName' / '3001.jpg').is_file())
        self.assertTrue((self.root / 'pixiv' / 'NewName' / 'keep.png').is_file(),
                        '改名迁移不删除其它文件')
        self.assertEqual(host.labels, {'pixiv/NewName': 'New/Name'})
        self.assertIn(('pixiv/OldName', 'pixiv/NewName'),
                      list(host.calls[-1][1].items()))


class ReconcileFoldersTests(unittest.TestCase):
    """R13/R40：重校验目录校正的取名口径、歧义判定与失败隔离。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / 'pixiv'
        self.root.mkdir(parents=True)
        self.artists = Path(self._tmp.name) / 'artists.json'

    def _file(self, folder: str, iid: int) -> Path:
        path = self.root / folder / f'{iid}.png'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'img')
        return path

    def _run(self, works, local, **kwargs):
        return recheck_folders.reconcile_available_folders(
            self.root, self.artists, works, local, **kwargs)

    def test_authors_name_wins_and_mixed_works_names_are_not_ambiguous(self):
        p1 = self._file('OldName', 1001)
        p2 = self._file('OldName', 1002)
        works = {
            1001: {'source_state': 'available', 'user_id': 33, 'user_name': 'OldName'},
            1002: {'source_state': 'available', 'user_id': 33, 'user_name': 'New/Name'},
        }
        renames = []
        n = self._run(
            works, {1001: [p1], 1002: [p2]},
            authors={33: {'name': 'New/Name', 'state': 'active'}},
            on_rename=lambda old, new: renames.append((old, new)))

        self.assertEqual(n, 1)
        self.assertFalse((self.root / 'OldName').exists())
        self.assertTrue((self.root / 'NewName' / '1001.png').is_file())
        self.assertTrue((self.root / 'NewName' / '1002.png').is_file())
        self.assertEqual(renames, [('OldName', 'NewName')])
        self.assertEqual(artist_mod.load_cache(self.artists).get('33'), 'NewName')

    def test_falls_back_to_works_user_name_when_authors_name_empty(self):
        path = self._file('OldName', 1001)
        works = {1001: {'source_state': 'available', 'user_id': 33,
                        'user_name': 'New Name'}}
        n = self._run(works, {1001: [path]},
                      authors={33: {'name': '', 'state': 'active'}})
        self.assertEqual(n, 1)
        self.assertTrue((self.root / 'New Name' / '1001.png').is_file())

    def test_folder_with_two_authors_is_skipped(self):
        p1 = self._file('Mixed', 1)
        p2 = self._file('Mixed', 2)
        works = {
            1: {'source_state': 'available', 'user_id': 33, 'user_name': '作者A'},
            2: {'source_state': 'available', 'user_id': 44, 'user_name': '作者B'},
        }
        n = self._run(works, {1: [p1], 2: [p2]},
                      authors={33: {'name': '作者A'}, 44: {'name': '作者B'}})
        self.assertEqual(n, 0)
        self.assertTrue((self.root / 'Mixed').is_dir())
        self.assertFalse(self.artists.exists(), '没有改名不应写 artists.json')

    def test_folder_with_untracked_work_is_skipped(self):
        p1 = self._file('只此作者', 10)
        p2 = self._file('只此作者', 11)
        works = {10: {'source_state': 'available', 'user_id': 33, 'user_name': '新名'}}
        n = self._run(works, {10: [p1], 11: [p2]},
                      authors={33: {'name': '新名'}})
        self.assertEqual(n, 0, '同一目录里有归属不明的作品时不能改名')
        self.assertTrue((self.root / '只此作者').is_dir())

    def test_existing_target_is_skipped(self):
        path = self._file('OldName', 31)
        (self.root / 'NewName').mkdir()
        works = {31: {'source_state': 'available', 'user_id': 33,
                      'user_name': 'New/Name'}}
        n = self._run(works, {31: [path]},
                      authors={33: {'name': 'New/Name'}})
        self.assertEqual(n, 0)
        self.assertTrue((self.root / 'OldName').is_dir())

    def test_callback_and_cache_save_failures_do_not_stop_the_pass(self):
        p1 = self._file('OldA', 21)
        p2 = self._file('OldB', 22)
        works = {
            21: {'source_state': 'available', 'user_id': 33, 'user_name': '新名A'},
            22: {'source_state': 'available', 'user_id': 44, 'user_name': '新名B'},
        }
        renames = []

        def broken_callback(old, new):
            renames.append((old, new))
            raise RuntimeError('回调失败')

        invalidated = []
        with mock.patch.object(recheck_folders.artist_mod, 'save_cache',
                               side_effect=RuntimeError('落盘失败')):
            n = self._run(
                works, {21: [p1], 22: [p2]},
                authors={33: {'name': '新名A'}, 44: {'name': '新名B'}},
                on_rename=broken_callback,
                invalidate_host=invalidated.append)

        self.assertEqual(n, 2, '一个回调抛错不能阻止第二个目录改名')
        self.assertTrue((self.root / '新名A' / '21.png').is_file())
        self.assertTrue((self.root / '新名B' / '22.png').is_file())
        self.assertEqual(renames, [('OldA', '新名A'), ('OldB', '新名B')])
        self.assertEqual(invalidated, ['pixiv-sync:recheck-rename'],
                         '缓存落盘失败也要继续通知宿主')


if __name__ == '__main__':
    unittest.main()
