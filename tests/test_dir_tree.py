"""目录索引原语（`shell/backend/dirs.py`）的回归测试。

固化的行为契约（每条都对应一个会真出问题的分支）：

- `walk_full` 返回 `{'snapshot', 'files'}`；`files` 只含文件、`(mtime, size)` 来自同一次
  枚举，`snapshot` 里不含 `files`；
- 全树未变时：`statted == 目录数`、`changed == []`、`expanded == 0`；
- `verify` 只 stat **目录**：`os.scandir` 被换成抛异常的桩也能跑完，且 `Path.stat`
  的调用次数恰好等于目录数（不 stat 任何文件）；
- 目录增删改名由父目录 mtime 捕获；`expand` 递归展开新增子树、整棵清掉消失子树；
  同一趟里"新增一个子目录 + 另一个子目录消失"两条都要报；
- 命名空间节点（`__<token>`）不被 stat、不计入 `statted`，其 `children` 只由
  `expand` / `walk_full` 写入；整趟 `expand` 会顺带刷新它**并回它的顶层文件**
  （记在 `namespaces`，不占 `expanded`）；不可达的根不会被当成"消失"清掉；
- 核对期间 `mark_stale()` → 本次结果作废，`walked_at` 不回到可信值；主根不可达时
  即使 `complete` 也不盖章；
- `budget` 用尽时 `complete=False` 且**不写** `walked_at`；
- `snapshot()` 连续调用只读库一次；`dir_index_version` 不符时整份清空并返回 `None`；
  读库期间被丢掉视图（`expand` / `invalidate`）时，旧视图不能被装回缓存；
- `verify(start=...)` 能按 cursor 续跑；`invalidate` 只把 `dir_mtime` 置 0（不丢行、
  不动条目），且**不等写锁**；
- 新增目录超过上限时 `new_dirs_truncated` 真的会涨（不能靠 `field[:-1]` 推键名）。

运行：
    venv/bin/python -m unittest tests.test_dir_tree -v

本文件直接对真实的 `FreshnessStore` 跑：契约 §2 的四个目录索引方法（`children_of` /
`replace_children` / `drop_children` / `ensure_dir_index`）与 `dir_children` 表已由引擎侧
落地，`test_store_surface` 把它们的存在性固定下来 —— 少了任何一个，这里先红。
"""

import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shell.backend.dirs import DIR_INDEX_VERSION, DirIndex
from shell.backend.freshness import FreshnessStore, FsSource

_STORE_METHODS = ('children_of', 'replace_children', 'drop_children', 'ensure_dir_index')


class _CountingStore(FreshnessStore):
    """真实的指纹库 + `connect()` 计数（验证"快照只读库一次"）。"""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.connect_count = 0

    def connect(self) -> sqlite3.Connection:
        self.connect_count += 1
        return super().connect()


def _make_store(path: Path) -> _CountingStore:
    return _CountingStore(path)


class _PausableStore(_CountingStore):
    """读 `meta.walked_at` 时可以把调用挂起（制造"读库期间视图被丢掉"的竞态）。"""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.block_next = False
        self.blocked = threading.Event()
        self.release = threading.Event()

    def meta_get(self, conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
        # 只挂 `snapshot()` 里最后那次读（`dirs` 与 `dir_children` 已经读完、尚未装缓存）
        if self.block_next and key == 'walked_at':
            self.block_next = False
            self.blocked.set()
            if not self.release.wait(5):
                raise AssertionError('用例没有释放被挂起的读库')
        return super().meta_get(conn, key, default)


def _write(path: Path, payload: bytes = b'x') -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


class _StaleDuringVerify(DirIndex):
    """第一次 `stat` 时触发一次回调（用来钉"核对期间被标脏 → 结果作废"这条语义）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.trigger: Optional[Any] = None

    def _stat_dir(self, path: Path) -> Any:
        trigger, self.trigger = self.trigger, None
        if trigger is not None:
            trigger()
        return super()._stat_dir(path)


class DirTreeTestCase(unittest.TestCase):
    """一棵小树：lib/{a/{b/{c/{one.png}}}, x/{one.png}}。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / 'lib'
        self.extra = base / 'extra'
        _write(self.root / 'a' / 'b' / 'c' / 'one.png')
        _write(self.root / 'x' / 'one.png')
        self.extra.mkdir(parents=True)
        (self.extra / 'sub').mkdir()
        self.store = _make_store(base / 'freshness.db')
        self.source = FsSource(roots=(self.root,), include=('.png', '.jpg'))
        self.index = DirIndex(self.store, source=lambda: self.source,
                              version=DIR_INDEX_VERSION)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ===== 共用工具 =====

    def _walk(self, index: Optional[DirIndex] = None) -> Dict[str, Any]:
        walk = (index or self.index).walk_full()
        self.assertIsNotNone(walk)
        assert walk is not None
        return walk

    def _persist(self, walk: Dict[str, Any], keys: Optional[Sequence[str]] = None) -> None:
        """模拟引擎的收集段：把目录行（含指纹与条目）写进 `dirs` / `entries`。"""
        conn = self.store.connect()
        try:
            for key, record in walk['snapshot']['dirs'].items():
                if keys is not None and key not in keys:
                    continue
                files = walk['files'].get(key, [])
                fingerprint = (float(record['mtime']), len(files),
                               sum(int(item[2]) for item in files),
                               max((float(item[1]) for item in files), default=0.0))
                entries = [(f'{key}/{name}' if key else str(name), float(mtime), int(size))
                           for name, mtime, size in files]
                self.store.replace_dir(conn, key, fingerprint, entries,
                                       version=1, prefix=record['prefix'])
        finally:
            conn.close()

    def _ready(self, index: Optional[DirIndex] = None) -> DirIndex:
        """走过盘 + 收集段落盘之后的索引（快照可用的稳态）。"""
        target = index or self.index
        self._persist(self._walk(target))
        return target

    def _meta(self, key: str, default: Any = None) -> Any:
        conn = self.store.connect()
        try:
            return self.store.meta_get(conn, key, default)
        finally:
            conn.close()

    def _set_meta(self, key: str, value: Any) -> None:
        conn = self.store.connect()
        try:
            self.store.meta_set(conn, key, value)
        finally:
            conn.close()

    # ===== 全树枚举 =====

    def test_walk_full_returns_snapshot_and_files(self) -> None:
        walk = self._walk()
        self.assertEqual(sorted(walk['snapshot']['dirs']),
                         ['', 'a', 'a/b', 'a/b/c', 'x'])
        self.assertEqual(sorted(walk['files']), ['', 'a', 'a/b', 'a/b/c', 'x'])
        self.assertEqual([item[0] for item in walk['files']['x']], ['one.png'])
        self.assertGreater(walk['files']['x'][0][2], 0)
        self.assertEqual(walk['files']['a'], [])
        # 目录行还没写：快照视图读不回来（收集段的责任）
        self.assertIsNone(self.index.snapshot())
        self._persist(walk)
        self.assertIsNotNone(self.index.snapshot())

    def test_walk_full_reports_unreachable_roots(self) -> None:
        """首次运行 + 外接盘没插：不能静默建立一个缺一个根的索引。"""
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        shutil.rmtree(self.extra)
        walk = self._walk()
        self.assertIn(str(self.extra), walk['unreachable_roots'])
        self.assertNotIn('__extra', walk['snapshot']['dirs'])
        self.assertIn('', walk['snapshot']['dirs'])

    def test_walk_full_files_have_no_directory_names(self) -> None:
        walk = self._walk()
        names = [item[0] for item in walk['files']['x']]
        self.assertEqual(names, ['one.png'])

    def test_snapshot_children_match_disk(self) -> None:
        self._ready()
        snapshot = self.index.snapshot()
        assert snapshot is not None
        self.assertEqual(snapshot['dirs']['a']['children'], ['b'])
        self.assertEqual(snapshot['dirs']['a/b/c']['children'], [])
        self.assertEqual(snapshot['dirs']['']['children'], ['a', 'x'])
        self.assertNotIn('files', snapshot)

    def test_snapshot_synthesizes_child_without_row(self) -> None:
        """父目录有行、刚被展开发现的新子目录还没有行：它必须出现在视图里。

        这是**每次展开之后的正常中间态**（`expand` 只写 `dir_children`，`dirs` 行由
        收集段写）。漏掉它，新目录就再也不会被核对。
        """
        self._ready()
        (self.root / 'a' / 'b' / 'c' / 'leaf').mkdir()
        conn = self.store.connect()
        try:
            self.store.replace_children(conn, 'a/b/c', ['leaf'])
        finally:
            conn.close()
        snapshot = self.index.snapshot()
        assert snapshot is not None
        self.assertIn('a/b/c/leaf', snapshot['dirs'])
        self.assertEqual(snapshot['dirs']['a/b/c/leaf']['mtime'], 0.0)
        report = self.index.verify()
        self.assertIn('a/b/c/leaf', report['changed'])

    def test_snapshot_synthesizes_parent_without_row(self) -> None:
        """父键自己只有 children 行、没有目录行：父键本身也要以 mtime=0 出现在视图里。"""
        walk = self._walk()
        # 故意不给 'a/b' 写目录行，但 `dir_children` 里有它（收集段还没跑到）
        self._persist(walk, keys=['', 'a', 'a/b/c', 'x'])
        snapshot = self.index.snapshot()
        assert snapshot is not None
        self.assertIn('a/b', snapshot['dirs'])
        self.assertEqual(snapshot['dirs']['a/b']['mtime'], 0.0)
        self.assertEqual(snapshot['dirs']['a/b']['children'], ['c'])
        self.assertIn('a/b', self.index.verify()['changed'])

    # ===== 核对：未变树 =====

    def test_verify_unchanged_tree(self) -> None:
        self._ready()
        report = self.index.verify()
        self.assertTrue(report['complete'])
        self.assertEqual(report['changed'], [])
        self.assertEqual(report['vanished'], [])
        self.assertEqual(report['statted'], 5)
        self.assertIsNone(report['cursor'])
        self.assertFalse(report['roots_changed'])

    def test_verify_never_scans(self) -> None:
        self._ready()
        boom = AssertionError('verify 不许 scandir')
        with mock.patch('os.scandir', side_effect=boom):
            report = self.index.verify()
        self.assertTrue(report['complete'])
        self.assertEqual(report['changed'], [])

    def test_verify_stats_only_directories(self) -> None:
        self._ready()
        calls: List[Path] = []
        real = Path.stat

        def counted(target: Path, *args: Any, **kwargs: Any) -> Any:
            calls.append(target)
            return real(target, *args, **kwargs)

        with mock.patch.object(Path, 'stat', counted):
            report = self.index.verify()
        # 只对库里的目录 stat：次数恰好等于被核对的目录数，没有任何文件被 stat。
        # （库里之外的 stat 来自 `FreshnessStore.connect()` 的 `mkdir(exist_ok=True)`，
        #  与核对无关，按前缀排除。）
        inside = [target for target in calls if str(target).startswith(str(self.root))]
        self.assertEqual(len(inside), report['statted'])
        self.assertEqual(len(inside), 5)
        self.assertEqual({str(target) for target in inside},
                         {str(self.root), str(self.root / 'a'), str(self.root / 'a' / 'b'),
                          str(self.root / 'a' / 'b' / 'c'), str(self.root / 'x')})

    def test_verify_detects_changed_dir(self) -> None:
        self._ready()
        _write(self.root / 'a' / 'b' / 'c' / 'two.png', b'yy')
        report = self.index.verify()
        self.assertEqual(report['changed'], ['a/b/c'])
        self.assertTrue(report['complete'])

    def test_verify_exact_mtime_no_tolerance(self) -> None:
        """精确比较：改动后目录 mtime 只前进几毫秒也必须报出来。"""
        self._ready()
        conn = self.store.connect()
        try:
            row = conn.execute("SELECT dir_mtime FROM dirs WHERE key = ?", ('x',)).fetchone()
            assert row is not None
            stored = float(row[0])
        finally:
            conn.close()
        conn = self.store.connect()
        try:
            with conn:
                conn.execute('UPDATE dirs SET dir_mtime = ? WHERE key = ?',
                             (stored + 0.001, 'x'))
        finally:
            conn.close()
        report = self.index.verify()
        self.assertEqual(report['changed'], ['x'])

    # ===== 展开 =====

    def test_expand_new_deep_dir_expands_to_leaf(self) -> None:
        self._ready()
        _write(self.root / 'a' / 'b' / 'c' / 'leaf' / 'deep' / 'three.png', b'zzz')
        report = self.index.verify()
        self.assertIn('a/b/c', report['changed'])
        expanded = self.index.expand(report['changed'])
        self.assertIn('a/b/c/leaf', expanded['new_dirs'])
        self.assertIn('a/b/c/leaf/deep', expanded['new_dirs'])
        self.assertIn('a/b/c/leaf/deep', expanded['files'])
        self.assertEqual(expanded['files']['a/b/c/leaf/deep'][0][0], 'three.png')
        # 新目录的 prefix 交给收集段拼条目键
        self.assertEqual(expanded['prefixes'].get('a/b/c/leaf'), '')
        # 收集段落盘后再次核对应当稳定（`a/b/c` 自己也变了：它多了一个子目录）
        self._persist(self._walk(),
                      keys=['a/b/c', 'a/b/c/leaf', 'a/b/c/leaf/deep'])
        self.assertEqual(self.index.verify()['changed'], [])

    def test_expand_vanished_subtree(self) -> None:
        self._ready()
        shutil.rmtree(self.root / 'a' / 'b' / 'c')
        report = self.index.verify()
        self.assertIn('a/b', report['changed'])
        expanded = self.index.expand(report['changed'])
        self.assertIn('a/b/c', expanded['vanished_dirs'])
        self.assertIn('a/b/c/one.png', expanded['removed_entries'])
        snapshot = self.index.snapshot()
        assert snapshot is not None
        self.assertNotIn('a/b/c', snapshot['dirs'])

    def test_expand_does_not_filter_by_changed(self) -> None:
        """入参是"引擎算出的需要读取的目录"，未变化的目录被点名也要读并回 files。"""
        self._ready()
        expanded = self.index.expand(['x'])
        self.assertEqual(expanded['expanded'], 1)
        self.assertEqual([item[0] for item in expanded['files']['x']], ['one.png'])
        self.assertEqual(expanded['new_dirs'], [])

    def test_expand_without_changes_scans_nothing(self) -> None:
        self._ready()
        expanded = self.index.expand([])
        self.assertEqual(expanded['expanded'], 0)
        self.assertEqual(expanded['namespaces'], 0)
        self.assertEqual(expanded['new_dirs'], [])
        self.assertEqual(expanded['vanished_dirs'], [])
        self.assertEqual(expanded['files'], {})

    def test_expand_reports_add_and_remove_in_one_pass(self) -> None:
        """同一趟里父目录新增一个子目录、另一个子目录消失：两条都要报。"""
        self._ready()
        (self.root / 'a' / 'b' / 'new').mkdir()
        shutil.rmtree(self.root / 'a' / 'b' / 'c')
        report = self.index.verify()
        self.assertIn('a/b', report['changed'])
        expanded = self.index.expand(report['changed'])
        self.assertIn('a/b/new', expanded['new_dirs'])
        self.assertIn('a/b/c', expanded['vanished_dirs'])
        self.assertIn('a/b/c/one.png', expanded['removed_entries'])

    def test_new_dirs_truncated_counter(self) -> None:
        """超过列表上限时截断计数要真的涨（不能靠 `field[:-1]` 推键名）。"""
        self._ready()
        bulk = self.root / 'a' / 'b' / 'c' / 'bulk'
        bulk.mkdir()
        for index in range(51):
            (bulk / f'd{index:02d}').mkdir()
        report = self.index.verify()
        self.assertIn('a/b/c', report['changed'])
        expanded = self.index.expand(report['changed'])
        self.assertEqual(len(expanded['new_dirs']), 50)
        self.assertEqual(expanded['new_dirs_truncated'], 2)     # bulk + 51 个子目录，超出 50

    # ===== 命名空间节点（额外根） =====

    def test_namespace_node_not_statted_and_children_from_expand(self) -> None:
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        self._ready()
        report = self.index.verify()
        # 物理目录：根 + a + a/b + a/b/c + x + extra/sub = 6；
        # 命名空间节点 `__extra` 没有物理目录，既不 stat 也不计入 statted。
        self.assertEqual(report['statted'], 6)
        self.assertNotIn('__extra', report['changed'])
        self.assertNotIn('__extra', report['vanished'])
        # 整趟展开会顺带刷新命名空间节点：键在 `files` 里（值为空 = 扫过且没有文件）
        expanded = self.index.expand([])
        self.assertEqual(expanded['namespaces'], 1)
        self.assertEqual(expanded['expanded'], 0)
        self.assertEqual(expanded['new_dirs'], [])
        self.assertEqual(expanded['files'].get('__extra'), [])
        # 额外根顶层新增目录：没有物理目录可 stat，靠 expand 发现
        (self.extra / 'fresh').mkdir()
        expanded = self.index.expand([])
        self.assertIn('__extra/fresh', expanded['new_dirs'])
        self.assertEqual(expanded['prefixes']['__extra/fresh'], '__extra')

    def test_expand_namespace_returns_root_level_files(self) -> None:
        """额外根顶层直接放着的文件属于 `__extra` 这个目录键，展开时必须一起回。"""
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        self._ready()
        _write(self.extra / 'top.png')
        expanded = self.index.expand(['__extra'])
        self.assertEqual([item[0] for item in expanded['files']['__extra']], ['top.png'])
        # 命名空间节点没有物理目录可扫进 `expanded`，单独记在 `namespaces`
        self.assertEqual(expanded['expanded'], 0)
        self.assertEqual(expanded['namespaces'], 1)

    def test_vanished_dirs_truncated_counter(self) -> None:
        """消失方向与新增方向对称：超过上限时 `vanished_dirs_truncated` 要涨。"""
        self._ready()
        target = self.root / 'a' / 'b' / 'c'
        for index in range(51):
            (target / f'd{index:02d}').mkdir()
        self._persist(self._walk(), keys=[f'a/b/c/d{index:02d}' for index in range(51)])
        for index in range(51):
            shutil.rmtree(target / f'd{index:02d}')
        report = self.index.verify()
        self.assertIn('a/b/c', report['changed'])
        expanded = self.index.expand(report['changed'])
        self.assertEqual(len(expanded['vanished_dirs']), 50)
        self.assertEqual(expanded['vanished_dirs_truncated'], 1)

    def test_extra_root_top_level_file_is_detected(self) -> None:
        """额外根顶层新增一张图：没有别的键能反映它，只能核对一次根目录本身。"""
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        self._ready()
        _write(self.extra / 'top.png')
        report = self.index.verify()
        self.assertIn('__extra', report['changed'])
        expanded = self.index.expand(report['changed'])
        self.assertEqual([item[0] for item in expanded['files']['__extra']], ['top.png'])

    def test_unreachable_root_keeps_rows(self) -> None:
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        self._ready()
        shutil.rmtree(self.extra)
        report = self.index.verify()
        self.assertIn(str(self.extra), report['unreachable_roots'])
        self.assertEqual(report['vanished'], [])
        self.assertEqual(report['changed'], [])
        self.assertTrue(report['complete'])

    def test_unreachable_root_is_not_pruned_by_expand(self) -> None:
        """拔盘后顺带刷新命名空间节点：不能把该根的子树当成"消失"清掉（契约 §5）。"""
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        _write(self.extra / 'top.png')
        self._ready()
        shutil.rmtree(self.extra)
        expanded = self.index.expand([''])
        self.assertEqual(expanded['removed_entries'], [])
        self.assertEqual(expanded['vanished_dirs'], [])
        snapshot = self.index.snapshot()
        assert snapshot is not None
        self.assertIn('__extra', snapshot['dirs'])
        conn = self.store.connect()
        try:
            self.assertEqual([name for name in self.store.children_of(conn, '__extra')], ['sub'])
            self.assertEqual(sorted(self.store.entries_of(conn, '__extra')),
                             ['__extra/top.png'])
        finally:
            conn.close()

    def test_expand_of_unreachable_key_does_not_prune(self) -> None:
        """调用方直接点名不可达根的键（校验 / stat_entries 路径）：同样不能清。"""
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        self._ready()
        shutil.rmtree(self.extra)
        expanded = self.index.expand(['__extra'])
        self.assertEqual(expanded['removed_entries'], [])
        self.assertEqual(expanded['vanished_dirs'], [])
        snapshot = self.index.snapshot()
        assert snapshot is not None
        self.assertIn('__extra', snapshot['dirs'])

    def test_unreachable_extra_root_still_stamps(self) -> None:
        """只有额外根不可达时仍照常盖章：一块长期不插的盘不该让整个库永远 stale。"""
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        self._ready()
        self._set_meta('walked_at', 111.0)
        shutil.rmtree(self.extra)
        report = self.index.verify()
        self.assertIn(str(self.extra), report['unreachable_roots'])
        self.assertTrue(report['complete'])
        self.assertGreater(float(self._meta('walked_at', 0.0)), 111.0)

    def test_unreachable_root_recovers_without_loss(self) -> None:
        """根恢复可达后：行还在，下一趟展开不产生删除。"""
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        _write(self.extra / 'top.png')
        self._ready()
        shutil.rmtree(self.extra)
        self.assertEqual(self.index.expand([''])['removed_entries'], [])
        (self.extra / 'sub').mkdir(parents=True)
        _write(self.extra / 'top.png')
        expanded = self.index.expand([''])
        self.assertEqual(expanded['removed_entries'], [])
        self.assertEqual(expanded['vanished_dirs'], [])
        snapshot = self.index.snapshot()
        assert snapshot is not None
        self.assertIn('__extra', snapshot['dirs'])

    # ===== 代次 / 失效 =====

    def test_forget_refreshes_view_without_false_changes(self) -> None:
        """收集段写完 `dirs` 行后必须让视图过期：只丢内存，不碰库，也不制造假变更。"""
        self._ready()
        target = self.root / 'a' / 'b' / 'c'
        old_mtime = target.stat().st_mtime
        self.assertEqual(self.index.verify()['changed'], [])      # 基线：未变树
        (target / 'leaf').mkdir()
        report = self.index.verify()
        self.assertIn('a/b/c', report['changed'])
        self.index.expand(report['changed'])
        # 并发的 list_albums 在"expand 丢视图之后、收集段写行之前"读了库：缓存住旧 mtime
        view = self.index.snapshot()
        assert view is not None
        self.assertEqual(view['dirs']['a/b/c']['mtime'], old_mtime)
        # 模拟收集段：把新 mtime 写进目录行（叶子的行也补上）
        new_mtime = target.stat().st_mtime
        leaf_mtime = (target / 'leaf').stat().st_mtime
        conn = self.store.connect()
        try:
            self.store.replace_dir(conn, 'a/b/c', (new_mtime, 0, 0, 0.0), [],
                                   version=1, prefix='')
            self.store.replace_dir(conn, 'a/b/c/leaf', (leaf_mtime, 0, 0, 0.0), [],
                                   version=1, prefix='')
        finally:
            conn.close()
        # 还没 forget：视图仍是旧时间（下一趟核对会拿它比出新旧差异 → 假变更）
        stale = self.index.snapshot()
        assert stale is not None
        self.assertEqual(stale['dirs']['a/b/c']['mtime'], old_mtime)
        self.index.forget()
        fresh = self.index.snapshot()
        assert fresh is not None
        self.assertEqual(fresh['dirs']['a/b/c']['mtime'], new_mtime)
        # forget 之后连续两趟核对都稳定：不因为收集段写行而制造假变更
        self.assertEqual(self.index.verify()['changed'], [])
        self.assertEqual(self.index.verify()['changed'], [])

    def test_mark_stale_during_verify_discards_result(self) -> None:
        self._ready()
        self._set_meta('walked_at', 111.0)
        index = _StaleDuringVerify(self.store, source=lambda: self.source,
                                   version=DIR_INDEX_VERSION)
        index.trigger = index.mark_stale        # 第一次 stat 时标脏：在途核对必须作废
        report = index.verify()
        self.assertFalse(report['complete'])
        self.assertEqual(report['changed'], [])
        self.assertEqual(float(self._meta('walked_at', 0.0)), 0.0)

    def test_invalidate_keeps_keys_discoverable(self) -> None:
        self._ready()
        touched = self.index.invalidate(['a/b/c'])
        self.assertEqual(touched, 1)                     # 只置脏点名的键，不动祖先
        snapshot = self.index.snapshot()
        assert snapshot is not None
        # 行还在（`dir_children` 的父引用不能断），只有 mtime 被置 0 → 必然 changed
        self.assertIn('a/b/c', snapshot['dirs'])
        self.assertEqual(snapshot['dirs']['a/b/c']['mtime'], 0.0)
        # 条目原样保留：下一次收集段比对不出增删，插件不会收到多余的派生重算
        conn = self.store.connect()
        try:
            kept = self.store.entries_of(conn, 'a/b/c')
        finally:
            conn.close()
        self.assertEqual(sorted(kept), ['a/b/c/one.png'])
        report = self.index.verify()
        self.assertEqual(report['changed'], ['a/b/c'])

    def test_invalidate_unknown_path_is_noop(self) -> None:
        self._ready()
        self.assertEqual(self.index.invalidate(['nope/never']), 0)

    def test_invalidate_then_expand_keeps_entries_stable(self) -> None:
        """置脏 → 核对 → 展开：文件没变，条目无增删（收集段因此不会调派生重算）。"""
        self._ready()
        conn = self.store.connect()
        try:
            before = dict(self.store.entries_of(conn, 'a/b/c'))
        finally:
            conn.close()
        self.assertEqual(self.index.invalidate(['a/b/c']), 1)
        self.assertEqual(self.index.verify()['changed'], ['a/b/c'])
        expanded = self.index.expand(['a/b/c'])
        self.assertEqual([item[0] for item in expanded['files']['a/b/c']], ['one.png'])
        conn = self.store.connect()
        try:
            after = dict(self.store.entries_of(conn, 'a/b/c'))
        finally:
            conn.close()
        self.assertEqual(sorted(after), sorted(before))
        self.assertEqual(after['a/b/c/one.png'], before['a/b/c/one.png'])

    def test_invalidate_does_not_wait_for_write_lock(self) -> None:
        """调用方是插件的请求线程：写锁被一次完整核对持有时也必须立刻返回。"""
        self._ready()
        generation = self.index._generation
        done = threading.Event()
        result: List[int] = []

        def run_invalidate() -> None:
            result.append(self.index.invalidate(['a/b/c']))
            done.set()

        # 本线程持有写锁（模拟一次完整核对），并**一直持有到断言之后**：
        # 如果 `invalidate` 去等锁，它永远走不到 `done.set()`。
        self.index._write_lock.acquire()
        worker = threading.Thread(target=run_invalidate)
        try:
            worker.start()
            self.assertTrue(done.wait(0.5),
                            'invalidate 在等写锁（写锁此刻仍被本线程持有）')
        finally:
            worker.join(0.5)
            self.index._write_lock.release()
        self.assertGreater(self.index._generation, generation)
        self.assertEqual(result, [1])
        self.assertEqual(self.index.verify()['changed'], ['a/b/c'])

    # ===== 版本 / 快照缓存 =====

    def test_snapshot_reads_db_once(self) -> None:
        self._ready()
        self.store.connect_count = 0
        for _ in range(3):
            self.assertIsNotNone(self.index.snapshot())
        self.assertEqual(self.store.connect_count, 1)

    def test_snapshot_does_not_install_stale_view(self) -> None:
        """读库期间视图被丢掉（expand 写完新子项）：旧视图不能被装回缓存。"""
        self._ready()
        store = _PausableStore(self.store.db_path)
        index = DirIndex(store, source=lambda: self.source, version=DIR_INDEX_VERSION)
        store.block_next = True
        results: List[Optional[Dict[str, Any]]] = []
        thread = threading.Thread(target=lambda: results.append(index.snapshot()))
        thread.start()
        try:
            self.assertTrue(store.blocked.wait(5), '读库没有被挂起')
            # 模拟另一个线程（expand / invalidate）在读完之前丢掉了视图
            index.invalidate(['x'])
        finally:
            store.release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        self.assertIsNotNone(results[0])
        # 旧视图没有被装回：下一次 snapshot() 必须重新读库
        before = store.connect_count
        self.assertIsNotNone(index.snapshot())
        self.assertEqual(store.connect_count, before + 1)

    def test_version_mismatch_drops_index(self) -> None:
        self._ready()
        bumped = DirIndex(self.store, source=lambda: self.source,
                          version=DIR_INDEX_VERSION + 1)
        self.assertIsNone(bumped.snapshot())
        conn = self.store.connect()
        try:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM dirs').fetchone()[0], 0)
            self.assertEqual(
                conn.execute('SELECT COUNT(*) FROM dir_children').fetchone()[0], 0)
        finally:
            conn.close()

    # ===== 续跑 =====

    def test_verify_resumes_from_cursor(self) -> None:
        self._ready()
        small = DirIndex(self.store, source=lambda: self.source,
                         version=DIR_INDEX_VERSION, max_stat=2)
        seen = 0
        cursor: Optional[str] = None
        for _ in range(10):
            report = small.verify(start=cursor)
            seen += report['statted']
            self.assertLessEqual(report['statted'], 2)
            if report['complete']:
                self.assertIsNone(report['cursor'])
                break
            cursor = report['cursor']
            self.assertIsNotNone(cursor)
        else:
            self.fail('核对没有在预期趟数内走完')
        self.assertEqual(seen, 5)

    def test_budget_exhausted_does_not_stamp_walked_at(self) -> None:
        """核对没走完不能盖"可信"章，否则下游会把半趟结论当成全库新鲜。"""
        self._ready()
        self._set_meta('walked_at', 111.0)
        small = DirIndex(self.store, source=lambda: self.source,
                         version=DIR_INDEX_VERSION, max_stat=2)
        report = small.verify()
        self.assertFalse(report['complete'])
        self.assertIsNotNone(report['cursor'])
        self.assertEqual(float(self._meta('walked_at', 0.0)), 111.0)

    def test_primary_root_unreachable_does_not_stamp(self) -> None:
        """主根拔掉时一个目录都没核对：`complete` 为真也不能盖章。"""
        self._ready()
        self._set_meta('walked_at', 111.0)
        shutil.rmtree(self.root)
        report = self.index.verify()
        self.assertEqual(report['statted'], 0)
        self.assertIn(str(self.root), report['unreachable_roots'])
        self.assertEqual(report['changed'], [])
        self.assertEqual(float(self._meta('walked_at', 0.0)), 111.0)

    def test_roots_change_reported(self) -> None:
        self._ready()
        self.source = FsSource(roots=(self.root, self.extra), include=('.png',))
        report = self.index.verify()
        self.assertTrue(report['roots_changed'])
        self.assertFalse(report['complete'])
        self.assertEqual(report['statted'], 0)
        self.assertIsNotNone(self.index.walk_full())


class StoreSurfaceTestCase(unittest.TestCase):
    """契约 §2 的数据面方法：少了任何一项，`DirIndex` 就没有可用的目录事实存储。"""

    def test_store_surface(self) -> None:
        for name in _STORE_METHODS:
            self.assertTrue(callable(getattr(FreshnessStore, name, None)), name)
