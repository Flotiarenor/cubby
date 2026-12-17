"""重校验（Recheck）的离线用例：真实插件实例 + 假 Pixiv 客户端。"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIXIV_BACKEND = PROJECT_ROOT / "plugins" / "pixiv-sync" / "backend"
for _p in (str(PROJECT_ROOT), str(PIXIV_BACKEND), str(PIXIV_BACKEND / "libs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pixiv_mini import PixivError
from pixiv_sync import recheck as recheck_mod
from pixiv_sync.recheck_store import RecheckStore
from pixiv_sync.source_repair import has_usable_urls, normalize_urls

from shell.backend.tasks import BackgroundTask

PLACEHOLDER_URL = "https://s.pximg.net/common/images/limit_unknown_360.png"


def _load_plugin_class():
    main_path = PIXIV_BACKEND / "main.py"
    spec = importlib.util.spec_from_file_location("pixiv_sync_recheck_plugin_test", str(main_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PixivSyncPlugin


class _StaticLimiter:
    def wait(self, stop_event=None):
        pass


class _RunningTask:
    def status(self):
        return {"running": True}


class _FakeClient:
    def __init__(self):
        self.details = {}
        self.missing = set()
        self.detail_errors = {}
        self.calls = []
        self.stop_events = []

    def set_stop_event(self, event):
        self.stop_events.append(event)

    def illust_detail(self, iid):
        iid = int(iid)
        self.calls.append(iid)
        if iid in self.detail_errors:
            raise self.detail_errors[iid]
        if iid in self.missing:
            raise PixivError(f"GET /v1/illust/detail HTTP 404: {iid}")
        detail = self.details.get(iid)
        if detail is None:
            raise PixivError(f"GET /v1/illust/detail HTTP 404: {iid}")
        return {"illust": detail}


def _detail(iid: int, *, user_id: int = 1, user_name: str = "A", tags=None,
            urls=None, work_type: str = "illust"):
    return {
        "id": iid, "type": work_type, "title": f"w{iid}", "page_count": 1,
        "create_date": "2026-01-01T00:00:00+00:00",
        "user": {"id": user_id, "name": user_name},
        "tags": [{"name": t} for t in (tags or [])],
        "urls": urls if urls is not None else [f"https://img/{iid}.jpg"],
    }


def _item(iid: int, *, urls=None, user_id: int = 1, user_name: str = "A",
          title=None, done: bool = False, kind_type: str = "illust"):
    return {
        "id": iid, "type": kind_type, "title": title if title is not None else f"w{iid}",
        "page_count": 1, "create_date": "2026-01-01T00:00:00+00:00",
        "user": {"id": user_id, "name": user_name},
        "urls": urls if urls is not None else [f"https://img/{iid}.jpg"],
        "tags": [], "done": done,
    }


class RecheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin_class = _load_plugin_class()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "pixiv" / "A").mkdir(parents=True)
        (self.root / "pixiv" / "B").mkdir(parents=True)
        (self.root / "pixiv" / "ふらっしゃー").mkdir(parents=True)
        original = getattr(self.plugin_class, "_resolved_config", None)
        self.plugin_class._resolved_config = {"download_dir": str(self.root)}
        try:
            self.plugin = self.plugin_class({"name": "pixiv-sync"}, {"directories": {}})
        finally:
            self.plugin_class._resolved_config = original
        self.plugin.session.authenticate = lambda: None
        self.plugin.session.limiter = _StaticLimiter()
        self.client = _FakeClient()
        self.plugin._pixiv_client = self.client
        self.plugin.recheck._interval = 0
        self.store = self.plugin.recheck._store

    def tearDown(self):
        self.plugin.on_unload()
        self._tmp.cleanup()

    def _write(self, rel: str, data: bytes = b"x") -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    # ---------- 重校验主流程 ----------

    def test_recheck_imports_available_and_binds_lost_authors(self):
        self._write("pixiv/A/1001.png")
        self._write("pixiv/ふらっしゃー/1002.png")
        self._write("pixiv/B/1006.png")
        self._write("pixiv/A/1008.png")
        self.client.details[1001] = _detail(1001, user_id=11, user_name="Alice", tags=["tag1"])
        detail_1008 = _detail(1008, user_id=12, user_name="Bob")
        detail_1008["page_count"] = 2
        self.client.details[1008] = detail_1008
        # 1002 详情 404，按别名绑定旧账号
        self.client.missing.add(1002)
        # 1006 404 且作者未知 -> unknown
        self.client.missing.add(1006)
        self.store.set_author(102659495, "ふらっしゃー", "archived")
        self.store.set_alias("ふらっしゃー", 102659495)

        task = BackgroundTask(kind="test")
        self.plugin.recheck._run(task)

        works = self.store.list_works()
        self.assertEqual(works[1001]["source_state"], "available")
        self.assertEqual(works[1001]["user_id"], 11)
        self.assertEqual(works[1001]["kind"], "manual")
        self.assertTrue(works[1001]["done"])
        conn = self.plugin._db().conn()
        tags = [row[0] for row in conn.execute(
            "SELECT t.name FROM work_tags wt JOIN tags t ON t.id=wt.tag_id WHERE wt.work_id=1001"
        )]
        self.assertEqual(tags, ["tag1"])
        self.assertEqual(works[1002]["source_state"], "lost")
        self.assertEqual(works[1002]["user_id"], 102659495)
        self.assertEqual(works[1002]["urls"], [])
        self.assertNotIn(1006, works)
        self.assertFalse(works[1008]["done"])
        self.assertEqual(self.plugin.recheck._last_report["incomplete"], 1)
        self.assertEqual(self.plugin.recheck._last_report["unknown"], 1)
        # 任务 client 挂了取消令牌，收尾清空；根固定已解除
        self.assertIs(self.client.stop_events[0], task.stop_event)
        self.assertIsNone(self.client.stop_events[-1])
        self.assertEqual(self.plugin.paths.active_depth(), 0)
        status = self.plugin.status.report()
        self.assertEqual(status["manual_total"], 3)
        self.assertEqual(status["manual_done"], 2)
        self.assertEqual(status["manual_incomplete"], 1)
        self.assertEqual(status["manual_available_total"], 2)
        self.assertEqual(status["manual_available_done"], 1)
        self.assertEqual(status["manual_available_incomplete"], 1)
        self.assertEqual(status["manual_lost_total"], 1)

    def test_recheck_incomplete_ignores_pending_lists_and_counts_imported_by_state(self):
        # 待下清单（following/done=0）不应被算进重校验的「缺页」
        self.plugin._db().save_pending("following", [_item(2001, done=False)], {})
        self.plugin.recheck._run(BackgroundTask(kind="test"))
        self.assertEqual(self.plugin.recheck._last_report["targets"], 0)
        self.assertEqual(self.plugin.recheck._last_report["incomplete"], 0)

        # 本地真图导入后缺页 -> incomplete+1；详情全占位 URL 被降为 lost -> imported 不计
        detail = _detail(2002)
        detail["page_count"] = 2
        self.client.details[2002] = detail
        self._write("pixiv/A/2002.png")
        self.client.details[2003] = _detail(2003, urls=[PLACEHOLDER_URL])
        self._write("pixiv/A/2003.png")
        self.plugin.recheck._run(BackgroundTask(kind="test"))
        report = self.plugin.recheck._last_report
        self.assertEqual(report["imported"], 1)
        self.assertEqual(report["incomplete"], 1)
        self.assertEqual(self.store.get_work(2002)["source_state"], "available")
        self.assertFalse(self.store.get_work(2002)["done"])
        self.assertEqual(self.store.get_work(2003)["source_state"], "lost")
        self.assertEqual(self.store.get_work(2003)["urls"], [])

    def test_recheck_reconciles_available_author_folder_and_notifies_host(self):
        self._write("pixiv/OldName/3001.png")
        self.client.details[3001] = _detail(3001, user_id=33, user_name="New/Name")
        calls = []
        self.plugin.recheck._invalidate_host = calls.append

        self.plugin.recheck._run(BackgroundTask(kind="test"))

        self.assertFalse((self.root / "pixiv" / "OldName").exists())
        self.assertTrue((self.root / "pixiv" / "NewName" / "3001.png").exists())
        cache = self.plugin.recheck._paths.artists_file()
        self.assertIn('"33": "NewName"', cache.read_text(encoding="utf-8"))
        self.assertEqual(calls, ["pixiv-sync:recheck-rename"])

    def test_recheck_reconciles_slash_name_without_moving_folder(self):
        self._write("pixiv/トプtopu/142993384.png")
        self.client.details[142993384] = _detail(
            142993384, user_id=5850450, user_name="トプ/topu")
        calls = []
        self.plugin.recheck._invalidate_host = calls.append

        self.plugin.recheck._run(BackgroundTask(kind="test"))

        self.assertTrue((self.root / "pixiv" / "トプtopu" / "142993384.png").exists())
        self.assertFalse((self.root / "pixiv" / "トプ_topu").exists())
        cache = self.plugin.recheck._paths.artists_file()
        self.assertIn('"5850450": "トプtopu"', cache.read_text(encoding="utf-8"))
        self.assertEqual(calls, [])

    def test_recheck_removes_placeholders_and_marks_unavailable(self):
        ph1 = self._write("pixiv/A/1003.png")
        ph2 = self._write("pixiv/A/1004.png")
        ph3 = self._write("pixiv/A/1007.png")
        self.plugin.recheck._is_placeholder = lambda p: p.name in (
            "1003.png", "1004.png", "1007.png")
        self.client.details[1003] = _detail(1003)  # 详情 200 的占位图仍按 unavailable
        self.client.missing.add(1004)
        self.client.missing.add(1007)
        self.store.upsert_work("following", {
            "id": 1004, "type": "illust", "title": "", "page_count": 1,
            "user": {"id": 0, "name": ""}, "urls": [PLACEHOLDER_URL],
            "tags": [], "done": True,
        }, "available")
        # 404 占位清理时用原 works 行回填作者/标题/source_url
        self.store.upsert_work("following", _item(
            1007, title="Known title", user_id=42, user_name="Author",
            urls=["https://img/1007.jpg"],
        ), "available")
        self.plugin.records.downloaded().update({1003, 1004, 1007})
        self.plugin.records.save_downloaded()

        self.plugin.recheck._run(BackgroundTask(kind="test"))

        self.assertFalse(ph1.exists())
        self.assertFalse(ph2.exists())
        self.assertFalse(ph3.exists())
        self.assertNotIn(1003, self.plugin.records.downloaded())
        self.assertNotIn(1004, self.plugin.records.downloaded())
        self.assertNotIn(1004, self.store.list_works())
        conn = self.plugin._db().conn()
        rows = dict(conn.execute("SELECT id, reason FROM unavailable").fetchall())
        self.assertEqual(rows.get(1003), "placeholder")
        self.assertEqual(rows.get(1004), "placeholder_404")
        row1007 = conn.execute(
            "SELECT reason, user_id, user_name, title, source_url"
            " FROM unavailable WHERE id=1007").fetchone()
        self.assertEqual(row1007[0], "placeholder_404")
        self.assertEqual(row1007[1], 42)
        self.assertEqual(row1007[2], "Author")
        self.assertEqual(row1007[3], "Known title")
        self.assertEqual(row1007[4], "https://img/1007.jpg")

    def test_recheck_resets_old_ugoira_gif(self):
        self._write("pixiv/A/1005.gif")
        self.store.upsert_work("following", {
            "id": 1005, "type": "ugoira", "title": "gif", "page_count": 1,
            "user": {"id": 5, "name": "A"}, "urls": [], "tags": [], "done": True,
        }, "available")
        self.plugin.records.downloaded().add(1005)
        self.plugin.records.save_downloaded()
        self.client.missing.add(1005)

        self.plugin.recheck._run(BackgroundTask(kind="test"))

        self.assertNotIn(1005, self.plugin.records.downloaded())
        self.assertFalse(self.store.list_works()[1005]["done"])
        self.assertEqual(self.plugin.recheck._last_report["old_ugoira"], 1)

    def test_recheck_requeues_local_only_old_ugoira_gif(self):
        self._write("pixiv/A/1301.gif")
        self.client.details[1301] = _detail(
            1301, work_type="ugoira", urls=["https://img/1301.zip"])
        self.plugin.records.downloaded().add(1301)
        self.plugin.records.save_downloaded()

        self.plugin.recheck._run(BackgroundTask(kind="test"))

        row = self.store.get_work(1301)
        self.assertIsNotNone(row, "无 works 行的本地旧 ugoira GIF 应补入 manual 待补")
        self.assertEqual(row["kind"], "manual")
        self.assertEqual(row["source_state"], "available")
        self.assertFalse(row["done"])
        self.assertNotIn(1301, self.plugin.records.downloaded())
        self.assertEqual(self.plugin.recheck._last_report["old_ugoira"], 1)

    def test_recheck_skips_zero_byte_files(self):
        self._write("pixiv/A/1201.png", b"")
        self.client.details[1201] = _detail(1201)

        self.plugin.recheck._run(BackgroundTask(kind="test"))

        self.assertIsNone(self.store.get_work(1201))
        self.assertEqual(self.plugin.recheck._last_report["targets"], 0)
        self.assertEqual(self.plugin.recheck._last_report["imported"], 0)

    # ---------- 429 与取消令牌 ----------

    def test_fetch_treats_only_http_429_as_rate_limit(self):
        self.client.detail_errors[9001] = PixivError(
            "请求失败（已重试 3 次）: 作品 429001 超时")
        self.client.detail_errors[9002] = PixivError(
            "GET /v1/illust/detail HTTP 429: 9002")
        self.client.detail_errors[9003] = PixivError(
            "GET /v1/illust/detail HTTP 404: 9003")

        self.assertEqual(self.plugin.recheck._fetch(self.client, 9001), (None, None))
        self.assertEqual(self.plugin.recheck._fetch(self.client, 9002), (429, None))
        self.assertEqual(self.plugin.recheck._fetch(self.client, 9003), (404, None))

    def test_recheck_429_cools_then_retries_same_target(self):
        self._write("pixiv/A/9101.png")
        self.client.detail_errors[9101] = PixivError(
            "GET /v1/illust/detail HTTP 429: 9101")
        with mock.patch.object(recheck_mod, "COOLDOWN_SECONDS", 0.0):
            self.plugin.recheck._run(BackgroundTask(kind="test"))

        report = self.plugin.recheck._last_report
        self.assertEqual(report["targets"], 1)
        self.assertEqual(report["errors"], 1)
        self.assertEqual(self.client.calls, [9101, 9101])
        self.assertIsNone(self.store.get_work(9101))

    # ---------- RecheckStore ----------

    def test_store_repair_is_explicit_and_idempotent(self):
        conn = self.plugin._db().conn()
        conn.execute(
            "INSERT OR REPLACE INTO works(id, kind, title, page_count, urls, done, source_state)"
            " VALUES(144526859, 'manual', '', 8, ?, 1, 'available')",
            ('["' + PLACEHOLDER_URL + '"]',),
        )
        conn.execute("DELETE FROM meta WHERE key='source_repair_v1'")
        conn.commit()

        store = RecheckStore(self.plugin.workspace, self.plugin._task_lock)
        # 构造不写库：修理前仍是 available
        self.assertEqual(store.get_work(144526859)["source_state"], "available")
        self.assertEqual(store.repair_placeholder_sources(), 1)
        row = store.get_work(144526859)
        self.assertEqual(row["source_state"], "lost")
        self.assertEqual(row["urls"], [])
        self.assertEqual(store.repair_placeholder_sources(), 0, "meta 标记保证幂等")
        store.upsert_work("manual", {
            "id": 144526860, "page_count": 1,
            "urls": [PLACEHOLDER_URL],
            "user": {"id": 63406008, "name": ""},
        }, "available")
        self.assertEqual(store.get_work(144526860)["source_state"], "lost")

    def test_store_legacy_worksdb_argument_still_supported(self):
        store = RecheckStore(self.plugin._db(), self.plugin._task_lock)
        store.upsert_work("manual", _item(1501), "available")
        self.assertEqual(store.get_work(1501)["source_state"], "available")

    def test_store_repair_failure_only_warns(self):
        class _BrokenDB:
            def conn(self):
                raise RuntimeError("works.db 不可用")

        class _BrokenWorkspace:
            def db(self):
                return _BrokenDB()

        store = RecheckStore(_BrokenWorkspace(), self.plugin._task_lock)
        with self.assertLogs("pixiv_sync.recheck_store", level="WARNING") as captured:
            self.assertEqual(store.repair_placeholder_sources(), 0)
        self.assertTrue(any("占位来源修理" in line or "清单库" in line
                            for line in captured.output))

    def test_store_follows_workspace_db_after_root_change(self):
        self.plugin.paths.root = lambda: self.root  # type: ignore[method-assign]
        store = RecheckStore(self.plugin.workspace, self.plugin._task_lock)
        store.upsert_work("manual", _item(1601), "available")
        self.assertIsNotNone(store.get_work(1601))
        self.assertEqual(store.repair_placeholder_sources(), 0)

        new_root = self.root / "second-root"
        (new_root / "pixiv" / "A").mkdir(parents=True)
        try:
            self.plugin.paths.root = lambda: new_root  # type: ignore[method-assign]
            self.plugin.workspace.close_db()
            db = self.plugin.workspace.db()
            conn = db.conn()
            conn.execute(
                "INSERT OR REPLACE INTO works(id, kind, urls, done, source_state)"
                " VALUES(1602, 'manual', ?, 1, 'available')",
                ('["' + PLACEHOLDER_URL + '"]',),
            )
            conn.commit()
            self.assertIsNone(store.get_work(1601), "换根后应读新根的库")
            self.assertEqual(store.get_work(1602)["source_state"], "available")
            # 新根库的标记不存在，显式修理应作用到新根
            self.assertEqual(store.repair_placeholder_sources(), 1)
            self.assertEqual(store.get_work(1602)["source_state"], "lost")
        finally:
            self.plugin.paths.root = lambda: self.root  # type: ignore[method-assign]

    def test_store_normalises_non_list_urls(self):
        self.assertFalse(has_usable_urls(None))
        self.assertFalse(has_usable_urls(123))
        self.assertTrue(has_usable_urls("https://img/a.jpg"))
        self.assertFalse(has_usable_urls(PLACEHOLDER_URL))
        self.assertEqual(normalize_urls("https://img/a.jpg"), ["https://img/a.jpg"])
        self.assertEqual(normalize_urls(None), [])

        store = RecheckStore(self.plugin.workspace, self.plugin._task_lock)
        store.upsert_work("manual", {
            "id": 1701, "urls": "https://img/1701.jpg",
            "user": {"id": 1, "name": "A"},
        }, "available")
        row = store.get_work(1701)
        self.assertEqual(row["urls"], ["https://img/1701.jpg"])
        self.assertEqual(row["source_state"], "available")
        store.upsert_work("manual", {
            "id": 1702, "urls": None, "user": {"id": 1, "name": "A"},
        }, "available")
        row2 = store.get_work(1702)
        self.assertEqual(row2["urls"], [])
        self.assertEqual(row2["source_state"], "lost")

    def test_store_set_author_empty_name_keeps_existing_name(self):
        store = RecheckStore(self.plugin.workspace, self.plugin._task_lock)
        store.set_author(77, "Known", "archived")
        store.set_author(77, "", "active")
        self.assertEqual(store.authors()[77], {"name": "Known", "state": "archived"})
        store.set_author(88, "Keep", "active")
        store.set_author(88, "", "archived")
        self.assertEqual(store.authors()[88], {"name": "Keep", "state": "archived"})

    def test_store_get_work_reads_single_row(self):
        store = RecheckStore(self.plugin.workspace, self.plugin._task_lock)
        store.upsert_work("manual", _item(1801, title="T1801"), "available")
        self.assertIsNone(store.get_work(199999))
        row = store.get_work(1801)
        self.assertIsNotNone(row)
        self.assertEqual(row["title"], "T1801")

    # ---------- 清单写入规则与断点 ----------

    def test_db_write_paths_apply_placeholder_rule(self):
        db = self.plugin._db()
        db.save_pending("following", [_item(1901, urls=[PLACEHOLDER_URL])], {})
        self.assertEqual(self.store.get_work(1901)["source_state"], "lost")
        self.assertEqual(self.store.get_work(1901)["urls"], [])

        mixed = _item(1902, urls=[PLACEHOLDER_URL, "https://img/1902.jpg"])
        db.save_pending("following", [mixed], {})
        row = self.store.get_work(1902)
        self.assertEqual(row["source_state"], "available")
        self.assertEqual(row["urls"], [PLACEHOLDER_URL, "https://img/1902.jpg"])

        _items, _scan = db.load_pending("following")
        db.replace_artist("following", 1, [_item(1903, urls=[PLACEHOLDER_URL])], {})
        self.assertEqual(self.store.get_work(1903)["source_state"], "lost")

    def test_replace_artist_scan_none_keeps_breakpoint(self):
        db = self.plugin._db()
        db.save_pending("following", [_item(2001)], {"done_uids": [1], "complete": True})
        db.replace_artist("following", 1, [_item(2002)], None)
        items, scan = db.load_pending("following")
        self.assertEqual(scan, {"done_uids": [1], "complete": True})
        self.assertEqual([it["id"] for it in items], [2002])

    # ---------- 互斥文案 ----------

    def test_maintenance_refusal_uses_generic_busy_text(self):
        self.plugin.recheck._task = _RunningTask()
        try:
            result = self.plugin.maintenance.refresh_downloaded()
        finally:
            self.plugin.recheck._task = None
        self.assertFalse(result["ok"])
        self.assertIn("其他维护任务", result["error"])


if __name__ == "__main__":
    unittest.main()
