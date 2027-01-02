"""壳级「网络位置」来源登记（`shell/backend/network_locations.py`）的回归。

登记的是本地目录 → 来源描述（团体 / 用户 / 共享目录 / 下级目录）。它必须：
- 落盘到配置目录并在新实例读回（保存设置 / 重启后目录行仍显示为「网络位置」）；
- 对本地路径去重，Windows 盘符路径大小写不敏感；
- 丢弃形状非法 / 超限的段，不因一条坏数据影响其它目录；
- 写接口对非数组输入返回可展示错误。

运行：
    venv/Scripts/python -m unittest tests.test_shell_network_locations -v
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend.network_locations import (
    MAX_LOCATIONS,
    MAX_SEGMENTS,
    NetworkLocationStore,
    normalize_local_path,
    normalize_locations,
)


class NetworkLocationStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='cubby-netloc-store-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.store = NetworkLocationStore(str(self.tmp))

    def _entry(self, local: str, **extra):
        return {
            'localPath': local,
            'provider': 'group-mesh',
            'providerLabel': '团体组网',
            'segments': [
                {'label': '团体', 'value': 'harness'},
                {'label': '用户', 'value': 'owner'},
                {'label': '共享目录', 'value': 'photos'},
                {'label': '下级目录', 'value': '相册'},
            ],
            **extra,
        }

    def test_roundtrip_persists_across_instances(self) -> None:
        result = self.store.set_locations([self._entry('D:\\network-demo\\')])
        self.assertTrue(result['success'], result)
        self.assertEqual(result['locations'][0]['localPath'], 'D:\\network-demo')
        fresh = NetworkLocationStore(str(self.tmp))
        locations = fresh.read()
        self.assertEqual(len(locations), 1, locations)
        self.assertEqual(locations[0]['provider'], 'group-mesh')
        self.assertEqual(locations[0]['providerLabel'], '团体组网')
        self.assertEqual(
            [seg['label'] for seg in locations[0]['segments']],
            ['团体', '用户', '共享目录', '下级目录'],
        )

    def test_dedups_windows_paths_case_and_trailing_separator(self) -> None:
        result = self.store.set_locations([
            self._entry('D:\\network-demo', segments=[{'label': '团体', 'value': 'old'}]),
            self._entry('d:/NETWORK-DEMO/', segments=[{'label': '团体', 'value': 'new'}]),
        ])
        self.assertTrue(result['success'], result)
        locations = self.store.read()
        self.assertEqual(len(locations), 1, locations)
        self.assertEqual(locations[0]['segments'][0]['value'], 'new', '后写覆盖前写')

    def test_drops_invalid_entries_and_limits_segments(self) -> None:
        too_many = [{'label': f'段{i}', 'value': f'值{i}'} for i in range(MAX_SEGMENTS + 5)]
        locations = normalize_locations([
            None,
            'not-a-dict',
            {'localPath': '', 'segments': [{'label': 'x', 'value': 'y'}]},
            {'localPath': 'D:\\no-source', 'segments': []},
            self._entry('D:\\ok', segments=too_many),
            self._entry('D:\\empty-seg', segments=[{'label': '团体', 'value': ''}, 'bad']),
        ])
        paths = [item['localPath'] for item in locations]
        self.assertEqual(paths, ['D:\\ok'], locations)
        self.assertEqual(len(locations[0]['segments']), MAX_SEGMENTS)

    def test_normalize_local_path_keeps_roots(self) -> None:
        self.assertEqual(normalize_local_path('  D:\\  '), 'D:\\')
        self.assertEqual(normalize_local_path('D:/'), 'D:/')
        self.assertEqual(normalize_local_path('/'), '/')
        self.assertEqual(normalize_local_path('/home/me/pics///'), '/home/me/pics')

    def test_non_list_write_is_rejected(self) -> None:
        for bad in ({'a': 1}, 'oops', None):
            result = self.store.set_locations(bad)
            self.assertFalse(result['success'], result)
        self.assertEqual(self.store.read(), [])

    def test_caps_total_entries(self) -> None:
        entries = [self._entry(f'D:\\dir-{i}') for i in range(MAX_LOCATIONS + 10)]
        result = self.store.set_locations(entries)
        self.assertTrue(result['success'], result)
        self.assertEqual(len(result['locations']), MAX_LOCATIONS)
        self.assertEqual(result['locations'][0]['localPath'], 'D:\\dir-10')


if __name__ == '__main__':
    unittest.main()
