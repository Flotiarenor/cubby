"""目录索引原语（DirIndex）：目录集合与子目录表的唯一事实源。

**为什么需要它**：目录的 mtime 只反映"它自己的直接子项被增删改名"，不向上传播 —— 根目录
mtime 未变证明不了深层没变，于是各插件只能靠 TTL 兜底，一过 TTL 就在请求线程里重走全树。
本原语把"目录树的事实"做成可核对的快照：**核对只做一次 `stat`**（证明"没变"），
**发现只对变化目录 `scandir`**（弄清"变了什么"），未变的目录一个字节都不读。

三段职责（与 `FreshnessEngine._pass` 的接缝，见 docs 契约 §3）：

- `verify()`：逐个**目录** `stat`，给出 `changed` / `vanished` / `unreachable_roots`；
  不 stat 任何文件（文件指纹由下两段的 `files` 提供）。
- `expand()`：对调用方给出的一批目录键 `scandir`，写 `dir_children`，并把"这些目录里
  纳入了哪些文件"连 `(mtime, size)` 一起带回去（取自同一次枚举的 `DirEntry.stat()`，
  不二次 stat）。入参是**引擎算出来的"需要读取的目录"**，本原语不判断该扫哪些。
- `walk_full()`：首次运行 / 重建 / 版本不符时的全树枚举，返回 `{'snapshot', 'files'}`。

**文件表为什么由这里带回来**：`scandir` 只允许出现在这两段（硬约束），而引擎的收集段要对
变化目录里的文件逐个比对 —— 让引擎自己再枚举一遍既违反约束，也会丢掉 Windows 上
`DirEntry.stat()` 零额外系统调用的优势。`snapshot()` 不缓存这份表（每趟的临时产物）。

**本原语不写 `dirs` 表**（目录指纹与 `entries` 由引擎的收集段写）：数据面只有一个属主，
这里只写 `dir_children` 与 `meta`（`walked_at` / `roots` / `verify_cursor`）。因此
`walk_full()` 的返回值供收集段继续处理；本原语的快照视图在收集段写完目录行之后才读得回来。

依赖方向（硬约束）：本模块**运行时只依赖标准库**，`FsSource` 由调用方构造后注入，
`FreshnessStore` 只出现在类型注解里（`if TYPE_CHECKING`）—— 否则会形成
`freshness → dirs → freshness` 的环。

数据面契约（由 `FreshnessStore` 实现，方法清单与契约 §2 一致）：
`connect()` / `dirs(conn)` / `drop_dir(conn, key)` / `meta_get` / `meta_set`
（既有）与 `children_of(conn, parent_key)` / `replace_children(conn, parent_key, names)` /
`drop_children(conn, parent_keys)` / `ensure_dir_index(conn, version)`
（目录索引新增；`ensure_dir_index` 返回"是否因版本不符整份重建过"）。

失效语义（契约 §5，实现按此）：目录增删改名由父目录 mtime 捕获；同名文件**原地替换**
（等长、内容不同）**发现不了** —— 权威结论只有手动校验的逐项 stat，与按需读取时的
mtime/size 校验；不可达的根只记录、不判删除；命名空间节点不 stat 虚拟路径（只 stat 它的
物理载体，见 `verify`）。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from bisect import bisect_left
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

if TYPE_CHECKING:
    from shell.backend.freshness import FreshnessStore, FsSource

log = logging.getLogger(__name__)

#: 单趟核对最多 stat 多少个目录。**不进 `FreshnessSpec`**：核对走 `verify_cursor` 续跑，
#: 任何规模的库都能跨趟走完，插件没有调它的真实场景（契约 §7 裁决 1）。只供测试与基准调低。
DEFAULT_MAX_STAT = 20000

#: 目录索引的 schema 版本。判据与 `FreshnessSpec.content_version`、`_KEY_LAYOUT` 都无关：
#: 它只描述"目录事实"的落盘形状（契约 §2.3）。
DIR_INDEX_VERSION = 1

#: 新增 / 消失目录的列表上限（与引擎的 `_DIR_LIST_CAP` 同口径，前端按它做展示）。
_DIR_LIST_CAP = 50

#: 单趟报告里最多保留多少条错误（报告要走 HTTP，与引擎的 `_ERROR_CAP` 同口径）。
_ERROR_CAP = 20

#: `invalidate` / `mark_stale` 不拿插件的写锁：调用方是请求线程（删除 / 移动、保存设置），
#: 而写锁可能正被一次完整核对持有数十秒。它们只递增代次 + 丢内存视图 + 走数据面做一次
#: 短写；拿不到库就记 warning，靠"真实改动必然改父目录 mtime"兜底。

#: 截断计数器的字段名映射。不能靠 `field[:-1]` 推：`'new_dirs'[:-1]` 是 `'new_dir'`，
#: 写出来的 `new_dir_truncated` 没人读，报告里的 `new_dirs_truncated` 永远是 0。
_TRUNCATED_FIELDS = {
    'new_dirs': 'new_dirs_truncated',
    'vanished_dirs': 'vanished_dirs_truncated',
}

#: `{目录键: [(文件名, mtime, size), ...]}`：一次枚举里"纳入了哪些文件"的临时产物。
FileTable = Dict[str, List[Tuple[str, float, int]]]

Snapshot = Dict[str, Any]


def _verify_report() -> Dict[str, Any]:
    """一次核对的报告（`VerifyReport`，契约 §1.2）。"""
    return {
        'statted': 0,
        'changed': [],
        'vanished': [],
        'unreachable_roots': [],
        'complete': False,
        'cursor': None,
        'errors': [],
        # 根集合与上次 `walk_full` 时不同：调用方必须先 `walk_full()` 才能继续
        # （契约 §5「额外根增删」）。
        'roots_changed': False,
    }


def _expand_report() -> Dict[str, Any]:
    """一次展开的报告（`ExpandReport`，契约 §1.2）。"""
    return {
        'expanded': 0,
        'namespaces': 0,
        'new_dirs': [],
        'vanished_dirs': [],
        'new_dirs_truncated': 0,
        'vanished_dirs_truncated': 0,
        'prefixes': {},
        'errors': [],
        # 附加字段（契约之外，向下兼容）：
        # - `namespaces`：整趟顺带刷新的命名空间节点数（它们没有物理目录，单独计数，
        #   `expanded` 只数物理目录 —— 契约 §1.2 的口径）。
        # - `files`：见模块说明。值里**只有文件**，子目录名不在其中；
        #   每趟都会给出被扫描目录的键（值为空列表也算"扫过且没有文件"），
        #   否则调用方无法区分"没扫"与"扫过但为空"。
        # - `removed_entries`：消失子树里被删掉的条目键，供调用方清插件派生缓存。
        'files': {},
        'removed_entries': [],
    }


class DirIndex:
    """目录集合的内存视图 + 只 stat 的核对 + 只对给定目录的展开。

    线程模型（契约 §1.3.2）：`verify` / `expand` / `walk_full` 共用一个可重入写锁，同一时刻
    只有一个在跑（引擎侧本来也是单飞，这里再兜一层）；`snapshot()` 只读内存、永不阻塞；
    `invalidate` / `mark_stale` 递增代次后抢写锁（带超时），在途核对看到代次变化即作废结果。
    """

    def __init__(self, store: 'FreshnessStore', *, source: Callable[[], 'FsSource'],
                 version: int = DIR_INDEX_VERSION,
                 max_stat: int = DEFAULT_MAX_STAT) -> None:
        self._store = store
        self._source: Callable[[], 'FsSource'] = source
        self._version = int(version)
        self._max_stat = max(1, int(max_stat))
        self._write_lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._cache: Optional[Snapshot] = None
        # 视图纪元：`_drop_cache()` 时递增。`snapshot()` 在写锁外读库，读完到装缓存之间
        # 可能被 `expand` / `walk_full` / `invalidate` 丢掉视图 —— 只比 `_generation`
        # 不够（丢缓存不递增代次），必须比这个纪元，否则旧视图会被装回去：快照里没有的
        # 新键永远不会被 stat，它们的子树再也不会被核对，且没有任何日志。
        self._view_epoch = 0
        self._generation = 0
        self._last_pass: Dict[str, Any] = {
            'statted': 0, 'expanded': 0, 'namespaces': 0, 'walked_at': 0.0,
            'db_dirs': 0, 'files': 0,
        }

    # ===== 诊断 =====

    @property
    def version(self) -> int:
        """目录索引 schema 版本（`ensure_dir_index` 的判据）。"""
        return self._version

    @property
    def last_pass(self) -> Dict[str, Any]:
        """最近一次核对 / 展开的计数（契约 §1.3.1 的诊断字段）。"""
        return dict(self._last_pass)

    # ===== 快照视图 =====

    def snapshot(self) -> Optional[Snapshot]:
        """当前目录集合的内存视图；库里没有任何目录记录时返回 None。

        首次调用读一次库（`dirs` + **一条全量**的 `dir_children`，在 Python 里按父目录
        分组），此后只读内存；失效点只有 `expand` / `walk_full` / `invalidate`（`verify`
        只改 `walked_at`，不换视图）。返回的 `dirs` 是内部字典（不深拷贝）：调用方**只读**，
        不要修改记录；`files` 不在其中。

        为什么不能逐目录查 `children_of`：10278 个目录就是 10278 次点查询（真实库实测
        首次 `snapshot()` 287.8 ms），而一条全表 SELECT 只要 11 ms —— 这条路径是
        `list_albums` 的首屏，慢在这里就是每次进相册页都慢。
        """
        cached = self._peek_cache()
        if cached is not None:
            return {'roots': list(cached['roots']),
                    'walked_at': float(cached['walked_at']),
                    'dirs': cached['dirs']}
        epoch = self._epoch_now()
        conn = self._open()
        try:
            self._ensure_schema(conn)
            rows = self._store.dirs(conn)
            children = self._load_children(conn)
            if not rows:
                # 一条目录行都没有（刚 `walk_full`、收集段还没跑）：索引还没建立。
                # 这时 `dir_children` 里已经有东西也不能当成有效视图 —— 否则下游会拿到
                # 一整套 mtime=0 的目录，并把"还没建完"当成"全都变了"。
                return None
            records: Dict[str, Dict[str, Any]] = {}
            for key, row in rows.items():
                # (dir_mtime, file_count, size_sum, max_mtime, version, prefix)
                # 每个叶子一个新列表：共享同一个空列表时，谁 `append` 一下就会污染所有叶子
                # （与"按引用返回内部字典"是同一类 footgun，10278 个空列表的分配可忽略）。
                records[key] = {
                    'mtime': row[0],
                    'children': children.get(key) or [],
                    'prefix': row[5] or '',
                    'version': row[4],
                }
            # 有 children 行、没有目录行的键必须补进视图（mtime=0 → 下一次核对必然报
            # changed → 展开 → 收集段补行）。两种情形都会出现，而且都是**正常中间态**：
            #   ① 父目录有行、它刚被 `expand` 发现的子目录还没有行（每次展开之后）；
            #   ② 某个目录自己只有 children 行、没有目录行（旧库、行被清过）。
            # 只合成子项、不管父键是错的：父键丢了，它的子树就再也不会被核对。
            candidates: Dict[str, None] = {}
            for parent, names in children.items():
                candidates[parent] = None
                for name in names:
                    candidates[f'{parent}/{name}' if parent else str(name)] = None
            for key in candidates:
                if key in records:
                    continue
                records[key] = {'mtime': 0.0, 'children': children.get(key, []),
                                'prefix': '', 'version': 0}
            walked_at = float(self._store.meta_get(conn, 'walked_at', 0) or 0)
            roots = self._read_roots(conn)
        finally:
            conn.close()
        if not records:
            return None
        snapshot: Snapshot = {'roots': roots, 'walked_at': walked_at, 'dirs': records}
        with self._cache_lock:
            if self._cache is not None:
                snapshot = self._cache
            elif epoch != self._view_epoch:
                # 读库期间视图被丢过（expand 写完了新子项 / invalidate 置脏了行）：
                # 这份视图已经落后，可以返回给本次调用，但**不能**装回缓存。
                return {'roots': list(snapshot['roots']),
                        'walked_at': float(snapshot['walked_at']),
                        'dirs': snapshot['dirs']}
            else:
                self._cache = snapshot
        self._last_pass['db_dirs'] = len(snapshot['dirs'])
        return {'roots': list(snapshot['roots']),
                'walked_at': float(snapshot['walked_at']),
                'dirs': snapshot['dirs']}

    # ===== 核对（只 stat 目录） =====

    def verify(self, scope_key: str = '', *, budget: Optional[int] = None,
               start: Optional[str] = None) -> Dict[str, Any]:
        """逐个目录 `stat`，判定哪些目录需要展开。

        - 只做**目录**的 `stat`：实现里不出现 `os.scandir` / `os.listdir` /
          `Path.iterdir`，也不 stat 任何文件（契约 §1.3.1、lead 裁决第 4 条）；
        - 命名空间节点（`__<token>`）没有物理目录：**不 stat 那个虚拟路径、不计入
          `statted`**，顶层的 `children` 由 `expand` / `walk_full` 对所属根枚举得到；
          但会 stat 一次它的**物理载体（根目录本身）**，必要时把该键报进 `changed` ——
          额外根顶层直接新增 / 删除的文件没有任何别的键能反映（兄弟子目录的 mtime 不会
          跟着变），不核对这一次，它们只有全树枚举才能被发现；
        - `start` 是上一趟的 `report['cursor']`（不传时读 `meta.verify_cursor`）：
          按快照目录键排序继续，走完 `cursor=None`；`budget` 用尽即返回新的 cursor；
        - 核对期间到达的 `invalidate` / `mark_stale` 会让本次结果作废：不写 `walked_at`、
          清空 `changed` / `vanished`（契约 §1.3.2）；
        - **主根不可达时不盖章**：那一趟所有键都被过滤掉，一个目录都没核对，写 `walked_at`
          会让下游把一份空结论报成"新鲜"；只有额外根不可达时仍照常盖章（否则长期不插的盘
          会让整个库永远 stale），不可达的根只进 `unreachable_roots`。
        """
        with self._write_lock:
            generation = self._generation
            report = _verify_report()
            source = self._load_source(report)
            if source is None:
                return report
            snapshot = self.snapshot()
            current_roots = self._roots_of(source)
            if snapshot is None or list(snapshot.get('roots') or []) != current_roots:
                # 还没有索引，或根集合变了：调用方必须先 walk_full()，核对没有可比的对象
                report['roots_changed'] = True
                return report
            unreachable, unreachable_prefixes = self._reachability(source)
            report['unreachable_roots'] = unreachable
            scope = (scope_key or '').strip('/')
            records = snapshot['dirs']
            keys = [
                key for key in sorted(records)
                if self._in_scope(key, scope)
                and not self._is_namespace_key(source, key)
                and source.prefix_of(key) not in unreachable_prefixes
            ]
            limit = self._max_stat if budget is None else max(1, int(budget))
            conn = self._open()
            try:
                self._ensure_schema(conn)
                resume = (str(start).strip('/') if start is not None
                          else str(self._store.meta_get(conn, 'verify_cursor', '') or ''))
                offset = bisect_left(keys, resume) if resume else 0
                complete = True
                report['cursor'] = None
                for key in keys[offset:]:
                    if report['statted'] >= limit:
                        complete = False
                        report['cursor'] = key
                        break
                    report['statted'] += 1
                    path = self._path_of(source, key)
                    if path is None:
                        self._add_error(report, f'{key}: 无法解析物理路径')
                        continue
                    try:
                        info = self._stat_dir(path)
                    except (FileNotFoundError, NotADirectoryError):
                        # 目录已不存在：交给 expand 确认（父目录 mtime 变了 → 父目录也在
                        # changed 里；先把键报出来，调用方可以只对 vanished 做定向展开）
                        report['vanished'].append(key)
                        continue
                    except OSError as exc:
                        # 权限 / 竞态：**不**判消失（契约 §5）。判消失会连带清掉插件派生数据
                        self._add_error(report, f'{key}: {exc}')
                        continue
                    stored_mtime = float((records.get(key) or {}).get('mtime') or 0.0)
                    # 精确比较（契约 §7 裁决 8）：容差会把"刚变过"当成"没变"
                    if float(info.st_mtime) != stored_mtime:
                        report['changed'].append(key)
                report['complete'] = complete
                if complete and not scope:
                    # 命名空间节点：它没有物理目录，但它的物理载体就是**根目录本身**。
                    # 根目录自己的 mtime 只在它的顶层条目增删改名时前进，而"额外根顶层
                    # 新增 / 删除一张图"没有任何别的键能反映出来（子目录的 mtime 不会因为
                    # 兄弟条目变化而变）—— 不在这里核对一次，这些文件要等到下一次全树
                    # 枚举才会被索引。按契约它**不计入 `statted`**（那一条针对的是"虚拟
                    # 路径没有物理目录"），但这里 stat 的是物理根目录，不会失败。
                    for key in sorted(records):
                        if not self._is_namespace_key(source, key):
                            continue
                        prefix = source.prefix_of(key)
                        if prefix in unreachable_prefixes:
                            continue
                        try:
                            root_index = source.prefixes.index(prefix)
                            info = self._stat_dir(Path(source.roots[root_index]))
                        except (ValueError, IndexError, OSError):
                            continue
                        stored_mtime = float((records.get(key) or {}).get('mtime') or 0.0)
                        if float(info.st_mtime) != stored_mtime:
                            report['changed'].append(key)
                if complete:
                    if report['errors']:
                        # 走完了但有目录读不到：不宣布"可信"，只把续跑游标清掉
                        self._store.meta_set(conn, 'verify_cursor', '')
                    elif generation != self._generation:
                        # 核对期间被作废：结果丢弃，且**不得**把 walked_at 置回可信
                        report['complete'] = False
                        report['changed'] = []
                        report['vanished'] = []
                    elif '' in unreachable_prefixes:
                        # 主根不可达：它的键全被过滤掉，这一趟**一个目录都没核对**，不能盖章
                        # （否则 `list_albums` 会报 stale=False，而其实什么都没核对）。
                        # 只有额外根不可达时仍照常盖章：一块长期不插的盘不该让库永远 stale。
                        self._store.meta_set(conn, 'verify_cursor', '')
                    else:
                        now = time.time()
                        self._store.meta_set(conn, 'walked_at', now)
                        self._store.meta_set(conn, 'verify_cursor', '')
                        self._set_walked_at(now)
                elif report['cursor'] and generation == self._generation:
                    self._store.meta_set(conn, 'verify_cursor', report['cursor'])
            finally:
                conn.close()
            self._last_pass['statted'] = report['statted']
            return report

    # ===== 展开（对给定目录 scandir） =====

    def expand(self, changed: Sequence[str], scope_key: str = '') -> Dict[str, Any]:
        """对给定的目录键 `scandir`，写 `dir_children`，并递归展开新增子树。

        入参是**引擎算出来的"需要读取的目录"**（`verify.changed` ∪ 版本落后的目录 ∪
        `stat_entries` 的全部目录 ∪ 首次运行的全部目录），本原语不判断"哪些算变化"，
        也不做"只扫 changed"的过滤。

        - 除了入参目录与其新增子树，不碰别的目录；`expanded` 只计"因入参而扫的目录"；
        - 新增子树**一律展开到叶子**（契约 §7 裁决 6），不靠缓存 mtime 判断要不要往下扫；
        - `scope_key` 非空时只处理该子树；
        - 整趟（`scope_key` 为空）时**总是**刷新额外根的命名空间节点：那些键不会被核对
          覆盖（没有物理目录），它们下面的顶层增删只能靠这里发现；
        - **不可达的根（拔盘 / 断网）不会被判成消失**（契约 §5）：它们不进顺带刷新；即使
          调用方点名了它们下面的键，`scandir` 的 `FileNotFoundError` 也只跳过、不清行 ——
          否则拔一次外接盘就丢掉一个额外根的索引与相册配置；
        - `files` 给出每个被扫描目录里纳入索引的文件 `(名字, mtime, size)`，`(mtime, size)`
          来自同一次枚举的 `DirEntry.stat()`；**命名空间节点也回**（键就是 `__<token>`）——
          额外根顶层直接放着的文件正属于这个目录键，不回它们就永远收不进 `entries`；
        - stat 失败的文件仍列出（mtime/size 记 0），让调用方按"指纹变了"处理，而不是误判成
          文件消失；
        - 消失的子目录连同整棵子树一起清掉 `dir_children` 与 `dirs` 行，被删掉的条目键
          放进 `removed_entries` 交给调用方清插件派生缓存。
        """
        with self._write_lock:
            generation = self._generation
            report = _expand_report()
            source = self._load_source(report)
            if source is None:
                return report
            snapshot = self.snapshot()
            if snapshot is None:
                return report
            scope = (scope_key or '').strip('/')
            known = snapshot['dirs']
            # 不可达的根（拔盘 / 网络断开）**不算删除**（契约 §5）：它们的目录键不参与
            # 顺带刷新，万一被调用方点名，`scandir` 的 FileNotFoundError 也不能当成
            # "目录已消失"去清行 —— 那会让用户拔一次外接盘就丢一个额外根的索引与相册配置。
            _unreachable, unreachable_prefixes = self._reachability(source)
            requested: Set[str] = set()
            queue: deque[str] = deque()
            for item in dict.fromkeys(str(key or '').strip('/') for key in changed):
                if not self._in_scope(item, scope):
                    continue
                requested.add(item)
                queue.append(item)
            if not scope:
                for prefix in source.prefixes:
                    if prefix and prefix not in unreachable_prefixes:
                        queue.append(prefix)
            seen: Set[str] = set()
            changed_view = False
            conn = self._open()
            try:
                self._ensure_schema(conn)
                while queue:
                    key = queue.popleft()
                    if key in seen:
                        continue
                    seen.add(key)
                    namespace = self._is_namespace_key(source, key)
                    path = self._path_of(source, key)
                    if path is None:
                        self._add_error(report, f'{key}: 无法解析物理路径')
                        continue
                    try:
                        names, _mtimes, files = self._scan(source, path)
                    except FileNotFoundError:
                        if source.prefix_of(key) in unreachable_prefixes:
                            # 根不可达，不是目录被删：保留行与条目，等根恢复后下一趟继续
                            continue
                        # 该目录自身已消失（父目录的另一趟展开里也会报）：整棵子树一起清
                        self._append_capped(report, 'vanished_dirs', key)
                        report['removed_entries'].extend(
                            self._drop_subtree(conn, snapshot, key))
                        changed_view = True
                        continue
                    except OSError as exc:
                        self._add_error(report, f'{key}: {exc}')
                        continue
                    if namespace:
                        report['namespaces'] += 1
                    else:
                        report['expanded'] += 1
                    self._store.replace_children(conn, key, names)
                    if key in requested or namespace:
                        # 命名空间节点也要回：额外根顶层直接放着的文件所属的目录键就是
                        # `__<token>` 本身，不回它们就永远收不进 `entries`。
                        report['files'][key] = files
                    stale = [str(name) for name in (known.get(key) or {}).get('children') or []]
                    for name in names:
                        child = f'{key}/{name}' if key else name
                        if child in known:
                            continue
                        self._append_capped(report, 'new_dirs', child)
                        report['prefixes'][child] = source.prefix_of(child)
                        requested.add(child)
                        queue.append(child)
                    for name in stale:
                        if name in names:
                            continue
                        child = f'{key}/{name}' if key else name
                        self._append_capped(report, 'vanished_dirs', child)
                        report['removed_entries'].extend(
                            self._drop_subtree(conn, snapshot, child))
                        changed_view = True
            finally:
                conn.close()
            if generation != self._generation:
                # 展开期间被作废：`dir_children` 已写（下一趟会重写），但报告不可信
                report['new_dirs'] = []
                report['vanished_dirs'] = []
                report['prefixes'] = {}
                report['files'] = {}
                report['removed_entries'] = []
                report['namespaces'] = 0
            elif changed_view or report['expanded'] or report['namespaces']:
                self._drop_cache()
            self._last_pass['expanded'] = report['expanded']
            self._last_pass['namespaces'] = report['namespaces']
            self._last_pass['files'] = sum(len(items) for items in report['files'].values())
            return report

    # ===== 全树枚举（首次 / 重建 / 版本不符） =====

    def walk_full(self) -> Optional[Dict[str, Any]]:
        """全树 `scandir`，写 `dir_children` 与 `meta`，返回 `{'snapshot', 'files', ...}`。

        只写 `dir_children`（子目录表）与 `meta`；目录行（`dirs`）由收集段写，所以
        **返回值就是收集段的输入**（`snapshot` 给目录与 mtime，`files` 给每个目录里
        纳入索引的文件）。`walked_at` 只在未被作废时落盘；被作废时 `snapshot['walked_at']`
        为 0，表示"这次结果不算可信"。来源求值失败时返回 None。

        返回值另带 `unreachable_roots`：不可达的根（拔盘 / 断网）会被跳过，但**必须**
        让调用方看见 —— 否则"首次运行 + 外接盘没插"会静默建立一个缺一个根的索引。
        """
        with self._write_lock:
            generation = self._generation
            report = _expand_report()
            source = self._load_source(report)
            if source is None:
                return None
            unreachable, unreachable_prefixes = self._reachability(source)
            records: Dict[str, Dict[str, Any]] = {}
            files_table: FileTable = {}
            queue: deque[Tuple[str, Path, float]] = deque()
            conn = self._open()
            try:
                self._ensure_schema(conn)
                for index, root in enumerate(source.roots):
                    prefix = source.prefixes[index] if index < len(source.prefixes) else ''
                    if prefix in unreachable_prefixes:
                        continue
                    root_path = Path(root)
                    try:
                        root_mtime = os.stat(root_path).st_mtime
                    except OSError:
                        continue
                    key = source.key_of(index, '')
                    try:
                        names, mtimes, files = self._scan(source, root_path)
                    except OSError as exc:
                        self._add_error(report, f'{key or "."}: {exc}')
                        continue
                    records[key] = {'mtime': float(root_mtime), 'children': names,
                                    'prefix': source.prefix_of(key), 'version': 0}
                    files_table[key] = files
                    self._store.replace_children(conn, key, names)
                    for name in names:
                        queue.append((f'{key}/{name}' if key else name,
                                      root_path / name, mtimes.get(name, 0.0)))
                while queue:
                    key, path, mtime = queue.popleft()
                    try:
                        names, mtimes, files = self._scan(source, path)
                    except OSError as exc:
                        self._add_error(report, f'{key}: {exc}')
                        continue
                    records[key] = {'mtime': float(mtime), 'children': names,
                                    'prefix': source.prefix_of(key), 'version': 0}
                    files_table[key] = files
                    self._store.replace_children(conn, key, names)
                    for name in names:
                        queue.append((f'{key}/{name}', path / name, mtimes.get(name, 0.0)))
                now = time.time() if generation == self._generation else 0.0
                if now:
                    self._store.meta_set(conn, 'walked_at', now)
                    self._store.meta_set(conn, 'roots', self.roots_payload(source))
                    self._store.meta_set(conn, 'verify_cursor', '')
            finally:
                conn.close()
            if generation != self._generation:
                self._add_error(report, '全树枚举期间索引被作废，本次结果不算可信')
            # 目录行还没写：丢掉内存视图，等收集段落盘后由下一次 snapshot() 重新读
            self._drop_cache()
            self._last_pass.update({'statted': 0, 'expanded': 0, 'namespaces': 0,
                                    'walked_at': now, 'db_dirs': len(records),
                                    'files': sum(len(items) for items in files_table.values())})
            return {'snapshot': {'roots': self._roots_of(source), 'walked_at': now,
                                 'dirs': records},
                    'files': files_table,
                    'unreachable_roots': unreachable}

    # ===== 失效 =====

    def forget(self) -> None:
        """丢弃内存视图，**不碰库**。

        供收集段（引擎写完 `dirs` 行的新 mtime 之后）调用：视图里存的是上一趟的 mtime，
        继续拿它去比磁盘会把"已经收集过的目录"永久判成变了 —— 每趟都展开、再收集、
        再写同一行，稳定不下来。库里行与子项一个都不动，下一趟 `snapshot()` 直接读回新值。
        """
        self._drop_cache()

    def invalidate(self, paths: Sequence[str]) -> int:
        """把这些目录键的 `dir_mtime` 置 0，让下一次核对重新展开它们。

        **只置 `dir_mtime = 0`：不丢行、不下沉子树、不动祖先**（契约 §7 裁决）。
        `dirs` 行里没有任何聚合值，所以：

        - 不丢行 —— 丢行会让父目录的 `dir_children` 失去父引用，整棵子树从快照里消失
          且再也不会被核对（`snapshot()` 只能看见"有行"或"被某行的 children 引用"的键）；
        - 不下沉子树、不动祖先 —— 聚合与封面的失效是**插件自己的索引**的事，这里只负责
          "这个目录需要重新读一遍"；连带把祖先/子孙判成脏只是白扫一遍。

        `entries` 与指纹原样保留：下一次收集段重新比对，文件没变就不会产生任何增删，
        插件也不会收到多余的派生重算。

        **不等写锁**（lead 裁决 S7）：先递增代次 + 丢内存视图（让在途核对的结果作废、
        让下一次读重新查库），再用一次短事务落地。拿不到库时记 warning 返回 0 —— 调用方
        是插件的请求线程，不能被一次完整核对拖住数十秒。

        返回被置脏的目录行数；空输入直接返回 0（不动代次、不丢视图：否则一次空调用会
        作废在途核对、让下一次 `snapshot()` 白读一遍全库）。
        """
        keys = list(dict.fromkeys(str(item or '').strip('/') for item in paths))
        if not keys:
            return 0
        self._bump_generation()
        self._drop_cache()
        return self._mark_rows_dirty(keys)

    def mark_stale(self) -> None:
        """把"可信时刻"清零（换根 / 额外根增删 / 排序类规则变化）。

        目录记录**保留**：下一次核对照常使用，`list_albums` 以 `stale=True` 出图。
        同样**不等写锁**：先递增代次 + 丢内存视图，再走数据面写一次 `meta.walked_at`。
        """
        self._bump_generation()
        self._drop_cache()
        try:
            conn = self._open()
        except sqlite3.Error as exc:
            log.warning('[DirIndex] 标脏连接失败（下一次核对会重新盖章）: %s', exc)
            return
        try:
            self._store.meta_set(conn, 'walked_at', '0')
        except (sqlite3.Error, OSError) as exc:
            log.warning('[DirIndex] 标脏失败（下一次核对会重新盖章）: %s', exc)
        finally:
            conn.close()

    # ===== 内部：来源与路径 =====

    def _load_source(self, report: Dict[str, Any]) -> Optional['FsSource']:
        """现取来源；规格求值失败（根声明非法、设置未就绪）时记错误并返回 None。"""
        try:
            return self._source()
        except Exception as exc:  # 规格是插件代码，异常不该打挂核对
            self._add_error(report, f'来源求值失败: {exc}')
            return None

    @staticmethod
    def _roots_of(source: 'FsSource') -> List[str]:
        return [str(Path(root)) for root in source.roots]

    @staticmethod
    def roots_payload(source: 'FsSource') -> str:
        """根集合 → `meta.roots` 的落盘字符串（**唯一**序列化口径）。

        `walk_full` 与"存量库升级时就地登记根集合"两处都必须调它：两边各写一份逐字
        相同的表达式，谁写歪一个字符，`verify` 就会把"同一份根集合"判成变了，再逼一次
        全树枚举 —— 而那个症状是无声的，只表现为升级后第一次同步要几分钟。
        """
        return json.dumps(DirIndex._roots_of(source), ensure_ascii=False)

    @staticmethod
    def _path_of(source: 'FsSource', key: str) -> Optional[Path]:
        """目录键 → 物理目录（命名空间节点映射到它所属的根目录本身）。"""
        prefix = source.prefix_of(key)
        try:
            index = source.prefixes.index(prefix)
        except ValueError:
            return None
        rel = key[len(prefix) + 1:] if prefix else key
        root = Path(source.roots[index])
        return root / rel if rel else root

    @staticmethod
    def _is_namespace_key(source: 'FsSource', key: str) -> bool:
        prefix = source.prefix_of(key)
        return bool(prefix) and key == prefix

    @staticmethod
    def _in_scope(key: str, scope: str) -> bool:
        if not scope:
            return True
        return key == scope or key.startswith(f'{scope}/')

    def _reachability(self, source: 'FsSource') -> Tuple[List[str], Set[str]]:
        """(不可达根的物理路径列表, 它们的虚拟前缀集合)；不可达不是"读取错误"。

        用 `os.path.isdir` 而不是 `Path.is_dir`：后者内部走 `Path.stat`，会让
        "`verify` 只对目录 stat 一次、且次数等于目录数"这条断言被根的探测污染。
        """
        names: List[str] = []
        prefixes: Set[str] = set()
        for index, root in enumerate(source.roots):
            try:
                reachable = os.path.isdir(str(root))
            except OSError:
                reachable = False
            if reachable:
                continue
            names.append(str(root))
            prefixes.add(source.prefixes[index] if index < len(source.prefixes) else '')
        return names, prefixes

    # ===== 内部：磁盘操作 =====

    def _stat_dir(self, path: Path) -> os.stat_result:
        """核对用的单次 `stat`（用例把它换成"顺带调用 mark_stale"来钉死代次语义）。"""
        return path.stat()

    @staticmethod
    def _scan(source: 'FsSource', path: Path
              ) -> Tuple[List[str], Dict[str, float], List[Tuple[str, float, int]]]:
        """扫一层：子目录名、子目录 mtime、纳入索引的文件 (名字, mtime, size)。

        子目录 mtime **必须现 stat 一次**，不能用 `DirEntry.stat()`：Windows 上目录枚举给出
        的目录时间戳会滞后于紧随其后的 `path.stat()`（实测差 1–3 ms，NTFS 的目录元数据是
        延迟更新的）。违反的后果不是"偶尔差一点"：每个目录的指纹都会与下一次核对看到的
        真实 mtime 对不上，于是**每次核对都把每个目录判成变了、白扫全树**，而这正是本次
        优化要消掉的那件事。文件仍取 `DirEntry.stat()`：Windows 上这些字段由枚举顺带给出，
        零额外系统调用；极端竞态下偏早的 mtime 只会让调用方多派生一次，不会丢数据。
        """
        dirs: List[str] = []
        mtimes: Dict[str, float] = {}
        files: List[Tuple[str, float, int]] = []
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if source.skips(entry.name):
                            continue
                        dirs.append(entry.name)
                        try:
                            mtimes[entry.name] = float(Path(entry.path).stat().st_mtime)
                        except OSError:
                            mtimes[entry.name] = 0.0
                        continue
                    if not source.wants(entry.name):
                        continue
                    try:
                        info = entry.stat()
                    except OSError:
                        # 枚举与 stat 之间被删 / 被独占：仍列出来（mtime/size 记 0），
                        # 让调用方按"指纹变了"处理，而不是误判成文件消失。
                        files.append((entry.name, 0.0, 0))
                        continue
                    files.append((entry.name, float(info.st_mtime), int(info.st_size)))
                except OSError:
                    continue
        dirs.sort()
        return dirs, mtimes, files

    def _drop_subtree(self, conn: sqlite3.Connection, snapshot: Snapshot, key: str) -> List[str]:
        """删掉该键及整棵下级的 `dir_children` 与 `dirs` 行，返回被删的条目键。"""
        keys = self._subtree_keys(snapshot, key)
        removed: List[str] = []
        for item in keys:
            removed.extend(self._store.drop_dir(conn, item))
        self._store.drop_children(conn, keys)
        return removed

    @staticmethod
    def _subtree_keys(snapshot: Snapshot, key: str) -> List[str]:
        records = snapshot['dirs']
        keys: List[str] = []
        queue: deque[str] = deque([key])
        seen: Set[str] = set()
        while queue:
            item = queue.popleft()
            if item in seen:
                continue
            seen.add(item)
            keys.append(item)
            for name in (records.get(item) or {}).get('children') or []:
                queue.append(f'{item}/{name}' if item else str(name))
        return keys

    # ===== 内部：数据面 =====

    def _open(self) -> sqlite3.Connection:
        return self._store.connect()

    def _load_children(self, conn: sqlite3.Connection) -> Dict[str, List[str]]:
        """一次读出全部子目表并按父目录分组（数据面提供，本模块不写 SQL）。

        为什么不逐目录问 `children_of`：10278 个目录就是 10278 次查询（真实库实测该路径
        117–137 ms），而一条全表 SELECT 只要 9–11 ms。这里只把每个父目录的名字表排序，
        让快照输出可复现。
        """
        children = self._store.all_children(conn)
        for names in children.values():
            names.sort()
        return children

    def _mark_rows_dirty(self, keys: Sequence[str]) -> int:
        """把点名目录的 `dir_mtime` 置 0（数据面的单事务批量更新，本模块不写 SQL）。

        不走插件的写锁：调用方是请求线程，写锁可能正被一次完整核对持有数十秒。拿不到库
        就放弃（只记 warning）—— 真实改动必然改父目录的 mtime，下一趟核对仍会发现。
        只改 `dir_mtime` 一列：`entries`、`file_count`/`size_sum` 与内容版本章都不动，
        收集段重新比对时因为文件没变**不会**产生增删，插件也就不会被叫去重算派生数据。
        """
        rows = [str(key).strip('/') for key in keys if str(key or '').strip()]
        if not rows:
            return 0
        try:
            conn = self._open()
        except sqlite3.Error as exc:
            log.warning('[DirIndex] 置脏连接失败（依赖父目录 mtime 兜底）: %s', exc)
            return 0
        try:
            return int(self._store.mark_dirs_dirty(conn, rows))
        except (sqlite3.Error, OSError) as exc:
            log.warning('[DirIndex] 置脏失败（依赖父目录 mtime 兜底）: %s', exc)
            return 0
        finally:
            conn.close()

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        """让库的目录索引版本与本次运行一致。

        版本不符时由 store 整份重建（`dir_children` → `dirs` → `entries` → 两个 meta 章），
        本原语的快照随之失效：下一次 `snapshot()` 会返回 None，调用方据此走 `walk_full()`。
        """
        if self._store.ensure_dir_index(conn, self._version):
            self._drop_cache()

    def _read_roots(self, conn: sqlite3.Connection) -> List[str]:
        raw = self._store.meta_get(conn, 'roots', '') or ''
        try:
            loaded = json.loads(str(raw))
        except (TypeError, ValueError):
            return []
        return [str(item) for item in loaded] if isinstance(loaded, list) else []

    # ===== 内部：内存视图与代次 =====

    def _peek_cache(self) -> Optional[Snapshot]:
        with self._cache_lock:
            return self._cache

    def _drop_cache(self) -> None:
        """丢掉内存视图并推进视图纪元（见 `_view_epoch` 的说明）。"""
        with self._cache_lock:
            self._cache = None
            self._view_epoch += 1

    def _epoch_now(self) -> int:
        with self._cache_lock:
            return self._view_epoch

    def _set_walked_at(self, value: float) -> None:
        with self._cache_lock:
            if self._cache is not None:
                self._cache['walked_at'] = value

    def _bump_generation(self) -> None:
        with self._cache_lock:
            self._generation += 1

    @staticmethod
    def _append_capped(report: Dict[str, Any], field: str, value: str) -> None:
        if len(report[field]) < _DIR_LIST_CAP:
            report[field].append(value)
            return
        counter = _TRUNCATED_FIELDS.get(field)
        if counter is not None:
            report[counter] = int(report.get(counter, 0)) + 1

    @staticmethod
    def _add_error(report: Dict[str, Any], message: str) -> None:
        errors = report.setdefault('errors', [])
        if len(errors) < _ERROR_CAP:
            errors.append(message)
        else:
            report['truncated_errors'] = int(report.get('truncated_errors', 0)) + 1
