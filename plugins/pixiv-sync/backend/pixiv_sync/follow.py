"""关注画师作品抓取与关注新作聚合流。

与 `scan.py` 的清单状态机分开：这里负责「怎么向 Pixiv 要作品」——逐画师
`user/illusts`（`illust` 与 `manga` 两种类型）以及 `illust_follow` 聚合流；
`scan.py` 负责断点、合并与落库。
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from pixiv_mini import PixivError

from . import tasks as tasks_mod
from .download import _work_id
from .limiter import RateLimitError, RequestBudget, RequestBudgetExceeded
from .scan_items import build_item
from .scan_items import uid_of as _uid_of

# 关注新作聚合流(illust_follow)单轮最多翻页数；超过仍未遇到「整页作品全部已入库」，
# 说明关注作品积压超出时间流窗口，转入逐画师兜底扫描（见 _fetch_follow_stream）。
MAX_FOLLOW_PAGES = 40


def _created_ts(value: Any) -> Optional[float]:
    """把 Pixiv 的 ISO 时间转成 Unix 时间戳；缺失或非法时返回 None。"""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def _known_floor(stored: Optional[float], following: List[tuple],
                 items_by_uid: Dict[int, List[Dict[str, Any]]]) -> float:
    """所有关注画师都已确认入库的时间下界。

    有上次完整增量的 `synced_at` 时直接使用；老库没有该字段时，退化为「每个
    画师已知作品的最大创建时间」的最小值——偏保守（可能多翻几页/走一次兜底），
    但不会把新关注画师刚全量扫到的作品误当成时间下界。
    """
    if isinstance(stored, (int, float)):
        return float(stored)
    latest: List[float] = []
    for uid, _name in following:
        dates = [ts for item in items_by_uid.get(uid, [])
                 if (ts := _created_ts(item.get("create_date"))) is not None]
        if dates:
            latest.append(max(dates))
    return min(latest) if latest else 0.0


def fetch_artist(p, uid: int, known_ids=None,
                 budget: Optional[RequestBudget] = None) -> List[Dict[str, Any]]:
    """扫描一个画师的作品（模块级）。

    已知作品 id 集合传入后，从最新往回翻，遇到已知 id 就停（增量尾巴）；
    否则全量翻到最后一页。`illust` 与 `manga` 是两个独立的作品类型：只拉
    `illust` 会漏掉画师的漫画作品，因此两种类型各翻一次并按 id 去重。
    传入 `budget` 时，每次翻页请求前先占用预算；预算耗尽抛
    `RequestBudgetExceeded`，由扫描窗口按截断处理，不把未翻完的画师记完成。
    """
    client = p._client()
    illusts: List[Dict[str, Any]] = []
    seen: Set[int] = set()
    for work_type in ("illust", "manga"):
        q = None
        while not p._cancel_flag:
            try:
                if budget is not None and not budget.consume():
                    raise RequestBudgetExceeded()
                p._rate_limiter.wait(getattr(p, "_cancel_event", None))  # 全局限速（多线程共享）
                if q:
                    params = dict(q)
                    params.pop("user_id", None)
                    params.pop("type", None)
                    page = client.user_illusts(uid, type=work_type, **params)
                else:
                    page = client.user_illusts(uid, type=work_type)
                batch = page.get("illusts", []) or []
                if not batch:
                    break
                for ill in batch:
                    wid = _work_id(ill)
                    if wid is not None and wid not in seen:
                        seen.add(wid)
                        illusts.append(ill)
                if known_ids is not None:
                    hit = any(
                        _work_id(ill) in known_ids
                        for ill in batch
                        if _work_id(ill) is not None
                    )
                    if hit:
                        break  # 后面都是上一轮已入库的旧作品
                nxt = page.get("next_url")
                if not nxt:
                    break
                q = client.parse_qs(nxt)
            except PixivError as e:
                if "HTTP 429" in str(e):
                    raise RateLimitError("触发 Pixiv 限流（429），任务已停止，请等待冷却后重试") from None
                raise
    return illusts


def _fetch_follow_stream(p, task, ids, items_by_uid, floor_ts: float,
                         scan_meta: Dict[str, Any]) -> bool:
    """illust_follow 聚合增量：把全部关注画师的新作从最新往回翻。

    停止条件：某一页（约 30 条）作品**全部已入库**，且这一页最旧作品的时间
    已经落回上次完整增量的时间下界 `floor_ts`（`scan.synced_at`）。两条都满足
    才能断定更旧区域没有未入库新作——只看「整页已入库」不够：刚关注的画师
    被全量扫过之后，它的作品无论新旧都已知，一页全是它的作品并不能说明
    其他画师在同时间段没有漏下的新作。

    收集到的新作按画师并入 items_by_uid 并落库（途中断点保护，最终由
    main 的 save_pending 全量覆盖）。途中写库带上调用方传入的当前断点
    `scan_meta`（`done_uids` / `complete` / `synced_at`），不能写成空的完成态，
    否则中断续跑会把已扫画师当未扫。
    返回 need_polish：没翻到满足上述条件的整页就结束/翻满 MAX_FOLLOW_PAGES，
    调用方应转逐画师兜底补齐，保证不漏。
    """
    client = p._client()
    known_ids: Set[int] = set()
    for group in items_by_uid.values():
        for i in group:
            iid = _work_id(i)
            if iid is not None:
                known_ids.add(iid)
    collected: Dict[int, List[Dict[str, Any]]] = {}
    qs = None
    pages = 0
    collected_total = 0
    saw_nonempty_batch = False
    saw_full_known_page = False
    while not p._cancel_flag:
        try:
            p._rate_limiter.wait(getattr(p, "_cancel_event", None))
            if qs:
                params = dict(qs)
                params.pop("restrict", None)
                page = client.illust_follow(**params)
            else:
                page = client.illust_follow()
        except PixivError as e:
            if "HTTP 429" in str(e):
                raise RateLimitError("触发 Pixiv 限流（429），任务已停止，请等待冷却后重试") from None
            raise
        batch = page.get("illusts", []) or []
        if batch:
            saw_nonempty_batch = True
        page_had_new = False
        for ill in batch:
            iid = _work_id(ill)
            if iid is None or iid in known_ids:
                continue
            item = build_item(ill, ids)
            if item is None:
                continue
            uid = _uid_of(item)
            if uid is None:
                continue  # follow 流作品必然带画师；孤儿忽略
            collected.setdefault(uid, []).append(item)
            known_ids.add(iid)
            page_had_new = True
            collected_total += 1
        pages += 1
        if batch and not page_had_new:
            oldest = min(
                (ts for ill in batch
                 if (ts := _created_ts(ill.get("create_date"))) is not None),
                default=None,
            )
            if floor_ts > 0 and oldest is not None and oldest <= floor_ts:
                saw_full_known_page = True
                break  # 整页已入库且已回到完整同步点 → 更旧区域无未入库新作
        nxt = page.get("next_url")
        if not nxt or pages >= MAX_FOLLOW_PAGES:
            break
        qs = client.parse_qs(nxt)
    need_polish = saw_nonempty_batch and not saw_full_known_page
    # 合并进内存清单并途中落库
    if collected:
        meta: Dict[str, Any] = dict(scan_meta)
        for uid, new_items in collected.items():
            old = items_by_uid.get(uid, [])
            items_by_uid[uid] = old + new_items
            p._db().replace_artist(
                "following", uid, items_by_uid[uid], meta,
            )
        task["current"] = f"关注新作增量 {collected_total} 条"
        tasks_mod.persist_task(p._tasks_file(), task)
    return need_polish
