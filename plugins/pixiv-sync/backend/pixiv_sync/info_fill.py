"""信息待补：按 ID 查询 Pixiv 详情补全元数据，并把 unknown 条目归为仅本地记录。

只处理清单里已标为 available 且 title / user_name / tags 缺失的作品，以及
unknown_works 里来源 404 且作者无法确认的条目；不做全量 404 扫描，也不删除本地图片。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from pixiv_mini import PixivCancelled, PixivError

from shell.backend.tasks import BackgroundTask

from .download import all_image_urls
from .info_store import InfoStore

log = logging.getLogger(__name__)

DEFAULT_INTERVAL = 0.4
DEFAULT_COOLDOWN = 60.0
LIST_LIMIT = 100


def _as_int(value: Any) -> Optional[int]:
    try:
        iid = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return iid if iid > 0 else None


def _tags_of(illust: Dict[str, Any]) -> List[str]:
    return [
        str(tag["name"]) for tag in illust.get("tags") or []
        if isinstance(tag, dict) and tag.get("name")
    ]


class InfoFill:
    def __init__(self, session, workspace, lock, runner, library,
                 interval: float = DEFAULT_INTERVAL,
                 cooldown: float = DEFAULT_COOLDOWN,
                 other_busy=None, sync_labels=None) -> None:
        self._session = session
        self._workspace = workspace
        self._runner = runner
        self._library = library
        self._interval = max(0.0, float(interval))
        self._cooldown = max(0.0, float(cooldown))
        self._other_busy = other_busy
        self._sync_labels = sync_labels
        self._store = InfoStore(self._workspace, lock)
        self._task: Optional[BackgroundTask] = None
        self._last_report: Optional[Dict[str, Any]] = None

    # ---------- 状态投影 ----------

    def pending(self) -> List[Dict[str, Any]]:
        try:
            return self._store.metadata_pending()
        except Exception as exc:
            log.warning("[pixiv-sync] 读取待补元数据失败: %s", exc)
            return []

    def unknown(self) -> List[Dict[str, Any]]:
        try:
            return self._store.list_unknown()
        except Exception as exc:
            log.warning("[pixiv-sync] 读取 unknown 条目失败: %s", exc)
            return []

    def pending_summary(self) -> Dict[str, Any]:
        items = self.pending()
        return {
            "count": len(items),
            "items": items[:LIST_LIMIT],
            "truncated": len(items) > LIST_LIMIT,
        }

    def unknown_summary(self) -> Dict[str, Any]:
        items = self.unknown()
        return {
            "count": len(items),
            "items": items[:LIST_LIMIT],
            "truncated": len(items) > LIST_LIMIT,
        }

    def state(self) -> Dict[str, Any]:
        task = self._task.status() if self._task is not None else None
        return {
            "available": True,
            "busy": bool(task and task.get("running")),
            "task": task,
            "last_report": self._last_report,
        }

    # ---------- 控制 ----------

    def start_batch(self) -> Dict[str, Any]:
        return self._start(None, "pixiv-sync-metadata")

    def start_one(self, target: Any) -> Dict[str, Any]:
        iid = _as_int(target)
        if iid is None:
            return {"ok": False, "error": "请输入作品 ID"}
        ids = [row["id"] for row in self.pending() if row["id"] == iid]
        if not ids:
            return {"ok": False, "error": f"作品 {iid} 不在信息待补列表"}
        return self._start(ids, "pixiv-sync-metadata-one")

    def cancel(self) -> Dict[str, Any]:
        if self._task is None or not self._task.status().get("running"):
            return {"ok": False, "error": "当前没有信息补齐任务"}
        self._task.cancel()
        return {"ok": True}

    def unknown_to_local(self, target: Any) -> Dict[str, Any]:
        """人工确认后把 unknown 条目落成 manual/仅本地（lost）行。"""
        iid = _as_int(target)
        if iid is None:
            return {"ok": False, "error": "请输入作品 ID"}
        blocked = self._blocked("再处理 unknown")
        if blocked:
            return {"ok": False, "error": blocked}
        try:
            result = self._store.unknown_to_local(iid)
        except Exception as exc:
            return {"ok": False, "error": f"写入仅本地记录失败: {exc}"}
        if result is None:
            return {"ok": False, "error": f"unknown 条目 {iid} 不存在"}
        return {"ok": True, **result}

    def _blocked(self, suffix: str) -> str:
        if self._task and self._task.status().get("running"):
            return "信息补齐正在进行"
        if self._runner.is_running():
            return f"同步任务进行中，结束后{suffix}"
        if self._other_busy and self._other_busy():
            return f"正在执行其他维护任务，结束后{suffix}"
        try:
            if self._library.state().get("busy"):
                return f"正在校验本地内容，结束后{suffix}"
        except Exception as exc:
            log.warning("[pixiv-sync] 读取本地校验状态失败: %s", exc)
        return ""

    def _start(self, ids: Optional[List[int]], kind: str) -> Dict[str, Any]:
        blocked = self._blocked("再补齐元数据")
        if blocked:
            return {"ok": False, "error": blocked}
        if ids is None:
            ids = [row["id"] for row in self.pending()]
        if not ids:
            return {"ok": False, "error": "没有待补元数据的作品"}
        task = BackgroundTask(kind=kind)
        self._task = task
        task.start(self._run, (list(ids),))
        return {"ok": True, "started": True, **task.status()}

    # ---------- 工作线程 ----------

    def _run(self, task: BackgroundTask, ids: List[int]) -> None:
        counts: Dict[str, int] = {
            "targets": len(ids), "filled": 0, "lost": 0,
            "incomplete": 0, "errors": 0, "remaining": 0,
        }
        self._workspace.begin()
        try:
            with self._session.task_scope() as client:
                try:
                    client.set_stop_event(task.stop_event)
                    self._process(task, counts, ids, client)
                finally:
                    try:
                        client.set_stop_event(None)
                    except Exception as exc:
                        log.warning("[pixiv-sync] 清除取消令牌失败: %s", exc)
        finally:
            try:
                counts["remaining"] = len(self.pending())
            except Exception as exc:
                log.warning("[pixiv-sync] 统计剩余待补元数据失败: %s", exc)
            report = dict(counts)
            self._last_report = report
            task.update(extra=report)
            try:
                if self._sync_labels is not None:
                    try:
                        self._sync_labels()
                    except Exception as exc:
                        log.warning("[pixiv-sync] 同步作者目录显示名失败: %s", exc)
            finally:
                try:
                    self._workspace.finish()
                finally:
                    try:
                        self._runner.after_external_task()
                    except Exception as exc:
                        log.warning("[pixiv-sync] 应用延迟设置重置失败: %s", exc)

    def _process(self, task: BackgroundTask, counts: Dict[str, int],
                 ids: List[int], client) -> None:
        try:
            self._session.authenticate()
        except PixivCancelled:
            return
        except Exception as exc:
            counts["errors"] += len(ids)
            task.add_error(f"Pixiv 登录失败，未补齐元数据: {exc}")
            return
        task.update(total=len(ids), current="准备查询 Pixiv 详情…", extra=dict(counts))
        for idx, iid in enumerate(ids, 1):
            if task.cancelled:
                break
            task.update(current=f"查询作品 {iid}（{idx}/{len(ids)}）")
            try:
                self._session.limiter.wait(task.stop_event)
            except Exception as exc:
                log.warning("[pixiv-sync] 等待限速失败: %s", exc)
            if task.stop_event.is_set():
                break
            if self._interval > 0 and task.stop_event.wait(self._interval):
                break
            try:
                status, illust = self._fetch(client, iid)
            except PixivCancelled:
                break
            if status == 429:
                try:
                    self._session.note_rate_limited(60.0)
                except Exception as exc:
                    log.warning("[pixiv-sync] 记录限流失败: %s", exc)
                task.update(current=f"429 冷却后重试作品 {iid}…")
                if self._cooldown > 0 and task.stop_event.wait(self._cooldown):
                    break
                try:
                    status, illust = self._fetch(client, iid)
                except PixivCancelled:
                    break
            try:
                if status == 200 and isinstance(illust, dict):
                    self._handle_detail(task, counts, iid, illust)
                elif status == 404:
                    try:
                        marked = self._store.mark_lost(iid)
                    except Exception as exc:
                        counts["errors"] += 1
                        task.add_error(f"作品 {iid} 标记来源失效失败: {exc}")
                    else:
                        if marked:
                            counts["lost"] += 1
                        else:
                            counts["errors"] += 1
                            task.add_error(f"作品 {iid} 已不在清单中")
                elif status == 429:
                    counts["errors"] += 1
                    task.add_error(f"作品 {iid} 查询失败: 429")
                    try:
                        self._session.note_rate_limited(60.0)
                    except Exception as exc:
                        log.warning("[pixiv-sync] 记录限流失败: %s", exc)
                    break
                elif status == 200:
                    counts["errors"] += 1
                    task.add_error(f"作品 {iid} 未返回作品详情")
                else:
                    counts["errors"] += 1
                    task.add_error(f"作品 {iid} 查询失败: {status or '网络错误'}")
            except Exception as exc:
                # 单条元数据处理异常不终止整批：记失败后继续下一件。
                counts["errors"] += 1
                task.add_error(f"作品 {iid} 处理失败: {exc}")
            task.update(processed=idx, extra=dict(counts))

    def _fetch(self, client, iid: int) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
        try:
            body = client.illust_detail(iid)
        except PixivCancelled:
            raise
        except PixivError as exc:
            message = str(exc)
            if "HTTP 404" in message:
                return 404, None
            if "HTTP 429" in message:
                return 429, None
            return None, None
        except Exception as exc:
            log.warning("[pixiv-sync] 查询作品 %s 异常: %s", iid, exc)
            return None, None
        illust = body.get("illust") if isinstance(body, dict) else None
        return (200, illust) if isinstance(illust, dict) else (200, None)

    def _handle_detail(self, task: BackgroundTask, counts: Dict[str, int],
                       iid: int, illust: Dict[str, Any]) -> None:
        user = illust.get("user") or {}
        uid = int(user.get("id") or 0)
        uname = str(user.get("name") or "")
        tags = _tags_of(illust)
        urls = all_image_urls(None, illust)
        item = {
            "id": iid,
            "type": str(illust.get("type") or "illust"),
            "title": str(illust.get("title") or ""),
            "page_count": int(illust.get("page_count") or 1),
            "create_date": illust.get("create_date"),
            "user": {"id": uid, "name": uname},
            "urls": urls,
            "tags": tags,
        }
        if uid:
            try:
                self._store.set_author(uid, uname, "active")
            except Exception as exc:
                log.warning("[pixiv-sync] 更新作者 %s 失败: %s", uid, exc)
        try:
            result = self._store.fill_metadata(iid, item)
        except Exception as exc:
            counts["errors"] += 1
            task.add_error(f"作品 {iid} 元数据写入失败: {exc}")
            return
        if result is None:
            counts["errors"] += 1
            task.add_error(f"作品 {iid} 已不在清单中")
            return
        if result["state"] == "lost":
            counts["lost"] += 1
            return
        if result["missing"]:
            counts["incomplete"] += 1
        else:
            counts["filled"] += 1
