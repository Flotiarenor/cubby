"""状态聚合：把任务、清单统计、账号与本地校验进度汇总成一次 `get_status` 返回。

为什么聚合单独成组件：状态是首屏唯一的热路径（面板空闲时每 8 秒轮询一次），它读的
东西横跨任务线程、清单库、去重记录与引擎。放在入口会让"读状态"与"跑任务"两种代码
混在一处；放在这里，每一段的失败兜底（数据库读不出来就报 0）也只有一处。
"""

import logging
from typing import Dict, Optional

log = logging.getLogger(__name__)


class StatusReport:
    def __init__(self, paths, records, selection, session, runner, workspace,
                 library, settings, recheck=None, manual_fill=None, gif_batch=None,
                 info_fill=None) -> None:
        self._paths = paths
        self._records = records
        self._selection = selection
        self._session = session
        self._runner = runner
        self._workspace = workspace
        self._library = library
        self._settings = settings
        self._recheck = recheck
        self._manual_fill = manual_fill
        self._gif_batch = gif_batch
        self._info_fill = info_fill

    def _task_state(self, task, label: str) -> Optional[Dict]:
        """读取单个任务的状态投影；任务实现异常不能拖垮整个状态轮询。"""
        if task is None:
            return None
        try:
            return task.state()
        except Exception as e:
            log.warning(f"[pixiv-sync] 读取{label}状态失败: {e}")
            return None

    def report(self) -> Dict:
        task = self._runner.task_snapshot()
        root = None
        try:
            root = str(self._paths.root())
        except Exception:
            pass
        ids = self._records.downloaded()

        def cnt(db, kind: str, done: Optional[int] = None) -> int:
            try:
                return db.counts(kind, done)
            except Exception:
                return 0

        following_total = following_done = bookmarks_total = bookmarks_done = 0
        manual_total = manual_done = 0
        try:
            db = self._workspace.db()
            following_total = cnt(db, "following")
            following_done = cnt(db, "following", 1)
            bookmarks_total = cnt(db, "bookmarks")
            bookmarks_done = cnt(db, "bookmarks", 1)
            manual_total = cnt(db, "manual")
            manual_done = cnt(db, "manual", 1)
        except Exception as e:
            log.error(f"[pixiv-sync] 读取清单统计失败: {e}")
        try:
            library = self._library.state()
        except Exception as e:
            log.warning(f"[pixiv-sync] 读取本地内容状态失败: {e}")
            library = {}
        manual_available_total = manual_available_done = manual_lost_total = 0
        if self._recheck is not None:
            breakdown = self._recheck.manual_counts()
            manual_available_total = int(breakdown.get("available_total", 0))
            manual_available_done = int(breakdown.get("available_done", 0))
            manual_lost_total = int(breakdown.get("lost_total", 0))
        metadata_pending = {"count": 0, "items": [], "truncated": False}
        unknown_works = {"count": 0, "items": [], "truncated": False}
        if self._info_fill is not None:
            try:
                metadata_pending = self._info_fill.pending_summary()
                unknown_works = self._info_fill.unknown_summary()
            except Exception as e:
                log.warning(f"[pixiv-sync] 读取信息待补失败: {e}")
        return {
            "task": task,
            "root_dir": root,
            "token_configured": bool((self._settings.setting("refresh_token") or "").strip()),
            "gif_to_webp": bool(self._settings.setting("gif_to_webp", True)),
            "downloaded_total": len(ids),
            "running": self._runner.is_running(),
            "selected_artists": len(self._selection.selected()),
            "selected_file": str(self._paths.selected_file()),
            # 清单统计
            "following_total": following_total,
            "following_done": following_done,
            "pending_following": following_total - following_done,
            "bookmarks_total": bookmarks_total,
            "bookmarks_done": bookmarks_done,
            "pending_bookmarks": bookmarks_total - bookmarks_done,
            "manual_total": manual_total,
            "manual_done": manual_done,
            "manual_incomplete": max(0, manual_total - manual_done),
            "manual_available_total": manual_available_total,
            "manual_available_done": manual_available_done,
            "manual_available_incomplete": max(0, manual_available_total - manual_available_done),
            "manual_lost_total": manual_lost_total,
            "other_done": max(0, len(ids) - following_done - bookmarks_done),
            # 永久跳过（404/已删除）
            "failed_skipped": len(self._records.failed()),
            # 429 冷却倒计时（秒），0 表示无需冷却
            "rate_limit_cooldown": self._session.cooldown_seconds(),
            # 本地内容校验（后台任务）的进度投影：前端据此画进度条与停止按钮
            "library": library,
            # 完整重校验（后台任务）的进度投影
            "recheck": self._task_state(self._recheck, "重校验"),
            "manual_fill": self._task_state(self._manual_fill, "补齐缺页"),
            "gif_batch": self._task_state(self._gif_batch, "GIF 批量"),
            "info_fill": self._task_state(self._info_fill, "信息待补"),
            "metadata_pending": metadata_pending,
            "unknown_works": unknown_works,
        }
