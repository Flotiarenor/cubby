"""封面库：按条目 id 读写 ThumbCache，供壳的 `/thumbs` 与前端抽帧回写。

状态自持：ThumbCache 句柄与它的落点（媒体根下 `.cache/thumbs.db`）。音频内嵌封面 /
目录封面图由 `scanner.cover_generator` 懒生成；视频封面在用户打开页面时由
`cover_generator` 走内核 / ffmpeg 懒生成，也由权威刷新后的 `warm_missing()` 在后台
顺序预热（不经过 `put()`）；前端 canvas 抽帧只在两者都失败后经 `put()` 回写。
mtime/size 失效自动重生成，不再散落 `.cache/covers`。

`cover_generation` 由入口注入 `scanner.COVER_GENERATION` 并传给 `ThumbCache`：解析来源或
解码器切换时递增它（S5 视频帧切到平台解码器后为 2），旧 generation 行自动失效并由
重建覆盖；`rebind()` 沿用同一个世代。
"""

import base64
import logging
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from shell.backend.thumb_cache import ThumbCache

log = logging.getLogger(__name__)

#: 前端回写封面的体积上限（data URL 里 base64 部分的字节数，约 2MB 图片数据）。
MAX_PUT_BASE64 = 3 * 1024 * 1024

#: 封面统一尺寸：前端按 1:1 卡片显示，源图可能是任意长宽比。
COVER_SIZE = (640, 640)


class CoverStore:
    """`ThumbCache` 的插件侧门面（按 item id 取 / 存封面）。"""

    def __init__(self, paths: Any, index: Any, generator: Any,
                 workers: int = 3, cover_generation: int = 0) -> None:
        self._paths = paths
        self._index = index
        self._generator = generator
        self._workers = workers
        self._cover_generation = int(cover_generation)
        self._cache_lock = threading.Lock()
        self._cache_ready = False
        self.cache = self._open()

    def _open(self) -> ThumbCache:
        return ThumbCache(self._paths.thumb_db, size=COVER_SIZE,
                          generator=self._generator, workers=self._workers,
                          generation=self._cover_generation)

    def _ensure_cache(self) -> None:
        """首次使用缓存前串行建库（schema + WAL）。

        `ThumbCache._connect()` 每次都会跑 `PRAGMA journal_mode=WAL` 与建表；
        多个 `/thumbs` 请求同刻首次打开一个还没建过的 DB 时，SQLite 的锁切换会让
        其余连接立即 `database is locked`（`ThumbCache.get` 吞掉异常返回 None）。
        这里用一次只读的 `has()` 在锁内把库建好，之后的并发连接只做普通读写。
        """
        if self._cache_ready:
            return
        with self._cache_lock:
            if self._cache_ready:
                return
            # 借一个一定存在的源文件触发 `_connect()`（冻结产物里插件源码不作为文件存在，
            # 解释器可执行文件始终可 stat）；只读查询，不会写入任何缓存行。
            self.cache.has('__cubby_init__', Path(sys.executable))
            self._cache_ready = True

    def rebind(self) -> None:
        """换数据根后重开封面库（由入口编排调用）。"""
        with self._cache_lock:
            self.cache = self._open()
            self._cache_ready = False

    # ===== 读 =====

    def get_thumb_data(self, rel_path: str) -> Optional[Tuple[bytes, str]]:
        """`/thumbs` 路由：按 item id 返回封面 (data, mime)；未索引/生成失败返回 None。"""
        item = self._index.get(rel_path)
        if item is None or not item.path:
            return None
        self._ensure_cache()
        return self.cache.get(rel_path, Path(item.path))

    def missing(self, item_ids: Optional[List[str]] = None) -> Dict:
        """批量查询哪些条目的封面尚未缓存（供前端按浏览位置预取，避免重复抽帧）。

        单连接批量判定（ThumbCache.has_many），避免每个 id 一次 SQLite 建连。
        """
        items: List[Tuple[str, Path]] = []
        for item_id in (item_ids or [])[:200]:
            item = self._index.get(item_id)
            if item is None or not item.path:
                continue
            items.append((item_id, Path(item.path)))
        if items:
            self._ensure_cache()
        return {'missing': self.cache.has_many(items)}

    # ===== 后台预热 =====

    def warm_missing(self, limit: Optional[int] = None,
                     stop_event: Optional[threading.Event] = None) -> Dict[str, Any]:
        """后台封面预热：为缺失封面的视频条目顺序生成缓存（并发固定 1）。

        只处理 `kind == 'video'`、`has_cover` 为真且 `ThumbCache` 判定缺失的条目；
        通过 `ThumbCache.get` 逐条生成（失败不写缓存，语义与 `/thumbs` 首次生成一致）。
        `limit` 是本次最多处理的条目数（None 表示不限制）；每个条目开始前检查
        `stop_event`，置位即停止。内核不可用（`CUBBY_NATIVE_KERNEL=off` / missing /
        冷却 / closing）时直接跳过，不在后台另起 ffmpeg 子进程。
        """
        summary: Dict[str, Any] = {
            'processed': 0, 'warmed': 0, 'failed': 0, 'cancelled': False, 'skipped': False,
        }
        if stop_event is not None and stop_event.is_set():
            summary['cancelled'] = True
            return summary
        try:
            from shell.backend.media_kernel import capabilities
        except ImportError:
            summary['skipped'] = True
            return summary
        try:
            outcome = capabilities()
        except Exception:
            summary['skipped'] = True
            return summary
        if outcome.status != 'ok':
            summary['skipped'] = True
            return summary
        items = [
            item for item in list(self._index.items.values())
            if item.kind == 'video' and item.has_cover and item.path
        ]
        items.sort(key=lambda item: item.id)
        if not items:
            return summary
        self._ensure_cache()
        missing_keys = set(self.cache.has_many(
            [(item.id, Path(item.path)) for item in items]))
        candidates = [item for item in items if item.id in missing_keys]
        if limit is not None:
            candidates = candidates[:max(0, int(limit))]
        for item in candidates:
            if stop_event is not None and stop_event.is_set():
                summary['cancelled'] = True
                break
            data = self.cache.get(item.id, Path(item.path))
            summary['processed'] += 1
            if data is not None:
                summary['warmed'] += 1
            else:
                summary['failed'] += 1
        return summary

    # ===== 写 =====

    def put(self, item_id: str = '', data_url: str = '') -> dict:
        """前端 canvas 抽帧回写封面（data URL → ThumbCache，不经过生成器）。

        仅接受 data:image/ 前缀，限制体积防滥用；源文件 mtime/size 一并记录，
        文件替换后条目自动失效（前端会重新抽帧）。
        """
        if not item_id or not data_url or not data_url.startswith('data:image/'):
            return {'success': False, 'error': '参数无效'}
        item = self._index.get(item_id)
        if item is None or not item.path:
            return {'success': False, 'error': '媒体不存在'}
        try:
            header, _, b64 = data_url.partition(',')
            if len(b64) > MAX_PUT_BASE64:
                return {'success': False, 'error': '数据过大'}
            data = base64.b64decode(b64, validate=True)
            if not data:
                return {'success': False, 'error': '数据为空'}
            mime = 'image/png' if 'png' in header else 'image/jpeg'
            self._ensure_cache()
            self.cache.put(item_id, data, mime, Path(item.path))
            return {'success': True}
        except Exception as error:
            return {'success': False, 'error': f'写入失败: {error}'}

    # ===== 失效（统一刷新基建的 prune / 对账 / 重建用） =====

    def delete(self, key: str) -> None:
        self._ensure_cache()
        self.cache.delete(key)

    def prune(self, valid_keys: Any) -> int:
        self._ensure_cache()
        return self.cache.prune(valid_keys)

    def clear(self) -> None:
        self._ensure_cache()
        self.cache.clear()
