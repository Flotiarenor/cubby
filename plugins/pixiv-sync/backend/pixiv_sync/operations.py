"""入口守卫：串行化「检查 → 启动」、前台操作互斥与下载根固定。

这些约束原本散在入口的装饰方法与各组件自检里；收进一个组件后入口只做装配，
启动竞态与前台操作互斥共用同一把短锁和同一个前台标志。
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Iterable, Tuple

log = logging.getLogger(__name__)


class OperationGuard:
    """入口并发约束的唯一持有者。"""

    def __init__(self, paths, after_task: Callable[[], None],
                 tasks_getter: Callable[[], Iterable[Tuple[str, Any]]]) -> None:
        self._paths = paths
        self._after_task = after_task
        self._tasks_getter = tasks_getter
        self._lock = threading.Lock()
        self._foreground = False

    @property
    def foreground_busy(self) -> bool:
        return self._foreground

    def other_busy(self) -> bool:
        """四类维护任务是否有在跑；任务状态读取失败只告警，不挡入口。"""
        for name, task in self._tasks_getter():
            if task is None:
                continue
            try:
                if task.state().get("busy"):
                    return True
            except Exception as error:
                log.warning("[pixiv-sync] 读取 %s 任务状态失败: %s", name, error)
        return False

    def guard_start(self, fn):
        """包住「检查 → 启动后台任务」：持锁期间完成，前台操作进行中则拒绝。"""
        def wrapped(*args, **kwargs):
            with self._lock:
                if self._foreground:
                    return {"ok": False, "error": "有操作正在进行，请稍后再试"}
                return fn(*args, **kwargs)
        return wrapped

    def guard_foreground(self, fn):
        """包住同步写操作：占用前台标志并固定下载根，结束后应用延迟的设置重置。"""
        def wrapped(*args, **kwargs):
            with self._lock:
                if self._foreground:
                    return {"ok": False, "error": "有操作正在进行，请稍后再试"}
                self._foreground = True
            try:
                self._paths.begin_task()
                return fn(*args, **kwargs)
            finally:
                self._paths.finish_task()
                with self._lock:
                    self._foreground = False
                self._after_task()
        return wrapped
