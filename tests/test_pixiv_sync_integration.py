"""共享层集成用例：任务级 client、启动守卫、根固定与状态轮询兜底。"""

from __future__ import annotations

import contextvars
import importlib.util
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIXIV_BACKEND = PROJECT_ROOT / "plugins" / "pixiv-sync" / "backend"
for _p in (str(PROJECT_ROOT), str(PIXIV_BACKEND), str(PIXIV_BACKEND / "libs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pixiv_sync.limiter import RateLimiter, RequestMetrics
from pixiv_sync.session import PixivSession


def _load_plugin_class():
    main_path = PIXIV_BACKEND / "main.py"
    spec = importlib.util.spec_from_file_location(
        "pixiv_sync_integration_plugin_test", str(main_path)
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PixivSyncPlugin


class _Settings:
    def __init__(self, values):
        self._values = dict(values)

    def setting(self, key, default=None):
        return self._values.get(key, default)


class _Host:
    def __init__(self, root):
        self._root = root

    def get_data_root(self):
        return str(self._root)

    def list_roots(self):
        return [{"path": str(self._root), "prefix": ""}]

    def invalidate_derived(self, reason):
        return None

    def get_directory_labels(self):
        return {}

    def apply_directory_labels(self, labels=None, renames=None):
        return {"success": True}


class RequestMetricsTests(unittest.TestCase):
    def test_rate_limiter_counts_waits_and_metrics_records_delta(self):
        limiter = RateLimiter(rate=10.0)
        before = limiter.calls
        limiter.wait()
        limiter.wait()
        self.assertEqual(limiter.calls - before, 2)

        metrics = RequestMetrics(limiter)
        limiter.wait()
        task = {"state": "done"}
        self.assertEqual(metrics.apply(task), 1)
        self.assertEqual(task["api_requests"], 1)


class SessionTaskScopeTests(unittest.TestCase):
    def _session(self):
        return PixivSession(_Settings({"rate_limit": 3}), lambda key, value: True)

    def test_task_scope_yields_distinct_clients_and_nests(self):
        session = self._session()
        outer = session.task_scope()
        first = outer.__enter__()
        try:
            nested = session.task_scope()
            self.assertIs(nested.__enter__(), first)
            nested.__exit__(None, None, None)
            self.assertIs(session.client(), first)
        finally:
            outer.__exit__(None, None, None)
        second_scope = session.task_scope()
        second = second_scope.__enter__()
        try:
            self.assertIsNot(second, first)
        finally:
            second_scope.__exit__(None, None, None)

    def test_injected_client_is_reused_and_propagates_to_threads(self):
        session = self._session()
        fake = object()
        session.cached_client = fake
        with session.task_scope() as client:
            self.assertIs(client, fake)
            self.assertIs(session.client(), fake)
            ctx = contextvars.copy_context()
            with ThreadPoolExecutor(max_workers=1) as pool:
                got = pool.submit(ctx.run, session.client).result()
            self.assertIs(got, fake)

    def test_shared_client_is_not_used_inside_task_scope(self):
        session = self._session()
        shared = session.client()
        with session.task_scope() as client:
            self.assertIsNot(client, shared)
            self.assertIs(session.client(), client)
        self.assertIs(session.client(), shared)


class PluginGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin_class = _load_plugin_class()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "root"
        self.root.mkdir(parents=True)
        original = getattr(self.plugin_class, "_resolved_config", None)
        self.plugin_class._resolved_config = {"download_dir": str(self.root)}
        try:
            self.plugin = self.plugin_class({"name": "pixiv-sync"}, {"directories": {}})
        finally:
            self.plugin_class._resolved_config = original
        self.plugin._host = _Host(self.root)

    def tearDown(self):
        self.plugin.on_unload()
        self._tmp.cleanup()

    def test_paths_pin_depth_and_workspace_pinned(self):
        paths = self.plugin.paths
        self.assertEqual(paths.active_depth(), 0)
        paths.begin_task()
        paths.begin_task()
        self.assertEqual(paths.active_depth(), 2)
        self.assertTrue(self.plugin.workspace.pinned())
        paths.finish_task()
        self.assertEqual(paths.active_depth(), 1)
        paths.finish_task()
        self.assertEqual(paths.active_depth(), 0)
        self.assertFalse(self.plugin.workspace.pinned())

    def test_deferred_reset_waits_for_last_pin(self):
        runner = self.plugin.runner
        calls = []
        runner._runtime.reset_root_state = lambda: calls.append("root")
        runner._runtime._deferred_root_reset = True
        self.plugin.workspace.begin()
        runner.after_external_task()
        self.assertEqual(calls, [])
        self.assertTrue(runner._runtime._deferred_root_reset)
        self.plugin.workspace.finish()
        runner.after_external_task()
        self.assertEqual(calls, ["root"])
        self.assertFalse(runner._runtime._deferred_root_reset)

    def test_busy_settings_change_defers_then_applies(self):
        runner = self.plugin.runner
        calls = []
        runner._runtime.reset_root_state = lambda: calls.append("root")
        runner.apply_settings_changed({"download_dir"}, busy=True)
        self.assertTrue(runner._runtime._deferred_root_reset)
        self.assertEqual(calls, [])
        runner.apply_settings_changed({"download_dir"}, busy=False)
        self.assertEqual(calls, ["root"])
        self.assertFalse(runner._runtime._deferred_root_reset)

    def test_foreground_guard_pins_root_and_blocks_background_start(self):
        plugin = self.plugin
        seen = {}

        def fake_download(*args, **kwargs):
            seen["pinned"] = plugin.workspace.pinned()
            seen["busy"] = plugin.guard.foreground_busy
            return {"ok": True}

        plugin.single.download_work = fake_download
        api = plugin.register_api()
        self.assertEqual(api["download_work"]("1", False), {"ok": True})
        self.assertTrue(seen["pinned"])
        self.assertTrue(seen["busy"])
        self.assertFalse(plugin.workspace.pinned())
        self.assertFalse(plugin.guard.foreground_busy)

        started = threading.Event()
        release = threading.Event()

        def blocking_download(*args, **kwargs):
            started.set()
            release.wait(2)
            return {"ok": True}

        plugin.single.download_work = blocking_download
        api = plugin.register_api()
        worker = threading.Thread(target=lambda: api["download_work"]("1", False))
        worker.start()
        self.assertTrue(started.wait(2))
        try:
            rejected = api["recheck_sources"]()
            self.assertFalse(rejected["ok"])
            self.assertIn("有操作正在进行", rejected["error"])
        finally:
            release.set()
            worker.join(2)

    def test_start_guard_serializes_checks(self):
        plugin = self.plugin
        state = {"now": 0, "max": 0}

        def fake_start():
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
            time.sleep(0.05)
            state["now"] -= 1
            return {"ok": True}

        plugin.runner.sync_following = fake_start
        api = plugin.register_api()
        threads = [
            threading.Thread(target=lambda: api["sync_following"]())
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
        self.assertEqual(state["max"], 1)

    def test_status_survives_task_state_error(self):
        class _Boom:
            def state(self):
                raise RuntimeError("boom")

        self.plugin.status._gif_batch = _Boom()
        report = self.plugin.status.report()
        self.assertIsNone(report["gif_batch"])

    def test_other_task_busy_survives_state_error(self):
        class _Boom:
            def state(self):
                raise RuntimeError("boom")

        self.plugin.info_fill = _Boom()
        self.assertFalse(self.plugin.guard.other_busy())


if __name__ == "__main__":
    unittest.main()
