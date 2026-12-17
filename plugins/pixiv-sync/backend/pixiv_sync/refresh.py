"""只刷新名单的后台任务执行体（从 SyncRunner 抽出以控制入口行数）。"""

import logging
import threading
import time
from typing import Any, Optional

from pixiv_mini import PixivCancelled, PixivError

from . import scan
from . import tasks as tasks_mod
from .limiter import RateLimitError, RequestMetrics

log = logging.getLogger(__name__)


def run_refresh_task(runner: Any, kind: str,
                     token: Optional[threading.Event], client: Any) -> None:
    if token is None:
        event = runner._cancel_event
        token = event if isinstance(event, threading.Event) else threading.Event()
    runner._run_tokens[threading.get_ident()] = token
    runner._workspace.begin()
    task = tasks_mod.new_task(f"refresh_{kind}")
    task["state"] = "running"
    runner._workspace.persist_task(task)
    runner._task = task
    metrics = RequestMetrics(runner._session.limiter)
    try:
        runner._set_phase(task, "正在登录 Pixiv…")
        runner._session.authenticate()
        client.set_stop_event(token)
        runner._set_phase(task, f"正在更新{'关注' if kind == 'following' else '收藏'}作品清单…")
        ids = runner._records.downloaded()
        if kind == "following":
            items, scan_data = scan.collect_following_pending(runner._operand, task, ids)
        else:
            items, scan_data = scan.collect_bookmarks_pending(runner._operand, task, ids)
        runner._workspace.db().save_pending(kind, items, scan_data)
        task["state"] = "cancelled" if token.is_set() else "done"
        task["total"] = len(items)
        done_cnt = sum(1 for i in items if i.get("done"))
        task["current"] = (
            f"清单 {len(items)} 条（已下 {done_cnt}）· 已扫描"
            + ("完成" if (scan_data or {}).get("complete") else "部分（可再点刷新继续）")
        )
    except RateLimitError as e:
        task["state"] = "failed"
        task["error"] = str(e)
        runner._session.note_rate_limited()
    except PixivCancelled:
        task["state"] = "cancelled"
    except PixivError as e:
        task["state"] = "failed"
        task["error"] = str(e)
    except Exception as e:
        task["state"] = "failed"
        task["error"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            client.set_stop_event(None)
        except Exception:
            pass
        runner._run_tokens.pop(threading.get_ident(), None)
        task["finished_at"] = time.time()
        if token.is_set():
            task["state"] = "cancelled"
        metrics.apply(task)
        runner._workspace.persist_task(task)
        if runner._sync_labels is not None:
            runner._sync_labels()
        runner._finish_task_runtime()
