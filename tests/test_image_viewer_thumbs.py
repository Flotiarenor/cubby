"""`ThumbStore` 尺寸元数据落盘的并发安全（image-viewer）。

现场日志（用户实机）：

    listing.py  list_folder_items → self._thumbs.flush()
    thumbs.py   flush → write_json(self._paths.meta_file, self._meta)
    json_cache.py  json.dump(payload, handle, ...)
    RuntimeError: dictionary changed size during iteration

机制：`flush()` 把 `self._meta`（本机 105341 条）**直接**交给 `json.dump` 遍历，而
`fill_image_sizes` 的线程池（8 线程）此刻正在往同一个 dict 插新条目。pixiv-sync 批量
下载新图时命中密集，于是 `list_folder_items` 整个请求抛异常，前端网格拿不到数据
（表现是"图片打不开"）。

这条用例用"迭代到第二项就往自己里面插一条"的 dict 子类**确定性**复现那一瞬间：
不靠线程时序、不 `sleep`。把活字典直接交给序列化必然抛；`flush` / `save_meta` 现在
序列化的是 `_meta_snapshot()` 的浅拷贝，所以能写完，且落盘条目数等于快照时刻的条目数。

运行：
    venv/Scripts/python.exe -m unittest tests.test_image_viewer_thumbs -v
"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PIL import Image


def _load_plugin_module():
    main_path = PROJECT_ROOT / 'plugins' / 'image-viewer' / 'backend' / 'main.py'
    spec = importlib.util.spec_from_file_location('image_viewer_thumbs_test', str(main_path))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _MutatingMeta(dict):
    """`items()` 迭代到第二项时往自己里面插一条新条目。

    为什么用 dict 子类而不是真开线程：json 对 dict **子类**走 Python 编码器（调用
    `dct.items()`），于是这次插入正好命中 CPython 的
    "dictionary changed size during iteration" 检查 —— 与现场日志里 `json.dump` 抛的
    是同一处。真线程需要赌"插入恰好落在遍历中间"，这里不需要。
    """

    def __init__(self, data):
        super().__init__(data)
        self.injected = 0

    def items(self):
        for index, item in enumerate(dict.items(self)):
            if index == 1 and not self.injected:
                self.injected = 1
                dict.__setitem__(self, '并发写入的条目',
                                 {'mtime': 0.0, 'width': 1, 'height': 1})
            yield item


class ThumbMetaFlushTestCase(unittest.TestCase):
    """落盘序列化必须对着快照做，而不是正在被别的线程写入的活字典。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / 'albumA').mkdir()
        Image.new('RGB', (60, 40), (10, 20, 30)).save(self.root / 'albumA' / '001.png')
        self.module = _load_plugin_module()
        self.module.ImageViewerPlugin._resolved_config = {'root_dir': str(self.root)}
        self.plugin = self.module.ImageViewerPlugin(
            {'name': 'image-viewer'},
            {'directories': {'data_root': str(self.root)}},
        )
        self.store = self.plugin.thumbs
        self.meta_file = self.plugin.paths.meta_file

    def _live_meta(self):
        return _MutatingMeta({
            'a': {'mtime': 1.0, 'width': 10, 'height': 20},
            'b': {'mtime': 2.0, 'width': 30, 'height': 40},
        })

    def test_control_live_dict_raises_when_serialized(self):
        """对照：把活字典直接交给序列化，必然在遍历中途抛（改造前的行为）。"""
        live = self._live_meta()
        with self.assertRaises(RuntimeError):
            json.dumps(live)
        self.assertEqual(live.injected, 1, '插入应当发生在序列化中途')

    def test_flush_writes_a_snapshot_while_entries_grow(self):
        self.store._meta = self._live_meta()
        self.store._dirty = True

        # 改造前：`flush` 把活字典交给 json.dump，这里会抛 RuntimeError
        self.store.flush()

        # 修复的判据：活字典根本没有被遍历（`dict(...)` 在 C 层取键值，不调 items()）。
        # 旧实现会在这里注入并抛异常 —— 对照用例已证明这条构造确实能触发。
        self.assertEqual(self.store._meta.injected, 0, '活字典不应被序列化遍历')
        self.assertFalse(self.store._dirty, '落盘成功后脏标记要清掉')
        payload = json.loads(self.meta_file.read_text(encoding='utf-8'))
        self.assertEqual(sorted(payload), ['a', 'b'], '落盘的是快照时刻的两条')
        self.assertNotIn('并发写入的条目', payload,
                         '落盘内容不许被中途插入的条目污染（它只晚一趟落盘）')

    def test_flush_raises_if_the_snapshot_is_replaced_by_the_live_dict(self):
        """回退守门：把快照换回活字典，`flush` 必然抛。

        这条钉住的是同一条调用路径（`flush` → `write_json` → `json.dump`），比抽象的
        "活字典序列化会抛"更直接：任何人把 `_meta_snapshot()` 改回 `self._meta`，这里
        立刻会红。
        """
        self.store._meta = self._live_meta()
        self.store._dirty = True

        def live_snapshot():
            return self.store._meta

        original = self.store._meta_snapshot
        self.store._meta_snapshot = live_snapshot
        try:
            with self.assertRaises(RuntimeError):
                self.store.flush()
        finally:
            self.store._meta_snapshot = original
        self.assertTrue(self.store._dirty, '落盘失败时脏标记要保留，下一次还会重试')

    def test_save_meta_writes_a_snapshot_while_entries_grow(self):
        self.store._meta = self._live_meta()
        self.store._dirty = False

        self.store.save_meta()

        self.assertEqual(self.store._meta.injected, 0, '活字典不应被序列化遍历')
        payload = json.loads(self.meta_file.read_text(encoding='utf-8'))
        self.assertEqual(sorted(payload), ['a', 'b'])


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
