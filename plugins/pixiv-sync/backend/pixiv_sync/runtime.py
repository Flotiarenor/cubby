"""任务运行期的根目录固定、延迟设置重置与换根后的缓存重置。"""

from __future__ import annotations

from typing import Callable


class RuntimeSettings:
    """持有延迟重置标记；运行中的任务结束且根固定解除后再应用。"""

    def __init__(self, workspace, session, records, selection, library,
                 task_lock, reload_task: Callable[[], None]) -> None:
        self._workspace = workspace
        self._session = session
        self._records = records
        self._selection = selection
        self._library = library
        self._task_lock = task_lock
        self._reload_task = reload_task
        self._deferred_root_reset = False
        self._deferred_client_reset = False

    def finish_task(self) -> None:
        """同步任务结束：解除根固定，最后一个固定解除后应用延迟重置。"""
        self._workspace.finish()
        if not self._workspace.pinned():
            self._apply_deferred()

    def after_external_task(self) -> None:
        """外部任务或前台操作结束：没有任务固定根时应用延迟重置。"""
        if self._workspace.pinned():
            return
        self._apply_deferred()

    def _apply_deferred(self) -> None:
        if self._deferred_root_reset:
            self._deferred_root_reset = False
            self.reset_root_state()
        if self._deferred_client_reset:
            self._deferred_client_reset = False
            self._session.reset_client()

    def reset_root_state(self) -> None:
        """下载目录变更后重置所有依赖根目录的缓存状态。"""
        with self._task_lock:
            self._workspace.close_db()
            self._records.reset()
            self._selection.reset()
            self._library.reset()
        self._reload_task()
        engine = self._library.engine()
        if engine is not None:
            # 换根后清掉去抖，让下一次被动同步立刻按新根重扫
            engine.reset_throttle()

    def apply_settings_changed(self, changed_keys, busy: bool = False,
                               active: bool = False) -> None:
        """设置变更：有任务存活时延迟到结束后重置，空闲时立刻重置。"""
        running = bool(busy) or active
        if changed_keys & {"refresh_token", "proxy"}:
            if running:
                # 运行中的任务继续用旧 client/代理，结束后再重置。
                self._deferred_client_reset = True
            else:
                self._deferred_client_reset = False
                self._session.reset_client()
        if "download_dir" in changed_keys:
            # 下载根目录变了：所有缓存文件路径与 SQLite 连接都指向新目录。
            # 若任务正在跑，先固定旧根目录，任务结束后再切换。
            if running:
                self._deferred_root_reset = True
            else:
                self._deferred_root_reset = False
                self.reset_root_state()
        if "rate_limit" in changed_keys:
            self._session.apply_rate_setting()
