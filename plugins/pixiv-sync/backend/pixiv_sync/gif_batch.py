"""GIF 批量转换/回退：重新下载原始 GIF，再转 WebP 或恢复 GIF；失败项可单条重试。"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from pixiv_mini import PixivError

from shell.backend.tasks import BackgroundTask

from . import store
from .gif_convert import convert_gif_to_webp
from .limiter import RateLimitError
from .recheck_store import RecheckStore

log = logging.getLogger(__name__)


def _ext(url: str) -> str:
    return os.path.splitext(urlparse(url).path)[1].lower()


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _is_rate_limited(exc: BaseException) -> bool:
    """限流判据看 HTTP 状态码，避免把作品 ID 里的 429 当成限流。"""
    return isinstance(exc, RateLimitError) or (
        isinstance(exc, PixivError) and "HTTP 429" in str(exc)
    )


class GifBatch:
    def __init__(self, session, paths, workspace, lock, runner, library,
                 other_busy=None, invalidate_host=None) -> None:
        self._session = session
        self._paths = paths
        self._workspace = workspace
        self._lock = lock
        self._runner = runner
        self._library = library
        self._other_busy = other_busy
        self._invalidate_host = invalidate_host
        self._store = RecheckStore(self._workspace, self._lock)
        self._task: Optional[BackgroundTask] = None
        self._last_report: Optional[Dict[str, Any]] = None
        self._failures: Dict[Tuple[int, int, str], Dict[str, Any]] = {}

    # ---------- 控制 ----------

    def start(self, direction: str = "to_webp") -> Dict[str, Any]:
        if direction not in ("to_webp", "to_gif"):
            return {"ok": False, "error": "未知的 GIF 转换方向"}
        return self._begin("all", direction, None)

    def retry_failed(self) -> Dict[str, Any]:
        failures = self.failures()
        if not failures:
            return {"ok": False, "error": "没有可重试的 GIF 失败项"}
        return self._begin("retry_all", None, failures)

    def retry_one(self, target: Any, page: Any = None,
                  direction: Any = None) -> Dict[str, Any]:
        iid = _int_or_none(target)
        if iid is None or iid <= 0:
            return {"ok": False, "error": "请输入作品 ID"}
        page_num = _int_or_none(page) if page is not None else None
        if page is not None and (page_num is None or page_num < 0):
            return {"ok": False, "error": "页码无效"}
        wanted_direction = str(direction or "")
        match = None
        for failure in self.failures():
            if failure["id"] != iid:
                continue
            if page_num is not None and failure["page"] != page_num:
                continue
            if wanted_direction and failure["direction"] != wanted_direction:
                continue
            match = failure
            break
        if match is None:
            return {"ok": False, "error": f"没有作品 {iid} 的 GIF 失败记录"}
        return self._begin("retry_one", match["direction"], [match])

    def _begin(self, mode: str, direction: Optional[str],
               failure_items: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
        if self._task and self._task.status().get("running"):
            return {"ok": False, "error": "GIF 批量任务正在进行"}
        if self._runner.is_running():
            return {"ok": False, "error": "同步任务进行中，结束后再处理 GIF"}
        if self._other_busy and self._other_busy():
            return {"ok": False, "error": "正在执行其他维护任务，结束后再处理 GIF"}
        try:
            if self._library.state().get("busy"):
                return {"ok": False, "error": "正在校验本地内容，结束后再处理 GIF"}
        except Exception as exc:
            log.warning("[pixiv-sync] 读取本地校验状态失败: %s", exc)
        if mode == "all":
            kind = f"pixiv-sync-gif-{direction}"
            worker_direction: Optional[str] = direction
        else:
            kind = "pixiv-sync-gif-retry" if mode == "retry_all" else f"pixiv-sync-gif-{direction}"
            worker_direction = direction
        task = BackgroundTask(kind=kind)
        self._task = task
        task.start(self._run, (mode, worker_direction, failure_items))
        return {"ok": True, "started": True, **task.status()}

    def cancel(self) -> Dict[str, Any]:
        if self._task is None or not self._task.status().get("running"):
            return {"ok": False, "error": "当前没有 GIF 批量任务"}
        self._task.cancel()
        return {"ok": True}

    def failures(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(item) for _key, item in sorted(self._failures.items())]

    def state(self) -> Dict[str, Any]:
        task = self._task.status() if self._task is not None else None
        failures = self.failures()
        return {
            "available": True,
            "busy": bool(task and task.get("running")),
            "task": task,
            "last_report": self._last_report,
            "failures": failures,
            "failure_count": len(failures),
        }

    # ---------- 候选 ----------

    def _scan(self, root: Path) -> Dict[int, Dict[int, Path]]:
        local: Dict[int, Dict[int, Path]] = {}
        if not root.exists():
            return local
        for current, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                match = store.ID_NAME_RE.match(name)
                if not match:
                    continue
                iid = int(match.group(1))
                page = int(match.group(2) or 0)
                local.setdefault(iid, {})[page] = Path(current) / name
        return local

    def _candidates(self, direction: str) -> List[tuple]:
        root = self._paths.pixiv_root()
        local = self._scan(root)
        works = self._store.list_works()
        out: List[tuple] = []
        for iid, row in works.items():
            if str(row.get("source_state") or "") != "available":
                continue
            # 动图（ugoira）的本地文件是动画 WebP，不是 GIF 上传件；来源 URL 若碰巧
            # 以 .gif 结尾也不能按普通 GIF 转/回退。
            if str(row.get("type") or "").lower() == "ugoira":
                continue
            urls = row.get("urls") or []
            pages = local.get(iid) or {}
            for index, url in enumerate(urls):
                if _ext(url) != ".gif":
                    continue
                path = pages.get(index)
                if path is None:
                    continue
                target = self._target(path, direction)
                if target is None:
                    continue
                out.append((iid, index, url, path, target, direction))
        return out

    @staticmethod
    def _target(path: Path, direction: str) -> Optional[Path]:
        if direction == "to_webp" and path.suffix.lower() == ".gif":
            return path.with_suffix(".webp")
        if direction == "to_gif" and path.suffix.lower() == ".webp":
            return path.with_suffix(".gif")
        return None

    def _retry_candidates(self, failures: List[Dict[str, Any]]) -> List[tuple]:
        local = self._scan(self._paths.pixiv_root())
        out: List[tuple] = []
        for failure in failures:
            item = self._retry_candidate(failure, local)
            if item is not None:
                out.append(item)
        return out

    def _retry_candidate(self, failure: Dict[str, Any],
                         local: Dict[int, Dict[int, Path]]) -> Optional[tuple]:
        try:
            iid = int(failure["id"])
            page = int(failure.get("page") or 0)
        except (KeyError, TypeError, ValueError):
            return None
        direction = str(failure.get("direction") or "")
        url = str(failure.get("url") or "")
        if direction not in ("to_webp", "to_gif") or _ext(url) != ".gif":
            return None
        path = (local.get(iid) or {}).get(page)
        if path is None:
            return None
        target = self._target(path, direction)
        if target is None:
            return None
        return (iid, page, url, path, target, direction)

    # ---------- 下载与处理 ----------

    def _download(self, task: BackgroundTask, client, url: str, tmp: Path) -> Path:
        if self._session.limiter:
            self._session.limiter.wait(task.stop_event)
        if task.cancelled:
            raise RuntimeError("已取消")
        name = Path(urlparse(url).path).name or "source.gif"
        client.download(url, path=str(tmp), name=name, replace=True)
        return tmp / name

    def _run(self, task: BackgroundTask, mode: str, direction: Optional[str],
             failure_items: Optional[List[Dict[str, Any]]]) -> None:
        counts: Dict[str, Any] = {
            "targets": 0, "completed": 0, "failed": 0, "skipped": 0,
            "direction": direction or "retry", "mode": mode,
        }
        dirty = False
        self._workspace.begin()
        try:
            # 任务级 client 与取消令牌覆盖整趟；致命失败直接抛出，让 BackgroundTask
            # 标 success=false（错误经 task.errors 出去），不被这里吞掉。
            with self._session.task_scope() as client:
                client.set_stop_event(task.stop_event)
                try:
                    if mode == "all":
                        assert direction is not None
                        candidates = self._candidates(direction)
                    else:
                        items = list(failure_items or [])
                        candidates = self._retry_candidates(items)
                        counts["skipped"] = max(0, len(items) - len(candidates))
                    candidate_keys = {(c[0], c[1], c[5]) for c in candidates}
                    counts["targets"] = len(candidates)
                    if mode != "all":
                        dirs = {c[5] for c in candidates}
                        counts["direction"] = dirs.pop() if len(dirs) == 1 else "retry"
                    task.update(total=len(candidates), current="准备处理 GIF…", extra=dict(counts))
                    if candidates:
                        try:
                            self._session.authenticate()
                        except Exception as exc:
                            if _is_rate_limited(exc):
                                self._session.note_rate_limited()
                            raise
                        for index, (iid, page, url, local_file, target, item_direction) in enumerate(candidates, 1):
                            if task.cancelled:
                                break
                            task.update(current=f"处理作品 {iid} 第 {page + 1} 页（{index}/{len(candidates)}）")
                            tmp = Path(tempfile.mkdtemp(prefix=".pixiv-sync-gif-", dir=str(local_file.parent)))
                            key = (iid, page, item_direction)
                            try:
                                source = self._download(task, client, url, tmp)
                                if item_direction == "to_webp":
                                    if not convert_gif_to_webp(source, target):
                                        raise RuntimeError("GIF 转 WebP 失败")
                                    try:
                                        local_file.unlink(missing_ok=True)
                                    except OSError as exc:
                                        log.warning(f"[pixiv-sync] 删除旧 GIF 失败 {local_file}: {exc}")
                                else:
                                    os.replace(source, target)
                                    local_file.unlink(missing_ok=True)
                                counts["completed"] += 1
                                dirty = True
                                with self._lock:
                                    self._failures.pop(key, None)
                            except Exception as exc:
                                if task.cancelled or task.stop_event.is_set():
                                    break
                                counts["failed"] += 1
                                reason = str(exc) or "GIF 批量处理失败"
                                task.add_error(f"{iid} 第 {page + 1} 页: {exc}")
                                with self._lock:
                                    self._failures[key] = {
                                        "id": iid, "page": page, "url": url,
                                        "reason": reason, "direction": item_direction,
                                    }
                                if _is_rate_limited(exc):
                                    self._session.note_rate_limited()
                                    task.add_error("触发 Pixiv 限流（429），已停止 GIF 批量")
                                    break
                            finally:
                                shutil.rmtree(tmp, ignore_errors=True)
                            task.update(processed=index, extra=dict(counts))
                    if mode == "all":
                        with self._lock:
                            stale = [
                                key for key in self._failures
                                if key[2] == direction and key not in candidate_keys
                            ]
                            for key in stale:
                                self._failures.pop(key, None)
                finally:
                    try:
                        client.set_stop_event(None)
                    except Exception:
                        pass
        finally:
            report = dict(counts)
            self._last_report = report
            try:
                task.update(extra=report)
            finally:
                self._workspace.finish()
                try:
                    # 宿主失效通知整批只发一次（与同步任务收尾同口径）。
                    if dirty and self._invalidate_host is not None:
                        self._invalidate_host("pixiv-sync:gif-batch")
                except Exception as error:
                    log.warning(f"[pixiv-sync] 通知宿主失效派生数据失败: {error}")
                finally:
                    self._runner.after_external_task()
