"""「校验内容」把缺页作品重新入队的插件层测试（走真实的 PixivSyncPlugin）。

链路：本地半截文件（3 页只有 p0）→ `verify_downloaded` 移出去重集合 + 重置 done
→ 下次同步开始前的旧图导入不再把 id 认回来 → 下载阶段只补缺的页，补齐后重新入记。

运行：
    venv/bin/python -m unittest tests.test_pixiv_sync_verify -v
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIXIV_BACKEND = PROJECT_ROOT / "plugins" / "pixiv-sync" / "backend"
for _p in (str(PROJECT_ROOT), str(PIXIV_BACKEND), str(PIXIV_BACKEND / "libs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pixiv_sync import download, store

from shell.backend.freshness import engine_for


def _load_plugin_class():
    main_path = PIXIV_BACKEND / "main.py"
    spec = importlib.util.spec_from_file_location("pixiv_sync_plugin_test", str(main_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PixivSyncPlugin


class _FakeImageClient:
    """只记真正会发起的下载：文件已存在时按 pixiv_mini 语义返回 False（不覆盖）。"""

    def __init__(self):
        self.requested = []

    def download(self, url: str, path: str = ".", name: str | None = None) -> bool:
        target = Path(path) / name
        if target.exists() and target.stat().st_size > 0:
            return False
        self.requested.append(url)
        Path(path).mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
        return True


class PixivSyncVerifyTests(unittest.TestCase):
    """一件 3 页作品只下到第 0 页：修复链路必须把它补齐且不被旧图导入撤销。"""

    WORK_ID = 4242
    DONE_ID = 777

    @classmethod
    def setUpClass(cls):
        cls.plugin_class = _load_plugin_class()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work_dir = self.root / "pixiv" / "A" / str(self.WORK_ID)
        self.work_dir.mkdir(parents=True)
        (self.work_dir / f"{self.WORK_ID}_p0.jpg").write_bytes(b"x")

        cache = self.root / ".cache" / "pixiv-sync"
        cache.mkdir(parents=True)
        (cache / "downloaded_ids.json").write_text(
            json.dumps({"ids": [self.WORK_ID, self.DONE_ID]}), encoding="utf-8"
        )
        (cache / "failed_ids.json").write_text(json.dumps({"ids": []}), encoding="utf-8")

        original = getattr(self.plugin_class, "_resolved_config", None)
        self.plugin_class._resolved_config = {"download_dir": str(self.root)}
        try:
            self.plugin = self.plugin_class({"name": "pixiv-sync"}, {"directories": {}})
        finally:
            self.plugin_class._resolved_config = original

        self.plugin._db().save_pending(
            "following",
            [{
                "id": self.WORK_ID,
                "type": "illust",
                "title": "half",
                "page_count": 3,
                "create_date": "2025-07-09T00:02:37+09:00",
                "user": {"id": 1, "name": "A"},
                "urls": ["u0", "u1", "u2"],
                "tags": [],
                "done": False,
            }],
            {"complete": True},
        )
        self.plugin._db().mark_done("following", [self.WORK_ID])

    def tearDown(self):
        self.plugin.on_unload()  # 关 SQLite：Windows 下不关连接临时目录删不掉（WinError 32）
        self._tmp.cleanup()

    def _done(self) -> bool:
        items, _ = self.plugin._db().load_pending("following")
        return next(i["done"] for i in items if i["id"] == self.WORK_ID)

    def _verify_sync(self):
        """同步跑一次全量校验。

        `verify_downloaded` 现在启动后台任务（面板上要有进度条），测试里不等线程，
        直接走引擎的同一条路径拿审计结果——两条路径共用 `on_verified` 钩子。
        """
        report = engine_for(self.plugin).verify()
        return report.get("audited") or {}

    def test_verify_requeues_incomplete_work(self):
        """校验内容：缺页作品移出去重集合、done 归 0，本地无文件的失效 id 同样移除。"""
        self.assertTrue(self._done())  # 旧状态：半截下载被当成已下载

        result = self._verify_sync()

        self.assertEqual(result["incomplete"], 1)
        self.assertEqual(result["stale_removed"], 1)  # 777 本地无文件
        self.assertEqual(store.load_ids(self.plugin._ids_file()), set())
        self.assertFalse(self._done())

    def test_imported_work_is_marked_done_in_the_list(self):
        """导入的作品在清单里要变成已下载，而不是被两边各算一次。

        回归：导入只改 ids、不写清单 done，面板会把同一件作品同时算进「关注待下」
        （按清单 done 统计）与「其他作品」（按 ids 统计），待下永远不归零。
        """
        extra = self.root / "pixiv" / "B" / "556.jpg"
        extra.parent.mkdir(parents=True)
        extra.write_bytes(b"x")
        self.plugin._db().save_pending(
            "bookmarks",
            [{
                "id": 556,
                "type": "illust",
                "title": "manual",
                "page_count": 1,
                "create_date": "2026-01-02T00:00:00+09:00",
                "user": {"id": 2, "name": "B"},
                "urls": ["u"],
                "tags": [],
                "done": False,
            }],
            {"complete": True},
        )

        result = self._verify_sync()
        report = self.plugin.status.report()

        self.assertEqual(result["imported"], 1)
        self.assertEqual(report["bookmarks_done"], 1)
        self.assertEqual(report["pending_bookmarks"], 0)
        self.assertEqual(report["other_done"], 0)

    def test_sync_import_does_not_take_partial_work_back(self):
        """校验内容之后，同步开始前的旧图导入不会把缺页作品重新认成已下载。"""
        self._verify_sync()

        found = self.plugin._scan_existing_ids()

        self.assertEqual(found, 0)  # 本地只有缺页作品的文件，一个都不并入
        self.assertNotIn(self.WORK_ID, self.plugin._load_ids())

    def test_download_fills_only_missing_pages_and_records_again(self):
        """重新入队后同步只补缺的页；补齐后作品重新入去重集合、清单 done 置 1。"""
        self._verify_sync()
        self.plugin._scan_existing_ids()
        client = _FakeImageClient()
        self.plugin._pixiv_client = client
        task = {"done": 0, "downloaded": 0, "failed": 0, "skipped": 0, "current": ""}

        download.download_pending(
            self.plugin, task, self.plugin._load_ids(), set(), "following"
        )

        self.assertEqual(client.requested, ["u1", "u2"])  # p0 不再重下
        self.assertEqual(
            sorted(f.name for f in self.work_dir.iterdir()),
            [f"{self.WORK_ID}_p0.jpg", f"{self.WORK_ID}_p1.jpg", f"{self.WORK_ID}_p2.jpg"],
        )
        self.assertIn(self.WORK_ID, self.plugin._load_ids())
        self.assertTrue(self._done())
        self.assertEqual(task["failed"], 0)
        self.assertEqual(task["downloaded"], 1)

    def test_cancel_task_takes_effect_immediately(self):
        """取消立刻定稿：不等后台线程走到下一个检查点。"""
        runner = self.plugin.runner
        runner._task = {
            "kind": "following", "state": "running", "done": 0, "total": 10,
            "downloaded": 0, "skipped": 0, "failed": 0, "current": "正在下载",
            "started_at": 0.0, "phase_started_at": 0.0, "finished_at": None, "error": "",
        }

        result = runner.cancel_task()

        self.assertTrue(result["ok"])
        self.assertTrue(runner.cancel_event.is_set())
        self.assertEqual(runner._task["state"], "cancelled")
        self.assertIsNotNone(runner._task["finished_at"])
        # 落盘也是立刻的：进程重启后读到的就是已取消，不会回到 running
        saved = json.loads(self.plugin._tasks_file().read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "cancelled")

    def test_cancel_task_is_noop_when_idle(self):
        runner = self.plugin.runner
        runner._task = {"kind": "following", "state": "done"}
        self.assertEqual(runner.cancel_task(), {"ok": True})
        self.assertEqual(runner._task["state"], "done")

    def test_cancel_during_login_finishes_cancelled(self):
        """取消发生在登录后：任务走 cancelled 分支，不能抛 AttributeError。

        这条锁住的是取消状态只能经 `cancel_event` / `cancel_flag` 访问；曾经
        取消改成令牌后 `_run_sync` 里还留着 `self._cancel_flag`，一点取消就
        `AttributeError` 把任务记成失败。
        """
        runner = self.plugin.runner

        def fake_auth():
            runner.cancel_flag = True

        runner._session.authenticate = fake_auth
        runner._run_sync("following")

        task = runner.task_snapshot()
        self.assertEqual(task["state"], "cancelled")
        self.assertEqual(task["finished_at"] is not None, True)

    def test_runner_source_has_no_removed_cancel_attribute(self):
        source = (PIXIV_BACKEND / "pixiv_sync" / "runner.py").read_text(encoding="utf-8")
        self.assertNotIn("self._cancel_flag", source)
        self.assertIn("self._cancel_event", source)

    # ===== 统一刷新基建（同步 / 校验）=====

    def _engine(self):
        engine = engine_for(self.plugin)
        self.assertIsNotNone(engine, 'pixiv-sync 必须声明 freshness_spec()')
        engine.spec.min_sync_interval = 0.0
        return engine

    def test_passive_sync_rebuilds_ids_from_disk(self):
        """被动同步走指纹库：手动放入的完整作品会被并入，半截/失效的不算。"""
        extra = self.root / "pixiv" / "B" / "8888"
        extra.mkdir(parents=True)
        (extra / "8888_p0.jpg").write_bytes(b"x")

        self._engine().sync("", force=True)

        ids = self.plugin._load_ids()
        self.assertIn(8888, ids, "手动放入的完整作品要能识别（旧图导入）")
        self.assertNotIn(self.WORK_ID, ids, "缺页作品仍不算已下载")
        self.assertNotIn(self.DONE_ID, ids, "本地无文件的失效 id 要被移出")
        self.assertEqual(store.load_ids(self.plugin._ids_file()), ids)

    def test_ids_are_updated_in_place(self):
        """ids 必须**就地**增删：`_run_sync` 持有同一个 set 对象，换对象会丢记录。"""
        held = self.plugin._load_ids()

        self._engine().sync("", force=True)

        self.assertIs(held, self.plugin._load_ids(), "不能把 _downloaded_ids 换成新对象")
        self.assertEqual(held, self.plugin._load_ids(), "持有方必须看到同一份内容")

    def test_zero_byte_fragment_is_not_a_page(self):
        """0 字节残片不算有效页（否则半截下载会被判成下全了），并按旧行为清掉。"""
        fragment = self.work_dir / f"{self.WORK_ID}_p1.jpg"
        fragment.write_bytes(b"")

        self._engine().sync("", force=True)

        self.assertFalse(fragment.exists(), "0 字节残片要顺手清掉")
        self.assertNotIn(self.WORK_ID, self.plugin._load_ids())

    # ===== 维护入口的并发保护与状态投影 =====

    def test_refresh_downloaded_refuses_while_sync_runs(self):
        """同步任务在跑时「刷新记录」直接返回占用：两条路都会就地改同一个集合。"""
        gate = threading.Event()
        worker = threading.Thread(target=gate.wait, args=(10,), daemon=True)
        worker.start()
        self.plugin.runner._thread = worker
        self.plugin.runner._cancel_event.clear()
        try:
            result = self.plugin.maintenance.refresh_downloaded()
        finally:
            gate.set()
            worker.join(timeout=5)
            self.plugin.runner._thread = None

        self.assertFalse(result["ok"])
        self.assertIn("同步任务进行中", result["error"])

    def test_refresh_downloaded_still_works_when_idle(self):
        """空闲时照常走一遍同步并回报结果（占用判据不能把正常路径也挡掉）。"""
        result = self.plugin.maintenance.refresh_downloaded()

        self.assertTrue(result["ok"])
        self.assertIn("stale_removed", result)

    def test_status_projects_index_version_fields(self):
        """面板要判断「索引是否待更新」，状态里就得有这两个字段。"""
        library = self.plugin.status.report()["library"]

        self.assertIn("version_stale", library)
        self.assertIn("stale_dirs", library)
        self.assertIsInstance(library["version_stale"], bool)
        self.assertIsInstance(library["stale_dirs"], int)

    # ===== 停止校验 =====

    def test_cancel_verify_is_benign_when_idle(self):
        """没有校验任务时取消按幂等成功处理：刚结束的校验不能报成无原因的失败。"""
        result = self.plugin.maintenance.cancel_verify()

        self.assertTrue(result["ok"], result)
        self.assertFalse(result.get("cancelled"), result)

    def test_cancel_verify_explains_passive_sync_phase(self):
        """被动同步占用索引时没有可取消的校验任务，失败原因要说明当前阶段。"""
        engine = self._engine()
        seen = []
        original = engine.spec.derive

        def derive(items):
            seen.append(self.plugin.maintenance.cancel_verify())
            return original(items) if original is not None else {"count": len(items)}

        engine.spec.derive = derive
        try:
            engine.sync("", force=True)
        finally:
            engine.spec.derive = original

        self.assertTrue(seen, "被动同步必须走到 derive 钩子")
        self.assertFalse(seen[0]["ok"], seen)
        self.assertIn("同步", seen[0].get("error", ""), "没有可取消的校验时要说明当前阶段")
        self.assertNotIn("未知错误", seen[0].get("error", ""))

    def test_cancel_verify_stops_running_verify(self):
        """校验任务在跑时取消请求要被接受，任务进入 cancelled 并释放占用。"""
        engine = self._engine()
        entered = threading.Event()
        release = threading.Event()
        original = engine.spec.derive

        def derive(items):
            entered.set()
            release.wait(5)
            return original(items) if original is not None else {"count": len(items)}

        engine.spec.derive = derive
        try:
            started = engine.start_verify()
            self.assertTrue(started.get("started"), started)
            self.assertTrue(entered.wait(5), "校验应走到 derive 钩子")

            result = self.plugin.maintenance.cancel_verify()
            self.assertTrue(result["ok"], result)
            self.assertTrue(result.get("cancelled"), result)

            release.set()
            deadline = time.time() + 5
            while time.time() < deadline and engine.state()["busy"]:
                time.sleep(0.02)
            state = engine.state()
            self.assertFalse(state["busy"], state)
            self.assertEqual((state.get("task") or {}).get("state"), "cancelled", state)
        finally:
            release.set()
            engine.spec.derive = original
            task = engine._task
            thread = getattr(task, "_thread", None)
            if thread is not None:
                thread.join(5)


if __name__ == "__main__":
    unittest.main()
