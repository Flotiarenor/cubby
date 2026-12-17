"""全量重建按钮的后端编排：标记置位、自动多轮、完成后清除标记。"""

from __future__ import annotations

import importlib.util
import json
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

from pixiv_sync import download as download_mod
from pixiv_sync import runner as runner_mod
from pixiv_sync import scan as scan_mod


def _load_plugin_class():
    main_path = PIXIV_BACKEND / "main.py"
    spec = importlib.util.spec_from_file_location("pixiv_sync_rebuild_test", str(main_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PixivSyncPlugin


class RebuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin_class = _load_plugin_class()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        cache = self.root / ".cache" / "pixiv-sync"
        cache.mkdir(parents=True)
        (cache / "downloaded_ids.json").write_text(json.dumps({"ids": []}), encoding="utf-8")
        (cache / "failed_ids.json").write_text(json.dumps({"ids": []}), encoding="utf-8")
        original = getattr(self.plugin_class, "_resolved_config", None)
        self.plugin_class._resolved_config = {"download_dir": str(self.root)}
        try:
            self.plugin = self.plugin_class({"name": "pixiv-sync"}, {"directories": {}})
        finally:
            self.plugin_class._resolved_config = original

    def tearDown(self):
        self.plugin.on_unload()
        self._tmp.cleanup()

    def test_begin_backfill_resets_only_when_starting_a_new_round(self):
        db = self.plugin.workspace.db()
        db.save_pending("following", [], {
            "complete": True, "done_uids": [1], "synced_at": 100,
        })
        meta = db.begin_backfill("following")
        self.assertTrue(meta["backfill"])
        self.assertFalse(meta["complete"])
        self.assertEqual(meta["done_uids"], [])
        self.assertEqual(meta["synced_at"], 100)

        db.save_pending("following", [], {
            "backfill": True, "complete": False, "done_uids": [1],
        })
        meta2 = db.begin_backfill("following")
        self.assertEqual(meta2["done_uids"], [1], "已有回补进度不能被重置")

    def test_rebuild_runs_rounds_until_backfill_is_cleared(self):
        seen = []

        def fake_collect(_operand, _task, _ids):
            scan_meta = self.plugin.workspace.db().load_pending("following")[1]
            seen.append(bool((scan_meta or {}).get("backfill")))
            if len(seen) == 1:
                return [], {"backfill": True, "complete": False, "done_uids": [1]}
            return [], {"complete": True, "done_uids": [1, 2], "synced_at": 123}

        with mock.patch.object(self.plugin.session, "authenticate", return_value=None), \
                mock.patch.object(scan_mod, "collect_following_pending", side_effect=fake_collect), \
                mock.patch.object(download_mod, "download_pending", return_value=None), \
                mock.patch.object(runner_mod, "REBUILD_PAUSE_SECONDS", 0):
            self.plugin.runner._run_sync("following", rebuild=True)

        task = self.plugin.runner.task_snapshot()
        self.assertEqual(task["state"], "done")
        self.assertEqual(seen, [True, True])
        meta = self.plugin.workspace.db().load_pending("following")[1]
        self.assertTrue((meta or {}).get("complete"))
        self.assertNotIn("backfill", meta or {})
        self.assertEqual(meta.get("done_uids"), [1, 2])


if __name__ == "__main__":
    unittest.main()
