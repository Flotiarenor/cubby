"""信息待补（InfoFill）的离线用例：真实插件实例 + 假 Pixiv 客户端。

覆盖待补元数据识别、单条/批量补齐、404 与占位 URL 的 lost 归类、
生产形状详情（meta_single_page / meta_pages / image_urls）、合并后缺失判定、
本地图片保留、unknown 转仅本地记录、任务互斥与取消、取消令牌与根固定收尾，
以及状态投影/API 表与截断汇总。
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Callable, Optional
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIXIV_BACKEND = PROJECT_ROOT / "plugins" / "pixiv-sync" / "backend"
for _p in (str(PROJECT_ROOT), str(PIXIV_BACKEND), str(PIXIV_BACKEND / "libs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pixiv_mini import PixivCancelled, PixivError


def _load_plugin_class():
    main_path = PIXIV_BACKEND / "main.py"
    spec = importlib.util.spec_from_file_location("pixiv_sync_info_fill_plugin_test", str(main_path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PixivSyncPlugin


class _RecordingLimiter:
    def __init__(self):
        self.calls = 0

    def wait(self, stop_event=None):
        self.calls += 1


class _FakeClient:
    def __init__(self):
        self.details = {}
        self.missing = set()
        self.rate_limit_once = set()
        self.rate_limited = set()
        self.error_messages = {}
        self.empty = set()
        self.calls = []
        self.after_detail: Optional[Callable[[int], None]] = None
        self.before_detail: Optional[Callable[[int], None]] = None
        self.before_missing: Optional[Callable[[int], None]] = None
        self.stop_events = []

    def set_stop_event(self, event):
        self.stop_events.append(event)

    def illust_detail(self, iid):
        iid = int(iid)
        self.calls.append(iid)
        if iid in self.error_messages:
            raise PixivError(self.error_messages[iid])
        if iid in self.rate_limited:
            raise PixivError("GET /v1/illust/detail HTTP 429: Too Many Requests")
        if iid in self.rate_limit_once:
            self.rate_limit_once.discard(iid)
            raise PixivError("GET /v1/illust/detail HTTP 429: Too Many Requests")
        if iid in self.missing:
            if self.before_missing is not None:
                self.before_missing(iid)
            raise PixivError(f"GET /v1/illust/detail HTTP 404: {iid}")
        detail = self.details.get(iid)
        if iid in self.empty:
            return {"illust": None}
        if detail is None:
            raise PixivError(f"GET /v1/illust/detail HTTP 404: {iid}")
        if self.before_detail is not None:
            self.before_detail(iid)
        if self.after_detail is not None:
            self.after_detail(iid)
        return {"illust": detail}


def _detail(iid: int, *, user_id: int = 1, user_name: str = "Alice",
            title: str | None = None, tags=None, urls=None, page_count: int = 1):
    """构造贴近生产形状的 illust 详情：没有顶层 urls，靠 meta/meta_pages/image_urls。"""
    links = [f"https://img/{iid}.jpg"] if urls is None else [str(u) for u in urls]
    detail = {
        "id": iid, "type": "illust",
        "title": f"w{iid}" if title is None else title,
        "page_count": page_count,
        "create_date": "2026-01-01T00:00:00+00:00",
        "user": {"id": user_id, "name": user_name},
        "tags": [{"name": t} for t in (tags if tags is not None else ["tag1"])],
        "image_urls": {"large": links[0] if links else ""},
    }
    if len(links) > 1:
        detail["meta_pages"] = [{"image_urls": {"original": u}} for u in links]
    elif links:
        detail["meta_single_page"] = {"original_image_url": links[0]}
    return detail


class InfoFillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin_class = _load_plugin_class()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "pixiv" / "A").mkdir(parents=True)
        original = getattr(self.plugin_class, "_resolved_config", None)
        self.plugin_class._resolved_config = {"download_dir": str(self.root)}
        try:
            self.plugin = self.plugin_class({"name": "pixiv-sync"}, {"directories": {}})
        finally:
            self.plugin_class._resolved_config = original
        self.plugin.session.authenticate = lambda: None
        self.limiter = _RecordingLimiter()
        self.plugin.session.limiter = self.limiter
        self.rate_limited = []
        self.plugin.session.note_rate_limited = lambda *args, **kwargs: self.rate_limited.append(args)
        self.client = _FakeClient()
        self.plugin._pixiv_client = self.client
        self.plugin.info_fill._interval = 0
        self.plugin.info_fill._cooldown = 0
        self.store = self.plugin.recheck._store

    def tearDown(self):
        self.plugin.on_unload()
        self._tmp.cleanup()

    # ---------- 合成数据辅助 ----------

    def _write(self, rel: str, data: bytes = b"local-bytes") -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def _upsert(self, iid: int, *, title: str = "", user_id: int = 0,
                user_name: str = "", tags=(), urls=None, kind: str = "manual",
                done: bool = True, page_count: int = 1) -> None:
        self.store.upsert_work(kind, {
            "id": iid, "type": "illust", "title": title,
            "page_count": page_count,
            "create_date": "2026-01-01T00:00:00+00:00",
            "user": {"id": user_id, "name": user_name},
            "urls": list(urls) if urls is not None else [f"https://img/{iid}.jpg"],
            "tags": list(tags), "done": done,
        }, "available")

    def _insert_raw_work(self, iid: int, *, title, user_name, tags_json,
                         source_state: str = "available",
                         with_tag_row: bool = False, done: bool = True) -> None:
        """直接写行，覆盖「tags_json 与 work_tags 不同步」这类边界组合。"""
        conn = self.plugin.workspace.db().conn()
        with self.plugin._task_lock:
            conn.execute(
                "INSERT OR REPLACE INTO works"
                " (id, kind, type, title, page_count, create_date, user_id, user_name,"
                "  urls, tags_json, done, source_state)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (iid, "manual", "illust", title, 1, None, 0, user_name,
                 "[]", tags_json, 1 if done else 0, source_state),
            )
            if with_tag_row:
                conn.execute("INSERT OR IGNORE INTO tags(name) VALUES (?)", ("tag",))
                row = conn.execute("SELECT id FROM tags WHERE name=?", ("tag",)).fetchone()
                if row:
                    conn.execute(
                        "INSERT OR IGNORE INTO work_tags(work_id, tag_id) VALUES (?,?)",
                        (iid, row[0]),
                    )
            conn.commit()

    def _wait_idle(self, component, timeout: float = 5.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not component.state().get("busy"):
                return
            time.sleep(0.01)
        self.fail("后台任务未在限定时间内结束")

    def _fill_one(self, iid: int) -> dict:
        result = self.plugin.register_api()["fill_metadata_one"](str(iid))
        self.assertTrue(result.get("ok"), result)
        self._wait_idle(self.plugin.info_fill)
        return result

    def _fill_batch(self) -> dict:
        result = self.plugin.register_api()["fill_metadata"]()
        self.assertTrue(result.get("ok"), result)
        self._wait_idle(self.plugin.info_fill)
        return result

    # ---------- 状态投影 ----------

    def test_status_projects_pending_metadata_and_unknown_list(self):
        status = self.plugin.status.report()
        self.assertEqual(status["metadata_pending"]["count"], 0)
        self.assertEqual(status["unknown_works"]["count"], 0)
        self.assertTrue(status["info_fill"]["available"])
        self.assertFalse(status["info_fill"]["busy"])

        self._upsert(1001, title="", user_id=0, user_name="", tags=[])
        self._upsert(1002, title="完整", user_id=7, user_name="A", tags=["t"])
        self._upsert(1003, title="", user_id=8, user_name="B", tags=["t"])
        self.store.add_unknown(2001, "source_lost_author_unknown")

        status = self.plugin.status.report()
        pending = status["metadata_pending"]
        self.assertEqual(pending["count"], 2)
        by_id = {item["id"]: item for item in pending["items"]}
        self.assertEqual(by_id[1001]["missing"], ["title", "user_name", "tags"])
        self.assertEqual(by_id[1003]["missing"], ["title"])
        self.assertNotIn(1002, by_id)
        self.assertEqual(by_id[1001]["title"], "")
        unknown = status["unknown_works"]
        self.assertEqual(unknown["count"], 1)
        self.assertEqual(unknown["items"][0]["id"], 2001)
        self.assertEqual(unknown["items"][0]["reason"], "source_lost_author_unknown")

    # ---------- 单条补齐 ----------

    def test_fill_metadata_one_preserves_kind_done_and_local_file(self):
        local = self._write("pixiv/A/3001.png")
        self._upsert(3001, title="", user_id=0, user_name="", tags=[],
                     kind="following", done=False)
        self.client.details[3001] = _detail(
            3001, title="新标题", user_id=55, user_name="Alice",
            tags=["tag1", "tag2"], urls=["https://img/3001.jpg"],
        )

        self._fill_one(3001)

        row = self.plugin.recheck._store.get_work(3001)
        self.assertEqual(row["kind"], "following", "补齐保留原 kind")
        self.assertFalse(row["done"], "补齐保留原 done")
        self.assertEqual(row["source_state"], "available")
        self.assertEqual(row["title"], "新标题")
        self.assertEqual(row["user_id"], 55)
        self.assertEqual(row["user_name"], "Alice")
        self.assertEqual(row["urls"], ["https://img/3001.jpg"])
        self.assertEqual(row["tags_json"], '["tag1", "tag2"]')
        authors = self.plugin.recheck._store.authors()
        self.assertEqual(authors[55]["name"], "Alice")
        self.assertEqual(local.read_bytes(), b"local-bytes")
        self.assertEqual(self.limiter.calls, 1)
        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["targets"], 1)
        self.assertEqual(report["filled"], 1)
        self.assertEqual(report["incomplete"], 0)
        self.assertEqual(report["remaining"], 0)
        self.assertEqual(self.plugin.status.report()["metadata_pending"]["count"], 0)
        # 任务级客户端挂上本任务令牌，收尾清空
        task = self.plugin.info_fill._task
        assert task is not None
        self.assertIs(self.client.stop_events[0], task.stop_event)
        self.assertIsNone(self.client.stop_events[-1])

    def test_fill_metadata_reads_multi_page_urls_from_meta_pages(self):
        self._upsert(3101, title="", user_id=0, user_name="", tags=[], page_count=2)
        self.client.details[3101] = _detail(
            3101, title="多页", page_count=2,
            urls=["https://img/3101_p0.jpg", "https://img/3101_p1.jpg"],
        )

        self._fill_one(3101)

        row = self.plugin.recheck._store.get_work(3101)
        self.assertEqual(row["urls"], ["https://img/3101_p0.jpg", "https://img/3101_p1.jpg"])
        self.assertEqual(row["page_count"], 2)
        self.assertEqual(row["source_state"], "available")

    # ---------- 批量与 lost 归类 ----------

    def test_fill_metadata_batch_handles_404_and_placeholder_without_deleting_files(self):
        f1 = self._write("pixiv/A/4001.png")
        f2 = self._write("pixiv/A/4002.png")
        f3 = self._write("pixiv/A/4003.png")
        self._upsert(4001, title="", user_id=1, user_name="Old", tags=["keep"],
                     kind="following", done=False)
        self.client.missing.add(4001)
        self._upsert(4002, title="", user_id=0, user_name="", tags=[],
                     kind="following", done=False)
        self.client.details[4002] = _detail(
            4002, title="占位来源", user_id=9, user_name="Bob", tags=["p"],
            urls=["https://s.pximg.net/common/images/limit_unknown_360.png"],
        )
        self._upsert(4003, title="", user_id=0, user_name="", tags=[])
        self.client.details[4003] = _detail(4003, title="完整", tags=["x"])

        self._fill_batch()

        row1 = self.plugin.recheck._store.get_work(4001)
        self.assertEqual(row1["source_state"], "lost")
        self.assertEqual(row1["urls"], [])
        self.assertEqual(row1["kind"], "following")
        self.assertFalse(row1["done"])
        self.assertEqual(row1["user_name"], "Old", "404 仍保留已有的可用信息")
        self.assertEqual(row1["tags_json"], '["keep"]')
        row2 = self.plugin.recheck._store.get_work(4002)
        self.assertEqual(row2["source_state"], "lost", "占位 URL 按来源规则归为 lost")
        self.assertEqual(row2["urls"], [])
        self.assertEqual(row2["title"], "占位来源", "其余可用元数据仍写入")
        self.assertEqual(row2["user_name"], "Bob")
        self.assertEqual(row2["kind"], "following")
        self.assertFalse(row2["done"])
        row3 = self.plugin.recheck._store.get_work(4003)
        self.assertEqual(row3["source_state"], "available")
        self.assertEqual(row3["title"], "完整")
        self.assertEqual(row3["user_name"], "Alice")
        self.assertEqual(row3["tags_json"], '["x"]')
        self.assertEqual(self.plugin.status.report()["metadata_pending"]["count"], 0)
        self.assertTrue(f1.exists() and f2.exists() and f3.exists(), "本地图片不能被删除")
        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["targets"], 3)
        self.assertEqual(report["filled"], 1)
        self.assertEqual(report["lost"], 2)
        self.assertEqual(report["errors"], 0)
        self.assertEqual(report["remaining"], 0)

    # ---------- 限流 ----------

    def test_fill_metadata_retries_after_429_then_succeeds(self):
        self._upsert(5001, title="", user_id=0, user_name="", tags=[])
        self.client.rate_limit_once.add(5001)
        self.client.details[5001] = _detail(5001, title="重试成功", tags=["t"])

        self._fill_one(5001)

        self.assertEqual(self.client.calls.count(5001), 2, "429 后重试同一作品一次")
        self.assertEqual(len(self.rate_limited), 1)
        row = self.plugin.recheck._store.get_work(5001)
        self.assertEqual(row["source_state"], "available")
        self.assertEqual(row["title"], "重试成功")
        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["filled"], 1)
        self.assertEqual(report["errors"], 0)

    def test_fill_metadata_persistent_429_counts_error_and_stops_batch(self):
        self._upsert(5002, title="", user_id=0, user_name="", tags=[])
        self.client.rate_limited.add(5002)
        self._upsert(5003, title="", user_id=0, user_name="", tags=[])
        self.client.details[5003] = _detail(5003, title="后续")

        self._fill_batch()

        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["errors"], 1)
        self.assertEqual(report["filled"], 0)
        self.assertEqual(self.client.calls, [5002, 5002], "持续 429 中断整批，不再请求后续作品")
        self.assertEqual(self.plugin.status.report()["metadata_pending"]["count"], 2)
        row = self.plugin.recheck._store.get_work(5002)
        self.assertEqual(row["source_state"], "available")
        self.assertGreaterEqual(len(self.rate_limited), 1)

    def test_network_error_with_429_in_work_id_is_not_treated_as_rate_limit(self):
        self._upsert(9002, title="", user_id=0, user_name="", tags=[])
        self.client.details[9002] = _detail(9002, title="正常")
        self._upsert(42900123, title="", user_id=0, user_name="", tags=[])
        self.client.error_messages[42900123] = (
            "请求失败（已重试 2 次）: HTTPSConnectionPool(host='app-api.pixiv.net', port=443):"
            " Max retries exceeded with url: /v1/illust/detail?illust_id=42900123"
            " (Caused by NewConnectionError)"
        )

        self._fill_batch()

        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["targets"], 2)
        self.assertEqual(report["filled"], 1)
        self.assertEqual(report["errors"], 1)
        self.assertEqual(report["remaining"], 1)
        self.assertEqual(self.client.calls, [9002, 42900123], "网络错误不中断后续作品")
        self.assertEqual(self.rate_limited, [], "URL 里的 429 不能触发限流冷却")

    def test_empty_illust_response_reports_missing_detail(self):
        self._upsert(5100, title="", user_id=0, user_name="", tags=[])
        self.client.empty.add(5100)

        self._fill_one(5100)

        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["errors"], 1)
        self.assertEqual(report["filled"], 0)
        self.assertEqual(report["remaining"], 1)
        errors = self.plugin.info_fill.state()["task"]["errors"]
        self.assertTrue(any("未返回作品详情" in message for message in errors), errors)
        self.assertFalse(any("查询失败: 200" in message for message in errors), errors)

    # ---------- 取消 ----------

    def test_cancel_interrupts_in_flight_detail_query(self):
        for iid in (6301, 6302):
            self._upsert(iid, title="", user_id=0, user_name="", tags=[])
            self.client.details[iid] = _detail(iid)

        def interrupt(iid: int) -> None:
            if iid == 6301:
                task = self.plugin.info_fill._task
                assert task is not None
                task.cancel()
                raise PixivCancelled("已取消")

        self.client.before_detail = interrupt
        result = self.plugin.register_api()["fill_metadata"]()
        self.assertTrue(result.get("ok"), result)
        self._wait_idle(self.plugin.info_fill)

        state = self.plugin.info_fill.state()
        self.assertEqual(state["task"]["state"], "cancelled")
        self.assertEqual(self.client.calls, [6301], "取消中断在途查询后不再请求后续作品")
        self.assertEqual(state["last_report"]["errors"], 0, "被取消的在途请求不计失败")
        self.assertEqual(state["last_report"]["remaining"], 2)

    def test_fill_metadata_cancel_stops_remaining_items(self):
        for iid in (6001, 6002, 6003):
            self._upsert(iid, title="", user_id=0, user_name="", tags=[])
            self.client.details[iid] = _detail(iid)

        def cancel_after_first(iid: int) -> None:
            if iid == 6001 and self.plugin.info_fill._task is not None:
                self.plugin.info_fill._task.cancel()

        self.client.after_detail = cancel_after_first
        result = self.plugin.register_api()["fill_metadata"]()
        self.assertTrue(result.get("ok"), result)
        self._wait_idle(self.plugin.info_fill)

        state = self.plugin.info_fill.state()
        self.assertEqual(state["task"]["state"], "cancelled")
        self.assertEqual(self.client.calls, [6001], "取消后不再查询后续作品")
        self.assertEqual(state["last_report"]["remaining"], 2)
        self.assertEqual(self.plugin.status.report()["metadata_pending"]["count"], 2)

    # ---------- 互斥 ----------

    def test_info_fill_mutex_with_sync_and_other_tasks(self):
        self._upsert(6101, title="", user_id=0, user_name="", tags=[])
        self.client.details[6101] = _detail(6101)
        with mock.patch.object(self.plugin.runner, "is_running", return_value=True):
            result = self.plugin.register_api()["fill_metadata"]()
        self.assertFalse(result["ok"])
        self.assertIn("同步任务", result["error"])

        class _RunningTask:
            def status(self):
                return {"running": True}

        self.plugin.info_fill._task = _RunningTask()
        try:
            self.assertTrue(self.plugin.guard.other_busy(), "信息补齐计入其他维护任务")
            for method, result in (
                ("fill_metadata", self.plugin.register_api()["fill_metadata"]()),
                ("fill_metadata_one", self.plugin.register_api()["fill_metadata_one"]("6101")),
                ("gif_to_webp_all", self.plugin.register_api()["gif_to_webp_all"]()),
                ("fill_missing_pages", self.plugin.register_api()["fill_missing_pages"]()),
                ("recheck_sources", self.plugin.register_api()["recheck_sources"]()),
                ("download_work", self.plugin.register_api()["download_work"]("6101", False)),
            ):
                self.assertFalse(result["ok"], method)
            self.assertIn("信息补齐正在进行", self.plugin.register_api()["fill_metadata"]()["error"])
            self.assertIn("其他维护任务", self.plugin.register_api()["gif_to_webp_all"]()["error"])
            self.assertIn("其他维护任务", self.plugin.register_api()["recheck_sources"]()["error"])
        finally:
            self.plugin.info_fill._task = None

    def test_fill_metadata_without_pending_returns_error(self):
        result = self.plugin.register_api()["fill_metadata"]()
        self.assertFalse(result["ok"])
        self.assertIn("没有待补元数据", result["error"])
        result = self.plugin.register_api()["fill_metadata_one"]("6999")
        self.assertFalse(result["ok"])
        self.assertIn("不在信息待补列表", result["error"])

    # ---------- unknown 处理 ----------

    def test_unknown_to_local_keeps_local_image_and_marks_source_lost(self):
        local = self._write("pixiv/A/7001.png")
        self.store.add_unknown(7001, "source_lost_author_unknown")
        before = self.plugin.status.report()
        self.assertEqual(before["unknown_works"]["count"], 1)

        result = self.plugin.register_api()["unknown_to_local"]("7001")

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "manual")
        self.assertEqual(result["source_state"], "lost")
        row = self.plugin.recheck._store.get_work(7001)
        self.assertIsNotNone(row)
        self.assertEqual(row["kind"], "manual")
        self.assertEqual(row["source_state"], "lost")
        self.assertEqual(row["urls"], [], "不伪造来源")
        self.assertEqual(row["title"], "")
        self.assertEqual(row["tags_json"], "[]")
        self.assertTrue(row["done"])
        self.assertTrue(local.exists(), "本地真实图片保留")
        status = self.plugin.status.report()
        self.assertEqual(status["unknown_works"]["count"], 0)
        self.assertEqual(status["manual_lost_total"], before["manual_lost_total"] + 1)
        again = self.plugin.register_api()["unknown_to_local"]("7001")
        self.assertFalse(again["ok"])
        self.assertIn("不存在", again["error"])

    def test_unknown_to_local_preserves_existing_work_fields(self):
        self._upsert(7002, title="原标题", user_id=3, user_name="阿三", tags=["t"],
                     kind="following", done=False)
        self.store.add_unknown(7002, "source_lost_author_unknown")

        result = self.plugin.register_api()["unknown_to_local"]("7002")

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "following")
        row = self.plugin.recheck._store.get_work(7002)
        self.assertEqual(row["kind"], "following")
        self.assertFalse(row["done"])
        self.assertEqual(row["title"], "原标题")
        self.assertEqual(row["user_name"], "阿三")
        self.assertEqual(row["source_state"], "lost")
        self.assertEqual(row["urls"], [])
        self.assertEqual(self.plugin.status.report()["unknown_works"]["count"], 0)

    def test_unknown_to_local_mutex(self):
        self.store.add_unknown(7003, "source_lost_author_unknown")
        with mock.patch.object(self.plugin.runner, "is_running", return_value=True):
            result = self.plugin.register_api()["unknown_to_local"]("7003")
        self.assertFalse(result["ok"])
        self.assertIn("同步任务", result["error"])
        self.assertEqual(self.plugin.status.report()["unknown_works"]["count"], 1)

    # ---------- 合并后缺失判定 / 错误分支 ----------

    def test_incomplete_counts_follow_merged_row_values(self):
        # 8001：详情 title 为空，但库里已有旧标题，合并后应算补齐
        self._upsert(8001, title="原题", user_id=0, user_name="", tags=[])
        self.client.details[8001] = _detail(
            8001, title="", user_name="Alice", tags=["t"],
        )
        # 8002：详情仍缺作者名与标签，合并后仍不完整
        self._upsert(8002, title="题", user_id=0, user_name="", tags=[])
        self.client.details[8002] = _detail(
            8002, title="题", user_id=0, user_name="", tags=[],
        )

        self._fill_batch()

        row1 = self.plugin.recheck._store.get_work(8001)
        self.assertEqual(row1["title"], "原题", "详情空标题回退旧值")
        self.assertEqual(row1["user_name"], "Alice")
        self.assertEqual(row1["tags_json"], '["t"]')
        row2 = self.plugin.recheck._store.get_work(8002)
        self.assertEqual(row2["user_name"], "")
        self.assertEqual(row2["tags_json"], "[]")
        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["targets"], 2)
        self.assertEqual(report["filled"], 1)
        self.assertEqual(report["incomplete"], 1)
        self.assertEqual(report["errors"], 0)
        self.assertEqual(report["remaining"], 1)
        pending = self.plugin.status.report()["metadata_pending"]
        self.assertEqual(pending["count"], 1)
        self.assertEqual(pending["items"][0]["id"], 8002)

    def test_auth_failure_counts_errors_and_keeps_pending(self):
        self._upsert(9100, title="", user_id=0, user_name="", tags=[])

        def auth_fail():
            raise PixivError("未配置 refresh_token，请先在设置中填写")

        self.plugin.session.authenticate = auth_fail
        self._fill_batch()

        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["targets"], 1)
        self.assertEqual(report["errors"], 1)
        self.assertEqual(report["filled"], 0)
        self.assertEqual(report["remaining"], 1)
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.plugin.status.report()["metadata_pending"]["count"], 1)
        errors = self.plugin.info_fill.state()["task"]["errors"]
        self.assertTrue(any("Pixiv 登录失败" in message for message in errors), errors)

    def test_mark_lost_false_reports_work_missing(self):
        self._upsert(9200, title="", user_id=0, user_name="", tags=[])
        self.client.missing.add(9200)

        def drop_work(iid: int) -> None:
            self.store.delete_work(iid)

        self.client.before_missing = drop_work
        self._fill_batch()

        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["lost"], 0)
        self.assertEqual(report["errors"], 1)
        self.assertIsNone(self.plugin.recheck._store.get_work(9200))
        errors = self.plugin.info_fill.state()["task"]["errors"]
        self.assertTrue(any("已不在清单中" in message for message in errors), errors)

    def test_single_item_exception_does_not_abort_batch(self):
        self._upsert(9501, title="", user_id=0, user_name="", tags=[])
        malformed = _detail(9501)
        malformed["user"] = {"id": "not-a-number", "name": "X"}
        self.client.details[9501] = malformed
        self._upsert(9502, title="", user_id=0, user_name="", tags=[])
        self.client.details[9502] = _detail(9502, title="后续")

        self._fill_batch()

        report = self.plugin.info_fill.state()["last_report"]
        self.assertEqual(report["targets"], 2)
        self.assertEqual(report["errors"], 1)
        self.assertEqual(report["filled"], 1)
        self.assertEqual(report["remaining"], 1)
        self.assertEqual(self.client.calls, [9501, 9502], "单条异常不终止整批")
        row = self.plugin.recheck._store.get_work(9502)
        self.assertEqual(row["title"], "后续")
        errors = self.plugin.info_fill.state()["task"]["errors"]
        self.assertTrue(any("处理失败" in message for message in errors), errors)

    # ---------- 收尾 / 根固定 ----------

    def test_run_wires_stop_event_and_calls_sync_labels(self):
        self._upsert(9300, title="", user_id=0, user_name="", tags=[])
        self.client.details[9300] = _detail(9300, title="补齐")
        sync_labels = mock.Mock()
        self.plugin.info_fill._sync_labels = sync_labels
        after_task = mock.Mock()
        self.plugin.runner.after_external_task = after_task

        self._fill_one(9300)

        task = self.plugin.info_fill._task
        assert task is not None
        self.assertIs(self.client.stop_events[0], task.stop_event)
        self.assertIsNone(self.client.stop_events[-1])
        sync_labels.assert_called_once_with()
        after_task.assert_called_once_with()
        self.assertFalse(self.plugin.workspace.pinned())
        self.assertEqual(self.plugin.paths.active_depth(), 0)

    def test_sync_labels_failure_does_not_leave_root_pinned(self):
        self._upsert(9400, title="", user_id=0, user_name="", tags=[])
        self.client.details[9400] = _detail(9400, title="补齐")
        self.plugin.info_fill._sync_labels = mock.Mock(side_effect=RuntimeError("boom"))

        self._fill_one(9400)

        state = self.plugin.info_fill.state()
        self.assertEqual(state["task"]["state"], "done")
        self.assertTrue(state["task"]["success"], "显示名同步失败不把任务标成失败")
        self.assertEqual(state["last_report"]["filled"], 1)
        self.assertEqual(self.plugin.status.report()["metadata_pending"]["count"], 0)
        self.assertFalse(self.plugin.workspace.pinned())
        self.assertEqual(self.plugin.paths.active_depth(), 0)

    # ---------- 汇总截断 ----------

    def test_summaries_truncate_over_limit(self):
        for offset in range(105):
            self._upsert(10000 + offset, title="", user_id=0, user_name="", tags=[])
            self.store.add_unknown(20000 + offset, "source_lost_author_unknown")

        status = self.plugin.status.report()
        pending = status["metadata_pending"]
        self.assertEqual(pending["count"], 105)
        self.assertEqual(len(pending["items"]), 100)
        self.assertTrue(pending["truncated"])
        unknown = status["unknown_works"]
        self.assertEqual(unknown["count"], 105)
        self.assertEqual(len(unknown["items"]), 100)
        self.assertTrue(unknown["truncated"])

    # ---------- InfoStore 装配 ----------

    def test_info_store_resolves_workspace_db_and_supports_legacy_db(self):
        from pixiv_sync.info_store import InfoStore

        store = InfoStore(self.plugin.workspace, self.plugin._task_lock)
        self._upsert(9600, title="", user_id=0, user_name="", tags=[])
        self.assertEqual([row["id"] for row in store.metadata_pending()], [9600])
        legacy = InfoStore(self.plugin.workspace.db(), self.plugin._task_lock)
        self.assertEqual([row["id"] for row in legacy.metadata_pending()], [9600])

        other_root = Path(self._tmp.name) / "other-root"
        (other_root / "pixiv").mkdir(parents=True, exist_ok=True)
        self.plugin._resolved_config = dict(self.plugin._resolved_config)
        self.plugin._resolved_config["download_dir"] = str(other_root)
        self.plugin.runner.reset_root_state()
        self.assertEqual(store.metadata_pending(), [], "换根后按新下载根的库取数据")

    def test_set_author_empty_name_only_updates_state(self):
        from pixiv_sync.info_store import InfoStore

        store = InfoStore(self.plugin.workspace, self.plugin._task_lock)
        store.set_author(4321, "原名", "active")
        store.set_author(4321, "   ", "archived")
        author = self.store.authors()[4321]
        self.assertEqual(author["name"], "原名", "空名不覆盖已有作者名")
        self.assertEqual(author["state"], "archived")
        store.set_author(4321, "", "active")
        author = self.store.authors()[4321]
        self.assertEqual(author["name"], "原名")
        self.assertEqual(author["state"], "archived", "active 不回退已归档状态")
        store.set_author(4322, "", "active")
        self.assertEqual(self.store.authors()[4322]["name"], "")

    def test_metadata_pending_prefilter_keeps_exact_boundary_semantics(self):
        # 20001：缺 title；tags_json 非空、无 work_tags 行 → 只缺 title
        self._insert_raw_work(20001, title="", user_name="A", tags_json='["t"]')
        # 20002：作者名只有空格；tags 由 work_tags 行提供 → 只缺 user_name
        self._insert_raw_work(20002, title="题", user_name="  ", tags_json='["t"]',
                              with_tag_row=True)
        # 20003：tags_json 非空但没有 work_tags 行，其余齐全 → 不得出现
        self._insert_raw_work(20003, title="题", user_name="A", tags_json='["t"]')
        # 20004 / 20005：tags_json 为 [] 与空串、无 work_tags 行 → 只缺 tags
        self._insert_raw_work(20004, title="题", user_name="A", tags_json="[]")
        self._insert_raw_work(20005, title="题", user_name="A", tags_json="")
        # 20006：三字段全缺
        self._insert_raw_work(20006, title="", user_name="", tags_json="[]", done=False)
        # 20007：齐全（tags 有 work_tags 行）→ 不得出现
        self._insert_raw_work(20007, title="完整", user_name="作者", tags_json='["x"]',
                              with_tag_row=True)
        # 20008：标题只有空格，tags 由 work_tags 行提供 → 只缺 title
        self._insert_raw_work(20008, title="  ", user_name="作者", tags_json="[]",
                              with_tag_row=True)
        # 20009：标题只有制表符（Python strip 视为空）→ 只缺 title
        self._insert_raw_work(20009, title="\t", user_name="作者", tags_json='["t"]')
        # 20010：tags_json 为空但 work_tags 行存在 → tags 不算缺，其余齐全 → 不得出现
        self._insert_raw_work(20010, title="题", user_name="A", tags_json="[]",
                              with_tag_row=True)
        # 20011：标题只有全角空格 → 只缺 title
        self._insert_raw_work(20011, title="\u3000", user_name="A", tags_json='["t"]')
        # 20012：lost 行即使缺字段也不进入待补
        self._insert_raw_work(20012, title="", user_name="", tags_json="[]",
                              source_state="lost")

        pending = self.plugin.info_fill.pending()
        self.assertEqual(
            [row["id"] for row in pending],
            [20001, 20002, 20004, 20005, 20006, 20008, 20009, 20011],
            "候选预筛不改变命中集合，且仍按 id 排序",
        )
        by_id = {row["id"]: row for row in pending}
        self.assertEqual(by_id[20001]["missing"], ["title"])
        self.assertEqual(by_id[20002]["missing"], ["user_name"])
        self.assertEqual(by_id[20004]["missing"], ["tags"])
        self.assertEqual(by_id[20005]["missing"], ["tags"])
        self.assertEqual(by_id[20006]["missing"], ["title", "user_name", "tags"])
        self.assertFalse(by_id[20006]["done"])
        self.assertEqual(by_id[20008]["missing"], ["title"])
        self.assertEqual(by_id[20009]["missing"], ["title"])
        self.assertEqual(by_id[20011]["missing"], ["title"])
        for excluded in (20003, 20007, 20010, 20012):
            self.assertNotIn(excluded, by_id)

    # ---------- API 表 ----------

    def test_new_api_keys_are_registered(self):
        api = self.plugin.register_api()
        for key in (
            "get_status", "rebuild_following", "fill_metadata", "fill_metadata_one",
            "cancel_metadata_fill",
            "unknown_to_local", "retry_gif_failures", "retry_gif_failure",
            "retry_fill_failures", "retry_fill_failure",
        ):
            self.assertIn(key, api, key)
            self.assertTrue(callable(api[key]), key)


if __name__ == "__main__":
    unittest.main()
