"""Pixiv 同步插件入口：同步、单张下载、重校验、补页、信息补齐与 GIF 批处理；只做装配与 API 委派。"""
import logging
import threading
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, Set

from pixiv_mini import PixivClient
from pixiv_sync import const, oauth
from pixiv_sync.gif_batch import GifBatch
from pixiv_sync.info_fill import InfoFill
from pixiv_sync.labels import DirectoryLabels
from pixiv_sync.library import LocalLibrary
from pixiv_sync.limits import SettingsLimits
from pixiv_sync.maintenance import Maintenance
from pixiv_sync.manual import SingleDownload
from pixiv_sync.manual_fill import ManualFill
from pixiv_sync.operations import OperationGuard
from pixiv_sync.paths import CachePaths
from pixiv_sync.recheck import Recheck
from pixiv_sync.recheck_store import RecheckStore
from pixiv_sync.records import IdRecords
from pixiv_sync.runner import SyncRunner
from pixiv_sync.selection import ArtistSelection
from pixiv_sync.session import PixivSession
from pixiv_sync.status import StatusReport
from pixiv_sync.workspace import TaskWorkspace

from shell.backend.freshness import engine_for
from shell.backend.plugin_base import PluginBase

log = logging.getLogger(__name__)


class PixivSyncPlugin(PluginBase):
    settings_schema: ClassVar[List[Dict[str, Any]]] = const.SETTINGS_SCHEMA

    def __init__(self, manifest, config) -> None:
        super().__init__(manifest, config)
        self._host = None
        self._lock = threading.Lock()          # 保护任务线程启动/取消（OAuth 向导也读它）
        self._task_lock = threading.RLock()    # 保护计数 / ids / failed 集合 / 清单写（可重入）
        self._oauth_verifier: Optional[str] = None
        self.paths = CachePaths(self, self._host_data_root)
        self.guard = OperationGuard(self.paths,
                                    lambda: self.runner.after_external_task(),
                                    lambda: ((n, getattr(self, n, None))
                                             for n in ("recheck", "manual_fill", "gif_batch", "info_fill")))
        self.session = PixivSession(self, self.update_setting)
        self.records = IdRecords(self.paths)
        self.limits = SettingsLimits(self)
        self.workspace = TaskWorkspace(self.paths, self._task_lock)
        self.library = LocalLibrary(self.paths, self.records, self.workspace.db,
                                    lambda: engine_for(self), self._task_lock,
                                    const.FRESHNESS_INCLUDE)
        self.selection = ArtistSelection(self.paths)
        self.labels = DirectoryLabels(self.paths, self.workspace, self._task_lock,
                                      self._get_host)
        self.runner = SyncRunner(self, self.records, self.session, self.workspace,
                                 self.library, self.selection, self._lock, self._task_lock,
                                 self._invalidate_host_derived, self.guard.other_busy,
                                 self.labels.sync)
        self.maintenance = Maintenance(self.records, self.library, self.runner,
                                       lambda: engine_for(self), self.guard.other_busy)
        self.recheck_store = RecheckStore(self.workspace, self._task_lock)
        self.recheck = Recheck(self.session, self.records, self.paths, self.workspace, self.runner,
                               self.library, self.recheck_store,
                               invalidate_host=self._invalidate_host_derived,
                               other_busy=self.guard.other_busy, sync_labels=self.labels.sync)
        self.single = SingleDownload(self.session, self.records, self.paths, self.workspace,
                                     self.runner, self.library, self._invalidate_host_derived,
                                     self._task_lock, self.guard.other_busy,
                                     lambda: bool(self.setting("gif_to_webp", True)),
                                     sync_labels=self.labels.sync)
        self.manual_fill = ManualFill(self.single, self.recheck, self.runner, self.library,
                                      self.guard.other_busy, lock=self._task_lock)
        self.gif_batch = GifBatch(self.session, self.paths, self.workspace, self._task_lock,
                                  self.runner, self.library, self.guard.other_busy,
                                  self._invalidate_host_derived)
        self.info_fill = InfoFill(self.session, self.workspace, self._task_lock,
                                  self.runner, self.library,
                                  other_busy=self.guard.other_busy,
                                  sync_labels=self.labels.sync)
        self.status = StatusReport(self.paths, self.records, self.selection, self.session, self.runner,
                                   self.workspace, self.library, self, self.recheck,
                                   self.manual_fill, self.gif_batch, self.info_fill)

    # ---------- 宿主访问 ----------

    def _get_host(self):
        if self._host is None:
            self._host = self.get_dependency("image-viewer")
            if self._host is None:
                raise RuntimeError("pixiv-sync 需要 image-viewer 插件已加载并声明依赖")
        return self._host

    def _host_data_root(self) -> Path:
        return Path(self._get_host().get_data_root())

    def _invalidate_host_derived(self, reason: str) -> None:
        """通知宿主失效派生数据；宿主未加载或没有该方法时跳过，异常只记 warning。"""
        try:
            invalidate = getattr(self._get_host(), 'invalidate_derived', None)
        except RuntimeError:
            return
        if callable(invalidate):
            try:
                invalidate(reason)
            except Exception as error:
                log.warning('[pixiv-sync] 通知宿主失效派生数据失败: %s', error)

    # ---------- 既有模块与用例按实例取用的成员：短委派，名字不变 ----------

    def _root(self) -> Path:
        return self.paths.root()
    def _ids_file(self) -> Path:
        return self.paths.ids_file()
    def _tasks_file(self) -> Path:
        return self.paths.tasks_file()
    def _artists_file(self) -> Path:
        return self.paths.artists_file()
    def _client(self) -> PixivClient:
        return self.session.client()

    def _db(self):
        """清单库连接（懒建，与任务线程共用同一把锁）。"""
        return self.workspace.db()

    def _load_ids(self) -> Set[int]:
        return self.records.downloaded()
    def _load_selected_artists(self) -> Set[str]:
        return self.selection.selected()
    def _scan_existing_ids(self) -> int:
        return self.library.scan_existing_ids()
    def _max_download(self) -> int:
        return self.limits.max_download()
    def _max_requests(self) -> int:
        return self.limits.max_requests()
    def _workers(self) -> int:
        return self.limits.workers()
    def _scan_workers(self) -> int:
        return self.limits.scan_workers()

    @property
    def _pixiv_client(self) -> Optional[PixivClient]:
        return self.session.cached_client

    @_pixiv_client.setter
    def _pixiv_client(self, value: Optional[PixivClient]) -> None:
        self.session.cached_client = value

    @property
    def _rate_limiter(self):
        return self.session.limiter

    @property
    def _thread(self):
        return self.runner.thread

    @property
    def _cancel_flag(self) -> bool:
        return self.runner.cancel_flag

    @_cancel_flag.setter
    def _cancel_flag(self, value: bool) -> None:
        self.runner.cancel_flag = value

    @property
    def _cancel_event(self):
        """本线程所属任务的取消令牌（供限速等待与客户端中断使用）。"""
        return self.runner.cancel_event

    # ---------- 壳按名调用的钩子：一行委派 ----------

    def get_cache_dir(self) -> Path:
        """缓存目录 = 本插件自己的 `<下载根>/.cache/pixiv-sync`。

        必须覆写：本插件不覆写 `get_data_root()`（根来自 `download_dir` 设置，
        未配置时才回落到宿主数据根），基类默认实现会去读 `config['directories']`，
        而本插件的测试与运行都可能不带 `data_root`。
        """
        return self.paths.cache_dir()

    def freshness_spec(self) -> Dict:
        return self.library.spec()

    def on_load(self) -> None:
        self.labels.sync()
        try:
            self.recheck_store.repair_placeholder_sources()
        except Exception as error:
            log.warning("[pixiv-sync] 来源占位修理失败: %s", error)

    def on_unload(self) -> None:
        self.runner.shutdown()

    def on_settings_changed(self, changed_keys) -> None:
        # 前台操作、同步线程与四类维护任务都会固定下载根；存活期间延迟换根/换客户端。
        busy = self.guard.foreground_busy or self.guard.other_busy() or self.runner.is_active()
        self.runner.apply_settings_changed(changed_keys, busy=busy)
    # ---------- OAuth 向导 ----------

    def start_oauth(self) -> Dict:
        return oauth.start(self)

    def finish_oauth(self, code: str) -> Dict:
        return oauth.finish(self, code)

    # ---------- API 表与扩展声明 ----------

    def register_api(self) -> dict:
        start = self.guard.guard_start
        foreground = self.guard.guard_foreground
        return {
            "get_status": self.status.report,
            "sync_following": start(self.runner.sync_following),
            "rebuild_following": start(self.runner.rebuild_following),
            "sync_bookmarks": start(self.runner.sync_bookmarks),
            "refresh_following_lists": start(self.runner.refresh_following_lists),
            "refresh_bookmarks_lists": start(self.runner.refresh_bookmarks_lists),
            "refresh_downloaded": foreground(self.maintenance.refresh_downloaded),
            "verify_downloaded": start(self.maintenance.verify_downloaded),
            "cancel_verify": self.maintenance.cancel_verify,
            "recheck_sources": start(self.recheck.start),
            "cancel_recheck": self.recheck.cancel,
            "fill_missing_pages": start(self.manual_fill.start),
            "cancel_manual_fill": self.manual_fill.cancel,
            "gif_to_webp_all": start(lambda: self.gif_batch.start("to_webp")),
            "restore_gifs": start(lambda: self.gif_batch.start("to_gif")),
            "cancel_gif_batch": self.gif_batch.cancel,
            "retry_gif_failures": start(self.gif_batch.retry_failed),
            "retry_gif_failure": start(self.gif_batch.retry_one),
            "fill_metadata": start(self.info_fill.start_batch),
            "fill_metadata_one": start(self.info_fill.start_one),
            "cancel_metadata_fill": self.info_fill.cancel,
            "unknown_to_local": foreground(self.info_fill.unknown_to_local),
            "retry_fill_failures": start(self.manual_fill.retry_failed),
            "retry_fill_failure": start(self.manual_fill.retry_one),
            "download_work": foreground(self.single.download_work),
            "retry_failed": start(self.runner.retry_failed),
            "cancel_task": self.runner.cancel_task,
            "open_config": self.selection.open_config,
            "start_oauth": self.start_oauth,
            "finish_oauth": self.finish_oauth,
            "get_settings": self.get_settings,
            "save_settings": self.save_settings,
        }

    def get_extensions(self) -> List[dict]:
        """注册到 image-viewer 左侧栏的扩展入口。"""
        return const.extensions()
