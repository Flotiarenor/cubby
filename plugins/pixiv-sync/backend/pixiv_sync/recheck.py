"""完整重校验：本地盘点、来源补录、目录校正、unavailable/unknown 归类；在线支持取消与 429 重试。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from pixiv_mini import PixivCancelled, PixivError

from shell.backend.tasks import BackgroundTask

from . import recheck_folders, recheck_scan, store
from .download import all_image_urls

log = logging.getLogger(__name__)

# 150 次/分钟（用户经验值）比默认 3/s 更保守；再叠加请求本身耗时。
DEFAULT_INTERVAL = 0.4
# 429 冷却等待（秒）：单次 429 先冷却再重试同一件。常量便于测试替换。
COOLDOWN_SECONDS = 60.0


class Recheck:
    def __init__(self, session, records, paths, workspace, runner, library,
                 store, interval: float = DEFAULT_INTERVAL, invalidate_host=None,
                 other_busy=None, sync_labels=None) -> None:
        self._session = session
        self._records = records
        self._paths = paths
        self._workspace = workspace
        self._runner = runner
        self._library = library
        self._store = store
        self._interval = max(0.0, float(interval))
        self._invalidate_host = invalidate_host
        self._other_busy = other_busy
        self._sync_labels = sync_labels
        self._task: Optional[BackgroundTask] = None
        self._last_report: Optional[Dict[str, Any]] = None

    # ---------- 控制 ----------

    def manual_counts(self) -> Dict[str, int]:
        try:
            return self._store.manual_counts()
        except Exception:
            return {"available_total": 0, "available_done": 0, "lost_total": 0}
    def start(self) -> Dict[str, Any]:
        if self._task and self._task.status().get("running"):
            return {"ok": False, "error": "重校验正在进行"}
        if self._runner.is_running():
            return {"ok": False, "error": "同步任务进行中，结束后再重校验"}
        if self._other_busy and self._other_busy():
            return {"ok": False, "error": "正在执行其他维护任务，结束后再重校验"}
        try:
            if self._library.state().get("busy"):
                return {"ok": False, "error": "正在校验本地内容，结束后再重校验"}
        except Exception:
            pass
        task = BackgroundTask(kind="pixiv-sync-recheck")
        self._task = task
        task.start(self._run)
        return {"ok": True, "started": True, **task.status()}
    def cancel(self) -> Dict[str, Any]:
        if self._task is None or not self._task.status().get("running"):
            return {"ok": False, "error": "当前没有重校验任务"}
        self._task.cancel()
        return {"ok": True}
    def state(self) -> Dict[str, Any]:
        task = self._task.status() if self._task is not None else None
        return {
            "available": True,
            "busy": bool(task and task.get("running")),
            "task": task,
            "last_report": self._last_report,
        }

    # ---------- 工作线程 ----------

    def _run(self, task: BackgroundTask) -> None:
        with self._session.task_scope() as client:
            self._workspace.begin()
            try:
                self._set_client_stop_event(client, task.stop_event)
                try:
                    self._run_body(task)
                finally:
                    self._set_client_stop_event(client, None)
            finally:
                self._workspace.finish()
                try:
                    self._runner.after_external_task()
                except Exception as e:
                    log.warning(f"[pixiv-sync] 重校验收尾应用延迟设置失败: {e}")

    @staticmethod
    def _set_client_stop_event(client: Any, event: Any) -> None:
        """把任务取消令牌挂到任务 client；测试注入的假客户端可能没有该能力。"""
        setter = getattr(client, "set_stop_event", None)
        if not callable(setter):
            return
        try:
            setter(event)
        except Exception as e:
            log.warning(f"[pixiv-sync] 设置客户端取消令牌失败: {e}")

    def _run_body(self, task: BackgroundTask) -> None:
        counts = {
            "targets": 0, "imported": 0, "local_confirmed": 0, "incomplete": 0,
            "unavailable": 0, "unknown": 0, "old_ugoira": 0,
            "placeholders_removed": 0, "errors": 0,
        }
        renames: List[Tuple[str, str]] = []
        try:
            self._run_inner(task, counts, renames)
        finally:
            report = dict(counts)
            self._last_report = report
            task.update(extra=report)
            try:
                self._records.save_downloaded()
            except Exception as e:
                log.warning(f"[pixiv-sync] 重校验保存去重记录失败: {e}")
            if self._sync_labels is not None:
                self._sync_labels(renames)

    def _run_inner(self, task: BackgroundTask, counts: Dict[str, int], renames: List[Tuple[str, str]]) -> None:
        pixiv_root = self._paths.pixiv_root()
        task.update(current="扫描本地图片…")
        local, _local_pages, real_paths, placeholder_paths = recheck_scan.scan_local(
            pixiv_root, self._is_placeholder)
        works = self._store.list_works()
        downloaded = self._records.downloaded()
        aliases = self._store.author_aliases()
        authors = self._store.authors()
        artist_names = recheck_scan.artists_by_name(self._paths.artists_file())
        dir_authors = recheck_scan.dir_authors(local, works, pixiv_root)

        # 旧 ugoira 预览 GIF：移出去重、重置 done，等下一次同步重下 WebP。
        old_ugoira: Set[int] = set()
        for iid, row in works.items():
            if str(row.get("type") or "").lower() != "ugoira":
                continue
            paths = local.get(iid, [])
            if any(p.suffix.lower() == ".gif" for p in paths) and not any(
                    p.suffix.lower() == ".webp" for p in paths):
                old_ugoira.add(iid)
        if old_ugoira:
            for iid in old_ugoira:
                downloaded.discard(iid)
            try:
                self._workspace.db().reset_done_ids(old_ugoira)
            except Exception as e:
                task.add_error(f"重置旧 ugoira done 失败: {e}")
            counts["old_ugoira"] = len(old_ugoira)

        targets: List[Tuple[int, str, List[Path], Optional[Dict[str, Any]]]] = []
        for iid in sorted(local):
            paths = local[iid]
            real = real_paths.get(iid, [])
            ph = placeholder_paths.get(iid, [])
            row = works.get(iid)
            if paths and not real and ph:
                targets.append((iid, "placeholder", ph, row))
            elif row is None and real:
                targets.append((iid, "local_only", real, None))
        counts["targets"] = len(targets)
        task.update(total=len(targets), current="准备查询 Pixiv 详情…", extra=dict(counts))

        if targets and not task.cancelled:
            try:
                self._session.authenticate()
            except PixivCancelled:
                return
            except PixivError as e:
                counts["errors"] += len(targets)
                task.add_error(f"Pixiv 登录失败，未处理在线目标: {e}")
                return
            client = self._session.client()
            for idx, (iid, kind, paths, row) in enumerate(targets, 1):
                if task.cancelled:
                    break
                task.update(current=f"查询作品 {iid}（{idx}/{len(targets)}）")
                try:
                    self._session.limiter.wait(task.stop_event)
                except Exception:
                    pass
                if task.stop_event.is_set():
                    break
                if self._interval > 0 and task.stop_event.wait(self._interval):
                    break
                try:
                    status, illust = self._fetch(client, iid)
                except PixivCancelled:
                    break
                if status == 429:
                    # 单次 429 先冷却再重试同一件；重试仍 429 才收工，已入库的
                    # 作品留在 DB，下一轮不会再次查询。
                    try:
                        self._session.note_rate_limited(COOLDOWN_SECONDS)
                    except Exception:
                        pass
                    task.update(current=(
                        f"429 冷却 {int(COOLDOWN_SECONDS)} 秒后重试作品 {iid}…"
                    ))
                    if task.stop_event.wait(COOLDOWN_SECONDS):
                        break
                    try:
                        status, illust = self._fetch(client, iid)
                    except PixivCancelled:
                        break
                if status == 200 and isinstance(illust, dict):
                    if kind == "placeholder":
                        self._handle_placeholder(task, counts, iid, paths, row, illust, "placeholder")
                    else:
                        self._handle_available(task, counts, iid, paths, illust)
                elif status == 404:
                    if kind == "placeholder":
                        self._handle_placeholder(task, counts, iid, paths, row, None, "placeholder_404")
                    else:
                        self._handle_lost(task, counts, iid, paths, aliases, authors,
                                          artist_names, dir_authors)
                else:
                    counts["errors"] += 1
                    task.add_error(f"作品 {iid} 查询失败: {status or '网络错误'}")
                    if status == 429:
                        try:
                            self._session.note_rate_limited(COOLDOWN_SECONDS)
                        except Exception:
                            pass
                        break
                task.update(processed=idx, extra=dict(counts))

        recheck_folders.reconcile_available_folders(
            pixiv_root, self._paths.artists_file(), self._store.list_works(),
            local,
            invalidate_host=self._invalidate_host,
            on_rename=lambda old, new: renames.append((old, new)),
            authors=self._store.authors())

    # ---------- 本地扫描 ----------

    _is_placeholder = staticmethod(recheck_scan.is_placeholder)

    # ---------- 在线结果处理 ----------

    def _fetch(self, client, iid: int) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
        try:
            body = client.illust_detail(iid)
        except PixivCancelled:
            raise
        except PixivError as e:
            msg = str(e)
            if "HTTP 404" in msg:
                return 404, None
            if "HTTP 429" in msg:
                return 429, None
            return None, None
        except Exception as e:
            log.warning(f"[pixiv-sync] 重校验查询 {iid} 异常: {e}")
            return None, None
        illust = body.get("illust") if isinstance(body, dict) else None
        return (200, illust) if isinstance(illust, dict) else (200, None)

    def _handle_available(self, task, counts, iid, paths, illust) -> None:
        user = illust.get("user") or {}
        uid = int(user.get("id") or 0)
        uname = str(user.get("name") or "")
        if uid:
            self._store.set_author(uid, uname, "active")
        tags = []
        for tag in illust.get("tags") or []:
            if isinstance(tag, dict) and tag.get("name"):
                tags.append(str(tag["name"]))
        urls = all_image_urls(None, illust)
        work_type = str(illust.get("type") or "illust")
        gif_only = (
            any(p.suffix.lower() == ".gif" for p in paths)
            and not any(p.suffix.lower() == ".webp" for p in paths)
        )
        if work_type.lower() == "ugoira" and gif_only:
            # 无清单行的本地旧 ugoira 预览 GIF：移出去重，按缺页的 manual 记录重新
            # 入队，由「补齐缺页」重下 WebP。
            self._records.downloaded().discard(iid)
            item = {
                "id": iid,
                "type": work_type,
                "title": str(illust.get("title") or ""),
                "page_count": 1,
                "create_date": illust.get("create_date"),
                "user": {"id": uid, "name": uname},
                "urls": urls,
                "tags": tags,
                "done": False,
            }
            self._store.upsert_work("manual", item, "available")
            self._count_imported(counts, iid)
            counts["old_ugoira"] += 1
            return
        local_pages = sorted({
            int(m.group(2) or 0) for path in paths
            for m in [store.ID_NAME_RE.match(path.name)] if m
        })
        page_count = max(int(illust.get("page_count") or 1), (max(local_pages) + 1) if local_pages else 1)
        expected = store.expected_pages(work_type, page_count)
        done = len(local_pages) >= expected
        item = {
            "id": iid,
            "type": work_type,
            "title": str(illust.get("title") or ""),
            "page_count": page_count,
            "create_date": illust.get("create_date"),
            "user": {"id": uid, "name": uname},
            "urls": urls,
            "tags": tags,
            "done": done,
        }
        self._store.upsert_work("manual", item, "available")
        self._count_imported(counts, iid)

    def _count_imported(self, counts: Dict[str, int], iid: int) -> None:
        """按 upsert 后的实际行状态计数：只有 available 才算补来源，未完成才算缺页。"""
        row = self._store.get_work(iid)
        if not row or row.get("source_state") != "available":
            return
        counts["imported"] += 1
        if not row.get("done"):
            counts["incomplete"] += 1

    def _handle_lost(self, task, counts, iid, paths, aliases, authors,
                     artist_names, dir_authors) -> None:
        directory = recheck_scan.top_dir(paths[0], self._paths.pixiv_root())
        uid, uname, _state = self._store.resolve_author(directory, aliases, authors,
                                                        artist_names, dir_authors)
        if not uid:
            self._store.add_unknown(iid, "source_lost_author_unknown")
            counts["unknown"] += 1
            return
        local_pages = sorted({
            int(m.group(2) or 0) for path in paths
            for m in [store.ID_NAME_RE.match(path.name)] if m
        })
        page_count = (max(local_pages) + 1) if local_pages else 1
        item = {
            "id": iid, "type": "illust", "title": "", "page_count": page_count,
            "create_date": None, "user": {"id": uid, "name": uname},
            "urls": [], "tags": [], "done": True,
        }
        self._store.upsert_work("manual", item, "lost")
        counts["local_confirmed"] += 1

    def _handle_placeholder(self, task, counts, iid, paths, row, illust,
                            reason: str) -> None:
        removed = 0
        for path in paths:
            try:
                path.unlink()
                removed += 1
            except OSError as e:
                task.add_error(f"删除占位图失败 {path}: {e}")
        if removed != len(paths):
            counts["errors"] += 1
            return
        downloaded = self._records.downloaded()
        downloaded.discard(iid)
        failed = self._records.failed()
        if iid in failed:
            failed.discard(iid)
            self._records.save_failed()
        row_data = row or {}
        user = (illust or {}).get("user") or {}
        uid = int(user.get("id") or 0) or int(row_data.get("user_id") or 0)
        uname = str(user.get("name") or "") or str(row_data.get("user_name") or "")
        title = str((illust or {}).get("title") or "") or str(row_data.get("title") or "")
        source_url = ""
        if row:
            source_url = next((str(u) for u in row.get("urls") or [] if u), "")
            try:
                self._store.delete_work(iid)
            except Exception as e:
                task.add_error(f"清理占位作品 {iid} 的 works 行失败: {e}")
                counts["errors"] += 1
                return
        self._store.add_unavailable(
            iid, reason, user_id=uid, user_name=uname, title=title,
            source_url=source_url,
        )
        counts["unavailable"] += 1
        counts["placeholders_removed"] += removed
        try:
            self._records.save_downloaded()
        except Exception as e:
            task.add_error(f"保存去重记录失败: {e}")
