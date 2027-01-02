"""接入壳的统一刷新基建（同步 / 校验）。

壳负责去抖、单飞、增量短路、幽灵清理、进度与状态展示，这里只回答三个问题 —— 管哪些
文件、怎么算指纹、哪些条目需要重活。两个用户可见的动作为：

- **同步**：被动、增量。目录 mtime + 纳入索引的名字个数没变就整目录跳过；变了才失效
  该目录的列表缓存与相册索引（相册的派生数据本来就是**惰性**重算的，所以"重活"在这里
  就是"丢掉旧结果"，下一帧按需重算）。
- **校验**：手动、全量。逐项 stat 校对指纹、清掉消失条目的缩略图与尺寸缓存，并按有效
  键集合对账缩略图库的孤儿行。

为什么值得接：旧实现里「刷新」只清几个内存缓存，既不清缩略图孤儿、也没有"删除/移动后
失效相册缓存"这条，而"改规则必须手动 +1"的约定一旦忘记就是静默失效。接入后这些判据
由壳统一托管。

状态自持：无（缓存都在相册索引、列表缓存与缩略图库里）。`engine_provider` 是入口给的
闭包：壳把刷新引擎挂在插件实例上，组件不持有宿主对象，只按需问"引擎在哪"。
"""

import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from shell.backend.freshness import drop_engine

log = logging.getLogger(__name__)


def _dir_signal(report: Any, key: str) -> int:
    """从引擎报告里取目录集合变化的规模：计数、目录列表或缺失都归一成整数。"""
    if not isinstance(report, dict):
        return 0
    value = report.get(key)
    if isinstance(value, (list, tuple, set, frozenset)):
        return len(value)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def rebind_engine(plugin: Any) -> None:
    """换根后丢掉缓存的刷新引擎，让下一次 `engine_for` 按新根重建。

    为什么需要：引擎在创建时按 `plugin.get_cache_dir()` 算定 `freshness.db` 的路径，而
    `engine_for` 把引擎缓存在插件实例上、`drop_engine` 只清模块级注册表。只重绑 paths
    的话，整个会话仍在写旧盘的那份库（重启后才切到新库）；换到一块新盘上、或旧盘被
    拔掉，就会直接变成写入失败。

    调用顺序不能反：先让 `paths.rebind` 把 `get_cache_dir()` 指向新根，再调本函数。
    """
    drop_engine(plugin.name)
    plugin._freshness_engine = None


def apply_root_change(plugin: Any, changed_keys: set[str]) -> None:
    """设置里 root_dir / extra_roots 变化时重绑路径并决定缓存是保留还是重来。

    纯追加额外根且旧根前缀未变时保留相册索引、目录条目与目录索引引擎，只清内存
    缓存并标脏；换主根或已有根的命名空间前缀变化时才重置相册索引与引擎。
    """
    rooted = 'root_dir' in changed_keys
    engine = getattr(plugin, '_freshness_engine', None)
    old_roots_count = 0
    old_roots: List[str] = []
    old_prefixes: set[str] = set()
    if engine is not None:
        try:
            snap = engine.dir_index.snapshot() or {}
            raw_roots = snap.get('roots') or []
            if isinstance(raw_roots, (list, tuple)):
                old_roots = [str(Path(str(item))) for item in raw_roots if str(item)]
            old_roots_count = len(old_roots)
            old_prefixes = {
                str((row or {}).get('prefix') or '')
                for row in (snap.get('dirs') or {}).values()
                if isinstance(row, dict)
            }
        except Exception:
            old_roots_count = 0
            old_roots = []
    paths = plugin.paths
    new_dir = plugin.setting('root_dir')
    root = (Path(str(new_dir)).resolve()
            if rooted and new_dir and Path(str(new_dir)).is_dir()
            else paths.root)
    paths.rebind(root)
    plugin.dir_labels.rebind()
    plugin.album_config.rebind()
    new_prefixes = [paths.virtual_path(item, '') for item in paths.freshness_roots()]
    new_roots = [str(Path(item)) for item in paths.freshness_roots()]
    roots_prefix_unchanged = (
        bool(old_roots)
        and len(new_roots) >= old_roots_count
        and new_roots[:old_roots_count] == old_roots
    )
    appended = (
        not rooted and engine is not None and old_roots_count > 0
        and len(new_prefixes) > old_roots_count
        and roots_prefix_unchanged
        and bool(old_prefixes) and old_prefixes <= set(new_prefixes)
        and set(new_prefixes[:old_roots_count]) == old_prefixes
    )
    if rooted:
        plugin.thumbs.rebind()
    if rooted or not appended:
        rebind_engine(plugin)
        plugin.albums.reset_index()
        plugin.listing.clear_cache()
        plugin.albums.invalidate()
    else:
        plugin.listing.clear_cache()
        plugin.albums.invalidate()


class FreshnessProvider:
    """向壳声明新鲜度规格，并实现它的三个钩子。"""

    def __init__(self, paths: Any, thumbs: Any, albums: Any, entries: Any,
                 listing: Any, books: Any, extensions: Any, limits: Any,
                 engine_provider: Callable[[], Optional[Any]]) -> None:
        self._paths = paths
        self._thumbs = thumbs
        self._albums = albums
        self._entries = entries
        self._listing = listing
        self._books = books
        self._extensions = extensions
        self._limits = limits
        self._engine = engine_provider

    def engine(self) -> Optional[Any]:
        """当前刷新引擎（壳按需创建并挂在插件上）；不可用时返回 `None`。

        目录事实（有哪些目录、各自的 mtime）由引擎持有，本插件的 `DirSnapshot` 只经它
        读快照、标脏与失效 —— 插件不自己走盘，也不自己判 TTL。
        """
        try:
            return self._engine()
        except Exception as exc:                 # 规格求值失败等：按"没有引擎"处理
            log.debug('[ImageViewer] 取刷新引擎失败: %s', exc)
            return None

    # ===== 规格 =====

    def spec(self) -> Dict[str, Any]:
        """声明本插件的新鲜度规格（字段语义见 shell/backend/freshness.py）。"""
        return {
            # 可调用：额外图片目录能在运行时增删，引擎是长期缓存的对象。
            # 用「配置里的全部根」（含暂时不可达者）：拔盘后引擎只把它记进
            # `unreachable_roots`，不会把它的目录行、缩略图与相册配置当成「目录被删」；
            # `/file` 的允许根与 `is_safe` 仍走 `paths.roots()`（只含存在的根）。
            'roots': self._paths.freshness_roots,
            # 前缀也必须跟着现算：命名空间 token 会因重名加序号，写死会与实际虚拟路径
            # 不一致（缩略图库的键就全对不上了）。token 按配置里的全部根分配，因此
            # 拔盘/挂载不会改变同一目录的虚拟前缀。
            'prefixes': lambda: tuple(self._paths.virtual_path(root, '')
                                      for root in self._paths.freshness_roots()),
            'include': tuple(sorted(self._extensions)),
            'derive': self.derive,
            'prune': self.prune,
            # 目录集合变化（新增 / 消失目录）单独一条信号：条目级失效保住了目录快照，
            # 而快照正是"有哪些目录"的来源，所以集合变化必须能单独把它作废。
            'on_dirs_changed': self.dirs_changed,
            'on_verified': self.audit,
            'on_pass_end': self.pass_end,
            'rebuild': self.rebuild,
            # 封面挑选规则变更时的整体失效信号：替代原先"记得手动 +1"的约定
            'content_version': self._limits.album_cache_version,
            # 逐条 stat 会把"进一次相册页"变成"给整库每个文件 stat 一次"：实测 6000 张
            # 的整树被动同步从 0.11s 涨到 0.29s（真实磁盘冷缓存下差距更大），而它换来的
            # 只是"原地改写文件也能被同步发现" —— 这件事由**校验**负责，插件自己在读图
            # 时也按 mtime 校验尺寸元数据。目录 mtime + 纳入索引的名字个数足以发现新增/
            # 删除/改名。
            'stat_entries': False,
            'unit': '张',
            'min_sync_interval': 5.0,
            'max_dirs_per_sync': 400,
        }

    # ===== 钩子（全部由壳在它自己的线程里调用，只做缓存失效，不做重活） =====

    def derive(self, items) -> Dict[str, Any]:
        """条目新增/变化：作废受影响的相册节点，让下一帧按需重算。

        相册的派生数据（图片列表、封面、递归计数）本来就是**惰性**重算的，所以这里不
        需要真的去算 —— 把旧结果丢掉，读盘时自然是最新的。

        **只丢"变化目录 + 各级父目录"**，其余节点继续按 mtime 复用：实测 6000 张 /
        1400 目录上，整表作废后重建 2.74s，精细作废后 1.40s —— 差的 1.34s 全在把 1400
        个目录重扫一遍，而其中 1399 个根本没变（全树枚举 1.40s 是两者都要付的底价）。

        列表缓存（≤200 条）仍整表清空：它便宜，且键在两种列表里形状不同，清子目录会
        留下父目录的陈旧连续浏览序列。

        **目录快照保留**：条目级失效已经按"变化目录 + 各级父目录"精确丢过，目录集合
        本身没变，重走全树只会把便宜的一次同步变成一次 6-23 秒的枚举。目录集合真的
        变了由 `dirs_changed` 单独作废快照。

        **纯 restamp 批次只丢条目**：引擎在 `content_version` 落后、按目录重算时会给
        条目带上 `restamp: True`；那些条目只是按新解析规则重算，文件集合没变。此时不
        删落盘的相册索引、也不清 TTL 缓存 —— 否则一次 9000 目录的升级会被 400 目录/
        趟的预算切成二十多趟，每趟都白删一次索引再重建一次。有真实增删改的批次行为
        不变（整份失效、保留快照）。引擎未带该字段时按"有变化"处理，宁可多失效一次。
        """
        entries = [item for item in (items or []) if isinstance(item, dict)]
        restamped = [item for item in entries if item.get('restamp')]
        self._entries.drop_nodes(entries)
        if len(restamped) < len(entries):
            self._listing.clear_cache()
            self._albums.invalidate(keep_snapshot=True)
        return {'count': len(entries), 'restamped': len(restamped)}

    def prune(self, keys) -> int:
        """条目消失：删缩略图行、丢尺寸元数据、作废所属目录的相册节点。

        与 `derive` 一样保留目录快照：消失的是文件，目录集合通常仍然存在，是否真有
        目录消失由 `dirs_changed` 的独立信号决定。
        """
        pruned = 0
        dirs = []
        for rel in keys:
            try:
                self._thumbs.delete_key(rel)
                abs_path, _ = self._paths.resolve_path(rel)
                self._thumbs.drop(str(abs_path or (self._paths.root / rel)))
                dirs.append({'dir': str(rel).rpartition('/')[0]})
                pruned += 1
            except Exception as exc:
                log.warning('[ImageViewer] 清理失效条目失败 %s: %s', rel, exc)
        if dirs:
            self._entries.drop_nodes(dirs)
            self._albums.invalidate(keep_snapshot=True)
        if pruned:
            self._thumbs.mark_dirty()
            self._thumbs.flush()
        return pruned

    def dirs_changed(self, report: Any = None) -> Dict[str, Any]:
        """目录集合发生变化（新增 / 消失目录）：丢掉相册索引并保留目录事实。

        引擎在整趟遍历后把目录集合的变化放进报告（`new_dirs` / `vanished_dirs`，
        计数或目录列表）。它自己已经把变化的目录展开、写好 `dir_children`，所以这里
        只需要让插件的相册索引重算（下一帧重建即可看到新目录）；**不走盘、也不标脏**
        —— 调用这一刻目录集合刚被核对过。
        """
        new = _dir_signal(report, 'new_dirs')
        vanished = _dir_signal(report, 'vanished_dirs')
        if not new and not vanished:
            return {'new_dirs': 0, 'vanished_dirs': 0}
        # 引擎刚刚核对并展开过目录集合（新增 / 消失的目录已写进 `dir_children`），所以
        # 这里不能再宣称"目录集合未核实"：传 `keep_snapshot=True` 只丢相册索引与列表缓存。
        self._albums.invalidate(keep_snapshot=True)
        self._listing.clear_cache()
        return {'new_dirs': new, 'vanished_dirs': vanished}

    def invalidate_derived(self, reason: str = '', keep_snapshot: bool = False,
                           dirs: Optional[List[str]] = None) -> Dict[str, Any]:
        """宿主侧派生数据失效入口：别的插件写完本插件的根之后调用。

        相册索引的 TTL、列表缓存与漫画根解析各有判据，只清一处会留下陈旧窗口。
        `keep_snapshot=True` 给**只改文件**的写入方（删除 / 移动图片）：目录集合没变，
        按 `dirs`（动过的目录）精确丢条目，下一次相册重建就不必重扫未变的目录；
        不知道动过哪些目录时整份丢条目。可能增删目录的写入方（新建 / 删除目录、下载器
        落盘）保持默认 False：额外把目录事实标脏（保留集合、`list_albums` 以
        `stale=True` 出图），等壳的被动同步核对 —— **本入口不再触发全树枚举**。
        `reason` 原样回传，供写入方区分来源。
        """
        if keep_snapshot:
            if dirs:
                self._entries.drop_nodes([{'dir': rel} for rel in dirs])
            else:
                self._entries.clear()
        self._albums.invalidate(keep_snapshot=keep_snapshot)
        self._listing.clear_cache()
        self._books.invalidate()
        return {'reason': reason}

    def pass_end(self, report, verified: bool) -> Dict[str, Any]:
        """整趟结束：**在任务里**把相册索引重建好，"完成"就等于下一帧直接可读。

        为什么放在这里：索引重建（全树枚举 + 变化目录重扫）实测在 6000 张 / 1400 目录
        上要 1.4-2.7s，而它是惰性重算的 —— 放在任务外，用户看到的就是"进度条已经满了、
        界面还要卡几秒再出内容"。宁可让"校验中"多显示这几秒：完成态必须意味着"现在读
        就是最新的"，而不是"现在读会触发几秒的重算"。
        """
        if not verified or report.get('partial') or report.get('errors'):
            return {}
        engine = self._engine()
        if engine is not None:
            engine.progress('重建相册索引')
        try:
            result = self._albums.list_albums()
        except Exception as exc:
            log.error('[ImageViewer] 校验后重建相册索引失败: %s', exc)
            return {'album_error': str(exc)}
        return {'albums': len(result.get('albums') or []),
                'albums_rescanned': int(result.get('changed') or 0)}

    def audit(self, keys) -> Dict[str, Any]:
        """全量校验后的对账：按"当前有效图片键集合"清缩略图库里的孤儿行。

        这是旧实现缺的那一环：只有插件内的删除会删缩略图行，在资源管理器 / pixiv-sync
        里删掉的图片会永久留在缩略图库里，而"刷新"不 prune、"全量重建"只能把整个库
        清空重来。
        """
        valid = {str(key) for key in keys}
        removed_rows = self._thumbs.prune_keys(valid)
        return {'thumb_rows_removed': removed_rows, 'valid_entries': len(valid)}

    def refresh(self) -> Dict:
        """兼容入口（API 名 `refresh`）：转发到壳的统一刷新「同步」，并清本地派生缓存。

        老前端与"保存设置后刷新"仍会调它。引擎不可用（规格非法）时退化成原来的行为，
        不让刷新整个失灵 —— 那时至少把本地缓存清掉。
        """
        report: Dict[str, Any] = {}
        engine = self._engine()
        if engine is not None:
            report = engine.sync('', force=True)
            self._listing.clear_cache()
            # 同步的钩子（`derive` / `prune` / `on_dirs_changed`）已经按"变化的目录"精确
            # 丢过条目，目录集合也刚被核对过：这里只丢内存缓存，不 `reset_index`、也不
            # 标脏。`reset_index` 会清空条目，让下一次重建重扫整棵树 —— 真实库实测
            # 28706 ms / 10278 个目录，而"保存设置"每次都走本入口。
            self._albums.invalidate(keep_snapshot=True)
            return {'success': True, **report}
        # 引擎不可用（规格非法 / 未接入）：退化成"整份丢掉重来"，至少让刷新不只是空动作
        self._listing.clear_cache()
        self._albums.reset_index()
        self._albums.invalidate()
        return {'success': True, **report}

    def rebuild(self, kind: str = 'derived') -> Dict[str, Any]:
        """逃生门：丢弃派生缓存（缩略图库 + 尺寸元数据 + 相册索引）。

        **不预生成**缩略图：`/thumbs` 会按需生成（预生成上万次随机小文件 I/O 得不偿
        失）。需要"一次生成整库"的场景仍走 `rebuild_all()`。
        """
        cleared: Dict[str, Any] = {'kind': kind}
        try:
            self._thumbs.cache.clear()
            cleared['thumbs'] = True
        except Exception as exc:
            cleared['thumbs_error'] = str(exc)
        self._thumbs.clear_meta()
        self._albums.reset_index()
        self._listing.clear_cache()
        self._albums.invalidate()
        return cleared
