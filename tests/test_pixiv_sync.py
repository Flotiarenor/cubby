"""pixiv-sync 核心逻辑的离线单元测试。

运行：
    venv/bin/python -m unittest tests.test_pixiv_sync -v
"""

from __future__ import annotations

import contextlib
import contextvars
import io
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from typing import ClassVar
from unittest import mock
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_BACKEND = PROJECT_ROOT / "plugins" / "pixiv-sync" / "backend"
PLUGIN_LIBS = PLUGIN_BACKEND / "libs"
PLUGIN_TOOL = PROJECT_ROOT / "plugins" / "pixiv-sync" / "tool"
for p in (str(PLUGIN_BACKEND), str(PLUGIN_LIBS), str(PLUGIN_TOOL)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pixiv_backfill_following as backfill_tool
import pixiv_purge_non_original as purge
from pixiv_mini import PixivCancelled, PixivClient, PixivError
from pixiv_sync import artist as artist_mod
from pixiv_sync import download, follow, scan, store
from pixiv_sync.db import WorksDB
from pixiv_sync.download import process_illust
from pixiv_sync.limiter import RateLimitError


class _StaticLimiter:
    def wait(self, stop_event=None):
        pass


# 一个合法的 PNG 文件头（魔数校验会读前 16 字节）
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-png-body"


@contextlib.contextmanager
def _fake_env(**kwargs):
    """临时根目录 + _FakeP，退出时**先关 SQLite 连接、再删目录**。

    这个顺序是 Windows 的硬要求：WorksDB 是懒连接且开了 WAL，会额外产生
    -wal/-shm 边车文件；文件被占用时 TemporaryDirectory 清尾会报 WinError 32
    （用例断言其实是绿的，红的是清理）。Linux 上删已打开文件是允许的，
    所以不修也只在 Windows 暴露 —— 这也是 CI 必须用 windows-latest 的原因。
    """
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        p = _FakeP(tmp, **kwargs)
        try:
            yield tmp, p
        finally:
            p.close()


class _FakeP:
    """只提供 pixiv_sync 模块需要的方法/属性（配合 _fake_env 使用）。"""

    def __init__(self, tmp: Path, *, max_requests: int = 0, scan_workers: int = 1):
        self.tmp = tmp
        self._cancel_flag = False
        self._task_lock = threading.Lock()
        self._tasks_file = lambda: tmp / ".cache" / "pixiv-sync" / "tasks.json"
        self._rate_limiter = _StaticLimiter()
        self._max_requests = lambda: max_requests
        self._scan_workers = lambda: scan_workers
        self._max_download = lambda: 0
        self._workers = lambda: 1
        self._root = lambda: tmp
        self._artists_file = lambda: tmp / ".cache" / "pixiv-sync" / "artists.json"
        self._load_selected_artists = lambda: set()
        self._db_wrapper = WorksDB(
            tmp / ".cache" / "pixiv-sync" / "works.db", self._task_lock
        )

    def close(self):
        """释放 SQLite 连接（可重复调用）。"""
        self._db_wrapper.close()

    def _client(self):
        return self.client

    def _db(self):
        return self._db_wrapper


class _FakeDownloadClient:
    def __init__(self, behaviors=None):
        self.behaviors = behaviors or {}

    def download(self, url: str, path: str = ".", name: str | None = None) -> bool:
        action = self.behaviors.get(url, True)
        if action is False:
            raise PixivError(f"download HTTP 404: {url}")
        if isinstance(action, Exception):
            raise action
        target = Path(path) / name
        if target.exists() and target.stat().st_size > 0:
            return False  # 与真实客户端一致：文件已存在则不覆盖，返回 False
        Path(path).mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
        return True


def _new_task():
    return {
        "done": 0,
        "downloaded": 0,
        "failed": 0,
        "skipped": 0,
        "current": "",
    }


def _work_item(iid: int, tags=None, uid: int = 1, create_date: str | None = None) -> dict:
    return {
        "id": iid,
        "type": "illust",
        "title": f"w{iid}",
        "page_count": 1,
        "create_date": create_date or f"2026-01-{iid % 28 + 1:02d}T00:00:00+00:00",
        "user": {"id": uid, "name": f"A{uid}"},
        "urls": [f"https://img/{iid}.jpg"],
        "tags": tags or [],
        "done": False,
    }


def _raw_illust(iid: int, uid: int = 1, create_date: str | None = None,
                work_type: str = "illust") -> dict:
    return {
        "id": iid,
        "type": work_type,
        "title": f"w{iid}",
        "page_count": 1,
        "create_date": create_date or f"2026-01-{iid % 28 + 1:02d}T00:00:00+00:00",
        "user": {"id": uid, "name": f"A{uid}"},
        "meta_pages": [],
        "meta_single_page": {"original_image_url": f"https://img/{iid}.jpg"},
        "tags": [],
    }



def _bookmark_page(iid: int, next_max: int | None):
    return {
        "illusts": [
            {
                "id": iid,
                "type": "illust",
                "title": f"w{iid}",
                "page_count": 1,
                "create_date": "2026-01-01T00:00:00+00:00",
                "user": {"id": 2, "name": "B"},
                "meta_pages": [],
                "meta_single_page": {"original_image_url": f"https://img/{iid}.jpg"},
                "tags": [],
            }
        ],
        "next_url": (
            f"/v1/user/bookmarks/illust?max_bookmark_id={next_max}"
            if next_max is not None
            else None
        ),
    }


class _FakeBookmarkClient:
    user_id = 1

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def parse_qs(self, next_url: str | None):
        if not next_url:
            return None
        return {k: v[-1] for k, v in parse_qs(urlparse(next_url).query).items()}

    def user_bookmarks_illust(self, user_id, **params):
        self.calls.append(dict(params))
        # 调用方会用 max_bookmark_id 作为翻页游标；首页无该参数。
        cursor = int(params.get("max_bookmark_id", 10))
        return self.pages[cursor]


class _FakeFollowingClient:
    """关注链路的假客户端，覆盖真实的三个接口（接口漂移会直接报错）：

    - user_following：关注列表（只返回 uid）
    - user_illusts  ：单画师作品，pages_by_uid[uid] 按调用顺序逐页返回
    - illust_follow ：关注新作聚合流（v0.5 增量主路径），follow_pages 逐页返回

    calls 记录 (uid, params)；聚合流没有 uid，记为 (None, params)。
    """

    user_id = 1

    def __init__(self, pages_by_uid=None, follow_pages=None, manga_by_uid=None):
        self.pages_by_uid = pages_by_uid or {}
        self.manga_by_uid = manga_by_uid or {}
        self.follow_pages = list(follow_pages or [])
        self.calls = []
        self._follow_index = 0

    def user_following(self, user_id, **params):
        return {
            "user_previews": [
                {"user": {"id": uid, "name": str(uid)}}
                for uid in self.pages_by_uid
            ],
            "next_url": None,
        }

    def illust_follow(self, restrict="public", offset=None):
        params = {"restrict": restrict}
        if offset:
            params["offset"] = offset
        self.calls.append((None, params))
        if self._follow_index >= len(self.follow_pages):
            return {"illusts": [], "next_url": None}
        page = self.follow_pages[self._follow_index]
        self._follow_index += 1
        return page

    def parse_qs(self, next_url: str | None):
        if not next_url:
            return None
        return {k: v[-1] for k, v in parse_qs(urlparse(next_url).query).items()}

    def user_illusts(self, uid, **params):
        self.calls.append((uid, dict(params)))
        work_type = str(params.get("type") or "illust")
        pages = (self.manga_by_uid if work_type == "manga" else self.pages_by_uid).get(uid, [])
        cursor = int(params.get("offset", 0))
        return pages[cursor] if cursor < len(pages) else {"illusts": [], "next_url": None}


class PixivSyncCancelTests(unittest.TestCase):
    """取消要能真的打断，而不是等当前请求超时。

    这两条锁住的是"用户点取消后最多等多久"：分块下载按块检查（毫秒级），
    重试退避用 `Event.wait` 而不是 `time.sleep`（不再等满 1.5 秒）。
    """

    class _SlowRaw:
        def __init__(self, chunks, delay=0.01):
            self.chunks = list(chunks)
            self.delay = delay
            self.read_calls = 0

        def read(self, size=-1):
            if not self.chunks:
                return b""
            self.read_calls += 1
            time.sleep(self.delay)
            return self.chunks.pop(0)

    class _Resp:
        def __init__(self, raw, status=200, headers=None):
            self.raw = raw
            self.status_code = status
            self.headers = headers or {
                "Content-Type": "image/jpeg",
                "Content-Length": str(1024 * 1024),
            }

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Session:
        def __init__(self, outcome):
            self.outcome = outcome
            self.calls = 0

        def request(self, method, url, **kwargs):
            self.calls += 1
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

    def _client(self, outcome):
        client = PixivClient()
        session = self._Session(outcome)
        # 直接替掉会话工厂：`_local` 是 threading.local，worker 线程拿不到主线程注入的会话。
        client._get_session = lambda: session  # 注入假传输层
        return client, session

    def test_download_aborts_within_one_chunk(self):
        chunk = b"\xff\xd8\xff" + b"x" * 65533
        raw = self._SlowRaw([chunk] * 200, delay=0.01)  # 全下完要 ~2 秒
        client, _ = self._client(self._Resp(raw))
        stop = threading.Event()
        client.set_stop_event(stop)
        with tempfile.TemporaryDirectory() as tmp:
            box = {}
            started = time.perf_counter()

            def work():
                try:
                    client.download("https://i.pximg.net/x.jpg", path=tmp, name="x.jpg")
                    box["ok"] = True
                except PixivCancelled:
                    box["cancelled"] = True
                except Exception as e:
                    box["error"] = e

            thread = threading.Thread(target=work, daemon=True)
            thread.start()
            time.sleep(0.06)
            stop.set()
            thread.join(timeout=3)
            elapsed = time.perf_counter() - started

            self.assertTrue(box.get("cancelled"), f"应抛 PixivCancelled，实测 {box}")
            self.assertLess(elapsed, 1.0, f"取消应在 <1 秒内生效，实测 {elapsed:.2f}s")
            self.assertLess(raw.read_calls, 60, "不该把整张图读完")
            self.assertFalse((Path(tmp) / "x.jpg").exists(), "半截文件要删掉")

    def test_retry_backoff_is_interruptible(self):
        import requests

        client, session = self._client(requests.exceptions.ConnectionError("boom"))
        client.api_retries = 2
        stop = threading.Event()
        client.set_stop_event(stop)
        box = {}
        started = time.perf_counter()

        def work():
            try:
                client.auth("token-whatever")
                box["ok"] = True
            except PixivCancelled:
                box["cancelled"] = True
            except Exception as e:
                box["error"] = e

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        time.sleep(0.05)
        stop.set()
        thread.join(timeout=3)
        elapsed = time.perf_counter() - started

        self.assertTrue(box.get("cancelled"), f"应抛 PixivCancelled，实测 {box}")
        self.assertLess(elapsed, 1.0, f"退避应可被取消打断，实测 {elapsed:.2f}s")
        self.assertEqual(session.calls, 1, "取消后不再发起下一次尝试")


class PixivSyncCoreTests(unittest.TestCase):
    def test_partial_page_failure_is_not_marked_downloaded(self):
        with _fake_env() as (tmp, p):
            p.client = _FakeDownloadClient({"u1": True, "u2": False})
            ids, failed = set(), set()
            task = _new_task()
            process_illust(
                p,
                {"id": 123, "title": "t", "urls": ["u1", "u2"]},
                task,
                ids,
                failed,
                tmp / "pixiv" / "A",
            )
            self.assertEqual(ids, set())
            self.assertEqual(failed, {123})  # 404 页永久跳过，但不写 ids
            self.assertEqual(task["failed"], 1)
            self.assertEqual(task["done"], 1)

    def test_all_pages_404_adds_permanent_failed_only(self):
        with _fake_env() as (tmp, p):
            p.client = _FakeDownloadClient({"u1": False})
            ids, failed = set(), set()
            process_illust(
                p,
                {"id": 456, "title": "gone", "urls": ["u1"]},
                _new_task(),
                ids,
                failed,
                tmp / "pixiv" / "A",
            )
            self.assertEqual(ids, set())
            self.assertEqual(failed, {456})

    def test_download_pending_uses_ids_not_stale_db_done(self):
        """删除本地文件 + 刷新记录后，done=1 的清单快照不能阻止重下。"""
        with _fake_env() as (tmp, p):
            p.client = _FakeDownloadClient({"u3": True})
            item = {
                "id": 124,
                "type": "illust",
                "title": "x",
                "page_count": 1,
                "create_date": "",
                "user": {"id": 1, "name": "A"},
                "urls": ["u3"],
                "tags": [],
                "done": True,  # 扫描时保存的快照；ids 已无此作品
            }
            p._db_wrapper.save_pending("following", [item], {"complete": True})
            task = _new_task()
            download.download_pending(p, task, set(), set(), "following")
            self.assertEqual(task["downloaded"], 1)
            self.assertTrue((tmp / "pixiv" / "A" / "124.jpg").exists())

    def test_list_done_is_written_while_downloading(self):
        """清单 done 随每批下载写回：任务运行期间「关注待下」就该减少。

        回归：done 原先只在整段下载收尾时写一次，运行期间 ids 一路增长而 done
        不动；状态面板的 `pending_following`（清单统计）与 `other_done`（按 ids
        计算）读的是两处不同步的数据，于是显示成「关注待下不降、其他作品反涨」，
        直到任务结束才一起修正。
        """
        with _fake_env() as (tmp, p):
            entered = threading.Event()
            release = threading.Event()
            calls: list = []

            class _BlockingClient:
                def download(self, url, path=".", name=None):
                    calls.append(name)
                    if len(calls) == 2:  # 第二件卡住，第一件此时已完成
                        entered.set()
                        release.wait(10)
                    target = Path(path) / str(name)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"x")
                    return True

            p.client = _BlockingClient()
            p._db_wrapper.save_pending(
                "following", [_work_item(201), _work_item(202)], {"complete": True}
            )
            ids: set = set()
            failed: set = set()
            task = _new_task()
            worker = threading.Thread(
                target=download.download_pending,
                args=(p, task, ids, failed, "following"),
                daemon=True,
            )
            worker.start()
            try:
                self.assertTrue(entered.wait(10), "第二件作品没有开始下载")
                self.assertEqual(p._db_wrapper.counts("following"), 2)
                self.assertEqual(p._db_wrapper.counts("following", 1), 1)
                self.assertEqual(task["downloaded"], 1)
            finally:
                release.set()
                worker.join(10)
            self.assertFalse(worker.is_alive())
            self.assertEqual(p._db_wrapper.counts("following", 1), 2)
            self.assertEqual(ids, {201, 202})

    def test_requeued_incomplete_work_refetches_only_missing_pages(self):
        """「校验内容」把缺页作品移出去重集合后，同步只补缺的页。"""
        with _fake_env() as (tmp, p):
            item = _work_item(301)
            item["page_count"] = 3
            item["urls"] = ["u0", "u1", "u2"]
            p._db_wrapper.save_pending("following", [item], {"complete": True})
            work_dir = tmp / "pixiv" / "A1" / "301"
            work_dir.mkdir(parents=True)
            (work_dir / "301_p0.jpg").write_bytes(b"x")

            _, _, pages = store.scan_local(tmp / "pixiv")
            self.assertEqual(p._db_wrapper.incomplete_ids(pages), [301])
            ids = {301}  # 旧记录：半截下载被本地扫描认成「已下载」
            for iid in p._db_wrapper.incomplete_ids(pages):
                ids.discard(iid)

            p.client = _FakeDownloadClient()
            task = _new_task()
            download.download_pending(p, task, ids, set(), "following")
            self.assertEqual(ids, {301})  # 全部页就位后重新记入去重集合
            self.assertEqual(
                sorted(f.name for f in work_dir.iterdir()),
                ["301_p0.jpg", "301_p1.jpg", "301_p2.jpg"],
            )
            self.assertEqual(task["failed"], 0)
            self.assertEqual(task["downloaded"], 1)

    def test_scan_local_reports_page_numbers(self):
        """scan_local 一次遍历同时给出 id 与页号：`{id}_p3.jpg` → 3，裸名/动图 WebP → 0。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "pixiv" / "A"
            root.mkdir(parents=True)
            for name in ("1.jpg", "2_p0.jpg", "2_p1.png", "2p2.png", "3.webp", "note.txt"):
                (root / name).write_bytes(b"x")
            ids, zero, pages = store.scan_local(root)
            self.assertEqual(ids, {1, 2, 3})
            self.assertEqual(zero, 0)
            self.assertEqual(pages[1], {0})  # 单图 = 第 0 页
            self.assertEqual(pages[2], {0, 1, 2})  # 无下划线的 2p2.png 也算
            self.assertEqual(pages[3], {0})  # 动图 WebP

    def test_scan_local_removes_zero_byte_files_only_when_asked(self):
        """0 字节残片不算有效图片；只有刷新记录/校验内容（remove_zero=True）才删。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "pixiv"
            root.mkdir()
            empty = root / "9_p0.jpg"
            empty.write_bytes(b"")

            self.assertEqual(store.scan_local(root), (set(), 0, {}))
            self.assertTrue(empty.exists())

            ids, zero, pages = store.scan_local(root, remove_zero=True)
            self.assertEqual((ids, zero, pages), (set(), 1, {}))
            self.assertFalse(empty.exists())

    def test_expected_pages_uses_one_for_ugoira_and_bad_values(self):
        self.assertEqual(store.expected_pages("ugoira", 12), 1)
        self.assertEqual(store.expected_pages("UGOIRA", None), 1)
        self.assertEqual(store.expected_pages("illust", 5), 5)
        self.assertEqual(store.expected_pages("manga", "3"), 3)
        self.assertEqual(store.expected_pages("illust", 0), 1)
        self.assertEqual(store.expected_pages("illust", None), 1)
        self.assertEqual(store.expected_pages(None, "x"), 1)

    def test_incomplete_ids_flags_missing_pages(self):
        """清单 page_count 比本地页数多 → 半截下载；本地无文件与清单外的作品不参与判断。"""
        with _fake_env() as (_, p):
            db = p._db_wrapper
            items = []
            for iid, page_count in ((101, 3), (102, 2), (103, 1)):
                item = _work_item(iid)
                item["page_count"] = page_count
                items.append(item)
            db.save_pending("following", items, {"complete": True})

            local = {101: {0, 1}, 102: {0, 1}, 103: set(), 999: {0}}
            self.assertEqual(db.incomplete_ids(local), [101])
            self.assertNotIn(103, db.incomplete_ids(local))  # 本地无文件交给失效 id 逻辑
            # 同步前的旧图导入与「刷新记录」共用本判据：缺页/无文件的不并入，其余照旧
            self.assertEqual(db.importable_ids(local), {102, 999})

    def test_bookmark_cursor_uses_max_bookmark_id(self):
        with _fake_env() as (_, p):
            p.client = _FakeBookmarkClient(
                {10: _bookmark_page(10, 9), 9: _bookmark_page(9, 8), 8: _bookmark_page(8, None)}
            )
            # 模拟上次扫描只完成了首页：断点保存为 next_qs={}
            p._db_wrapper.save_pending(
                "bookmarks", [_work_item(10)],
                {"next_qs": {}, "complete": False, "incremental": False},
            )
            task = _new_task()
            items, info = scan.collect_bookmarks_pending(p, task, set())
            self.assertEqual({i["id"] for i in items}, {10, 9, 8})
            self.assertTrue(info["complete"])
            self.assertNotIn("offset", info)
            # 续跑必须使用 max_bookmark_id，而不是 offset=None。
            self.assertEqual(p.client.calls[1].get("max_bookmark_id"), "9")
            self.assertEqual(p.client.calls[2].get("max_bookmark_id"), "8")

    def test_following_incremental_stops_at_known_tail(self):
        """增量轮走 illust_follow 聚合流：翻到「整页已入库」即停，不逐画师请求。"""
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {1: [{"illusts": [_raw_illust(10, 1)], "next_url": None}]},
                follow_pages=[
                    {"illusts": [_raw_illust(11, 1)],
                     "next_url": "/v2/illust/follow?offset=1"},
                    {"illusts": [_raw_illust(10, 1)],
                     "next_url": "/v2/illust/follow?offset=2"},
                ],
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1),
                _work_item(9, uid=1),
            ], {"complete": True, "done_uids": [1]})
            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertEqual({i["id"] for i in items}, {11, 10, 9})
            self.assertTrue(info["complete"])
            # 只拉两页：最新一页 + 命中已知尾巴的那一页，不再翻第 3 页。
            self.assertEqual([call[1].get("offset") for call in p.client.calls], [None, "1"])
            # 全部请求都来自聚合流（uid 记为 None），没有退化成逐画师请求。
            self.assertEqual({call[0] for call in p.client.calls}, {None})

    def test_following_fallback_scan_stops_each_artist_at_known_tail(self):
        """聚合流没遇到「整页已入库」→ 逐画师兜底，且每个画师也只拉到已知尾巴。"""
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {
                    1: [
                        {"illusts": [_raw_illust(11, 1)], "next_url": "/v1/user/illusts?offset=1"},
                        {"illusts": [_raw_illust(10, 1)], "next_url": "/v1/user/illusts?offset=2"},
                        {"illusts": [_raw_illust(9, 1)], "next_url": None},
                    ],
                    2: [
                        {"illusts": [_raw_illust(21, 2)], "next_url": "/v1/user/illusts?offset=1"},
                        {"illusts": [_raw_illust(20, 2)], "next_url": "/v1/user/illusts?offset=2"},
                        {"illusts": [_raw_illust(19, 2)], "next_url": None},
                    ],
                },
                # 聚合流只带回画师 1 的一条新作，且没翻到整页已入库 → 触发兜底
                follow_pages=[{"illusts": [_raw_illust(11, 1)], "next_url": None}],
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1),
                _work_item(9, uid=1),
                _work_item(20, uid=2),
                _work_item(19, uid=2),
            ], {"complete": True, "done_uids": [1, 2]})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertTrue(info["complete"])
            self.assertEqual(info["done_uids"], [1, 2])
            self.assertEqual({i["id"] for i in items}, {11, 10, 9, 21, 20, 19})
            # 画师 2 必须只拉到已知尾巴（offset=1），而不是全量扫到 offset=2。
            uid2_offsets = [
                c[1].get("offset")
                for c in p.client.calls
                if c[0] == 2 and c[1].get("type") == "illust"
            ]
            self.assertEqual(uid2_offsets, [None, "1"])
            # 画师 1 的新作 11 由聚合流收集，但它不算「已知尾巴」：兜底仍要翻到
            # 阶段 2 之前已入库的 10 才停（否则画师第二页起的新作会被跳过）。
            uid1_offsets = [
                c[1].get("offset")
                for c in p.client.calls
                if c[0] == 1 and c[1].get("type") == "illust"
            ]
            self.assertEqual(uid1_offsets, [None, "1"])

    def test_following_tail_batch_not_split_by_max_requests(self):
        """请求预算只约束「全量拉历史」；增量尾巴批次一次扫完，不被拆批。

        对应历史回归 18a125e：增量扫描被单轮全量上限拆分后退回全量扫描。
        """
        with _fake_env(max_requests=1, scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient({
                1: [
                    {"illusts": [_raw_illust(11, 1)], "next_url": "/v1/user/illusts?offset=1"},
                    {"illusts": [_raw_illust(10, 1)], "next_url": "/v1/user/illusts?offset=2"},
                    {"illusts": [_raw_illust(9, 1)], "next_url": None},
                ],
                2: [
                    {"illusts": [_raw_illust(21, 2)], "next_url": "/v1/user/illusts?offset=1"},
                    {"illusts": [_raw_illust(20, 2)], "next_url": "/v1/user/illusts?offset=2"},
                    {"illusts": [_raw_illust(19, 2)], "next_url": None},
                ],
            })
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1),
                _work_item(9, uid=1),
                _work_item(20, uid=2),
                _work_item(19, uid=2),
            ], {"complete": False, "done_uids": []})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertTrue(info["complete"])
            self.assertEqual(info["done_uids"], [1, 2])
            self.assertEqual({i["id"] for i in items}, {11, 10, 9, 21, 20, 19})
            # 每个画师都只翻两页就命中已知尾巴
            for uid in (1, 2):
                offsets = [
                    c[1].get("offset")
                    for c in p.client.calls
                    if c[0] == uid and c[1].get("type") == "illust"
                ]
                self.assertEqual(offsets, [None, "1"])



    def test_new_artist_full_scan_still_runs_incremental_for_old_artists(self):
        """新关注画师全量扫完后，同一轮必须继续补老画师的新作。

        回归：铺底阶段只要 `complete` 变成 True 就直接 return，导致「刚关注
        一位画师」的那次同步只下载新画师的作品，老画师从上次同步以来的新作
        整批漏掉；再点一次同步才会补。
        """
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {
                    1: [{"illusts": [_raw_illust(11, 1, "2026-12-10T00:00:00+09:00")],
                         "next_url": None}],
                    2: [{"illusts": [_raw_illust(30, 2, "2026-12-16T00:00:00+09:00")],
                         "next_url": None}],
                },
                follow_pages=[
                    {"illusts": [_raw_illust(30, 2, "2026-12-16T00:00:00+09:00")],
                     "next_url": "/v2/illust/follow?offset=1"},
                    {"illusts": [
                        _raw_illust(11, 1, "2026-12-10T00:00:00+09:00"),
                        _raw_illust(10, 1, "2026-12-01T00:00:00+09:00"),
                    ], "next_url": "/v2/illust/follow?offset=2"},
                    {"illusts": [_raw_illust(10, 1, "2026-12-01T00:00:00+09:00")],
                     "next_url": None},
                ],
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
            ], {"complete": True, "done_uids": [1]})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertEqual({i["id"] for i in items}, {10, 11, 30})
            self.assertTrue(info["complete"])
            # 老画师 1 由聚合流补齐；不锁定实现（改成逐画师尾巴也只允许 1 页，
            # 不允许为它翻到第 2 页做全量扫）。
            uid1_offsets = [
                c[1].get("offset")
                for c in p.client.calls
                if c[0] == 1 and c[1].get("type") == "illust"
            ]
            self.assertTrue(all(offset is None for offset in uid1_offsets))

    def test_follow_stream_waits_for_derived_floor_before_stopping(self):
        """聚合流不能只看「整页已入库」就停：新画师的全量作品会抬高已知集合。

        回归：刚关注的画师被全量扫过后，它的最新作品已全部入库；follow 流第一页
        可能全是它的作品。此时更旧的时间带里仍有老画师的新作（例如晚于老画师
        自己已知作品、但早于新画师最新作品的那些），只看整页已入库会提前停。
        本用例走的是无 `synced_at` 时的退化下界（min(各画师最新已知)）；
        落盘 `synced_at` 的下界见 test_follow_stream_uses_stored_synced_at。
        """
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {1: [], 2: []},
                follow_pages=[
                    {"illusts": [_raw_illust(30, 2, "2026-12-16T00:00:00+09:00")],
                     "next_url": "/v2/illust/follow?offset=1"},
                    {"illusts": [
                        _raw_illust(11, 1, "2026-12-10T00:00:00+09:00"),
                        _raw_illust(10, 1, "2026-12-01T00:00:00+09:00"),
                    ], "next_url": "/v2/illust/follow?offset=2"},
                    {"illusts": [_raw_illust(10, 1, "2026-12-01T00:00:00+09:00")],
                     "next_url": None},
                ],
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
                _work_item(30, uid=2, create_date="2026-12-16T00:00:00+09:00"),
            ], {"complete": True, "done_uids": [1, 2]})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertEqual({i["id"] for i in items}, {10, 11, 30})
            self.assertTrue(info["complete"])
            # 一直翻到最旧作品回到同步时间下界才停，且没有退化成逐画师请求。
            self.assertEqual({c[0] for c in p.client.calls}, {None})
            self.assertEqual([c[1].get("offset") for c in p.client.calls],
                             [None, "1", "2"])

    def test_follow_stream_known_page_triggers_fallback_when_floor_not_reached(self):
        """整页已入库但时间还没回到下界、流就结束 → 必须转逐画师兜底。"""
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {
                    1: [{"illusts": [
                        _raw_illust(11, 1, "2026-12-10T00:00:00+09:00"),
                        _raw_illust(10, 1, "2026-12-01T00:00:00+09:00"),
                    ], "next_url": None}],
                    2: [{"illusts": [_raw_illust(30, 2, "2026-12-16T00:00:00+09:00")],
                         "next_url": None}],
                },
                follow_pages=[
                    {"illusts": [_raw_illust(30, 2, "2026-12-16T00:00:00+09:00")],
                     "next_url": None},
                ],
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
                _work_item(30, uid=2, create_date="2026-12-16T00:00:00+09:00"),
            ], {"complete": True, "done_uids": [1, 2]})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertEqual({i["id"] for i in items}, {10, 11, 30})
            self.assertTrue(info["complete"])
            self.assertTrue([c for c in p.client.calls
                             if c[0] == 1 and c[1].get("type") == "illust"])

    def test_new_artist_full_scan_includes_manga(self):
        """新画师全量扫底必须同时拉 illust 与 manga，否则漫画作品永远漏。"""
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {2: [{"illusts": [_raw_illust(30, 2)], "next_url": None}]},
                follow_pages=[],
                manga_by_uid={2: [{"illusts": [_raw_illust(31, 2, work_type="manga")],
                                   "next_url": None}]},
            )
            p._db_wrapper.save_pending("following", [],
                                       {"complete": True, "done_uids": []})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertEqual({i["id"] for i in items}, {30, 31})
            self.assertTrue(info["complete"])
            self.assertTrue(any(c[0] == 2 and c[1].get("type") == "manga"
                                for c in p.client.calls))

    def test_follow_stream_uses_stored_synced_at(self):
        """上次完整同步时间已落盘时，以它为下界；不能每轮都退化成最老已知日期。"""
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {1: [], 2: []},
                follow_pages=[
                    {"illusts": [_raw_illust(30, 2, "2026-12-16T00:00:00+09:00")],
                     "next_url": "/v2/illust/follow?offset=1"},
                    {"illusts": [_raw_illust(11, 1, "2026-12-10T00:00:00+09:00")],
                     "next_url": None},
                ],
            )
            stored = datetime.fromisoformat("2026-12-16T00:00:00+09:00").timestamp()
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
                _work_item(30, uid=2, create_date="2026-12-16T00:00:00+09:00"),
            ], {"complete": True, "done_uids": [1, 2], "synced_at": stored})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertEqual({i["id"] for i in items}, {10, 30})
            self.assertTrue(info["complete"])
            self.assertNotEqual(info["synced_at"], stored)
            self.assertEqual([c[1].get("offset") for c in p.client.calls], [None])

    def test_fallback_tail_uses_pre_stage2_known_ids(self):
        """R3：翻页上限截断后兜底；本轮聚合流刚收的新作不算已知尾巴。

        画师 1 有 31 件新作（超过一页）：聚合流只翻到其中最新的一件就被
        MAX_FOLLOW_PAGES 截断；兜底尾巴如果把这件当已知，就会在第 1 页命中并停，
        第 2 页的 70 永久漏掉。用阶段 2 之前的已知 id 快照才能翻到 70。
        """
        with mock.patch.object(follow, "MAX_FOLLOW_PAGES", 2), \
                _fake_env(scan_workers=1) as (_, p):
            def a_date(i):
                if i == 100:
                    return "2026-02-10T00:00:00+09:00"
                return "2026-02-02T00:%02d:00+09:00" % (i - 70)

            a_all = [_raw_illust(i, 1, a_date(i)) for i in range(100, 69, -1)]
            p.client = _FakeFollowingClient(
                {
                    1: [
                        {"illusts": a_all[:30],
                         "next_url": "/v1/user/illusts?offset=1"},
                        {"illusts": a_all[30:], "next_url": None},
                    ],
                    2: [{"illusts": [
                        _raw_illust(201, 2, "2026-02-09T12:00:00+09:00"),
                        _raw_illust(200, 2, "2026-02-09T06:00:00+09:00"),
                    ], "next_url": None}],
                },
                follow_pages=[
                    {"illusts": [
                        _raw_illust(100, 1, a_date(100)),
                        _raw_illust(201, 2, "2026-02-09T12:00:00+09:00"),
                        _raw_illust(200, 2, "2026-02-09T06:00:00+09:00"),
                    ], "next_url": "/v2/illust/follow?offset=1"},
                    {"illusts": [
                        _raw_illust(99, 1, a_date(99)),
                        _raw_illust(98, 1, a_date(98)),
                    ], "next_url": "/v2/illust/follow?offset=2"},
                    {"illusts": [_raw_illust(97, 1, a_date(97))],
                     "next_url": None},
                ],
            )
            stored = datetime.fromisoformat("2026-02-01T00:00:00+09:00").timestamp()
            p._db_wrapper.save_pending("following", [
                _work_item(1, uid=1, create_date="2026-01-01T00:00:00+09:00"),
                _work_item(200, uid=2, create_date="2026-02-09T06:00:00+09:00"),
                _work_item(201, uid=2, create_date="2026-02-09T12:00:00+09:00"),
            ], {"complete": True, "done_uids": [1, 2], "synced_at": stored})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            got = {i["id"] for i in items}
            self.assertTrue(info["complete"])
            self.assertIn(70, got, "画师 1 第 2 页的新作必须补上")
            self.assertEqual(got, {1, 200, 201} | set(range(70, 101)))
            stream_offsets = [c[1].get("offset") for c in p.client.calls
                              if c[0] is None]
            self.assertEqual(stream_offsets, [None, "1"])
            uid1_offsets = [c[1].get("offset") for c in p.client.calls
                            if c[0] == 1 and c[1].get("type") == "illust"]
            self.assertEqual(uid1_offsets, [None, "1"])

    def test_first_full_build_skips_follow_stream_and_sets_floor(self):
        """R24：首次铺底（无断点、无 synced_at）扫完全部画师后直接写下界、不进阶段 2。

        回归：铺底完成后仍走聚合流，退化下界会打满 MAX_FOLLOW_PAGES 页再全员兜底。
        """
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient({
                1: [{"illusts": [_raw_illust(10, 1, "2020-01-01T00:00:00+09:00")],
                     "next_url": None}],
                2: [{"illusts": [_raw_illust(20, 2, "2026-12-02T00:00:00+09:00")],
                     "next_url": None}],
            })

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertEqual({i["id"] for i in items}, {10, 20})
            self.assertTrue(info["complete"])
            self.assertIn("synced_at", info)
            self.assertEqual(info["done_uids"], [1, 2])
            # 没有聚合流请求；每个画师只各拉 illust / manga 一次（无兜底尾巴）。
            self.assertFalse([c for c in p.client.calls if c[0] is None])
            self.assertEqual(len(p.client.calls), 4)

    def test_old_db_without_floor_still_runs_follow_stream(self):
        """R24 边界：老库有完整断点但没有 synced_at → 仍走阶段 2 回补新作。"""
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {1: [], 2: []},
                follow_pages=[{
                    "illusts": [_raw_illust(10, 1, "2026-12-01T00:00:00+09:00")],
                    "next_url": None,
                }],
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
                _work_item(20, uid=2, create_date="2026-12-02T00:00:00+09:00"),
            ], {"complete": True, "done_uids": [1, 2]})

            _, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertTrue(info["complete"])
            self.assertEqual([c[1].get("offset") for c in p.client.calls
                              if c[0] is None], [None])

    def test_scan_worker_inherits_task_client_context(self):
        """R2：逐画师线程池的 worker 必须继承调用方的任务级 client 上下文。"""
        with _fake_env(scan_workers=2) as (_, p):
            task_client = _FakeFollowingClient({
                1: [{"illusts": [_raw_illust(11, 1)], "next_url": None}],
                2: [{"illusts": [_raw_illust(21, 2)], "next_url": None}],
            })
            ctx: "contextvars.ContextVar[_FakeFollowingClient | None]" = (
                contextvars.ContextVar("probe_task_client", default=None)
            )
            ctx.set(task_client)
            p._client = lambda: ctx.get()  # type: ignore[method-assign]
            p._db_wrapper.save_pending("following", [],
                                       {"complete": True, "done_uids": []})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertTrue(info["complete"])
            self.assertEqual({i["id"] for i in items}, {11, 21})

    def test_stage2_checkpoint_write_keeps_current_meta(self):
        """R51：阶段 2 途中写库必须带当前断点，不能写成 done_uids=[] / complete=True。"""
        class _FailingStream(_FakeFollowingClient):
            def illust_follow(self, restrict="public", offset=None):
                if offset:
                    raise PixivError("GET /v2/illust/follow HTTP 429: rate limited")
                return super().illust_follow(restrict=restrict, offset=offset)

        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FailingStream(
                {1: [{"illusts": [_raw_illust(11, 1, "2026-12-10T00:00:00+09:00")],
                      "next_url": None}]},
                follow_pages=[{
                    "illusts": [_raw_illust(11, 1, "2026-12-10T00:00:00+09:00")],
                    "next_url": "/v2/illust/follow?offset=1",
                }],
            )
            stored = datetime.fromisoformat("2026-12-01T00:00:00+09:00").timestamp()
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
            ], {"complete": True, "done_uids": [1], "synced_at": stored})

            with self.assertRaises(RateLimitError):
                scan.collect_following_pending(p, _new_task(), set())
            _, scan_meta = p._db_wrapper.load_pending("following")
            self.assertEqual(scan_meta["done_uids"], [1])
            self.assertTrue(scan_meta["complete"])
            self.assertEqual(scan_meta["synced_at"], stored)

    def test_cancelled_stage2_does_not_advance_floor(self):
        """R53：阶段 2 取消时下一轮不能拿到推进后的下界。"""
        class _CancelOnFirstStream(_FakeFollowingClient):
            def __init__(self, *args, target=None, **kwargs):
                super().__init__(*args, **kwargs)
                self._target = target

            def illust_follow(self, restrict="public", offset=None):
                page = super().illust_follow(restrict=restrict, offset=offset)
                if offset is None and self._target is not None:
                    self._target._cancel_flag = True
                return page

        with _fake_env(scan_workers=1) as (_, p):
            p.client = _CancelOnFirstStream(
                {1: [{"illusts": [_raw_illust(11, 1, "2026-12-10T00:00:00+09:00")],
                      "next_url": None}]},
                follow_pages=[
                    {"illusts": [_raw_illust(11, 1, "2026-12-10T00:00:00+09:00")],
                     "next_url": "/v2/illust/follow?offset=1"},
                    {"illusts": [_raw_illust(10, 1, "2026-12-01T00:00:00+09:00")],
                     "next_url": None},
                ],
                target=p,
            )
            stored = datetime.fromisoformat("2026-12-01T00:00:00+09:00").timestamp()
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
            ], {"complete": True, "done_uids": [1], "synced_at": stored})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertFalse(info["complete"])
            self.assertEqual(info["synced_at"], stored)
            # 取消后仍保存了途中收到的作品（断点保护），但下界没动。
            self.assertIn(11, {i["id"] for i in items})
            _, scan_meta = p._db_wrapper.load_pending("following")
            self.assertEqual(scan_meta["synced_at"], stored)

    def test_old_artist_tail_includes_manga(self):
        """R53：旧画师（有记录）的增量尾巴也要拉 manga，不能只补 illust。"""
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {1: [{"illusts": [
                    _raw_illust(11, 1, "2026-12-10T00:00:00+09:00"),
                    _raw_illust(10, 1, "2026-12-01T00:00:00+09:00"),
                ], "next_url": None}]},
                follow_pages=[],
                manga_by_uid={1: [{"illusts": [
                    _raw_illust(16, 1, "2026-12-11T00:00:00+09:00",
                                work_type="manga"),
                    _raw_illust(15, 1, "2026-12-02T00:00:00+09:00",
                                work_type="manga"),
                ], "next_url": None}]},
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
                _work_item(15, uid=1, create_date="2026-12-02T00:00:00+09:00"),
            ], {"complete": True, "done_uids": []})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertTrue(info["complete"])
            self.assertEqual({i["id"] for i in items}, {10, 11, 15, 16})
            self.assertTrue(any(c[0] == 1 and c[1].get("type") == "manga"
                                for c in p.client.calls))

    def test_429_criterion_requires_http_status(self):
        """R22 同形：429 判据只看 HTTP 状态，id 里含 429 的网络错误不算限流。"""
        with _fake_env(scan_workers=1) as (_, p):
            class _NotRateLimit(_FakeFollowingClient):
                def illust_follow(self, restrict="public", offset=None):
                    raise PixivError(
                        "GET /v2/illust/follow?user_id=4291 HTTP 500: boom")

            p.client = _NotRateLimit({1: [], 2: []}, follow_pages=[])
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
                _work_item(20, uid=2, create_date="2026-12-02T00:00:00+09:00"),
            ], {"complete": True, "done_uids": [1, 2]})

            with self.assertRaises(PixivError):
                scan.collect_following_pending(p, _new_task(), set())

    def test_backfill_merges_rows_and_clears_flag(self):
        """R52：回补标记下全量拉取但保留现有行；完成后清标记、写下界、跳过阶段 2。"""
        with _fake_env(scan_workers=1) as (_, p):
            p.client = _FakeFollowingClient(
                {
                    1: [{"illusts": [
                        _raw_illust(11, 1, "2026-12-10T00:00:00+09:00"),
                        _raw_illust(10, 1, "2026-12-01T00:00:00+09:00"),
                    ], "next_url": None}],
                    2: [{"illusts": [
                        _raw_illust(21, 2, "2026-12-11T00:00:00+09:00"),
                        _raw_illust(20, 2, "2026-12-02T00:00:00+09:00"),
                    ], "next_url": None}],
                },
                follow_pages=[],
            )
            stored = datetime.fromisoformat("2026-12-01T00:00:00+09:00").timestamp()
            p._db_wrapper.save_pending("following", [
                _work_item(5, uid=1, create_date="2026-11-01T00:00:00+09:00"),
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
                _work_item(20, uid=2, create_date="2026-12-02T00:00:00+09:00"),
            ], {"complete": False, "done_uids": [], "synced_at": stored,
                "backfill": True})

            items, info = scan.collect_following_pending(p, _new_task(), set())
            got = {i["id"] for i in items}
            self.assertEqual(got, {5, 10, 11, 20, 21})
            self.assertTrue(info["complete"])
            self.assertNotIn("backfill", info)
            self.assertNotEqual(info["synced_at"], stored)
            self.assertFalse([c for c in p.client.calls if c[0] is None])
            # 收尾由 runner 全量写回（扫描途中只写逐画师断点）。
            p._db_wrapper.save_pending("following", items, info)
            _, scan_meta = p._db_wrapper.load_pending("following")
            self.assertNotIn("backfill", scan_meta)

    def test_backfill_is_batched_by_max_requests_and_resumes(self):
        """R52：回补受请求预算分批，未完成保留标记与进度，下轮续跑后清除。"""
        with _fake_env(scan_workers=1, max_requests=2) as (_, p):
            p.client = _FakeFollowingClient(
                {
                    1: [{"illusts": [
                        _raw_illust(11, 1, "2026-12-10T00:00:00+09:00"),
                        _raw_illust(10, 1, "2026-12-01T00:00:00+09:00"),
                    ], "next_url": None}],
                    2: [{"illusts": [
                        _raw_illust(21, 2, "2026-12-11T00:00:00+09:00"),
                        _raw_illust(20, 2, "2026-12-02T00:00:00+09:00"),
                    ], "next_url": None}],
                },
                follow_pages=[],
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
                _work_item(20, uid=2, create_date="2026-12-02T00:00:00+09:00"),
            ], {"complete": False, "done_uids": [], "backfill": True})

            _, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertFalse(info["complete"])
            self.assertTrue(info["backfill"])
            self.assertEqual(len(info["done_uids"]), 1)

            items, info2 = scan.collect_following_pending(p, _new_task(), set())
            self.assertTrue(info2["complete"])
            self.assertNotIn("backfill", info2)
            self.assertEqual({i["id"] for i in items}, {10, 11, 20, 21})

    def test_request_budget_mid_artist_is_not_marked_done(self):
        """预算在画师翻页途中断掉时，该画师不记 done，下轮预算足够后再扫完。"""
        with _fake_env(scan_workers=1, max_requests=1) as (_, p):
            p.client = _FakeFollowingClient(
                {
                    1: [{"illusts": [
                        _raw_illust(11, 1, "2026-12-10T00:00:00+09:00"),
                        _raw_illust(10, 1, "2026-12-01T00:00:00+09:00"),
                    ], "next_url": None}],
                },
                follow_pages=[],
            )
            p._db_wrapper.save_pending("following", [
                _work_item(10, uid=1, create_date="2026-12-01T00:00:00+09:00"),
            ], {"complete": False, "done_uids": [], "backfill": True})

            _, info = scan.collect_following_pending(p, _new_task(), set())
            self.assertFalse(info["complete"])
            self.assertTrue(info["backfill"])
            self.assertEqual(info["done_uids"], [])

            p._max_requests = lambda: 2
            items, info2 = scan.collect_following_pending(p, _new_task(), set())
            self.assertTrue(info2["complete"])
            self.assertNotIn("backfill", info2)
            self.assertEqual({i["id"] for i in items}, {10, 11})

    def test_backfill_tool_sets_flag_and_keeps_progress(self):
        """R52：工具需确认才置标记；重复运行不重置已完成的画师进度。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pixiv").mkdir()
            db_path = root / ".cache" / "pixiv-sync" / "works.db"
            db = WorksDB(db_path, threading.Lock())
            stored = datetime.fromisoformat("2026-12-01T00:00:00+09:00").timestamp()
            try:
                db.save_pending("following", [], {
                    "complete": True, "done_uids": [1], "synced_at": stored,
                })
            finally:
                db.close()  # Windows 下不关连接会让临时目录清不掉

            meta, err = backfill_tool.load_scan_meta(db_path)
            self.assertIsNone(err)
            self.assertEqual(meta["complete"], True)

            # 非交互且未加 --yes：不置位。
            with mock.patch.object(backfill_tool, "is_tty", return_value=False), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(backfill_tool.main(["--root", str(root)]), 1)
            meta, _ = backfill_tool.load_scan_meta(db_path)
            self.assertNotIn("backfill", meta)

            # 确认后置位：清进度、保留 synced_at。
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    backfill_tool.main(["--root", str(root), "--yes"]), 0)
            meta, _ = backfill_tool.load_scan_meta(db_path)
            self.assertTrue(meta["backfill"])
            self.assertFalse(meta["complete"])
            self.assertEqual(meta["done_uids"], [])
            self.assertEqual(meta["synced_at"], stored)

            # 模拟已扫过一位画师，重复运行工具不得重置进度。
            meta["done_uids"] = [1]
            updated, err = backfill_tool.mark_backfill(db_path, meta)
            self.assertIsNone(err)
            self.assertEqual(updated["done_uids"], [1])
            again, _ = backfill_tool.load_scan_meta(db_path)
            self.assertEqual(again["done_uids"], [1])

    def test_bookmarks_incremental_stops_at_known_tail(self):
        with _fake_env() as (_, p):
            p.client = _FakeBookmarkClient({
                10: _bookmark_page(11, 9),
                9: _bookmark_page(10, 8),
                8: _bookmark_page(8, None),
            })
            p._db_wrapper.save_pending("bookmarks", [
                _work_item(10),
                _work_item(9),
            ], {"complete": True})
            items, info = scan.collect_bookmarks_pending(p, _new_task(), set())
            self.assertEqual({i["id"] for i in items}, {11, 10, 9})
            self.assertTrue(info["complete"])
            self.assertEqual(len(p.client.calls), 2)



    def test_zero_byte_file_is_not_considered_downloaded(self):
        """零字节残片不算已下载；下载内容则必须通过魔数校验。"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            root = tmp / "pixiv"
            root.mkdir()
            empty = root / "999_p0.jpg"
            empty.write_bytes(b"")

            self.assertEqual(store.scan_local(root)[0], set())

            class _FakeResp:
                status_code = 200
                headers: ClassVar[dict] = {}
                raw = io.BytesIO(_PNG_BYTES)

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

            client = PixivClient()
            client._request = lambda *a, **kw: _FakeResp()
            result = client.download(
                "https://img/999_p0.jpg", path=str(root), name="999_p0.jpg"
            )
            self.assertTrue(result)
            self.assertEqual((root / "999_p0.jpg").read_bytes(), _PNG_BYTES)

    def test_download_rejects_non_image_content(self):
        """魔数校验失败必须抛 PixivError。

        v0.5 起「下载内容真实性校验」是有意设计，
        不是静默跳过：调用方拿不到文件，异常里带 URL 便于排查。
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "pixiv"
            root.mkdir()

            class _FakeResp:
                status_code = 200
                headers: ClassVar[dict] = {}
                raw = io.BytesIO(b"real-bytes")

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

            client = PixivClient()
            client._request = lambda *a, **kw: _FakeResp()
            with self.assertRaises(PixivError):
                client.download("https://img/999_p0.jpg", path=str(root), name="999_p0.jpg")

    def test_store_accepts_legacy_array_format(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "downloaded_ids.json"
            path.write_text("[1, 2, 3]", encoding="utf-8")
            self.assertEqual(store.load_ids(path), {1, 2, 3})
            self.assertTrue(store.save_failed_ids(path, {2, 4}))
            self.assertEqual(store.load_failed_ids(path), {2, 4})

    def test_existing_scan_accepts_p0_without_underscore(self):
        """部分历史文件命名为 123456p0.png（无下划线），也必须能识别。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "pixiv"
            root.mkdir()
            (root / "123456p0.png").write_bytes(b"x")
            (root / "123456_p1.png").write_bytes(b"x")
            self.assertEqual(store.scan_local(root)[0], {123456})

    def test_artist_sanitize_removes_path_separators(self):
        """路径分隔符直接删掉；这是 トプ/topu 与旧目录 トプtopu 能继续对齐的规则。"""
        self.assertEqual(artist_mod.sanitize("トプ/topu"), "トプtopu")
        self.assertEqual(artist_mod.sanitize("A\\B"), "AB")
        self.assertEqual(artist_mod.sanitize("a:b"), "a_b")

    def test_artist_collision_new_artist_uses_uid_suffix(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cache_file = tmp / ".cache" / "pixiv-sync" / "artists.json"
            cache = {"1": "Alice"}
            sub = artist_mod.artist_dir(
                tmp, cache_file, 2, "Alice", cache=cache, persist=False
            )
            self.assertEqual(sub, tmp / "pixiv" / "Alice (2)")
            self.assertEqual(cache["2"], "Alice (2)")

    def test_artist_collision_existing_shared_dir_is_not_moved(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cache_file = tmp / ".cache" / "pixiv-sync" / "artists.json"
            cache = {"1": "Alice", "2": "Alice"}
            shared = tmp / "pixiv" / "Alice"
            shared.mkdir(parents=True)
            (shared / "1.jpg").write_bytes(b"x")
            sub1 = artist_mod.artist_dir(tmp, cache_file, 1, "Alice", cache=cache, persist=False)
            sub2 = artist_mod.artist_dir(tmp, cache_file, 2, "Alice", cache=cache, persist=False)
            self.assertEqual(sub1, shared)
            self.assertEqual(sub2, shared)
            self.assertTrue((shared / "1.jpg").exists())

    def test_artist_rename_with_collision_migrates_unique_old_dir(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cache_file = tmp / ".cache" / "pixiv-sync" / "artists.json"
            cache = {"1": "OldA", "2": "Alice"}
            old = tmp / "pixiv" / "OldA"
            old.mkdir(parents=True)
            (old / "10.jpg").write_bytes(b"x")
            sub = artist_mod.artist_dir(
                tmp, cache_file, 1, "Alice", cache=cache, persist=False
            )
            self.assertEqual(sub, tmp / "pixiv" / "Alice (1)")
            self.assertTrue((sub / "10.jpg").exists())

    def test_db_list_update_refreshes_author_names_without_extra_scan(self):
        """清单更新里顺手更新作者名；无需另扫作者详情。"""
        with tempfile.TemporaryDirectory() as td:
            db = WorksDB(Path(td) / "works.db", threading.Lock())
            try:
                item = _work_item(31, ["a"], uid=7)
                item["user"]["name"] = "Old Name"
                db.save_pending("following", [item], {})
                conn = db.conn()
                self.assertEqual(conn.execute(
                    "SELECT name FROM authors WHERE user_id=7").fetchone()[0], "Old Name")
                conn.execute("UPDATE authors SET state='archived' WHERE user_id=7")
                conn.commit()
                item["user"]["name"] = "New Name"
                db.replace_artist("following", 7, [item], {})
                self.assertEqual(conn.execute(
                    "SELECT name, state FROM authors WHERE user_id=7").fetchone(),
                    ("New Name", "archived"))
                self.assertEqual(conn.execute(
                    "SELECT user_name FROM works WHERE id=31").fetchone()[0], "New Name")
            finally:
                db.close()

    def test_db_replacing_list_cleans_stale_tags(self):
        with tempfile.TemporaryDirectory() as td:
            db = WorksDB(Path(td) / "works.db", threading.Lock())
            try:
                db.save_pending("following", [_work_item(1, ["a", "b"])], {"complete": False})
                db.save_pending("following", [_work_item(1, ["b"])], {"complete": False})
                items, _ = db.load_pending("following")
                self.assertEqual(items[0]["tags"], ["b"])
            finally:
                db.close()  # Windows 下不关连接会让临时目录清不掉（WinError 32）

    def test_db_replace_artist_is_incremental(self):
        with tempfile.TemporaryDirectory() as td:
            db = WorksDB(Path(td) / "works.db", threading.Lock())
            try:
                db.save_pending("following", [
                    _work_item(11, ["a"], uid=1),
                    _work_item(21, ["b"], uid=2),
                ], {"done_uids": [1, 2]})
                db.replace_artist("following", 1, [_work_item(12, ["c"], uid=1)], {"done_uids": [1]})
                items, scan = db.load_pending("following")
                ids = {i["id"] for i in items}
                self.assertEqual(ids, {12, 21})  # 只替换 uid=1，uid=2 保留
                self.assertEqual(scan["done_uids"], [1])
            finally:
                db.close()

    def test_purge_tool_does_not_delete_original_larger_than_1200(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            p1 = tmp / "1300.jpg"
            p2 = tmp / "1200.jpg"
            p3 = tmp / "800.jpg"
            works = {
                1: {"dir": Path("A"), "pages": [p1, p2]},
                2: {"dir": Path("B"), "pages": [p3, p2]},
            }
            sizes = {p1: (1300, 1000), p2: (1200, 900), p3: (800, 600)}
            old = purge.image_size
            purge.image_size = lambda path: sizes.get(path)
            try:
                upgrade, _keep = purge.classify(works)
            finally:
                purge.image_size = old
            self.assertNotIn(1, upgrade)  # 1300 页证明已是原图，1200 页也不删
            self.assertIn(2, upgrade)
            self.assertEqual(upgrade[2]["delete"], [p2])  # 只删正好 1200 的页


class PurgeToolImageSizeTests(unittest.TestCase):
    """随包脚本纯标准库读取文件头；Pillow 只作为生成夹具的测试依赖。"""

    def test_reads_png_jpeg_gif_bmp_webp_headers(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for suffix, fmt in (
                ('.png', 'PNG'), ('.jpg', 'JPEG'), ('.gif', 'GIF'),
                ('.bmp', 'BMP'), ('.webp', 'WEBP'),
            ):
                with self.subTest(fmt=fmt):
                    path = tmp / f'sample{suffix}'
                    Image.new('RGB', (37, 19), (12, 80, 140)).save(path, format=fmt)
                    self.assertEqual(purge.image_size(path), (37, 19))

    def test_garbage_truncated_and_missing_return_none(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            garbage = tmp / 'garbage.png'
            garbage.write_bytes(b'not an image')
            self.assertIsNone(purge.image_size(garbage))
            truncated = tmp / 'truncated.png'
            truncated.write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 8)
            self.assertIsNone(purge.image_size(truncated))
            self.assertIsNone(purge.image_size(tmp / 'missing.jpg'))
            bad_jpeg = tmp / 'bad.jpg'
            bad_jpeg.write_bytes(b'\xff\xd8\xff\xc0\x00\x02')
            self.assertIsNone(purge.image_size(bad_jpeg))






if __name__ == "__main__":
    unittest.main()
