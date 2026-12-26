"""补齐手动作品的缺页：只遍历 manual/available/done=0 的作品；失败项可重试。"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List, Optional

from shell.backend.tasks import BackgroundTask

log = logging.getLogger(__name__)


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


class ManualFill:
    def __init__(self, single, recheck, runner, library, other_busy=None,
                 lock: Optional[Any] = None) -> None:
        self._single = single
        self._recheck = recheck
        self._runner = runner
        self._library = library
        self._other_busy = other_busy
        # 失败项在 worker 线程写、状态轮询线程读：未注入锁时自建一把。
        self._lock = lock if lock is not None else threading.RLock()
        self._task: Optional[BackgroundTask] = None
        self._last_report: Optional[Dict[str, Any]] = None
        self._failures: Dict[int, Dict[str, Any]] = {}

    def start(self) -> Dict[str, Any]:
        return self._start(None, "pixiv-sync-fill")

    def retry_failed(self) -> Dict[str, Any]:
        with self._lock:
            ids = sorted(self._failures)
        if not ids:
            return {"ok": False, "error": "没有可重试的补齐缺页失败项"}
        return self._start(ids, "pixiv-sync-fill-retry")

    def retry_one(self, target: Any) -> Dict[str, Any]:
        iid = _int_or_none(target)
        if iid is None or iid <= 0:
            return {"ok": False, "error": "请输入作品 ID"}
        with self._lock:
            known = iid in self._failures
        if not known:
            return {"ok": False, "error": f"没有作品 {iid} 的补齐缺页失败记录"}
        return self._start([iid], "pixiv-sync-fill-retry")

    def _start(self, ids: Optional[List[int]], kind: str) -> Dict[str, Any]:
        if self._task and self._task.status().get("running"):
            return {"ok": False, "error": "补齐缺页正在进行"}
        if self._runner.is_running():
            return {"ok": False, "error": "同步任务进行中，结束后再补齐缺页"}
        if self._recheck is not None and self._recheck.state().get("busy"):
            return {"ok": False, "error": "正在重校验来源，结束后再补齐缺页"}
        if self._other_busy and self._other_busy():
            return {"ok": False, "error": "正在执行其他维护任务，结束后再补齐缺页"}
        try:
            if self._library.state().get("busy"):
                return {"ok": False, "error": "正在校验本地内容，结束后再补齐缺页"}
        except Exception as exc:
            log.warning("[pixiv-sync] 读取本地校验状态失败: %s", exc)
        task = BackgroundTask(kind=kind)
        self._task = task
        task.start(self._run, (ids,))
        return {"ok": True, "started": True, **task.status()}

    def cancel(self) -> Dict[str, Any]:
        if self._task is None or not self._task.status().get("running"):
            return {"ok": False, "error": "当前没有补齐缺页任务"}
        self._task.cancel()
        return {"ok": True}

    def failures(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(self._failures[key]) for key in sorted(self._failures)]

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

    def _run(self, task: BackgroundTask, ids: Optional[List[int]]) -> None:
        counts: Dict[str, Any] = {"targets": 0, "completed": 0, "errors": 0, "skipped": 0}
        full_run = ids is None
        try:
            # 根固定与任务级 client（含取消令牌）覆盖整趟补齐，逐件下载嵌套复用。
            with self._single.root_scope(), self._single.task_scope(task.stop_event):
                if ids is None:
                    target_ids = [int(iid) for iid in self._single.incomplete_manual_ids()]
                else:
                    valid = {int(iid) for iid in self._single.incomplete_manual_ids()}
                    target_ids = []
                    stale: List[int] = []
                    for raw in ids:
                        iid = int(raw)
                        if iid in valid:
                            target_ids.append(iid)
                        else:
                            stale.append(iid)
                    if stale:
                        # 失败项已不满足 manual/available/done=0：跳过并清除，不计完成。
                        with self._lock:
                            for iid in stale:
                                self._failures.pop(iid, None)
                        counts["skipped"] += len(stale)
                counts["targets"] = len(target_ids)
                task.update(total=len(target_ids), current="准备补齐手动缺页…")
                for index, iid in enumerate(target_ids, 1):
                    if task.cancelled:
                        break
                    task.update(current=f"补齐作品 {iid}（{index}/{len(target_ids)}）")
                    result = self._single.download_work(str(iid), False, _internal=True)
                    if result.get("ok"):
                        counts["completed"] += 1
                        with self._lock:
                            self._failures.pop(int(iid), None)
                    else:
                        reason = result.get("error") or "下载失败"
                        counts["errors"] += 1
                        task.add_error(f"{iid}: {reason}")
                        with self._lock:
                            self._failures[int(iid)] = {"id": int(iid), "reason": str(reason)}
                    task.update(processed=index, extra=dict(counts))
                if full_run:
                    keep = {int(iid) for iid in target_ids}
                    with self._lock:
                        stale_keys = [key for key in self._failures if key not in keep]
                        for key in stale_keys:
                            self._failures.pop(key, None)
        finally:
            try:
                counts["remaining"] = len(self._single.incomplete_manual_ids())
            except Exception as exc:
                log.warning("[pixiv-sync] 统计剩余缺页失败: %s", exc)
            report = dict(counts)
            self._last_report = report
            task.update(extra=report)
            self._runner.after_external_task()
