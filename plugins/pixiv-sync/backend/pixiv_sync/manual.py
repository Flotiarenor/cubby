"""单张作品：按作品 ID/链接下载或覆盖，独立于关注/收藏清单。

两种入口共用同一套落盘规则（画师目录、多图子目录、原图优先、ugoira 转 WebP），
但不写 pending 清单，也不占用同步任务的去重集合语义之外的状态：

- 新作品下载成功后并入 `downloaded_ids.json`，并从 `failed_ids.json` 移除；
- 成功后把来源写入 `works.db`：已有 following/bookmarks 记录沿用原分支补来源；
  库中不存在时插入 `manual` 行（类型、标题、画师、页数、标签、原始 URL、done=1）；
- 已有文件默认跳过；勾选覆盖时先下载到同目录临时文件，成功后再替换，失败保留旧文件；
- ugoira 成功后顺带删除同目录遗留的 `{id}.gif`（旧版保存的预览图），避免同一作品
  在相册里同时出现 GIF 与 WebP。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

from pixiv_mini import PixivError

from . import artist as artist_mod
from . import ugoira as ugoira_mod
from .download import all_image_urls
from .gif_convert import convert_downloaded_gif
from .limiter import RateLimitError
from .local_pages import (
    as_int,
    normalize_root_pages,
    page_files,
    remove_legacy_gif,
    safe_ext,
)
from .recheck_store import RecheckStore

log = logging.getLogger(__name__)

_ARTWORK_PATH_RE = re.compile(r"/(?:artworks|illust|i)/(\d+)(?:\D|$)")
_ARTWORK_QUERY_RE = re.compile(r"[?&]illust_id=(\d+)")


def parse_work_input(value: Any) -> Optional[int]:
    """从作品 ID 或 pixiv 链接中提取正整数作品 id；无法识别返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        iid = int(text)
        return iid if iid > 0 else None
    if "://" in text:
        host = (urlparse(text).hostname or "").lower()
        if host != "pixiv.net" and not host.endswith(".pixiv.net"):
            return None
    for pattern in (_ARTWORK_PATH_RE, _ARTWORK_QUERY_RE):
        match = pattern.search(text)
        if match:
            iid = int(match.group(1))
            return iid if iid > 0 else None
    return None


class SingleDownload:
    """单张作品下载/覆盖组件（面板「单张作品」与后续工具共用）。"""

    def __init__(self, session, records, paths, workspace, runner, library,
                 notify_host: Callable[[str], None], lock, other_busy=None,
                 gif_to_webp: Optional[Callable[[], bool]] = None,
                 sync_labels: Optional[Callable[..., Any]] = None) -> None:
        self._session = session
        self._records = records
        self._paths = paths
        self._workspace = workspace
        self._runner = runner
        self._library = library
        self._notify_host = notify_host
        self._lock = lock
        self._other_busy = other_busy
        self._gif_to_webp = gif_to_webp or (lambda: True)
        self._sync_labels = sync_labels
        self._store = RecheckStore(self._workspace, self._lock)

    # ---------- 作用域 ----------

    @contextmanager
    def task_scope(self, stop_event: Optional[threading.Event] = None) -> Iterator[Any]:
        """任务级 client 作用域；嵌套调用复用上层 client，可挂任务取消令牌。"""
        with self._session.task_scope() as client:
            if stop_event is not None:
                client.set_stop_event(stop_event)
            try:
                yield client
            finally:
                if stop_event is not None:
                    try:
                        client.set_stop_event(None)
                    except Exception as error:
                        log.warning(f"[pixiv-sync] 清理任务取消令牌失败: {error}")

    @contextmanager
    def root_scope(self) -> Iterator[None]:
        """固定下载根（深度计数）；退出后交 runner 应用运行期间延迟的设置重置。"""
        self._workspace.begin()
        try:
            yield
        finally:
            self._workspace.finish()
            self._runner.after_external_task()

    # ---------- 入口 ----------

    def download_work(self, target: Any = "", overwrite: bool = False,
                      _internal: bool = False) -> Dict[str, Any]:
        """下载或覆盖一件作品；返回可 JSON 序列化的结果。"""
        iid = parse_work_input(target)
        if iid is None:
            return {"ok": False, "error": "请输入 Pixiv 作品 ID 或作品链接"}
        if not _internal:
            if self._runner.is_running():
                return {"ok": False, "error": "同步任务进行中，结束后再下载单张作品"}
            if self._other_busy and self._other_busy():
                return {"ok": False, "error": "正在执行其他维护任务，结束后再下载单张作品"}
            try:
                if self._library.state().get("busy"):
                    return {"ok": False, "error": "正在校验本地内容，结束后再下载单张作品"}
            except Exception as e:  # 索引状态不可用时不能连下载也挡掉
                log.warning(f"[pixiv-sync] 读取本地校验状态失败: {e}")
        if isinstance(overwrite, str):
            overwrite = overwrite.strip().lower() in {"1", "true", "yes", "on"}
        overwrite = bool(overwrite)
        renames: List[Tuple[str, str]] = []

        try:
            self._workspace.begin()
            try:
                try:
                    with self.task_scope() as client:
                        self._session.authenticate()
                        self._session.limiter.wait()
                        detail = client.illust_detail(iid)
                        illust = detail.get("illust") if isinstance(detail, dict) else None
                        if not isinstance(illust, dict):
                            return {"ok": False, "error": "Pixiv 未返回作品详情"}
                        if str(illust.get("type") or "").lower() == "ugoira":
                            return self._download_ugoira(client, iid, illust, overwrite, renames)
                        return self._download_illust(client, iid, illust, overwrite, renames)
                except RateLimitError:
                    self._session.note_rate_limited()
                    return {"ok": False,
                            "error": "触发 Pixiv 限流（429），已记录冷却，请稍后再试"}
                except PixivError as e:
                    message = str(e)
                    if "HTTP 429" in message:
                        self._session.note_rate_limited()
                        return {"ok": False,
                                "error": "触发 Pixiv 限流（429），已记录冷却，请稍后再试"}
                    if "HTTP 404" in message:
                        return {"ok": False,
                                "error": f"作品 {iid} 不存在或已删除（HTTP 404）"}
                    return {"ok": False, "error": message}
                except Exception as e:
                    log.error(f"[pixiv-sync] 单张下载 {iid} 异常: {type(e).__name__}: {e}")
                    return {"ok": False, "error": f"下载失败: {e}"}
                finally:
                    # 目录改名发生在 `_artist_dir` 里（可能早于下载失败），映射与相册配置的
                    # 迁移在 finally 做，失败路径上的目录改名也能同步到宿主；标签同步失败
                    # 不能让已经落盘/已经改名的结果报错。
                    if self._sync_labels is not None:
                        try:
                            self._sync_labels(renames)
                        except Exception as error:
                            log.warning(f"[pixiv-sync] 同步作者目录显示名失败: {error}")
            finally:
                self._workspace.finish()
        finally:
            self._runner.after_external_task()

    def incomplete_manual_ids(self) -> List[int]:
        """来源可用但本地缺页的 manual 作品，供补齐任务按作品遍历。"""
        return [
            iid for iid, row in self._store.list_works().items()
            if row["kind"] == "manual" and row["source_state"] == "available"
            and not row["done"]
        ]

    # ---------- 普通作品 ----------

    def _download_illust(self, client, iid: int, illust: Dict[str, Any],
                         overwrite: bool,
                         renames: Optional[List[Tuple[str, str]]] = None) -> Dict[str, Any]:
        urls = all_image_urls(None, illust)
        if not urls:
            return {"ok": False, "error": f"作品 {iid} 没有可下载的图片地址"}
        sub = self._artist_dir(illust, renames)
        if len(urls) > 1:
            normalize_root_pages(sub, iid)
        target_dir = sub / str(iid) if len(urls) > 1 else sub
        target_dir.mkdir(parents=True, exist_ok=True)

        downloaded = overwritten = skipped = converted = 0
        multi = len(urls) > 1
        for idx, url in enumerate(urls):
            ext = safe_ext(url)
            stem = f"{iid}_p{idx}" if multi else str(iid)
            name = f"{stem}{ext}"
            target = target_dir / name
            existing = page_files(target_dir, stem)
            if existing and not overwrite:
                # 已有页不覆盖；其中仍是 GIF 的按设置转换（转换改了文件，算变更）。
                if self._gif_to_webp():
                    for old in existing:
                        if old.suffix.lower() == ".gif" and convert_downloaded_gif(old):
                            converted += 1
                skipped += 1
                continue
            tmpdir = Path(tempfile.mkdtemp(prefix=".pixiv-sync-single-", dir=str(target_dir)))
            try:
                client.download(url, path=str(tmpdir), name=name, replace=True)
                os.replace(tmpdir / name, target)
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
            final = target
            if ext == ".gif" and self._gif_to_webp() and convert_downloaded_gif(target):
                converted += 1
                final = target.with_suffix(".webp")
            # 覆盖时清掉同页的旧扩展名文件（换格式后不留下重复页）；正在写入的最终文件除外。
            for old in existing:
                if old == final or not old.exists():
                    continue
                try:
                    old.unlink()
                except OSError as error:
                    log.warning(f"[pixiv-sync] 删除旧页文件失败 {old}: {error}")
            if existing:
                overwritten += 1
            else:
                downloaded += 1

        changed = downloaded + overwritten > 0 or converted > 0
        self._record_source(iid, illust, "illust")
        self._mark_downloaded(iid)
        if changed:
            self._notify_host("单张作品下载")
        return self._result(
            iid, illust, "illust",
            downloaded=downloaded, overwritten=overwritten, skipped=skipped,
            legacy_removed=False, converted=converted,
        )

    # ---------- ugoira ----------

    def _download_ugoira(self, client, iid: int, illust: Dict[str, Any],
                         overwrite: bool,
                         renames: Optional[List[Tuple[str, str]]] = None) -> Dict[str, Any]:
        sub = self._artist_dir(illust, renames)
        target = sub / f"{iid}.webp"
        existed = target.exists() and target.stat().st_size > 0
        if existed and not overwrite:
            self._record_source(iid, illust, "ugoira")
            self._mark_downloaded(iid)
            return self._result(
                iid, illust, "ugoira",
                downloaded=0, overwritten=0, skipped=1, legacy_removed=False,
            )

        self._session.limiter.wait()
        meta = client.ugoira_metadata(iid)
        zip_url, frames = ugoira_mod.parse_metadata(meta)
        if not zip_url or not frames:
            return {"ok": False, "error": f"ugoira {iid} 元数据为空（帧时序缺失）"}

        sub.mkdir(parents=True, exist_ok=True)
        tmpdir = Path(tempfile.mkdtemp(prefix=".pixiv-sync-single-", dir=str(sub)))
        out = sub / f".{iid}.webp.tmp"
        try:
            zip_path = tmpdir / f"{iid}.zip"
            client.download(zip_url, path=str(tmpdir), name=f"{iid}.zip", replace=True,
                            verify_image=False)
            ugoira_mod.convert(zip_path, frames, out)
            os.replace(out, target)
        finally:
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass
            shutil.rmtree(tmpdir, ignore_errors=True)

        legacy_removed = remove_legacy_gif(sub, iid)
        self._record_source(iid, illust, "ugoira")
        self._mark_downloaded(iid)
        self._notify_host("单张作品下载")
        return self._result(
            iid, illust, "ugoira",
            downloaded=0 if existed else 1,
            overwritten=1 if existed else 0,
            skipped=0, legacy_removed=legacy_removed,
        )

    # ---------- 落盘辅助 ----------

    def _artist_dir(self, illust: Dict[str, Any],
                    renames: Optional[List[Tuple[str, str]]] = None) -> Path:
        user = illust.get("user") or {}
        uid = as_int(user.get("id"))
        if uid:
            name = str(user.get("name") or uid)
            return artist_mod.artist_dir(
                self._paths.root(), self._paths.artists_file(), uid, name,
                renames=renames,
            )
        return self._paths.pixiv_root() / "未分类"

    def _record_source(self, iid: int, illust: Dict[str, Any], work_type: str) -> None:
        """把来源写回 works.db：已有行保留 kind 补来源，缺失行进入 manual 分支。"""
        try:
            user = illust.get("user") or {}
            uid = as_int(user.get("id")) or 0
            uname = str(user.get("name") or "")
            if uid:
                self._store.set_author(uid, uname, "active")
            current = self._store.get_work(iid)
            kind = current["kind"] if current else "manual"
            tags = [
                str(tag["name"]) for tag in illust.get("tags") or []
                if isinstance(tag, dict) and tag.get("name")
            ]
            urls = all_image_urls(None, illust)
            page_count = 1 if work_type == "ugoira" else max(
                1, int(illust.get("page_count") or len(urls) or 1),
            )
            self._store.upsert_work(kind, {
                "id": iid, "type": work_type,
                "title": str(illust.get("title") or ""),
                "page_count": page_count,
                "create_date": illust.get("create_date"),
                "user": {"id": uid, "name": uname},
                "urls": urls, "tags": tags, "done": True,
            }, "available")
        except Exception as e:  # 文件已落盘时来源写失败不应让操作报错
            log.warning(f"[pixiv-sync] 单张下载写来源失败 {iid}: {e}")

    def _mark_downloaded(self, iid: int) -> None:
        with self._lock:
            ids = self._records.downloaded()
            ids.add(iid)
            self._records.save_downloaded()
            failed = self._records.failed()
            if iid in failed:
                failed.discard(iid)
                self._records.save_failed()
        try:
            self._workspace.db().mark_done_ids({iid})
        except Exception as e:  # 清单库写失败不影响文件已落盘，面板统计稍后可由校验修正
            log.warning(f"[pixiv-sync] 单张下载写回清单 done 失败 {iid}: {e}")

    def _result(self, iid: int, illust: Dict[str, Any], work_type: str, *,
                downloaded: int, overwritten: int, skipped: int,
                legacy_removed: bool, converted: int = 0) -> Dict[str, Any]:
        title = str(illust.get("title") or "")
        if skipped and not downloaded and not overwritten:
            note = f"，已转换 {converted} 个 GIF 为 WebP" if converted else ""
            message = (f"本地已有作品 {iid}（{skipped} 个文件），未覆盖{note}；"
                       "勾选「覆盖已有文件」可重新下载")
        elif skipped:
            message = f"作品 {iid} 已下载 {downloaded} 个、覆盖 {overwritten} 个，跳过已有 {skipped} 个"
            if converted:
                message += f"，并转换了 {converted} 个 GIF 为 WebP"
        else:
            message = f"作品 {iid} 已下载 {downloaded} 个、覆盖 {overwritten} 个"
            if converted:
                message += f"，并转换了 {converted} 个 GIF 为 WebP"
        if legacy_removed:
            message += "，并清理了旧 GIF"
        return {
            "ok": True,
            "id": iid,
            "type": work_type,
            "title": title,
            "downloaded": downloaded,
            "overwritten": overwritten,
            "skipped": skipped,
            "legacy_gif_removed": legacy_removed,
            "message": message,
        }
