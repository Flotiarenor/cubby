"""刷新/扫描逻辑：拉取关注列表、逐画师全量列表、收藏列表，生成待下载清单。

清单已沉淀到 SQLite（见 db.py），本模块负责「先刷新再同步」的前半段：
- 画师级断点 scan.done_uids（关注）；
- 收藏断点 scan.next_qs（完整翻页参数，Pixiv 实际使用 max_bookmark_id）。
"""

import contextvars
import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from pixiv_mini import PixivError

from . import tasks as tasks_mod
from .bookmarks import collect_bookmarks_pending as collect_bookmarks_pending
from .download import _work_id
from .follow import _fetch_follow_stream, _known_floor, fetch_artist
from .limiter import RateLimitError, RequestBudget, RequestBudgetExceeded
from .scan_items import build_item
from .scan_items import flatten_items as _flatten_items
from .scan_items import group_items as _group_items

log = logging.getLogger(__name__)


def fetch_following(p, task: Dict[str, Any] | None = None) -> List[tuple]:
    """翻页拉取全部关注画师列表 [(user_id, name)]。"""
    client = p._client()
    following: List[tuple] = []
    qs = None
    while not p._cancel_flag:
        try:
            p._rate_limiter.wait(getattr(p, "_cancel_event", None))  # 全局限速
            if qs:
                qs.pop("user_id", None)
                page = client.user_following(client.user_id, **qs)
            else:
                page = client.user_following(client.user_id)
            for item in page.get("user_previews", []) or []:
                user = item.get("user") or {}
                if user.get("id"):
                    following.append((int(user["id"]), str(user.get("name") or user["id"])))
            next_url = page.get("next_url")
            if not next_url:
                break
            qs = client.parse_qs(next_url)
        except PixivError as e:
            if "HTTP 429" in str(e):
                raise RateLimitError("触发 Pixiv 限流（429），任务已停止，请等待冷却后重试") from None
            raise
    if task is not None:
        task["current"] = f"拉取 {len(following)} 位画师的作品列表…"
        tasks_mod.persist_task(p._tasks_file(), task)
    return following


def _scan_artist_window(p, task, ids, uids, items_by_uid, done_uids,
                        truncate=False, synced_at: Optional[float] = None,
                        known_ids_map: Optional[Dict[int, Set[int]]] = None,
                        merge_full: bool = False,
                        meta_extra: Optional[Dict[str, Any]] = None,
                        budget: Optional[RequestBudget] = None) -> tuple:
    """滑动窗口并行逐画师扫描，并把结果逐画师落库（断点保护）。

    - 画师在旧清单（items_by_uid）里有记录 → 增量尾巴（从最新翻到已入库作品停）；
      否则 → 全量翻底。
    - `known_ids_map` 指定「已知 id」的取数快照：阶段 2 兜底要传进入阶段 2 之前的
      已入库 id，否则本轮聚合流刚收的新作会被当成尾巴，画师第二页起的新作漏扫。
    - `merge_full=True` 时全量拉取但走合并路径（保留该画师现有清单行），用于一次性
      回补；`meta_extra` 追加进每次 replace_artist 的断点（回补时保留 `backfill` 标记）。
    - 每完成一个画师立即 replace_artist 写 works 与 scan.done_uids，
      429/中断后下次可续扫。
    - truncate=True 时由请求预算限制本轮全量扫描（最多 `max_requests` 次
      `user_illusts` 翻页请求，illust/manga 都计入）；预算耗尽按截断处理，
      未翻完的画师不记 done，下轮续扫。增量尾巴批次传 truncate=False，
      每画师平均 1 次请求即停，不受请求预算限制。
      被截断时会把尚未扫到的画师移出 done_uids，确保下轮仍会轮到它们。
    - 线程池的每个任务用 `contextvars.copy_context().run` 启动，worker 线程
      继承调用方的任务级 client 上下文（`PixivSession.task_scope`）。

    返回 (processed, truncated)。
    """
    uids = [u for u in uids]
    if not uids:
        return 0, False
    window = max(1, p._scan_workers())
    if truncate and budget is None:
        limit = p._max_requests()
        if limit > 0:
            budget = RequestBudget(limit)
    processed = 0
    truncated = False
    succeeded: Set[int] = set()
    with ThreadPoolExecutor(max_workers=min(window, len(uids))) as pool:
        it = iter(uids)
        running: Dict[Any, tuple] = {}

        def submit_next():
            if truncated:
                return
            try:
                uid = next(it)
            except StopIteration:
                return
            full_scan = uid not in items_by_uid
            known_ids = None
            if merge_full:
                # 回补：不按已知 id 停（翻到最后一页），但结果走合并路径保留现有行。
                known_ids = None
            elif not full_scan:
                if known_ids_map is not None and uid in known_ids_map:
                    known_ids = set(known_ids_map[uid])
                else:
                    known_ids = {_work_id(i) for i in items_by_uid.get(uid, [])}
            ctx = contextvars.copy_context()
            running[pool.submit(ctx.run, fetch_artist, p, uid, known_ids, budget)] = (
                uid, full_scan,
            )

        for _ in range(min(window, len(uids))):
            submit_next()

        while running:
            if p._cancel_flag:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            if p._cancel_flag:
                break
            for fut in done:
                uid, full_scan = running.pop(fut)
                try:
                    illusts = fut.result()
                except RequestBudgetExceeded:
                    truncated = True
                    continue
                except RateLimitError:
                    p._cancel_flag = True
                    raise
                except Exception as e:
                    log.error(f"[pixiv-sync] 拉取画师 {uid} 列表失败: {e}")
                    continue

                if full_scan and not merge_full:
                    built = []
                    for ill in reversed(illusts):  # 反转：旧作品在前
                        item = build_item(ill, ids)
                        if item is not None:
                            built.append(item)
                    items_by_uid[uid] = built
                    saved_items = built
                else:
                    old_items = items_by_uid.get(uid, [])
                    old_ids = {_work_id(i) for i in old_items}
                    new_items = []
                    for ill in reversed(illusts):  # 反转：旧作品在前
                        item = build_item(ill, ids)
                        if item is None or _work_id(item) in old_ids:
                            continue
                        new_items.append(item)
                    saved_items = old_items + new_items
                    items_by_uid[uid] = saved_items
                if done_uids is not None:
                    done_uids.add(uid)
                succeeded.add(uid)
                processed += 1
                done_label = len(done_uids) if done_uids is not None else processed
                task["current"] = f"已扫描画师 {done_label} 位"
                task["total"] = len(uids)
                tasks_mod.persist_task(p._tasks_file(), task)
                scan_meta: Dict[str, Any] = {
                    "done_uids": sorted(done_uids) if done_uids is not None else [],
                }
                if synced_at is not None:
                    scan_meta["synced_at"] = synced_at
                if meta_extra:
                    scan_meta.update(meta_extra)
                p._db().replace_artist(
                    "following", uid, saved_items, scan_meta,
                )

            if p._cancel_flag:
                break
            if not truncated:
                for _ in done:
                    submit_next()

    if truncated and done_uids is not None:
        # 截断（预算/取消）：只保留本轮确实完成的画师，其余移出 done_uids，
        # 保证下轮从它们继续；不能用切片，预算异常的画师可能打乱完成顺序。
        for uid in uids:
            if uid not in succeeded:
                done_uids.discard(uid)
    return processed, truncated


def collect_following_pending(p, task: Dict[str, Any], ids: Set[int]) -> tuple:
    """扫描关注画师作品，返回 (items, scan)。画师级断点：scan.done_uids / complete。

    状态机（避免每轮对所有画师逐个请求，显著降低 429 风险）：
    - 回补（scan.backfill 为真，由伴侣工具置位）：对所有关注画师全量翻底，但走合并
      路径保留现有清单行；完成后清标记并写 synced_at，本轮不走聚合流。
    - 铺底/断点（complete=False 或存在未完成画师）：只补扫 done_uids 之外
      的画师——DB 已有记录的画师 → 增量尾巴（每画师平均 1 次请求，不限额、
       单次任务一次扫完）；全新画师 → 全量翻底（每画师翻页多，受请求预算
       分批防 429）。未完成的画师下轮继续（不会重复扫已完成画师）。
      若本轮亲自扫完了全部关注画师（此前没有任何画师已确认），所有关注画师的
      作品都已在本轮入库，直接以本轮开始时间为完整下界并跳过阶段 2。
    - 增量（complete=True 且无待补画师）：
      1. 老画师新作改用 **illust_follow 聚合流**一次覆盖：从最新往回翻，
         遇到「整页作品全部已入库且回到下界」即停（通常 1~3 次请求），不再逐画师请求；
      2. 若翻满 MAX_FOLLOW_PAGES 页仍未见满足条件的整页（长时间未同步的积压
         超出时间流窗口）→ 转逐画师尾巴兜底一次补齐（不限额），保证不漏；
         兜底的已知 id 取进入阶段 2 之前的快照，本轮聚合流刚收的新作不算尾巴。
    """
    items, scan = p._db().load_pending("following")
    complete = bool(scan and scan.get("complete"))
    done_uids: Set[int] = set(scan.get("done_uids", [])) if isinstance(scan, dict) else set()
    backfill = bool(isinstance(scan, dict) and scan.get("backfill"))
    stored_synced_at = (
        float(scan["synced_at"])
        if isinstance(scan, dict) and isinstance(scan.get("synced_at"), (int, float))
        else None
    )
    sync_started_at = datetime.now(timezone.utc).timestamp()
    items_by_uid, orphans = _group_items(items)

    following = fetch_following(p, task)
    selected = p._load_selected_artists()
    if selected:
        following = [(u, n) for u, n in following
                     if str(u) in selected or n in selected]
    if not following:
        raise PixivError("关注列表为空或画师名单未匹配到任何画师")

    if backfill:
        # 回补：全量翻底却走合并路径（不删现有 works 行）；进度沿用 done_uids，
        # 被请求预算截断时下轮续跑，全部完成才清标记并写下界。
        if complete:
            # 置位前仍是完整状态：这是新一轮回补，从零进度开始。
            done_uids = set()
        todo_backfill = [uid for uid, _ in following if uid not in done_uids]
        if todo_backfill and not p._cancel_flag:
            _scan_artist_window(
                p, task, ids, todo_backfill, items_by_uid, done_uids,
                truncate=True, synced_at=stored_synced_at, merge_full=True,
                meta_extra={"backfill": True},
            )
        complete = all(uid in done_uids for uid, _ in following)
        backfill_out: Dict[str, Any] = {
            "done_uids": sorted(done_uids), "complete": complete,
        }
        if complete and not p._cancel_flag:
            backfill_out["synced_at"] = sync_started_at
        else:
            backfill_out["backfill"] = True
            if stored_synced_at is not None:
                backfill_out["synced_at"] = stored_synced_at
        flat = _flatten_items(items_by_uid, orphans)
        return flat, backfill_out

    # ---------- 阶段 1：铺底 / 断点续扫 / 新关注画师全量优先 ----------
    all_todo = all(uid not in done_uids for uid, _ in following)
    todo = [uid for uid, _ in following if uid not in done_uids]
    if todo or not complete:
        # 分层：需要「全量拉历史」的新画师 vs 只需「增量尾巴」的旧画师。
        # 请求预算只约束全量批次（每画师翻页多、429 主因）；尾巴批次
        # 不限额，单次任务内一次扫完，不再按轮反复点。
        todo_full = [uid for uid in todo if uid not in items_by_uid]
        todo_tail = [uid for uid in todo if uid in items_by_uid]
        if todo_full:
            _scan_artist_window(
                p, task, ids, todo_full, items_by_uid, done_uids, truncate=True,
                synced_at=stored_synced_at,
            )
        if todo_tail and not p._cancel_flag:
            # 尾巴批次不受请求预算限制；全量截断与否都照扫（进度不受累）
            _scan_artist_window(
                p, task, ids, todo_tail, items_by_uid, done_uids,
                synced_at=stored_synced_at,
            )
        # 全部关注画师都处理完才算 complete；否则下轮继续补扫
        complete = all(uid in done_uids for uid, _ in following)
        if not complete:
            scan_out: Dict[str, Any] = {
                "done_uids": sorted(done_uids), "complete": False,
            }
            if stored_synced_at is not None:
                scan_out["synced_at"] = stored_synced_at
            flat = _flatten_items(items_by_uid, orphans)
            return flat, scan_out
        if all_todo and not p._cancel_flag:
            # 本轮亲自扫完了全部关注画师（首次铺底/整批补扫）：此刻所有关注画师
            # 的作品都已入库，聚合流没有可补内容。直接以本轮开始时间为完整下界并
            # 跳过阶段 2，避免用退化下界打满 MAX_FOLLOW_PAGES 页再全员兜底。
            skip_out: Dict[str, Any] = {
                "done_uids": sorted(done_uids), "complete": True,
                "synced_at": sync_started_at,
            }
            flat = _flatten_items(items_by_uid, orphans)
            return flat, skip_out
        # 新关注画师全量扫完并不代表老画师的新作已经补齐：继续走阶段 2，
        # 不能让「刚关注了一位画师」把整轮增量吞掉。
    if p._cancel_flag:
        scan_out = {"done_uids": sorted(done_uids), "complete": complete}
        if stored_synced_at is not None:
            scan_out["synced_at"] = stored_synced_at
        flat = _flatten_items(items_by_uid, orphans)
        return flat, scan_out

    # ---------- 阶段 2：聚合增量（所有关注画师均已有完整记录） ----------
    floor_ts = _known_floor(stored_synced_at, following, items_by_uid)
    # 兜底尾巴的已知集合取进入阶段 2 之前的快照：聚合流本轮刚收的新作不算尾巴，
    # 否则某画师新作超过一页时，兜底会在第 1 页命中刚收的作品就停、漏掉后面的新作。
    prior_known: Dict[int, Set[int]] = {
        uid: {wid for i in group if (wid := _work_id(i)) is not None}
        for uid, group in items_by_uid.items()
    }
    stage2_meta: Dict[str, Any] = {
        "done_uids": sorted(done_uids), "complete": complete,
    }
    if stored_synced_at is not None:
        stage2_meta["synced_at"] = stored_synced_at
    need_polish = _fetch_follow_stream(
        p, task, ids, items_by_uid, floor_ts, stage2_meta,
    )
    if need_polish:
        # 积压超出 follow 时间流窗口：逐画师兜底。这些画师在 DB 均有记录，
        # 属增量尾巴（每画师 1~N 次请求即停），单次任务一次扫完、不受
        # 请求预算限制；先把全部移出 done_uids 再逐个扫回——429/中断时
        # 已确认的画师留在 done，未确认的下轮从阶段 1 的尾巴批次续扫（断点）。
        all_uids = [uid for uid, _ in following]
        for uid in all_uids:
            done_uids.discard(uid)
        _scan_artist_window(
            p, task, ids, all_uids, items_by_uid, done_uids,
            synced_at=stored_synced_at, known_ids_map=prior_known,
        )
        complete = all(uid in done_uids for uid, _ in following)
    scan_out = {"done_uids": sorted(done_uids), "complete": complete}
    if complete and not p._cancel_flag:
        scan_out["synced_at"] = sync_started_at
    elif stored_synced_at is not None:
        scan_out["synced_at"] = stored_synced_at
    flat = _flatten_items(items_by_uid, orphans)
    return flat, scan_out

