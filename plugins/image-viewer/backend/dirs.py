"""目录事实的读取面（薄壳）。

目录集合的唯一持有者是壳的 `shell/backend/dirs.py`（`DirIndex`）：它由 `FreshnessEngine`
持有，并按约定只暴露 `snapshot()` / `mark_stale()` / `invalidate(paths)` 三个委托。本组件
因此只剩三件职责：

1. **形状转换**：把引擎快照的 `{目录键: {'mtime': …, 'children': …}}` 转成相册树构建
   （`tree.AlbumTreeBuilder.build`）需要的 `{虚拟路径: mtime}`。`mtime == 0` 表示"这一行
   是合成的、还没有可信指纹"，构建时该项目录必然被当成"变了"重扫，这正是想要的。
2. **两套根的区分**：核对与展开用 `paths.freshness_roots()`（配置里的全部根，含暂时
   不可达者），`/file` 允许根、`is_safe` 与展示集合用 `paths.roots()`（只含当前存在的
   根）。本组件只读这份口径，不自己算命名空间。
3. **诊断投影**：`diagnose()` 的字段名是既有契约（用例与真实浏览器冒烟都读它），值改从
   引擎投影；字段一个都不删，语义变化写在各自的注释里。

**删掉的判据**（都收进了共享原语，同一条口径只该有一处实现）：落盘 `dirs_index.json`、
`dirs_ttl` 与 TTL 判据、`os.walk` 全树枚举、根 mtime 指纹比对、预热线程。磁盘上遗留的
`dirs_index.json` **不再读取，也不主动删除**：它只是死文件，删它属于维护动作，不该出现在
启动路径上（缓存目录里还有别的东西，顺手删文件是另一类风险）。

**这里没有走盘的入口**：`list_albums` 只用内存里的目录集合（引擎视图，或插件自己的条目
集合）重建相册树；目录集合的更新由壳的被动同步在后台完成，插件不参与。
"""

import logging
import threading
from typing import Any, Callable, Dict, Optional, Tuple

log = logging.getLogger(__name__)


class DirSnapshot:
    """目录集合的读取面：引擎视图 → `{虚拟路径: mtime}`，并给出"是否陈旧"。"""

    def __init__(self, paths: Any, engine_provider: Callable[[], Optional[Any]]) -> None:
        self._paths = paths
        #: 现取引擎（`FreshnessProvider.engine`）：引擎可能是懒创建的，构造顺序上也可能
        #: 晚于本组件，所以这里只存一个可调用对象，不存引擎本身。
        self._engine_provider = engine_provider
        # 视图转换的缓存：10278 个目录转一遍是毫秒级，但 `list_albums`、`diagnose` 都会问，
        # 每次重转没有必要。按**引擎快照里的 dirs 字典身份**缓存，引擎换视图就自动失效。
        self._cached_dirs: Optional[Dict[str, Any]] = None
        self._cached_view: Optional[Dict[str, float]] = None
        self._cached_stale = True
        self._cached_walked_at = 0.0

    # ===== 读取 =====

    def _engine(self) -> Optional[Any]:
        try:
            return self._engine_provider()
        except Exception as exc:                 # 引擎不可用 = 没有目录事实，不是错误路径
            log.debug('[ImageViewer] 取刷新引擎失败: %s', exc)
            return None

    def resolve(self) -> Tuple[Optional[Dict[str, float]], bool]:
        """(目录集合, 是否陈旧)；目录集合为 `None` 表示**没有任何目录事实可用**。

        `陈旧` 为真表示这份集合还没被本轮核对确认过（引擎的 `walked_at` 为 0）：相册树
        照常能建，但调用方要把 `stale` 透给前端，让"刚换根 / 目录可能变了"这件事可见。
        """
        engine = self._engine()
        if engine is None:
            return None, True
        try:
            snapshot = engine.snapshot()
        except Exception as exc:
            log.warning('[ImageViewer] 读取目录快照失败: %s', exc)
            return None, True
        if not snapshot:
            return None, True
        dirs = snapshot.get('dirs') or {}
        if not dirs:
            return None, True
        walked_at = float(snapshot.get('walked_at') or 0.0)
        stale = walked_at <= 0
        # 缓存键必须带上 `walked_at`：核对成功只更新这个时间戳，`dirs` 字典本身没换。
        # 只比字典身份会把"刚核对完"的一帧永久缓存成 stale=True。
        if dirs is self._cached_dirs and self._cached_view is not None \
                and walked_at == self._cached_walked_at:
            return self._cached_view, self._cached_stale
        view: Dict[str, float] = {}
        for key, record in dirs.items():
            if not isinstance(record, dict):
                continue
            try:
                view[str(key)] = float(record.get('mtime') or 0.0)
            except (TypeError, ValueError):
                continue
        if not view:
            return None, True
        self._cached_dirs = dirs
        self._cached_view = view
        self._cached_stale = stale
        self._cached_walked_at = walked_at
        return view, stale

    def view(self) -> Optional[Dict[str, float]]:
        """目录集合 `{虚拟路径: mtime}`；没有任何目录事实时返回 `None`。"""
        return self.resolve()[0]

    def stale(self) -> bool:
        """目录集合是否尚未被本轮核对确认（没有目录事实时同样为真）。"""
        return self.resolve()[1]

    # ===== 失效 =====

    def mark_stale(self) -> None:
        """把目录事实标脏：保留集合，让 `list_albums` 以 `stale=True` 出图。

        换根 / 额外根增删 / 排序规则变化时调用。真正的核对由下一趟被动同步做 —— 这里
        **不**触发任何走盘，那条路径属于引擎。
        """
        engine = self._engine()
        if engine is None:
            return
        try:
            engine.mark_stale()
        except Exception as exc:
            log.warning('[ImageViewer] 标记目录索引陈旧失败: %s', exc)

    # ===== 预热 =====

    def prewarm(self) -> None:
        """后台预热目录索引：把"首次读 `freshness.db`"藏到用户点开相册页之前。

        为什么值得：`DirIndex.snapshot()` 首次调用要读 `dirs` + `dir_children` 两张表
        （真实库实测 50–60 ms），本组件的形状转换还要 10–20 ms；这段成本落在
        `list_albums` 首屏上就是肉眼可见的一顿。插件加载发生在应用启动时、用户真正点开
        相册页之前，提前做掉即可（真实库实测首屏 163 ms → 94 ms）。

        守卫：只在指纹库**已存在**时预热。`DirIndex.snapshot()` 会经由 `store.connect()`
        建库建表，对一个从未用过目录索引的插件预热等于凭空给它造一个空库。

        失败不影响任何功能：下一次调用自己重读，最差只是没省下这几十毫秒。
        """
        engine = self._engine()
        if engine is None:
            return
        try:
            if not engine.store.db_path.exists():
                return
        except OSError:
            return
        threading.Thread(target=self._prewarm_worker, args=(engine,),
                         name='image-viewer-dir-index-prewarm', daemon=True).start()

    def _prewarm_worker(self, engine: Any) -> None:
        """预热的实际工作：读一次引擎快照，再把形状转换做掉（都进本组件的缓存）。"""
        try:
            engine.snapshot()
            self.view()
        except Exception as exc:
            log.debug('[ImageViewer] 目录索引预热失败（不影响功能）: %s', exc)

    # ===== 诊断 =====

    def _last_pass(self, engine: Optional[Any]) -> Dict[str, Any]:
        """引擎最近一趟核对 / 展开的规模；引擎不可用时给空字典（只读内存，不走盘）。"""
        if engine is None:
            return {}
        try:
            state = engine.state()
        except Exception:
            return {}
        info = state.get('last_pass') if isinstance(state, dict) else None
        return dict(info) if isinstance(info, dict) else {}

    def _roots_fingerprint(self) -> str:
        """诊断用：配置里的根集合（含暂时不可达者）与它们的一级 mtime。"""
        marks = []
        for root in self._paths.freshness_roots():
            try:
                marks.append(f'{root}={root.stat().st_mtime}')
            except OSError:
                marks.append(f'{root}=unreachable')
        return '; '.join(marks)

    def diagnostics(self) -> Dict[str, Any]:
        """诊断用：目录事实来自哪里、有多新，以及引擎最近一趟核对的规模。

        `album_dirs_walk_count` / `album_dirs_walk_ms` 是**既有字段名**，保留它们是为了
        不打断已有诊断消费者；本插件不再自己走盘，所以恒为 0。真正"这一趟走了多少"看
        `dir_index_last_pass`（引擎投影：`statted` / `expanded` / `namespaces` / `walked_at`）。
        """
        engine = self._engine()
        view, stale = self.resolve()
        walked_at = 0.0
        if engine is not None:
            try:
                snapshot = engine.snapshot() or {}
                walked_at = float(snapshot.get('walked_at') or 0.0)
            except Exception:
                walked_at = 0.0
        return {
            'dirs_cache_entries': len(view or {}),
            'dirs_snapshot_usable': view is not None and not stale,
            'dirs_snapshot_stale': bool(view is not None and stale),
            'dirs_snapshot_absent': view is None,
            'dirs_walked_at': round(walked_at, 3),
            'dirs_paths': [str(root) for root in self._paths.freshness_roots()],
            'roots_fingerprint': self._roots_fingerprint(),
            'album_dirs_walk_count': 0,
            'album_dirs_walk_ms': 0.0,
            'dir_index_engine': engine is not None,
            'dir_index_last_pass': self._last_pass(engine),
        }
